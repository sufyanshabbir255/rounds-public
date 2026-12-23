# Minimal image for executing untrusted student Python.
#
# Deliberately contains nothing but a Python interpreter: no pip, no shell
# utilities worth having, no credentials, no course data. If someone does break
# out of the interpreter, there is nothing here to find.
#
# Build (on the server, once):
#     docker build -t rounds-grader:latest rounds/grader-image/
FROM python:3.13-slim

# Drop pip and setuptools — students don't install anything, and their absence
# removes an obvious way to pull code in if the network were ever misconfigured.
RUN pip uninstall -y pip setuptools wheel 2>/dev/null || true

# The container is also run with --user 65534, --read-only and --network none
# by the caller; this is defence in depth, not the only layer.
USER 65534:65534

WORKDIR /tmp
ENTRYPOINT []
