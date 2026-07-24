# Minimal stand-in for DockerExecutionBackend integration tests.
# Mirrors deploy/Dockerfile.agent-runtime ENTRYPOINT egregore so
# docker run <image> run-sandboxed-job --job-json - matches production.
FROM python:3.13-slim
COPY fake_sandboxed_job_child.py /app/fake_sandboxed_job_child.py
RUN printf '%s\n' '#!/bin/sh' 'exec python3 /app/fake_sandboxed_job_child.py echo' > /usr/local/bin/egregore \
    && chmod +x /usr/local/bin/egregore
ENTRYPOINT ["egregore"]
