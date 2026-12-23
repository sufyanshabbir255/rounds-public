"""
Kubernetes backend for the grading sandbox: one locked-down Job per submission.

READ app/grader/sandbox.py's header first. This module is part of the sandbox:
the pod spec below is the whole of the containment, and every field in
_pod_spec() is there for a reason written next to it. Do not drop one to make a
cluster accept the pod; fix the cluster.

WHY A JOB PER SUBMISSION, NOT PER TEST CASE. A pod costs a second or more to
schedule and start. All of a submission's cases run in one pod, one after
another, under the same launcher the Docker backend uses (sandbox._LAUNCHER, in
"kubernetes" mode), which wipes the scratch dir and kills every process between
cases so each case still starts clean.

WHY A JOB, NOT A BARE POD. ttlSecondsAfterFinished: if Rounds dies between
creating the Job and deleting it, the cluster still cleans up after itself.
backoffLimit 0, so a failed run is never retried behind our back.

WHAT THE CLUSTER MUST PROVIDE (deploy/portal/grading/ has the manifests, and
deploy/attack_sandbox.py proves each one on the real cluster):

  * a namespace that holds nothing else, labelled pod-security "restricted";
  * a deny-all NetworkPolicy in it, AND a CNI that enforces NetworkPolicy —
    a policy on a cluster that ignores policies does nothing, silently;
  * RBAC for Rounds' service account: create/get/delete Jobs, list/get pods,
    get pods/log there; nothing else anywhere.

WHAT KUBERNETES CAN'T EXPRESS, AND WHAT COVERS IT INSTEAD:

  * no per-pod ulimit        -> the launcher sets RLIMIT_FSIZE/CORE itself;
  * no per-pod pid cap       -> RLIMIT_NPROC on SANDBOX_UID, which counts every
    (unless kubelet sets        grading process on the node. That only works if
    podPidsLimit)               nothing else on the node runs as SANDBOX_UID;
  * NetworkPolicy is applied -> the launcher's NETWORK GATE: no submission code
    ASYNCHRONOUSLY (measured:   runs until the API service is unreachable from
    ~1s of open network on a    the pod. A CNI that never enforces the policy
    new k3s pod)                makes every run a grader error, not a leak;
  * no noexec mounts         -> /tmp is NOT writable here. The only writable
                                place is the runtime's own /dev/shm, which is
                                noexec and charged to the pod's memory limit.
"""

from __future__ import annotations

import base64
import json
import math
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from .sandbox import MAX_OUTPUT_BYTES, MAX_WRITE_BYTES, RunResult, _LAUNCHER, _tidy_trace, _truncate

#: The uid every grading process runs as. Deliberately not 65534 ("nobody"),
#: which node agents such as node-exporter also use: RLIMIT_NPROC counts all
#: processes of a uid on the node, so a shared uid would let a fork bomb starve
#: them, and their threads would eat our budget.
SANDBOX_UID = 61000

#: RLIMIT_NPROC for submissions: processes + threads of SANDBOX_UID per NODE,
#: across all grading pods there. A backstop for clusters with no podPidsLimit;
#: a program that never forks or threads is never affected by it.
NPROC_PER_NODE = 512

#: Test inputs travel base64-encoded in environment variables (see the launcher
#: for why). Linux caps one variable at 128 KiB, so inputs are split.
_ENV_CHUNK = 96 * 1024
#: Keeps the Job object well under the API server's request size limit.
_MAX_PAYLOAD = 768 * 1024

#: Seconds allowed for scheduling, image pull, container start and the
#: launcher's network gate (up to 20s), on top of the cases' own time.
_START_GRACE = 45
_POLL_SEC = 0.2

#: Container waiting reasons that will not fix themselves: fail fast as a grader
#: error instead of making the trainee wait out the deadline.
_FATAL_WAITING = {
    "ErrImagePull", "ImagePullBackOff", "InvalidImageName",
    "CreateContainerConfigError", "CreateContainerError", "RunContainerError",
}

