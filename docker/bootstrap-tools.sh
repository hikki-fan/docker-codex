#!/usr/bin/env bash
set -euo pipefail
# The source is on the existing workspace bind mount: helper fixes survive
# recreation even while the base image stays pinned for manual maintenance.
source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
backup_dir=/home/codex/.local/share/codex-tools/bootstrap-backups
mkdir -p "$backup_dir" /opt/codex/bin
chmod 700 "$backup_dir"
copy_helper() {
  local source="$1" target="$2" mode="${3:-755}"
  if [ -f "$target" ] && cmp -s "$source_dir/$source" "$target"; then
    chmod "$mode" "$target"
    return
  fi
  if [ -L "$target" ]; then
    mv -- "$target" "$backup_dir/$(basename "$target").$(date +%s%N).link"
  elif [ -f "$target" ]; then
    cp -p -- "$target" "$backup_dir/$(basename "$target").$(date +%s%N)"
  fi
  install -m "$mode" "$source_dir/$source" "$target"
}
copy_helper codex-real-wrapper /usr/local/bin/codex-real
copy_helper codex-wrapper /opt/codex/bin/codex
copy_helper codex-terminal-guard.py /opt/codex/bin/codex-terminal-guard.py
copy_helper codex-terminal-idle.cjs /opt/codex/bin/codex-terminal-idle.cjs
copy_helper codex-terminal-proxy.cjs /opt/codex/bin/codex-terminal-proxy.cjs
copy_helper codex-relay-wrapper /opt/codex/bin/codex-relay
copy_helper codex-relay-history-fix.py /opt/codex/bin/codex-relay-history-fix.py
copy_helper codex-relay-history-helper.js /opt/codex/bin/codex-relay-history-helper.js 644
copy_helper agy-wrapper /opt/codex/bin/agy
copy_helper magpie-wrapper /opt/codex/bin/magpie
copy_helper codex-tools /usr/local/bin/codex-tools
copy_helper codex-magpie /usr/local/bin/codex-magpie
copy_helper codex-agent-console /usr/local/bin/codex-agent-console
copy_helper magpie-agent-console-bridge.cjs /usr/local/bin/magpie-agent-console-bridge.cjs
copy_helper t3-magpie-quota /opt/codex/bin/t3-magpie-quota
copy_helper t3-magpie-quota-setup.py /opt/codex/bin/t3-magpie-quota-setup.py 644
copy_helper t3-agy-bridge /opt/codex/bin/t3-agy-bridge

T3_HOME="${T3CODE_HOME:-/home/codex/.t3}"
mkdir -p "${T3_HOME}/bin"
copy_helper t3-agy-bridge "${T3_HOME}/bin/agy"

# Ensure manual or API-key CLI invocations never leave Magpie's shared OAuth
# antigravity-cli state stuck on gemini-api-key.
AGY_OAUTH_TOKEN="/home/codex/.gemini/antigravity-cli/antigravity-oauth-token"
AGY_AUTH_STATE="/home/codex/.gemini/antigravity-cli/cache/acp-auth-state.json"
if [ -f "${AGY_OAUTH_TOKEN}" ] && [ -f "${AGY_AUTH_STATE}" ] && grep -q '"gemini-api-key"' "${AGY_AUTH_STATE}" 2>/dev/null; then
  printf '{"methodId":"oauth-personal"}\n' > "${AGY_AUTH_STATE}"
fi
