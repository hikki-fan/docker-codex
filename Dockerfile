FROM node:24-bookworm

ARG CODEX_VERSION
ARG CODEX_RELAY_VERSION=latest
ARG DSH_VERSION=0.2.2-rc.1
ARG AGY_VERSION=latest
ARG VICOA_VERSION=1.9.10
ARG HTTP_PROXY
ARG HTTPS_PROXY
ARG NO_PROXY

ENV TZ=Asia/Shanghai
ENV HOME=/home/codex
ENV CODEX_VERSION=${CODEX_VERSION}
ENV CODEX_RELAY_VERSION=${CODEX_RELAY_VERSION}
ENV CODEX_BIN=/usr/local/bin/codex-real
ENV PATH="/opt/codex/bin:/usr/local/bin:/home/codex/.local/bin:${PATH}"

RUN apt update && \
    apt install -y \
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
      zip \
      unzip \
      && rm -rf /var/lib/apt/lists/*

RUN mkdir -p /home/codex /workspace

RUN npm_config_proxy="${HTTP_PROXY}" \
    npm_config_https_proxy="${HTTPS_PROXY}" \
    npm_config_noproxy="${NO_PROXY}" \
    npm_config_fetch_timeout=60000 \
    npm_config_fetch_retries=2 \
    npm install -g @openai/codex@${CODEX_VERSION} codex-relay@${CODEX_RELAY_VERSION} @deepseek-ai/dsh@${DSH_VERSION} && \
    dsh --version

COPY docker/install-web-tools /tmp/install-web-tools
RUN bash /tmp/install-web-tools && rm /tmp/install-web-tools

# Keep the shared-session entry point outside npm's global bin directory so
# an in-container npm upgrade cannot overwrite it. Retain codex-real for the
# supervisor's non-interactive commands.
COPY docker/codex-real-wrapper /usr/local/bin/codex-real
COPY docker/codex-wrapper /opt/codex/bin/codex
COPY docker/codex-terminal-guard.py /opt/codex/bin/codex-terminal-guard.py
COPY docker/codex-terminal-idle.cjs /opt/codex/bin/codex-terminal-idle.cjs
COPY docker/codex-terminal-proxy.cjs /opt/codex/bin/codex-terminal-proxy.cjs
COPY docker/codex-relay-wrapper /opt/codex/bin/codex-relay
COPY docker/codex-relay-history-fix.py docker/codex-relay-history-helper.js /opt/codex/bin/
COPY docker/agy-wrapper /opt/codex/bin/agy
COPY docker/magpie-wrapper /opt/codex/bin/magpie
COPY docker/codex-tools /usr/local/bin/codex-tools
COPY docker/codex-magpie /usr/local/bin/codex-magpie
COPY docker/codex-agent-console docker/magpie-agent-console-bridge.cjs /usr/local/bin/
COPY docker/t3-magpie-quota docker/t3-magpie-quota-setup.py /opt/codex/bin/
COPY docker/t3-agy-bridge /opt/codex/bin/t3-agy-bridge
COPY docker/codex-dsh-web /usr/local/bin/codex-dsh-web
COPY docker/codex-path.sh /etc/profile.d/codex-path.sh
RUN chmod +x /opt/codex/bin/* /usr/local/bin/codex-real /usr/local/bin/codex-tools /usr/local/bin/codex-magpie /usr/local/bin/codex-agent-console /usr/local/bin/magpie-agent-console-bridge.cjs /usr/local/bin/codex-dsh-web && \
    chmod 0644 /opt/codex/bin/codex-relay-history-helper.js /opt/codex/bin/t3-magpie-quota-setup.py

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

RUN npm install -g @vicoa/cli@${VICOA_VERSION} && vicoa --version

WORKDIR /workspace

LABEL org.opencontainers.image.title="codex-dev"
LABEL org.opencontainers.image.description="OpenAI Codex CLI development container"
LABEL org.opencontainers.image.version="${CODEX_VERSION}"
LABEL org.opencontainers.image.codex-relay.version="${CODEX_RELAY_VERSION}"
LABEL org.opencontainers.image.dsh.version="${DSH_VERSION}"
LABEL org.opencontainers.image.t3code.version="0.1.11"
LABEL org.opencontainers.image.magpie.version="0.1.4710"
LABEL org.opencontainers.image.antigravity.version="${AGY_VERSION}"

EXPOSE 8787 3080 3430 3773

CMD ["start-codex-container"]
