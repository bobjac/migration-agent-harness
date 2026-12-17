FROM python:3.12-slim

LABEL com.azure.containerizationassist.createdby="containerization-assist"
WORKDIR /workspace
ENV HOME=/tmp/copilot COPILOT_HOME=/tmp/copilot PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 COPILOT_CLI_EXTRACT_DIR=/opt/copilot

RUN apt-get update \
    && apt-get install -y --no-install-recommends git ripgrep ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 65532 agent && useradd -M -u 65532 -g 65532 agent \
    && mkdir -p /tmp/copilot
RUN python -m pip install --index-url https://packagefeedproxy.microsoft.io/pypi/simple \
    microsoft-copilot-sdk==2.0.5 'Django>=5.2,<6' \
    'djangorestframework>=3.16,<4' 'fastapi>=0.115,<1' 'httpx>=0.28,<1' \
    && python -c "from copilot._cli_download import download_cli; from copilot._cli_version import CLI_VERSION; assert CLI_VERSION == '1.0.118'; print(download_cli())" \
    && chmod -R a+rX /opt/copilot \
    && ln -s /opt/copilot/prebuilds/linux-x64/copilot /usr/local/bin/copilot-runtime

USER 65532:65532
HEALTHCHECK CMD ["copilot-runtime", "--version"]
CMD ["sleep", "infinity"]
