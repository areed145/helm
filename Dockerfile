FROM python:3.13-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir ".[all]" && useradd --system --home /var/lib/helm helm && mkdir -p /var/lib/helm /etc/helm \
    && chown helm /var/lib/helm
USER helm
ENV HELM_CONFIG=/etc/helm/helm.yaml HELM_STORE=sqlite:////var/lib/helm/helm.db PYTHONUNBUFFERED=1
EXPOSE 8102
VOLUME ["/var/lib/helm"]
HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8102/healthz')"
CMD ["helm", "serve"]
