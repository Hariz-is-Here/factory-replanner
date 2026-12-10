FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN useradd --create-home --uid 1000 app
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY prompts ./prompts
RUN pip install -e . && mkdir -p logs && chown app logs

USER app
EXPOSE 8095
HEALTHCHECK --interval=30s --timeout=5s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8095/health', timeout=4)"]
CMD ["replan", "--help"]
