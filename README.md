# docker-codex

Build a personal Docker image for the OpenAI Codex CLI and Codex Relay, then publish it to Docker Hub.

The image installs `@openai/codex`, `codex-relay`, DeepSeek Harness (`dsh`, pinned to `0.2.2-rc.1`), Google Antigravity CLI (`agy`), GitHub CLI (`gh`), Vicoa CLI (`vicoa`, pinned to 1.9.10), and common terminal tools. GitHub Actions checks upstream versions on manual runs and relevant pushes to `main`, then rebuilds when an upstream version or image source changes. Run `vicoa` in an interactive terminal to complete its own setup; installing it does not configure account access.

It also includes common terminal tools and `bubblewrap` for sandbox support. The compose file grants the container the extra sandbox permissions bubblewrap needs inside Docker.

## DeepSeek Harness

The image includes DeepSeek Harness (`dsh`), pinned to `0.2.2-rc.1` through
`DSH_VERSION`. It requires Node.js 24; change the Dockerfile ARG to pin another
release. Credentials are not baked into the image, and installing `dsh` does
not configure authentication. Its auth state can persist through the existing
`/home/codex` mount.

To enable its HTTPS Web UI, set `DSH_WEB_ENABLED=true` in Compose. The default
host binding is `127.0.0.1:3080`; use an SSH tunnel for remote access, or set
`DSH_WEB_HOST_BIND` to a specific trusted LAN address and
`DSH_WEB_PUBLIC_URL` to the matching browser origin (for example,
`https://192.168.1.10:3080/`). DSH listens on a concrete container IP, not
`0.0.0.0`. The helper generates a self-signed certificate for that origin only
when neither default TLS file exists. It preserves an existing pair.
To supply a trusted pair use `DSH_WEB_TLS_CERT` and `DSH_WEB_TLS_KEY` in the
container environment. When changing the browser hostname, provide a
certificate that matches it.

```bash
docker exec codex codex-dsh-web access  # private one-process login URL
docker exec -d codex codex-dsh-web serve  # optional manual startup
```

Configuration and sessions remain in `/home/codex/.dsh`. The TLS files and
protected startup log stay in `/home/codex/.local/share/dsh-web`. Do not share
the launch URL or publish the port to the internet. If an older sidecar
already owns host port 3080, stop only that sidecar before recreating Codex.

## T3 Code

The image includes T3 Code `0.1.11`. Set `T3CODE_ENABLED=true` to start it on
port `3773` with settings under `/home/codex/.t3`. A persisted
`/home/codex/.local/bin/t3` takes precedence over the bundled binary; an
explicit `T3CODE_BIN` overrides both. The sample Compose binds host port 3773
to loopback unless `T3CODE_HOST_BIND` is changed.

T3 starts with `NODE_USE_ENV_PROXY=1` by default so provider requests, including
Grok usage limits, honor `HTTP_PROXY`, `HTTPS_PROXY` and `NO_PROXY`. Existing
proxy addresses are preserved. Set `NODE_USE_ENV_PROXY=0` to opt out. Restart
the T3 server after changing its startup environment; refreshing the UI is not enough.

```bash
docker exec codex t3 --version
docker exec -it codex t3 pair  # keep pairing details private
```

Magpie is optional. To configure its T3 integration on demand, run
`docker exec codex magpie t3code provider magpie`. This writes T3-specific
provider instances and a model catalog; it is not run automatically and does
not change the terminal Codex model list. Use
`magpie visible t3code <provider-or-family>` to narrow T3's Magpie catalog.

When Magpie and T3 are both enabled, startup registers a local read-only
`Magpie subscriptions` usage source in T3. It reads Codex and Antigravity
subscription windows from Magpie and leaves model routing independent of the
usage source. The adapter listens on `127.0.0.1:3774`, uses a dedicated key
under T3's private data directory, and needs no published port. Grok uses
T3's native limits. API balances and Codex reset-credit actions stay in Magpie.
The source can be disabled in T3's provider settings.

