"""Hermetic tests for the Relay bounded-history hotfix and helper packaging."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
DOCKER = ROOT / "docker"
FIX_SCRIPT = DOCKER / "codex-relay-history-fix.py"
HELPER_JS = DOCKER / "codex-relay-history-helper.js"


SYNTHETIC_RELAY_SRC = """import { closeSync, openSync, readFileSync, readSync, statSync } from "node:fs";

function readRolloutThreadMessages(threadId, workspacePath = defaultWorkspacePath, selectedRolloutPath) {
\tconst lines = readFileSync(rolloutPath, "utf8").split("\\n");
\tconst messages = [];
\tfor (let index = 0; index < lines.length; index++) {
\t\tconst lineNumber = index + 1;
\t\tif (lines[index]) messages.push({ id: `rollout:${lineNumber}`, text: lines[index] });
\t}
\treturn messages;
}

function serializeThread(input) {
\treturn {
\t\tmessages: input.messages,
\t\tpendingInputRequests: input.pendingInputRequests
\t};
}

function refreshIfNeeded(forceRefresh, responseThread, thread) {
\tif (forceRefresh && responseThread.state !== "running") {
\t\treturn true;
\t}
\treturn false;
}

app.get("/v1/threads/:threadId", async () => {
\tif (cached) {
\t\tmessagesByThreadId.set(threadId, messages);
\t} else {
\t\tmessagesByThreadId.set(threadId, messages);
\t}
});
app.get("/v1/threads/:threadId/messages/", async () => {
\tmessagesByThreadId.set(threadId, messages);
});
"""


class RelayHistoryFixTests(unittest.TestCase):
    def test_applies_idempotently_and_preserves_incompatible_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "src.js"
            target.write_text(SYNTHETIC_RELAY_SRC, encoding="utf-8")

            first = subprocess.run(
                [sys.executable, str(FIX_SCRIPT), str(target)],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("Applied bounded-history hotfix", first.stdout)
            patched = target.read_text(encoding="utf-8")
            self.assertIn("// Relay bounded-history hotfix v1.", patched)
            self.assertIn("const historyWindow = relayReadHistoryWindow(rolloutPath);", patched)
            self.assertIn("const lineNumber = historyWindow.lineOffset + index + 1;", patched)
            self.assertIn("!relayLargeRollout(thread.path)", patched)
            self.assertEqual(patched.count("messagesByThreadId.set(threadId, relayRecentMessages(messages));"), 2)
            self.assertEqual(patched.count("messagesByThreadId.set(threadId, messages);"), 1)

            second = subprocess.run(
                [sys.executable, str(FIX_SCRIPT), str(target)],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("already applied", second.stdout)
            self.assertEqual(target.read_text(encoding="utf-8"), patched)

            incompatible = Path(tmp) / "unsupported.js"
            original = "function unrelated() {}\n"
            incompatible.write_text(original, encoding="utf-8")
            failed = subprocess.run(
                [sys.executable, str(FIX_SCRIPT), str(incompatible)],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(failed.returncode, 0)
            self.assertEqual(incompatible.read_text(encoding="utf-8"), original)

    def test_window_reader_preserves_line_offsets_and_utf8_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            module_path = Path(tmp) / "helper.mjs"
            module_path.write_text(
                'import { closeSync, openSync, readSync, statSync } from "node:fs";\n'
                + HELPER_JS.read_text(encoding="utf-8")
                + "\nexport { relayLargeRollout, relayReadHistoryWindow, relayRecentMessages };\n",
                encoding="utf-8",
            )
            check = """
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
const { relayLargeRollout, relayReadHistoryWindow, relayRecentMessages } = await import(process.argv[1]);
const dir = process.argv[2];

const small = path.join(dir, "small.jsonl");
fs.writeFileSync(small, "alpha\\n中文beta\\n");
assert.equal(relayLargeRollout(small), false);
const smallWin = relayReadHistoryWindow(small);
assert.equal(smallWin.lineOffset, 0);
assert.deepEqual(smallWin.lines, ["alpha", "中文beta", ""]);

const large = path.join(dir, "large.jsonl");
const prefix = "x".repeat(9 * 1024 * 1024) + "\\n";
const tail = Array.from({ length: 120 }, (_, i) => `消息-${i}`).join("\\n") + "\\n";
fs.writeFileSync(large, prefix + tail);
assert.equal(relayLargeRollout(large), true);
const largeWin = relayReadHistoryWindow(large);
assert.equal(largeWin.lineOffset, 1);
assert.equal(largeWin.lines[0], "消息-0");
assert.equal(largeWin.lines.at(-2), "消息-119");
assert.equal(relayRecentMessages(Array.from({ length: 150 }, (_, i) => i)).length, 100);
assert.equal(relayRecentMessages(Array.from({ length: 150 }, (_, i) => i))[0], 50);
"""
            subprocess.run(
                ["node", "--input-type=module", "-e", check, module_path.as_uri(), tmp],
                capture_output=True,
                text=True,
                check=True,
            )

    def test_dockerfile_and_bootstrap_install_all_new_helpers(self):
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        bootstrap = (DOCKER / "bootstrap-tools.sh").read_text(encoding="utf-8")
        for helper in (
            "codex-relay-history-fix.py",
            "codex-relay-history-helper.js",
            "codex-agent-console",
            "magpie-agent-console-bridge.cjs",
            "t3-magpie-quota",
            "t3-magpie-quota-setup.py",
            "t3-agy-bridge",
        ):
            self.assertIn(helper, dockerfile, f"{helper} missing from Dockerfile")
            self.assertIn(helper, bootstrap, f"{helper} missing from bootstrap-tools.sh")


if __name__ == "__main__":
    unittest.main()
