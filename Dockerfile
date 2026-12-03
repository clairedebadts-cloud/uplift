# Uplift worker image. Built for Fly.io (Frankfurt) but NOT deployed yet: the worker runs locally
# for now (see README "Moving the worker to Fly.io").
# No secrets in the image: everything comes from the host's secret store as environment variables.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN pip install --no-cache-dir "uv==0.9.*" && useradd --create-home --uid 10001 uplift
WORKDIR /app

COPY requirements.txt .
RUN uv pip install --system --no-cache -r requirements.txt

COPY uplift/ uplift/
COPY prompts/ prompts/
COPY context/ context/

# Temporary run directories live in the container's /tmp and are deleted after every job.
USER uplift
CMD ["python", "-m", "uplift.worker"]
