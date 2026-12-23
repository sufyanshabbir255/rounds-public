# Turning grading on inside the portal cluster

Rounds ships to the portal with `SANDBOX_BACKEND=disabled`: nothing anyone submits is
run. This folder is how to switch grading on **without** adding anything the cluster
doesn't already run. Each submission becomes a Kubernetes Job in a walled-off namespace.
There's no Docker daemon, no SSH, and no shared account.

**Do not** point Rounds at the portal's own `/api/exec/run` instead. It is built for labs,
not for isolating untrusted graded code (see `docs/portal-handoff.md`, note 3).

Everything here is a **one-time** step by someone with cluster-admin, in this order.
Step 4 is a hard gate.

---

## What was proven, and where

On 2026-12-22, on a local k3s 1.35 cluster (Colima, Docker runtime, flannel +
kube-router) set up to mirror the portal:

- `deploy/attack_sandbox.py kubernetes` passed **22/22** when run **from a pod in
  `itc-training` as the `rounds` service account**, so in-cluster auth, RBAC, pod security
  and network policy were all tested together.
- Every seeded challenge graded the same as under the Docker and subprocess backends.
- With the deny-all policy deleted, Rounds **refused to run** submissions, reporting a
  grader error. It did not run them with network access.

None of this proves the **portal's** cluster. Its CNI, kernel and node setup are
different. Step 4 is how you prove it there.

---

## Step 1 — the namespace, its walls, and Rounds' permissions

```bash
kubectl apply -f deploy/portal/grading/grading.yaml
```

This creates:

| Object | Why |
|---|---|
| Namespace `rounds-grading`, pod-security `restricted` | The API server rejects any pod here that could run as root, escalate, keep capabilities, or skip seccomp, even if a later Rounds change forgets one (verified: a privileged pod is refused). |
| NetworkPolicy `deny-all` | No traffic in or out of any grading pod. |
| ResourceQuota `grading-ceiling` | At most 20 grading pods, 20 CPU and 10 GiB at once. Past that, submissions wait and then come back as "grader error", instead of starving the portal. Tune it to the node. |
| ServiceAccount `itc-training/rounds` plus a Role | Rounds may create, get and delete Jobs, read pods and their logs, and read the policy, **only in `rounds-grading`**. In `itc-training` it gets nothing (verified with `kubectl auth can-i --list`). |

## Step 2 — the grader image

This is the empty box each submission runs in (`grader-image/`). It's **not** the Rounds
image. Build it on the K8s server the same way Rounds is built, and push it to the same
registry:

```bash
docker build -t localhost:5000/rounds-grader:1 services/rounds/grader-image/
docker push localhost:5000/rounds-grader:1
```

Use a new tag whenever `grader-image/Dockerfile` changes. Grading pods use
`imagePullPolicy: IfNotPresent`, so reusing a tag would keep stale copies on nodes.

## Step 3 — point Rounds at it

Make these changes in `IAC/k8s/rounds/deployment.yaml`, then apply it:

```yaml
    spec:
      serviceAccountName: rounds          # was: the namespace default
      automountServiceAccountToken: true  # was: false. Rounds now calls the API.
      ...
          env:
            - name: SANDBOX_BACKEND
              value: "kubernetes"           # was: "disabled"
            - name: K8S_GRADER_IMAGE
              value: "localhost:5000/rounds-grader:1"
```

The token Rounds now holds can only touch `rounds-grading` (step 1). That is the price of
grading, and it's kept as small as Kubernetes allows.

When Rounds starts, it checks it has every permission it needs and that `deny-all`
exists and denies everything. If either is missing, it **refuses to start**. Because the
rollout is `maxUnavailable: 0`, a pod that refuses to start never replaces the running
one.

## Step 4 — prove it ON THIS CLUSTER (hard gate)

Run the attack suite from inside the cluster, as Rounds' own service account and with
Rounds' own image:

```bash
kubectl apply -f - <<'EOF'
apiVersion: v1
kind: Pod
metadata: {name: rounds-attack, namespace: itc-training}
spec:
  serviceAccountName: rounds
  restartPolicy: Never
  securityContext: {runAsNonRoot: true, runAsUser: 10001}
  containers:
    - name: attack
      image: localhost:5000/rounds:<the tag deploy-rounds.sh printed>
      command: ["python", "deploy/attack_sandbox.py", "kubernetes"]
      env: [{name: K8S_GRADER_IMAGE, value: "localhost:5000/rounds-grader:1"}]
EOF
kubectl logs -f rounds-attack -n itc-training     # must end "Sandbox holds."
kubectl delete pod rounds-attack -n itc-training
```

The Rounds image doesn't contain `deploy/` (see `.dockerignore`). Copy
`deploy/attack_sandbox.py` in with `kubectl cp` before running it, or build a one-off
image that adds it, as was done for the local test.

**Any FAIL means grading stays off.** The ones most likely to differ from the local
cluster:

- **"no network"**: depends on the portal's CNI enforcing NetworkPolicy. If it doesn't,
  Rounds won't leak. Every run comes back as the grader error "network isolation is not
  in effect", and this case fails. The fix is a CNI that enforces policies, not a change
  to Rounds.
- **"fork bomb hits the pid limit"**: see the PID note below.

---

## What the cluster must provide, and why

- **A CNI that enforces NetworkPolicy.** Enforcement is asynchronous even where it
  works: on k3s a new pod had about **1 second of open network** before `deny-all`
  applied. Rounds' launcher therefore runs no submission code until the pod can no
  longer reach the cluster API's service address. It waits up to 20 seconds and
  otherwise refuses to run. This adds about 1s to each submission.
- **No other workload on the nodes running as uid 61000.** Kubernetes has no per-pod
  process limit unless the kubelet sets `podPidsLimit`; the local cluster's is `-1`,
  meaning none. The backstop is `RLIMIT_NPROC=512`, which counts every process of the
  grading uid on a node, across all grading pods. Setting `podPidsLimit` on the kubelet
  (for example 256) would give a proper per-pod cap. That's a node-level decision for
  the team.
- **Optional, stronger: gVisor.** Containers share the node's kernel, so a kernel exploit
  escapes one. If the cluster gains a gVisor `RuntimeClass`, set `K8S_RUNTIME_CLASS=gvisor`,
  re-run step 4, and grading pods get their own kernel.

## What grading costs

- **Time:** 3–7 seconds per submission locally, sometimes 10. All test cases run in
  **one** pod, so this doesn't grow with the number of tests. Docker takes about 0.3s
  plus the tests, so trainees will notice the difference.
- **Memory:** about 10 MB of each challenge's memory limit goes to the launcher process
  inside the pod.
- **Writing files:** submissions can write files only to `/dev/shm`, which is also their
  working directory and `TMPDIR`. Kubernetes can't mount a writable directory `noexec`,
  so `/tmp` is read-only here. None of the current course's challenges write files.

## Turning it off again

Set `SANDBOX_BACKEND=disabled` on the Deployment. Submissions are saved and marked
"not graded" again. The namespace can stay.