## Files

```text
.
|-- Dockerfile
|-- docker-compose.yml
|-- docker/
|   |-- start-codex-container.sh
|   |-- codex-supervisor.toml
|   |-- codex-supervisor-new-thread
|   |-- codex-supervisor-run-thread
|   `-- codex-supervisor-turn-monitor.mjs
`-- .github/
    `-- workflows/
        `-- update-codex-image.yml
```

## Docker Hub Settings

In the GitHub repository, open:

```text
Settings
  -> Secrets and variables
  -> Actions
```

Add these repository secrets:

```text
DOCKERHUB_USERNAME = your Docker Hub username
DOCKERHUB_TOKEN = your Docker Hub access token
```

Use a Docker Hub access token, not your Docker Hub password.

## Image builds and manual updates

The workflow in `.github/workflows/update-codex-image.yml` no longer runs daily:

```text
1. Manually from the GitHub Actions page, optionally with force rebuild enabled
2. When Dockerfile, files under `docker/`, or the workflow file change on main
```

Each run checks:

```text
npm view @openai/codex version
npm view codex-relay version
curl -fsSL https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/linux_amd64.json | jq -r '.version'
docker run your-dockerhub-username/codex-dev:latest codex --version
docker run your-dockerhub-username/codex-dev:latest node -p "require('/usr/local/lib/node_modules/codex-relay/package.json').version"
docker run your-dockerhub-username/codex-dev:latest agy --version
```

It builds and pushes only when one of these is true:

```text
1. No current Docker Hub image exists
2. The npm Codex version is newer than the image version
3. The npm Codex Relay version is newer than the image version
4. The Antigravity CLI version is newer than the image version
5. Dockerfile, a file under `docker/`, or the workflow file changed
6. A manual run enables force rebuild
```

## Image Tags

The workflow publishes two tags:

```text
your-dockerhub-username/codex-dev:latest
your-dockerhub-username/codex-dev:codex-0.142.3
your-dockerhub-username/codex-dev:codex-0.142.3-relay-1.2.4
```

Use `latest` on your NAS for normal updates. Use a version tag if you need to roll back.

## Exposed Port

The image declares port `8787`, and the compose file maps it to the host:

```yaml
ports:
  - "8787:8787"
```

This only opens the port mapping. A service still needs to listen on `8787` inside the container, such as a web terminal or code server.

## Bubblewrap

The image includes `bubblewrap`:

```bash
bwrap --version
```

Because bubblewrap creates Linux namespaces, Docker must grant extra permissions. The compose file includes:

```yaml
cap_add:
  - SYS_ADMIN
security_opt:
  - seccomp=unconfined
  - apparmor=unconfined
```

Without these options, `bwrap` may fail with:

```text
Creating new namespace failed: Operation not permitted
```

## Manual Build

```bash
CODEX_VERSION=$(npm view @openai/codex version)
CODEX_RELAY_VERSION=$(npm view codex-relay version)
AGY_VERSION=$(curl -fsSL https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/linux_amd64.json | jq -r .version)
docker build \
  --build-arg CODEX_VERSION="${CODEX_VERSION}" \
  --build-arg CODEX_RELAY_VERSION="${CODEX_RELAY_VERSION}" \
  --build-arg AGY_VERSION="${AGY_VERSION}" \
  -t codex-dev:local .
```

## NAS Deployment

Create these directories on the NAS:

```bash
mkdir -p /share/Docker/codex/home
mkdir -p /share/Docker/codex/workspace
```

Copy or deploy `docker-compose.yml`. The default Docker Hub namespace is `limairui`, but you can override it if needed:

```bash
export CODEX_HTTP_PROXY=http://192.168.50.161:7897
export CODEX_HTTPS_PROXY=http://192.168.50.161:7897
cd /share/Docker/codex
docker compose pull
docker compose up -d
```

