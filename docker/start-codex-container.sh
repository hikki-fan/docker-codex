#!/usr/bin/env bash
set -e

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [ -f "${script_dir}/bootstrap-tools.sh" ]; then
  bash "${script_dir}/bootstrap-tools.sh"
fi

export PATH="/opt/codex/bin:/usr/local/bin:/home/codex/.local/bin:${PATH}"
# Relay bundles a CLI that may lag the image's globally installed version.
export CODEX_BIN="${CODEX_BIN:-/usr/local/bin/codex-real}"

# The supervisor is the only component allowed to switch codex-switch
# profiles.  A pre-existing codex-switch daemon could race it during a quota
# handoff, so stop it before starting the supervisor.
if [ -x /home/codex/.local/bin/codex-switch ]; then
  /home/codex/.local/bin/codex-switch daemon stop >/dev/null 2>&1 || true
fi

# The supervisor source is intentionally kept on the persistent workspace (or
# the NAS bind mount) because the repository is private and must not be baked
# into a public Docker image.  The image only ships its safe default config and
# handoff launchers.
SUPERVISOR_SOURCE="${CODEX_SUPERVISOR_SOURCE:-/workspace/codex-account-supervisor}"
if [ ! -f "${SUPERVISOR_SOURCE}/pyproject.toml" ] && \
   [ -f /nas-docker/codex-account-supervisor/pyproject.toml ]; then
  SUPERVISOR_SOURCE=/nas-docker/codex-account-supervisor
fi

SUPERVISOR_DIR="${CODEX_SUPERVISOR_DIR:-/home/codex/.codex-supervisor}"
SUPERVISOR_CONFIG="${CODEX_SUPERVISOR_CONFIG:-${SUPERVISOR_DIR}/config.toml}"
SUPERVISOR_LOG="${SUPERVISOR_DIR}/supervisor.log"
SUPERVISOR_PID="${SUPERVISOR_DIR}/supervisor.pid"
TURN_MONITOR_PID="${SUPERVISOR_DIR}/turn-monitor.pid"
WARMUP_SCHEDULER_PID="${SUPERVISOR_DIR}/warmup-scheduler.pid"
mkdir -p "${SUPERVISOR_DIR}"
chmod 700 "${SUPERVISOR_DIR}"

pid_is_live() {
  local candidate="$1"
  case "${candidate}" in
    (''|*[!0-9]*) return 1 ;;
  esac
  [ -r "/proc/${candidate}/status" ] || return 1
  local state
  state=$(awk '/^State:/{print $2; exit}' "/proc/${candidate}/status" 2>/dev/null || true)
  [ "${state}" != "Z" ] && kill -0 "${candidate}" 2>/dev/null
}

# A PID file can outlive its process, and Linux may reuse the number for an
# unrelated process or for a thread of another process.  Check the command
# line as well as liveness before treating a persisted owner as running.
pid_is_expected() {
  local candidate="$1"
  local expected="$2"
  local command_line

  pid_is_live "${candidate}" || return 1
  [ -r "/proc/${candidate}/cmdline" ] || return 1
  command_line=$(tr '\0' ' ' < "/proc/${candidate}/cmdline" 2>/dev/null || true)
  case "${command_line}" in
    *"${expected}"*) return 0 ;;
    *) return 1 ;;
  esac
}

# Never overwrite an operator's persistent config.  The shipped file is a
# conservative default (98% used threshold and explicit idle signal required).
if [ "${CODEX_SUPERVISOR_ENABLED:-true}" = "true" ] && \
   [ ! -f "${SUPERVISOR_CONFIG}" ] && [ -f /usr/local/share/codex-supervisor/config.toml ]; then
  install -m 600 /usr/local/share/codex-supervisor/config.toml "${SUPERVISOR_CONFIG}"
fi

if [ "${CODEX_SUPERVISOR_ENABLED:-true}" != "true" ]; then
  # Explicit migration switch: disabling it also stops the existing owner.
  if [ -f "${SUPERVISOR_PID}" ]; then
    supervisor_pid=$(cat "${SUPERVISOR_PID}" 2>/dev/null || true)
    if pid_is_expected "${supervisor_pid}" "codex_account_supervisor"; then
      kill -TERM "${supervisor_pid}"
    fi
  fi
  echo "Account supervisor disabled; Magpie takeover must be explicitly configured"
