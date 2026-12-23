"""Application settings, read from the environment (or platform/.env)."""

from __future__ import annotations

import secrets
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# rounds/app/config.py -> the application root
APP_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=APP_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # "dev" relaxes a few guards for local work; "prod" tightens them.
    environment: str = "dev"

    # Signs the session cookie. Generated per-process if unset, which is fine
    # locally (it just logs everyone out on restart) but means every deploy
    # invalidates sessions — set it explicitly in production. The app refuses
    # to start in prod without one (see main.py); start.sh never checked.
    secret_key: str = secrets.token_urlsafe(48)

    database_url: str = f"sqlite:///{APP_DIR / 'data' / 'rounds.db'}"

    # Where the course material lives — the folder holding topics/,
    # challenges/ and solutions/. Only seed.py reads it, when importing the
    # course into the database.
    #
    # This used to be hardcoded as "the directory above this one", which was
    # true only while Rounds sat inside the course repo. It no longer does,
    # and a silently wrong path here does not fail loudly: seed.py would find
    # no topic files and import nothing at all.
    course_root: Path = APP_DIR.parent

    # ------------------------------------------------- training portal SSO
    # Rounds is being integrated into the ITC Training Portal, which owns
    # identity: consultants and staff sign in there (JWT for consultants,
    # Microsoft/MSAL for admin and SME), and arrive here already
    # authenticated. Set this to the portal's own JWT_SECRET to turn that on.
    #
    # EMPTY MEANS OFF, and off is the default on purpose. Rounds still has to
    # run standalone — the current Python batch uses it that way, and the
    # portal link does not exist yet. Local accounts keep working either way;
    # the portal is an additional way in, never a replacement that could
    # strand the tool if the secret is missing or wrong.
    # Where Rounds is mounted in a URL. EMPTY MEANS THE ROOT, which is how it
    # runs standalone and is the default. Set it to "/coding" to live behind
    # the training portal's nginx on the same hostname.
    #
    # nginx must STRIP the prefix when proxying — `proxy_pass http://rounds/`
    # with the trailing slash. The app keeps routing on /dashboard; only the
    # URLs it writes get the prefix. See app/urls.py.
    base_path: str = ""

    portal_jwt_secret: str = ""
    # Pinned, not read from the token. An attacker who can choose the
    # algorithm can choose "none".
    portal_jwt_algo: str = "HS256"

    # How the portal's roles become Rounds roles. The portal has admin, sme,
    # cdm and consultant; Rounds has instructor and trainee.
    #
    # cdm is deliberately UNMAPPED and therefore refused. A CDM is a delivery
    # manager, so mapping them to instructor is tempting — but the instructor
    # view includes the authorship readout (paste ratio, keystroke counts,
    # peer similarity), which is deliberately restricted. Who sees that is a
    # decision for the team, not a default I should pick. Add "cdm:admin"
    # here once it has been agreed.
    portal_role_map: str = "admin:admin,sme:admin,consultant:trainee"

    # Base URL of the portal's exec-server API, used at sign-in to ask which
    # cohort the arriving person belongs to (GET /user/batch). Inside their
    # cluster that is http://exec-server:8891; from outside,
    # https://trainingportal.itcapp.ai/api/exec.
    #
    # EMPTY MEANS OFF. When it is off, or the call fails, sign-in still
    # succeeds and the person keeps whatever enrolment they already had —
    # a portal that is slow or down must not stop someone opening a
    # challenge they are already enrolled on.
    portal_api_base: str = ""
    portal_api_timeout_sec: float = 3.0

    # "docker"     — production on a host with a Docker daemon.
    # "kubernetes" — production inside a cluster: a locked-down Job per
    #                submission. See deploy/portal/grading/.
    # "subprocess" — your laptop only.
    # "disabled"   — runs nothing; for a deployment with no safe sandbox yet.
    #                Submissions are saved and marked "not graded".
    sandbox_backend: str = "subprocess"
    docker_image: str = "rounds-grader:latest"

    # ------------------------------------------------- kubernetes backend only
    # The namespace grading pods run in. It must hold nothing else: its
    # deny-all NetworkPolicy and "restricted" pod security apply to every pod
    # in it, and Rounds' service account may create Jobs there.
    k8s_namespace: str = "rounds-grading"
    # The grader image (grader-image/), as the cluster's nodes pull it.
    k8s_grader_image: str = "rounds-grader:latest"
    # EMPTY MEANS IN-CLUSTER: the pod's own service account token and CA. Set
    # it only to point at `kubectl proxy` (e.g. http://127.0.0.1:8001) while
    # developing on a laptop.
    k8s_api_url: str = ""
    # Optional RuntimeClass for the grading pods, e.g. "gvisor", once the
    # cluster has one. Empty uses the node's default runtime.
    k8s_runtime_class: str = ""

    # Escape hatch for the production guard in main.py. Leave this alone unless
    # you genuinely understand that you are running untrusted code unsandboxed.
    allow_unsafe_sandbox_in_prod: bool = False

    # ---------------------------------------------------------------- dev only
    # Accept ANY password for ANY existing account, and skip the
    # change-password prompt. Lets you hop between an instructor and several
    # trainees while working on the design, without juggling credentials.
    #
    # Hard-wired to be impossible in production: main.py refuses to start if
    # this is true while ENVIRONMENT=prod, with no override flag. It is not a
    # convenience you can accidentally ship — the app simply will not boot.
    dev_login_any_password: bool = False

    # Ceilings applied on top of each challenge's own limits.
    max_time_limit_sec: float = 15.0
    max_memory_limit_mb: int = 512
    max_code_bytes: int = 100_000

    # How many submissions one trainee may make per challenge per minute.
    # Auto-grading means each submission spawns real processes, so this is
    # what stops one person (or one runaway browser tab) saturating the box.
    submit_rate_per_minute: int = 12

    session_max_age_days: int = 14

    @property
    def is_prod(self) -> bool:
        return self.environment.lower() in {"prod", "production"}


settings = Settings()
