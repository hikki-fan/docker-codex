#!/usr/bin/env python3
"""Apply the version-guarded Relay bounded-history hotfix."""
from pathlib import Path
import sys

source = Path(sys.argv[1])
s = source.read_text(encoding='utf-8')
if '// Relay bounded-history hotfix v1.' in s:
    print('History hotfix already applied:', source)
    raise SystemExit(0)
helper = Path(__file__).with_name('codex-relay-history-helper.js').read_text(encoding='utf-8')


def replace(old, new, count=1):
    global s
    if s.count(old) != count:
        raise SystemExit('Unsupported Relay source; no changes written: ' + old[:85])
    s = s.replace(old, new)


replace(
    'function readRolloutThreadMessages(threadId, workspacePath = defaultWorkspacePath, selectedRolloutPath) {',
    helper + '\nfunction readRolloutThreadMessages(threadId, workspacePath = defaultWorkspacePath, selectedRolloutPath) {',
)
replace(
    'const lines = readFileSync(rolloutPath, "utf8").split("\\n");',
    'const historyWindow = relayReadHistoryWindow(rolloutPath);\n\tconst lines = historyWindow.lines;',
)
replace(
    'const lineNumber = index + 1;',
    'const lineNumber = historyWindow.lineOffset + index + 1;',
)
replace(
    'if (forceRefresh && responseThread.state !== "running") {',
    'if (forceRefresh && responseThread.state !== "running" && !relayLargeRollout(thread.path)) {',
)
replace(
    'messages: input.messages,\n\t\tpendingInputRequests: input.pendingInputRequests',
    'messages: relayRecentMessages(input.messages),\n\t\tpendingInputRequests: input.pendingInputRequests',
)
# Bound the history cache too, without changing live streaming notifications.
start = s.index('app.get("/v1/threads/:threadId",')
end = s.index('app.get("/v1/threads/:threadId/messages/', start)
route = s[start:end]
if 'messagesByThreadId.set(threadId, messages);' not in route:
    raise SystemExit('Unsupported Relay route cache layout; no changes written')
route = route.replace(
    'messagesByThreadId.set(threadId, messages);',
    'messagesByThreadId.set(threadId, relayRecentMessages(messages));',
)
s = s[:start] + route + s[end:]
source.write_text(s, encoding='utf-8')
print('Applied bounded-history hotfix:', source)