elif [ -f "${SUPERVISOR_SOURCE}/pyproject.toml" ]; then
  if [ -f "${SUPERVISOR_PID}" ] && \
     pid_is_expected "$(cat "${SUPERVISOR_PID}" 2>/dev/null || true)" "codex_account_supervisor"; then
    : # An already-running instance owns the lock; do not create a duplicate.
    true
  else
    rm -f "${SUPERVISOR_PID}"
    PYTHONPATH="${SUPERVISOR_SOURCE}" \
      setsid python3 -m codex_account_supervisor run --config "${SUPERVISOR_CONFIG}" \
      </dev/null >>"${SUPERVISOR_LOG}" 2>&1 &
    echo $! >"${SUPERVISOR_PID}"
    chmod 600 "${SUPERVISOR_PID}" "${SUPERVISOR_LOG}" 2>/dev/null || true
  fi
else
  echo "codex-account-supervisor source not found; quota handoff supervisor is disabled" >&2
fi

# Hard cutover is driven exclusively by account-global usage and does not need
# thread/resume observation. Keep the legacy observer opt-in because attaching
# it to every saved thread can itself become an active writer and interfere
# with an operator's manual resume.
TURN_MONITOR_ENABLED="${CODEX_SUPERVISOR_TURN_MONITOR_ENABLED:-false}"
if [ "${TURN_MONITOR_ENABLED}" = "true" ] && \
   [ "${CODEX_SUPERVISOR_ENABLED:-true}" = "true" ] && \
   [ -f /usr/local/bin/codex-supervisor-turn-monitor.mjs ] && \
   [ -f "${SUPERVISOR_SOURCE}/pyproject.toml" ]; then
  if [ -f "${TURN_MONITOR_PID}" ] && \
     pid_is_expected "$(cat "${TURN_MONITOR_PID}" 2>/dev/null || true)" "codex-supervisor-turn-monitor.mjs"; then
    true
  else
    rm -f "${TURN_MONITOR_PID}"
    CODEX_SUPERVISOR_SOURCE="${SUPERVISOR_SOURCE}" \
    CODEX_SUPERVISOR_CONFIG="${SUPERVISOR_CONFIG}" \
      setsid node /usr/local/bin/codex-supervisor-turn-monitor.mjs \
      </dev/null >>"${SUPERVISOR_LOG}" 2>&1 &
    echo $! >"${TURN_MONITOR_PID}"
    chmod 600 "${TURN_MONITOR_PID}" 2>/dev/null || true
  fi
elif [ -f "${TURN_MONITOR_PID}" ]; then
  monitor_pid=$(cat "${TURN_MONITOR_PID}" 2>/dev/null || true)
  if pid_is_expected "${monitor_pid}" "codex-supervisor-turn-monitor.mjs"; then
    kill -TERM "${monitor_pid}" 2>/dev/null || true
  fi
  rm -f "${TURN_MONITOR_PID}"
fi

# Warm quota windows on the configured five-hour cadence without enabling
# codex-switch's account-switching daemon. The account supervisor remains the
# sole switch owner.
if [ "${CODEX_WARMUP_ENABLED:-true}" = "true" ] && \
   [ -x /usr/local/bin/codex-warmup-scheduler ] && \
   [ -x /home/codex/.local/bin/codex-switch ]; then
  if ! [ -f "${WARMUP_SCHEDULER_PID}" ] || \
     ! pid_is_expected "$(cat "${WARMUP_SCHEDULER_PID}" 2>/dev/null || true)" \
       "codex-warmup-scheduler"; then
    rm -f "${WARMUP_SCHEDULER_PID}"
    CODEX_WARMUP_TZ="${TZ:-Asia/Shanghai}" \
      setsid /usr/local/bin/codex-warmup-scheduler \
      </dev/null >>"${SUPERVISOR_LOG}" 2>&1 &
    echo $! >"${WARMUP_SCHEDULER_PID}"
    chmod 600 "${WARMUP_SCHEDULER_PID}" 2>/dev/null || true
  fi