Enter the container:

```bash
docker exec -it codex bash
codex --version
codex login
codex
```

The container starts the preinstalled Codex Relay in shared app-server mode:

```bash
codex-relay --bg --shared-app-server
```

The image puts the Codex wrapper at `/opt/codex/bin/codex`, ahead of npm's
`/usr/local/bin` entry point on PATH. Thus `codex resume` automatically connects
to the shared Unix socket even after an in-container npm upgrade. Login shells
also restore this path through `/etc/profile.d/codex-path.sh`. Other Codex
commands and explicitly supplied remote endpoints are passed through unchanged.
`CODEX_BIN=/usr/local/bin/codex-real` also directs Relay to the image's installed
CLI, so its bundled dependency cannot start an older app-server after upgrades.
The explicit equivalent is:

```bash
codex resume --remote unix://
```

Then it starts a shell inside a detached `tmux` session named `codex`.

## Account Supervisor

The container can run the private `codex-account-supervisor` from the persistent
workspace. Keep the checkout outside the image, for example:

```bash
git clone https://github.com/hikki-fan/codex-account-supervisor.git \
  /share/Docker/codex/workspace/codex-account-supervisor
```

The startup script then automatically:

1. Stops `codex-switch`'s background daemon so it cannot race the supervisor.
2. Starts one supervisor instance with a 98% *used* quota threshold. A target
   is eligible only while its own 5-hour usage is strictly below 98%. Hitting
   the threshold hard-stops the shared app-server and switches immediately,
   even if a turn is still running or the current account still has credits.
   If every account is at or above 98%, the supervisor pauses and stops Relay
   so credits are not burned as 5h overflow.
3. Uses supervisor >= 0.2.1 with `managed_runtime=true`: stops the real managed
   app-server daemon as well as Relay, verifies the restarted runtime account
   matches the selected profile, then resumes captured unfinished root tasks.
4. Polls forced account-global usage after each completed five-second wait.
   Any TUI, Relay/mobile, background, or concurrent session that contributes
   to the current account reaching 98% therefore triggers the same cutover.
5. Keeps state, locks, handoff packets, and logs under
   `/home/codex/.codex-supervisor` (the persistent `/home/codex` mount).

If three consecutive forced usage refreshes fail, the supervisor stops Relay
instead of continuing to consume quota while blind. It keeps probing without
parallel refreshes; after visibility returns it evaluates 98% before either
switching profiles or restoring Relay.

The legacy app-server turn monitor remains in the image but is disabled by
default. Threshold detection uses account-global usage; native RPC captures
unfinished root tasks only when needed for a cutover. The old observer can be
re-enabled only for the optional legacy drain mode by
setting `CODEX_SUPERVISOR_TURN_MONITOR_ENABLED=true`.

The supervisor hard-preempts at the 5h threshold: it does not wait for the
current turn to become idle and does not need to identify which thread caused
the aggregate usage. A manual/client integration can optionally record a turn
boundary for the legacy drain mode with:

```bash
PYTHONPATH=/workspace/codex-account-supervisor \
  python3 -m codex_account_supervisor turn-signal active \
  --turn-id TURN_ID --thread-id THREAD_ID

# after the turn is complete
PYTHONPATH=/workspace/codex-account-supervisor \
  python3 -m codex_account_supervisor turn-signal idle --turn-id TURN_ID
```

After a successful cutover, runtime account identity is verified with
`account/read`. Each captured task resumes in its exact original thread via
`thread/resume` and `turn/start`, without spawning a detached TUI or guessing
the last session. A durable per-task journal prevents blind redispatch after
ambiguous failures. Keep `enable_handoff_hook=false` to avoid two continuers.
Existing persistent configuration is not overwritten: enable `managed_runtime`
and `auto_resume_tasks` there when upgrading the private supervisor checkout.

### What the operator sees during a switch

