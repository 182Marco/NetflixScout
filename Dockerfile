# Backend image (web API, one worker). No data and no secrets inside: the Qdrant storage, the cinema database
# and .env are supplied at run time (docker-compose.yml, see .claude/plans/docker.md).
FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Dependencies first: this layer is reused while requirements.txt does not change.
COPY requirements.txt constraints.docker.txt ./
# constraints.docker.txt pins the transitive opentelemetry packages to the versions the host runs (see the file).
RUN pip install -r requirements.txt -c constraints.docker.txt

# Unprivileged user.
RUN useradd --create-home --uid 10001 netflixscout
COPY --chown=root:root . ./
USER netflixscout

EXPOSE 8000

# /ready, not /health: 200 only when Qdrant answers with the collections and the cinema file reads (web_api/readiness.py).
# urlopen raises on 503, so an unready backend exits 1.
HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/ready', timeout=8).status == 200 else 1)"

# One worker only: the conversation history lives in process memory (web_api/conversations/store.py).
CMD ["uvicorn", "web_api.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