elif [ "${CODEX_WARMUP_ENABLED:-true}" != "true" ] && [ -f "${WARMUP_SCHEDULER_PID}" ]; then
  warmup_pid=$(cat "${WARMUP_SCHEDULER_PID}" 2>/dev/null || true)
  if pid_is_expected "${warmup_pid}" "codex-warmup-scheduler"; then
    kill -TERM "${warmup_pid}"
  fi
fi

if [ "${CODEX_MAGPIE_ENABLED:-false}" = "true" ]; then
  codex-magpie start || echo "Magpie startup failed; existing Codex services remain available" >&2
fi

if [ "${DSH_WEB_ENABLED:-false}" = "true" ]; then
  codex-dsh-web serve &
fi

T3_BIN="${T3CODE_BIN:-}"
if [ -z "$T3_BIN" ]; then
  T3_BIN=/home/codex/.local/bin/t3
  if [ ! -x "$T3_BIN" ]; then T3_BIN=/usr/local/bin/t3; fi
fi
export T3CODE_HOME="${T3CODE_HOME:-/home/codex/.t3}"
T3_HOME="$T3CODE_HOME"
T3_HOST="${T3CODE_HOST:-0.0.0.0}"
T3_PORT="${T3CODE_PORT:-3773}"
T3_WORKDIR="${T3CODE_WORKDIR:-/workspace}"
T3_LOG="${T3_HOME}/t3-serve.log"
T3_PID="${T3_HOME}/t3-serve.pid"
if [ "${T3CODE_ENABLED:-true}" = "true" ] && [ -x "${T3_BIN}" ]; then
  (
    umask 077
    mkdir -p "${T3_HOME}" "${T3_HOME}/bin" "${T3_HOME}/userdata" && touch "${T3_LOG}" && chmod 600 "${T3_LOG}" || exit 1
    if [ -f "${script_dir}/t3-agy-bridge" ]; then
      install -m 755 "${script_dir}/t3-agy-bridge" "${T3_HOME}/bin/agy"
    elif [ -f /opt/codex/bin/t3-agy-bridge ]; then
      install -m 755 /opt/codex/bin/t3-agy-bridge "${T3_HOME}/bin/agy"
    fi
    AGY_OAUTH_TOKEN="/home/codex/.gemini/antigravity-cli/antigravity-oauth-token"
    AGY_AUTH_STATE="/home/codex/.gemini/antigravity-cli/cache/acp-auth-state.json"
    if [ -f "${AGY_OAUTH_TOKEN}" ] && [ -f "${AGY_AUTH_STATE}" ] && grep -q '"gemini-api-key"' "${AGY_AUTH_STATE}" 2>/dev/null; then
      printf '{"methodId":"oauth-personal"}\n' > "${AGY_AUTH_STATE}"
    fi
    python3 - "${T3_HOME}" <<'PY'
import json
import os
import sys

t3_home = sys.argv[1]
settings_path = os.path.join(t3_home, "userdata", "settings.json")
os.makedirs(os.path.dirname(settings_path), exist_ok=True)
data = {}
if os.path.isfile(settings_path):
    try:
        with open(settings_path, "r", encoding="utf-8") as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict):
            data = loaded
    except Exception:
        data = {}

orig_serialized = json.dumps(data, sort_keys=True, ensure_ascii=False)
instances = data.get("providerInstances")
if not isinstance(instances, dict):
    instances = {}
    data["providerInstances"] = instances

antigravity = instances.get("antigravity")
if not isinstance(antigravity, dict):
    antigravity = {}
    instances["antigravity"] = antigravity

config = antigravity.get("config")
if not isinstance(config, dict):
    config = {}
    antigravity["config"] = config

antigravity["driver"] = "antigravity"
antigravity["enabled"] = True
config["authMethod"] = "gemini-api-key"
if not isinstance(config.get("apiKey"), str) or not config.get("apiKey"):
    config["apiKey"] = "magpie"
config["binaryPath"] = os.path.join(t3_home, "bin", "agy")

