# Rounds — the web application.
#
# This is NOT the grader image. That one (grader-image/) is the empty box each
# submission runs in; this one serves the site. They are deliberately separate:
# the grader image must contain nothing worth stealing, and this one holds the
# app's code and, at runtime, its database credentials.
#
# Built on the portal's K8s server by scripts/deploy/deploy-rounds.sh, the same
# way exec-server is built: from a clean `git archive`, never a working copy.
#
# Python 3.13 matches the grader image and the version everything was tested on.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Dependencies first, in their own layer, so a code-only change rebuilds in
# seconds instead of reinstalling everything.
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY alembic.ini manage.py seed.py ./
COPY migrations migrations/
COPY app app/

# Never run as root. The app writes nothing to its own filesystem in
# production (PostgreSQL holds all state), so it needs no writable paths.
RUN useradd --system --uid 10001 --no-create-home rounds
USER 10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')" || exit 1

# One worker. Grading is synchronous and the class is small; scale by adding
# replicas, which the startup migration lock already makes safe.
# --proxy-headers so the client IP and scheme come from the portal's nginx.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