_SA_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"


class KubernetesUnavailable(Exception):
    pass


class _Api:
    """The four calls we need, over urllib. No client library: the official
    one pulls in a dozen packages to make the same handful of requests."""

    def __init__(self, url: str):
        if url:
            # kubectl proxy on a laptop: it authenticates for us.
            self.base, self.ctx, self.token_path = url.rstrip("/"), None, None
            return
        host = os.environ.get("KUBERNETES_SERVICE_HOST")
        port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
        if not host:
            raise KubernetesUnavailable(
                "not running inside a cluster, and K8S_API_URL is empty"
            )
        if ":" in host:
            host = f"[{host}]"
        self.base = f"https://{host}:{port}"
        self.ctx = ssl.create_default_context(cafile=f"{_SA_DIR}/ca.crt")
        self.token_path = f"{_SA_DIR}/token"

    def call(self, method: str, path: str, body: dict | None = None,
             limit: int = 1 << 20, timeout: float = 15) -> tuple[int, bytes]:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if self.token_path:
            # Re-read every time: bound service-account tokens rotate.
            with open(self.token_path) as fh:
                req.add_header("Authorization", "Bearer " + fh.read().strip())
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=self.ctx) as resp:
                # Bounded read: nothing the API (or a pod's log) sends can make
                # the grader hold more than `limit` bytes.
                return resp.status, resp.read(limit)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(4096)