new_serialized = json.dumps(data, sort_keys=True, ensure_ascii=False)
if new_serialized != orig_serialized or not os.path.isfile(settings_path):
    with open(settings_path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
PY
    if [ "$(id -u)" = "0" ] && id codex >/dev/null 2>&1; then
      chown -R codex:codex "${T3_HOME}/bin" "${T3_HOME}/userdata" 2>/dev/null || true
    fi
    if [ "${CODEX_MAGPIE_ENABLED:-false}" = "true" ]; then
      quota_setup="${script_dir}/t3-magpie-quota-setup.py"
      if [ ! -f "$quota_setup" ]; then quota_setup=/opt/codex/bin/t3-magpie-quota-setup.py; fi
      if [ -f "$quota_setup" ]; then
        python3 "$quota_setup" "${T3_HOME}" || echo "T3 Magpie quota setup failed" >&2
      fi
    fi
    if [ ! -f "${T3_PID}" ] || \
       ! pid_is_expected "$(cat "${T3_PID}" 2>/dev/null || true)" "t3 serve"; then
      # Keep the proxy enabled without adding its warning to Antigravity's browser-helper output.
      NODE_OPTIONS="${NODE_OPTIONS:+${NODE_OPTIONS} }--disable-warning=UNDICI-EHPA" \
        NODE_USE_ENV_PROXY="${NODE_USE_ENV_PROXY:-1}" \
        T3CODE_TELEMETRY_ENABLED=false \
        T3CODE_OTEL_SDK_DISABLED=true \
        setsid "${T3_BIN}" serve --host "${T3_HOST}" --port "${T3_PORT}" --lan "${T3_WORKDIR}" \
        </dev/null >>"${T3_LOG}" 2>&1 &
      echo $! >"${T3_PID}"
      chmod 600 "${T3_PID}"
    fi
    if [ -f "${script_dir}/t3-bark-pusher" ]; then
      mkdir -p /opt/codex/bin
      install -m 755 "${script_dir}/t3-bark-pusher" /opt/codex/bin/t3-bark-pusher
    fi
    T3_BARK_PID="${T3_HOME}/t3-bark.pid"
    T3_BARK_SUPERVISOR_PID="${T3_HOME}/t3-bark-supervisor.pid"
    T3_BARK_LOG="${T3_HOME}/t3-bark.log"
    if [ "${T3_BARK_ENABLED:-true}" = "false" ]; then
      for pid_file in "${T3_BARK_SUPERVISOR_PID}" "${T3_BARK_PID}"; do
        if [ -f "${pid_file}" ]; then
          bark_pid=$(cat "${pid_file}" 2>/dev/null || true)
          if pid_is_expected "${bark_pid}" "t3-bark-pusher"; then
            kill -TERM "${bark_pid}" 2>/dev/null || true
          fi
          rm -f "${pid_file}"
        fi
      done
    elif [ -x /opt/codex/bin/t3-bark-pusher ]; then
      if [ ! -f "${T3_BARK_SUPERVISOR_PID}" ] || \
         ! pid_is_expected "$(cat "${T3_BARK_SUPERVISOR_PID}" 2>/dev/null || true)" "t3-bark-pusher"; then
        rm -f "${T3_BARK_SUPERVISOR_PID}" "${T3_BARK_PID}"
        touch "${T3_BARK_LOG}" && chmod 600 "${T3_BARK_LOG}"
        setsid bash -c '
          t3_home="$1"
          bark_log="$2"
          bark_pid_file="$3"
          child_pid=""
          trap '\''[ -n "${child_pid}" ] && kill -TERM "${child_pid}" 2>/dev/null || true; exit 0'\'' TERM INT
          while true; do
            /opt/codex/bin/t3-bark-pusher run --t3-home "${t3_home}" </dev/null >>"${bark_log}" 2>&1 &
            child_pid=$!
            printf "%s\n" "${child_pid}" >"${bark_pid_file}" 2>/dev/null || true
            chmod 600 "${bark_pid_file}" 2>/dev/null || true
            wait "${child_pid}" || true
            child_pid=""
            sleep 2
          done
        ' _ "${T3_HOME}" "${T3_BARK_LOG}" "${T3_BARK_PID}" </dev/null >/dev/null 2>&1 &
        echo $! >"${T3_BARK_SUPERVISOR_PID}"
        chmod 600 "${T3_BARK_SUPERVISOR_PID}"
      fi
    fi
  ) || echo "T3 Code startup failed; existing Codex services remain available" >&2
fi

exec tail -f /dev/null