In a foreground `codex` CLI attached to the shared Relay, the current turn is
aborted when the 5h threshold is reached. During the Relay stop/start window
the CLI may report a closed connection, reconnect message, or return to its
prompt. Wait until the supervisor is back in `WATCH` and Relay is healthy:

```bash
docker exec codex python3 -m codex_account_supervisor status \
  --config /home/codex/.codex-supervisor/config.toml
```

Then reconnect to view the original session (or supply its ID). The unfinished
task is continued by the supervisor; do not submit the same task again:

```bash
docker exec -it codex codex resume --remote unix:// <THREAD_ID>
```

Background turns are interrupted and automatically continued after verified
cutover. Completed turns are not replayed. Tasks requiring a human approval or
decision still wait for the operator; arbitrary external side effects cannot
be guaranteed exactly-once across abrupt process termination.

The mobile client itself may briefly reconnect while Relay restarts. Its usage
is included in the same account-global quota sample.

The startup script also runs `codex-warmup-scheduler`. It executes one targeted
`codex-switch warmup --json <alias>` attempt for each account every five hours.
The schedule is a deterministic five-day cycle: account A starts at day 1
00:00, then repeats every five hours; account B uses the same cadence starting
150 minutes later. Therefore day 5 ends at A 19:00 / B 21:30 and day 6 returns
to day 1. The scheduler persists state under
`/home/codex/.codex-supervisor/warmup-scheduler.json` and writes only redacted
status lines to `/home/codex/.codex-switch/logs/warmup.log`.

