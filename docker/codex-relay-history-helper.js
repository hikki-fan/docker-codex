// Relay bounded-history hotfix v1. Full rollouts remain untouched.
const relayHistoryWindowBytes = 8 * 1024 * 1024;
const relayHistoryMessageLimit = 100;
function relayRecentMessages(messages) {
 return messages.length > relayHistoryMessageLimit ? messages.slice(-relayHistoryMessageLimit) : messages;
}
function relayLargeRollout(rolloutPath) {
 try { return !!rolloutPath && statSync(rolloutPath).size > relayHistoryWindowBytes; }
 catch { return false; }
}
function relayReadHistoryWindow(rolloutPath) {
 const descriptor = openSync(rolloutPath, "r");
 try {
  const size = statSync(rolloutPath).size;
  let start = Math.max(0, size - relayHistoryWindowBytes);
  const buffer = Buffer.allocUnsafe(size - start);
  let read = 0;
  while (read < buffer.length) {
   const n = readSync(descriptor, buffer, read, buffer.length - read, start + read);
   if (!n) break;
   read += n;
  }
  let content = buffer.subarray(0, read);
  if (start > 0) {
   const newline = content.indexOf(10);
   if (newline < 0) return { lines: [], lineOffset: 0 };
   start += newline + 1;
   content = content.subarray(newline + 1);
  }
  // Preserve original rollout line IDs. Count skipped lines without decoding
  // or parsing the hundreds of megabytes of historical JSON.
  let lineOffset = 0;
  const scan = Buffer.allocUnsafe(Math.min(start, 1024 * 1024));
  for (let position = 0; position < start;) {
   const n = readSync(descriptor, scan, 0, Math.min(scan.length, start - position), position);
   if (!n) break;
   for (let i = scan.indexOf(10, 0); i >= 0 && i < n; i = scan.indexOf(10, i + 1)) lineOffset++;
   position += n;
  }
  return { lines: content.toString("utf8").split("\n"), lineOffset };
 } finally { closeSync(descriptor); }
}
