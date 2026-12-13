# Hugging Face Space image. It downloads BriefHound from its public GitHub repository and runs it
# the same way as the project's own Dockerfile, so the Space needs only this file and README.md.
# Keys come from the Space's Secrets, which the Space passes to the container as environment
# variables. Saved data lives in the container and resets when the Space restarts.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app \
    DATA_DIR=/app/data \
    PORT=8000 \
    FRAME_ANCESTORS="https://huggingface.co"

WORKDIR /app

# Spaces run the container as user 1000.
RUN useradd --create-home --uid 1000 app && chown app:app /app

# Docker re-downloads this archive on every build and reuses the cached layers only while it is
# unchanged, so a new commit on main always reaches the Space after a rebuild.
ARG SOURCE=https://github.com/kritikGianta/BriefHound/archive/refs/heads/main.tar.gz
ADD ${SOURCE} /tmp/source.tar.gz
RUN tar -xzf /tmp/source.tar.gz --strip-components=1 -C /app \
    && rm /tmp/source.tar.gz \
    && pip install -r requirements.txt \
    && mkdir -p /app/data \
    && chown -R app:app /app

USER app

EXPOSE 8000

CMD ["sh", "-c", "exec uvicorn briefhound.web:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