class KubernetesJobRunner:
    """Runs each submission as a Job in a dedicated, locked-down namespace."""

    name = "kubernetes"
    safe_for_production = True
    uid = SANDBOX_UID

    def __init__(self, namespace: str, image: str, api_url: str = "",
                 runtime_class: str = ""):
        self.namespace = namespace
        self.image = image
        self.api_url = api_url
        self.runtime_class = runtime_class
        self._api: _Api | None = None
        self._canary: str | None = None

    def api(self) -> _Api:
        if self._api is None:
            self._api = _Api(self.api_url)
        return self._api

    # ------------------------------------------------------------ startup check

    def available(self) -> tuple[bool, str]:
        """Can we run grading pods, and is the namespace walled off? Checked
        at startup so a missing piece is a loud refusal, not every submission
        quietly becoming a grader error."""
        try:
            api = self.api()
            needed = [
                ("create", "batch", "jobs", ""),
                ("delete", "batch", "jobs", ""),
                ("list", "", "pods", ""),
                ("get", "", "pods", "log"),
                ("get", "networking.k8s.io", "networkpolicies", ""),
            ]
            for verb, group, resource, sub in needed:
                status, data = api.call(
                    "POST", "/apis/authorization.k8s.io/v1/selfsubjectaccessreviews",
                    {"apiVersion": "authorization.k8s.io/v1",
                     "kind": "SelfSubjectAccessReview",
                     "spec": {"resourceAttributes": {
                         "namespace": self.namespace, "verb": verb,
                         "group": group, "resource": resource,
                         "subresource": sub}}},
                )
                if status != 201:
                    return False, f"access review failed: HTTP {status} {data[:200]!r}"
                if not json.loads(data).get("status", {}).get("allowed"):
                    what = resource + (f"/{sub}" if sub else "")
                    return False, (
                        f"service account may not {verb} {what} in namespace "
                        f"'{self.namespace}' — apply deploy/portal/grading/"
                    )

            # The policy must exist and must deny everything. Whether the CNI
            # actually ENFORCES it only a real connection attempt can tell:
            # that is deploy/attack_sandbox.py's "no network" case.
            status, data = api.call(
                "GET", f"/apis/networking.k8s.io/v1/namespaces/{self.namespace}"
                       "/networkpolicies/deny-all")
            if status != 200:
                return False, (
                    f"no 'deny-all' NetworkPolicy in namespace '{self.namespace}' "
                    f"(HTTP {status}) — grading pods would have network access"
                )
            spec = json.loads(data).get("spec", {})
            if (spec.get("podSelector") not in ({}, None)
                    or set(spec.get("policyTypes", [])) != {"Ingress", "Egress"}
                    or spec.get("ingress") or spec.get("egress")):
                return False, (
                    f"NetworkPolicy 'deny-all' in '{self.namespace}' does not deny "
                    "all ingress and egress for every pod"
                )
        except (KubernetesUnavailable, OSError, ValueError) as exc:
            return False, f"kubernetes API unreachable: {exc}"
        return True, ""

    # ------------------------------------------------------------------ running

    def run(self, code: str, stdin: str, time_limit_sec: float,
            memory_limit_mb: int) -> RunResult:
        return self.run_many(code, [stdin], time_limit_sec, memory_limit_mb)[0]

    def run_many(self, code: str, stdins: list[str], time_limit_sec: float,
                 memory_limit_mb: int) -> list[RunResult]:
        n = len(stdins)
        if n == 0:
            return []

        def all_failed(why: str) -> list[RunResult]:
            # Only for failures that are ours. Anything the submission can
            # cause must come back as ITS result, never as a grader error —
            # otherwise it could make its own wrong answers unscored.
            return [RunResult("", "", -1, 0, False, internal_error=why)
                    for _ in range(n)]

        env = [{"name": "ROUNDS_CASES", "value": str(n)}]
        payload = len(code.encode("utf-8"))
        for i, stdin in enumerate(stdins):
            # base64, also because Kubernetes expands $(VAR) inside env values.
            b64 = base64.b64encode(stdin.encode("utf-8")).decode()
            payload += len(b64)
            for j, at in enumerate(range(0, len(b64), _ENV_CHUNK)):
                env.append({"name": f"ROUNDS_CASE_{i}_{j}",
                            "value": b64[at:at + _ENV_CHUNK]})
        if payload > _MAX_PAYLOAD:
            return all_failed(
                f"code plus test input is {payload} bytes; the kubernetes "
                f"backend carries at most {_MAX_PAYLOAD}"
            )

        try:
            api = self.api()
        except KubernetesUnavailable as exc:
            return all_failed(str(exc))

        name = f"grade-{uuid.uuid4().hex[:12]}"
        deadline = math.ceil(n * (time_limit_sec + 1)) + _START_GRACE
        started = time.perf_counter()
        jobs = f"/apis/batch/v1/namespaces/{self.namespace}/jobs"
        try:
            status, data = api.call(
                "POST", jobs,
                self._job(name, code, env, time_limit_sec, memory_limit_mb, deadline))
            if status != 201:
                return all_failed(
                    f"could not create grading job: HTTP {status} "
                    f"{data[:300].decode('utf-8', 'replace')}")

            pod, why = self._wait(api, name, started + deadline + 10)
            if pod is None:
                return all_failed(why)
            log = self._read_log(api, pod["metadata"]["name"], n)
            return self._results(log, n, pod, all_failed)
        except (OSError, ValueError) as exc:          # URLError is an OSError
            return all_failed(f"kubernetes API error: {exc}")
        finally:
            try:
                api.call("DELETE", f"{jobs}/{name}?propagationPolicy=Background")
            except OSError:
                pass                     # ttlSecondsAfterFinished cleans up

    def _job(self, name: str, code: str, env: list[dict], time_limit_sec: float,
             memory_limit_mb: int, deadline: int) -> dict:
        labels = {"app.kubernetes.io/name": "rounds-grader", "rounds-grade": name}
        return {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {"name": name, "labels": labels},
            "spec": {
                "backoffLimit": 0,                 # never retry behind our back
                "activeDeadlineSeconds": deadline,  # backstop; the launcher times cases
                "ttlSecondsAfterFinished": 120,    # cleaned up even if we die
                "template": {
                    "metadata": {
                        "labels": labels,
                        # The code reaches the pod as a READ-ONLY file through
                        # the downward API: no ConfigMap to create, no extra
                        # RBAC, and the program can't rewrite its own source.
                        "annotations": {"rounds/code": code},
                    },
                    "spec": self._pod_spec(env, time_limit_sec, memory_limit_mb),
                },
            },
        }

    def canary(self) -> str:
        """An address any pod can reach UNLESS its network is cut off: the
        cluster API's service. The launcher waits for it to become
        unreachable before running anything (see the network gate there)."""
        if self._canary is None:
            host = os.environ.get("KUBERNETES_SERVICE_HOST")
            port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
            if not host:
                # Off-cluster (kubectl proxy): ask the API where it lives.
                status, data = self.api().call(
                    "GET", "/api/v1/namespaces/default/services/kubernetes")
                if status != 200:
                    raise ValueError(
                        "cannot find the cluster API's service address to use "
                        f"as the network canary (HTTP {status})")
                svc = json.loads(data)["spec"]
                host, port = svc["clusterIP"], str(svc["ports"][0]["port"])
            self._canary = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        return self._canary

    def _pod_spec(self, env: list[dict], time_limit_sec: float,
                  memory_limit_mb: int) -> dict:
        memory = f"{memory_limit_mb}Mi"
        canary = self.canary()
        spec = {
            "restartPolicy": "Never",
            "terminationGracePeriodSeconds": 0,
            # No API credentials inside the sandbox, and no list of the
            # cluster's services in its environment.
            "automountServiceAccountToken": False,
            "enableServiceLinks": False,
            # No resolver to ask. (The NetworkPolicy blocks DNS anyway.)
            "dnsPolicy": "None",
            "dnsConfig": {"nameservers": ["127.0.0.1"]},
            "securityContext": {
                "runAsUser": SANDBOX_UID,
                "runAsGroup": SANDBOX_UID,
                "runAsNonRoot": True,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
            "containers": [{
                "name": "grader",
                "image": self.image,
                "imagePullPolicy": "IfNotPresent",
                "command": [
                    "python3", "-I", "-B", "-c", _LAUNCHER, "kubernetes",
                    str(time_limit_sec), str(MAX_OUTPUT_BYTES),
                    str(MAX_WRITE_BYTES), str(NPROC_PER_NODE), canary,
                ],
                "workingDir": "/tmp",
                "env": env,
                "resources": {
                    "limits": {"memory": memory, "cpu": "1",
                               "ephemeral-storage": "64Mi"},
                    "requests": {"memory": memory, "cpu": "100m",
                                 "ephemeral-storage": "64Mi"},
                },
                "securityContext": {
                    "privileged": False,
                    "allowPrivilegeEscalation": False,
                    "readOnlyRootFilesystem": True,
                    "capabilities": {"drop": ["ALL"]},
                },
                "volumeMounts": [
                    {"name": "submission", "mountPath": "/sandbox", "readOnly": True},
                ],
            }],
            "volumes": [{
                "name": "submission",
                "downwardAPI": {
                    "defaultMode": 0o444,
                    "items": [{
                        "path": "solution.py",
                        "fieldRef": {"fieldPath": "metadata.annotations['rounds/code']"},
                    }],
                },
            }],
        }
        if self.runtime_class:
            spec["runtimeClassName"] = self.runtime_class
        return spec

    def _wait(self, api: _Api, name: str, give_up_at: float) -> tuple[dict | None, str]:
        """Poll until the pod has finished. Returns (pod, "") or (None, why)."""
        selector = urllib.parse.quote(f"rounds-grade={name}")
        path = f"/api/v1/namespaces/{self.namespace}/pods?labelSelector={selector}"
        last = "no grading pod was created"
        while time.perf_counter() < give_up_at:
            status, data = api.call("GET", path)
            if status != 200:
                return None, f"could not read grading pod: HTTP {status}"
            items = json.loads(data).get("items", [])
            if items:
                pod = items[0]
                phase = pod.get("status", {}).get("phase", "")
                if phase in ("Succeeded", "Failed"):
                    return pod, ""
                for cs in pod.get("status", {}).get("containerStatuses", []) or []:
                    waiting = (cs.get("state") or {}).get("waiting") or {}
                    if waiting.get("reason") in _FATAL_WAITING:
                        return None, (f"grading pod cannot start: {waiting['reason']}: "
                                      f"{waiting.get('message', '')}"[:500])
                last = f"grading pod still {phase or 'unknown'}"
            time.sleep(_POLL_SEC)
        return None, (f"{last} after the deadline (check the namespace's "
                      f"ResourceQuota, pod security and `kubectl get events "
                      f"-n {self.namespace}`)")

    def _read_log(self, api: _Api, pod: str, n: int) -> bytes:
        # Exactly as much as the launcher can legitimately write, and no more:
        # each case is one line carrying two base64'd outputs of at most
        # MAX_OUTPUT_BYTES + 1 each.
        per_case = 2 * (4 * (MAX_OUTPUT_BYTES + 3) // 3) + 512
        limit = n * per_case + 4096
        status, data = api.call(
            "GET", f"/api/v1/namespaces/{self.namespace}/pods/{pod}/log"
                   f"?container=grader&limitBytes={limit}",
            limit=limit)
        if status != 200:
            raise ValueError(f"could not read grading log: HTTP {status}")
        return data

    def _results(self, log: bytes, n: int, pod: dict, all_failed) -> list[RunResult]:
        cases: list[dict] = []
        stray: list[bytes] = []
        for line in log.split(b"\n"):
            if line.startswith(b"ROUNDS-SANDBOX-CASE "):
                cases.append(json.loads(line[len(b"ROUNDS-SANDBOX-CASE "):]))
            elif line.startswith(b"ROUNDS-SANDBOX-STATUS "):
                status = json.loads(line[len(b"ROUNDS-SANDBOX-STATUS "):])
                return all_failed(status.get("error") or "sandbox launcher failed")
            elif line.strip() and line != b"ROUNDS-SANDBOX-DONE":
                stray.append(line)

        results = []
        for case in cases[:n]:
            rc = case["rc"]
            err = _truncate(base64.b64decode(case["err"]))
            if rc == -9 and not case["timed_out"]:
                # SIGKILL that wasn't ours: the memory cgroup's OOM killer.
                err = err or "Killed - exceeded the memory limit."
            elif rc == -25:
                err = err or "Killed - wrote more than the output limit."
            results.append(RunResult(
                stdout=_truncate(base64.b64decode(case["out"])),
                stderr=_tidy_trace(err),
                exit_code=rc,
                runtime_ms=case["ms"],
                timed_out=bool(case["timed_out"]),
            ))
        if len(results) == n:
            return results

        # The launcher stopped before the last case. Decide whose fault it is.
        state = {}
        for cs in pod.get("status", {}).get("containerStatuses", []) or []:
            state = (cs.get("state") or {}).get("terminated") or {}
        reason = state.get("reason") or pod.get("status", {}).get("reason", "")
        if reason == "OOMKilled":
            # The program's memory use took the whole pod down, launcher and
            # all. That is the program's result, for this case and the ones
            # that never got to run.
            filler = RunResult("", "Killed - exceeded the memory limit.", 137, 0, False)
        elif reason == "DeadlineExceeded" and results:
            # Cases had been running; the program used up the pod's time.
            filler = RunResult("", "", -1, 0, True)
        else:
            text = b"\n".join(stray)[-500:].decode("utf-8", "replace")
            return all_failed(
                f"grading pod ended early ({reason or 'no reason given'}): {text}")
        return results + [filler] * (n - len(results))
