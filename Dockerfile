# syntax=docker/dockerfile:1
FROM node:24-bookworm-slim

ARG CODEX_VERSION
ARG DSH_VERSION=0.2.2-rc.1
ARG AGY_VERSION=latest

ENV TZ=Asia/Shanghai
ENV HOME=/home/codex
ENV CODEX_VERSION=${CODEX_VERSION}
ENV CODEX_BIN=/usr/local/bin/codex-real
ENV PATH="/opt/codex/bin:/usr/local/bin:/home/codex/.local/bin:${PATH}"

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
      git \
      gh \
      curl \
      wget \
      vim \
      nano \
      tmux \
      ca-certificates \
      openssh-client \
      openssl \
      util-linux \
      bash \
      less \
      ripgrep \
      bubblewrap \
      jq \
      python3 \
      python3-pip \
      procps \
      lsof \
      file \
      tar \
      gzip \
      xz-utils \
      zip \
      unzip \
      && rm -rf /var/lib/apt/lists/*

RUN mkdir -p /home/codex /workspace

RUN --mount=type=cache,id=codex-dev-npm,target=/var/cache/codex-npm,sharing=locked \
    npm_config_cache=/var/cache/codex-npm \
    npm_config_fetch_timeout=60000 \
    npm_config_fetch_retries=2 \
    npm install -g @openai/codex@${CODEX_VERSION} ws @deepseek-ai/dsh@${DSH_VERSION} && \
    dsh --version

COPY docker/install-web-tools /tmp/install-web-tools
RUN bash /tmp/install-web-tools && rm /tmp/install-web-tools

# Pin the public xAI artifact to the version used in the persistent install.
RUN set -eu; \
    tmp="$(mktemp)"; \
    trap 'rm -f "$tmp"' EXIT; \
    curl -fsSL --retry 3 --max-time 240 \
      https://storage.googleapis.com/grok-build-public-artifacts/cli/grok-1.0.100-linux-x86_64 \
      -o "$tmp"; \
    printf '%s  %s\n' 0d124621fd4e6fa9267fb9983779c037d9df0a4b47b0acc23724c9cae5924cba "$tmp" | sha256sum -c -; \
    install -D -m 755 "$tmp" /opt/grok/bin/grok; \
    /opt/grok/bin/grok --version

# Keep the wrapper entry point outside npm's global bin directory so
# an in-container npm upgrade cannot overwrite it. Retain codex-real for
# non-interactive commands.
COPY docker/codex-real-wrapper /usr/local/bin/codex-real
COPY docker/codex-wrapper /opt/codex/bin/codex
COPY docker/codex-terminal-guard.py /opt/codex/bin/codex-terminal-guard.py
COPY docker/codex-terminal-idle.cjs /opt/codex/bin/codex-terminal-idle.cjs
COPY docker/codex-terminal-proxy.cjs /opt/codex/bin/codex-terminal-proxy.cjs
COPY docker/agy-wrapper /opt/codex/bin/agy
COPY docker/grok-wrapper /opt/codex/bin/grok
COPY docker/magpie-wrapper /opt/codex/bin/magpie
COPY docker/codex-tools /usr/local/bin/codex-tools
COPY docker/codex-magpie /usr/local/bin/codex-magpie
COPY docker/codex-agent-console docker/magpie-agent-console-bridge.cjs /usr/local/bin/
COPY docker/t3-magpie-quota docker/t3-magpie-quota-setup.py /opt/codex/bin/
COPY docker/t3-agy-bridge /opt/codex/bin/t3-agy-bridge
COPY docker/t3-bark-pusher /opt/codex/bin/t3-bark-pusher
COPY docker/codex-dsh-web /usr/local/bin/codex-dsh-web
COPY docker/codex-path.sh /etc/profile.d/codex-path.sh
RUN chmod +x /opt/codex/bin/* /usr/local/bin/codex-real /usr/local/bin/codex-tools /usr/local/bin/codex-magpie /usr/local/bin/codex-agent-console /usr/local/bin/magpie-agent-console-bridge.cjs /usr/local/bin/codex-dsh-web && \
    chmod 0644 /opt/codex/bin/t3-magpie-quota-setup.py

# AGY_VERSION invalidates this layer when the upstream Antigravity release changes.
# The official installer downloads the current binary and verifies its SHA-512 digest.
RUN echo "Installing Antigravity CLI ${AGY_VERSION}" && \
    curl -fsSL https://antigravity.google/cli/install.sh | \
      bash -s -- --dir /usr/local/bin && \
    agy --version

COPY docker/start-codex-container.sh /usr/local/bin/start-codex-container
COPY docker/codex-supervisor-new-thread /usr/local/bin/codex-supervisor-new-thread
COPY docker/codex-supervisor-run-thread /usr/local/bin/codex-supervisor-run-thread
COPY docker/codex-supervisor-turn-monitor.mjs /usr/local/bin/codex-supervisor-turn-monitor.mjs
COPY docker/codex-warmup-scheduler /usr/local/bin/codex-warmup-scheduler
COPY docker/codex-supervisor.toml /usr/local/share/codex-supervisor/config.toml

RUN chmod +x \
      /usr/local/bin/start-codex-container \
      /usr/local/bin/codex-supervisor-new-thread \
      /usr/local/bin/codex-supervisor-run-thread \
      /usr/local/bin/codex-supervisor-turn-monitor.mjs \
      /usr/local/bin/codex-warmup-scheduler && \
    chmod 0644 /usr/local/share/codex-supervisor/config.toml

WORKDIR /workspace

LABEL org.opencontainers.image.title="codex-dev"
LABEL org.opencontainers.image.description="OpenAI Codex CLI development container"
LABEL org.opencontainers.image.version="${CODEX_VERSION}"
LABEL org.opencontainers.image.dsh.version="${DSH_VERSION}"
LABEL org.opencontainers.image.t3code.version="0.1.11"
LABEL org.opencontainers.image.magpie.version="0.1.4710"
LABEL org.opencontainers.image.antigravity.version="${AGY_VERSION}"

EXPOSE 3080 3430 3773

CMD ["start-codex-container"]