When a warmup attempt returns `{ok: true, skipped: true}` because a quota window
is still active (for instance when a 5h slot arrives slightly earlier than the
previous window's completion time), the slot is not marked consumed. Instead, the
scheduler tracks a persistent, bounded retry in its state file:
- Retries are throttled with a configurable delay (`CODEX_WARMUP_RETRY_DELAY_SECONDS`,
  default 60s) to prevent polling storms every 20s.
- Failures and active skips are bounded by `CODEX_WARMUP_MAX_RETRIES` (default 5
  attempts); once reached, the slot is consumed to prevent infinite retry loops.
- Upon successful warmup (`warmup completed`), the scheduler automatically executes
  a forced usage refresh (`codex-switch --json list --force`) to update the local
  cache, parses the primary 5-hour quota metrics for the warmed profile, and logs
  only sanitized `used` and `reset` information without exposing credentials or tokens.
- State files are upgraded seamlessly with backward compatibility for legacy v1 states.

By default it discovers the two profiles and assigns the first two aliases in
sorted order to A/B. To pin the mapping and cycle anchor, set
`CODEX_WARMUP_A_ALIAS`, `CODEX_WARMUP_B_ALIAS`, and
`CODEX_WARMUP_EPOCH=YYYY-MM-DDTHH:MM:SS` (local `CODEX_WARMUP_TZ`, default
`Asia/Shanghai`). If no epoch is supplied, the first local calendar day after
startup is persisted as day 1. The `codex-switch` daemon remains disabled; the account
supervisor is still the only component allowed to switch accounts.

Startup PID checks ignore zombie processes. After an unclean container shutdown,
a reparented zombie monitor or supervisor no longer blocks startup from
removing its stale PID file and launching exactly one live process.

Inspect the live integration without exposing credentials:

```bash
docker exec codex sh -lc \
  'ps -ef | grep -E "[c]odex_account_supervisor|[c]odex-relay"; \
   tail -n 50 /home/codex/.codex-supervisor/supervisor.log'
```

If the private supervisor checkout is absent, the container continues to run
Relay and the normal terminal session, but logs that quota handoff is disabled.

Use one active turn per thread. Relay/mobile and the terminal can observe the
same live session through the shared app-server, but a second prompt submitted
while a turn is running must wait for the current turn to finish.

Attach from a phone SSH session:

```bash
ssh user@your-server
docker exec -it codex bash
tmux attach -t codex
```

If the session is gone, start it again:

```bash
tmux new -s codex
codex
```

## Magpie inside the Codex container

The Compose entrypoint loads the helper scripts from the persistent
`/workspace/docker-codex/docker` checkout. Keep that checkout available.
`bootstrap-tools.sh` restores command wrappers after container recreation.
The base image still supplies fallback Codex/Relay/AGY binaries until each tool
has been installed into the persistent tool directory.

Magpie `0.1.4710` is bundled as a fallback. A version installed in the
persistent tool directory takes precedence. To start or update manually:

```bash
codex-magpie start
codex-magpie status
```

Magpie lives under `/home/codex/.local/share/codex-tools/magpie`; its isolated
settings/cache and protected Web key live under
`/home/codex/.local/share/codex-magpie`. This is covered by the existing home
bind mount. The settings disable automatic updates/downloads, automatic update
restarts, but do not change Magpie's account-discovery preference. Discovery
follows Magpie's default and any existing operator settings; the service and
wrapper do not set `MAGPIE_NO_ACCOUNTS` by default. Existing settings are left
untouched. Installation does not import accounts, configure an account pool,
change Codex authentication, or route existing sessions through Magpie.

The gateway listens on container loopback port 3425. Only the Web interface is
published, to **host loopback only**, at `127.0.0.1:3430`. From your computer:

```bash
ssh -L 3430:127.0.0.1:3430 admin@YOUR_NAS
```

Then run `docker exec codex codex-magpie access` yourself and open the returned
URL in that computer's browser. Treat that URL as a secret; it grants management
access. Never paste it into an issue or commit it. The unkeyed page returns 401.
Use HTTPS through an authenticated reverse proxy/VPN before changing this to
LAN/public exposure. No gateway port is published in this initial setup.

The watchdog retries a failed Magpie process after five seconds, owns a single
lock, checks PID start-time before signaling, and logs lifecycle events only;
Magpie's startup login URL is not written into the log. Commands:

```bash
codex-magpie status
codex-magpie restart
codex-magpie stop
codex-tools status
```

### Update programs manually, without rebuilding the container

```bash
codex-tools update magpie
codex-magpie restart

# Run these in a maintenance window. Updating does NOT restart the services:
codex-tools update codex
codex-tools update relay
codex-tools update agy
```

Each installer stages and validates a version, then atomically changes its
`current` symlink; old versions remain available. Magpie verifies the official
release's SHA-256; AGY uses its official installer's SHA-512 verification.
Codex/Relay can be pinned with `--version VERSION`. Never use global npm updates
for persistent maintenance: they modify the disposable image layer instead.

For Codex/Relay upgrades, pause work and coordinate their restart with the
official managed-daemon CLI and Relay, then confirm client/server versions.
A running process still has the old executable until it is restarted; updating
the on-disk command alone is not proof that the running service was updated.
Do not perform those restarts in the middle of work without a recovery plan.
Base OS/Node security updates still require occasional image maintenance.

### Later account-pool migration

Before choosing to activate a Magpie account pool, validate the accounts,
routing cap, long-history compaction and tool calls.
Then stop the old supervisor and set `CODEX_SUPERVISOR_ENABLED=false` in Compose
so a restart cannot re-enable its switching. Set `CODEX_WARMUP_ENABLED=false`
when migrating warm-up ownership too. Never run two account-switch owners.
The actual deployment may already have these disabled; preserve that state.

## Image build flow

```text
Manual GitHub Actions run / relevant source change
  -> npm view @openai/codex version
  -> npm view codex-relay version
  -> Antigravity release manifest version
  -> docker pull Docker Hub latest image
  -> docker run latest image and read codex / codex-relay versions
  -> build and push only when an update is needed
```

There is no scheduled daily image build. Compose uses `pull_policy: missing`;
an intentional image pull/recreation remains an operator maintenance action.
