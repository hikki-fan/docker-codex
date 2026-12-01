"""Register and start the local quota source from the container entrypoint."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time


SOURCE_ID = "magpie-subscriptions"
SOURCE_URL = "http://127.0.0.1:3774"


def write_private(path, value):
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(value)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def start_adapter(state, key_path):
    adapter = Path(__file__).resolve().with_name("t3-magpie-quota")
    if not adapter.is_file():
        raise FileNotFoundError(adapter)
    with (state / "server.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        with socket.socket() as probe:
            probe.settimeout(0.2)
            if probe.connect_ex(("127.0.0.1", 3774)) == 0:
                raise OSError("Quota adapter port is already in use")
        with (state / "server.log").open("ab") as log:
            # The child retains the lock until it exits, including after a crash.
            child = subprocess.Popen(
                [sys.executable, str(adapter), "--key-file", str(key_path)],
                pass_fds=(lock.fileno(),), stdin=subprocess.DEVNULL,
                stdout=log, stderr=log, start_new_session=True,
            )
    deadline = time.monotonic() + 3
    while child.poll() is None and time.monotonic() < deadline:
        with socket.socket() as probe:
            probe.settimeout(0.2)
            if probe.connect_ex(("127.0.0.1", 3774)) == 0:
                return
        time.sleep(0.1)
    raise OSError("Quota adapter did not start")


def setup(t3_home):
    userdata = t3_home / "userdata"
    state = userdata / SOURCE_ID
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    state.chmod(0o700)
    with (state / "setup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        settings_path = userdata / "settings.json"
        before = settings_path.read_text() if settings_path.exists() else None
        settings = json.loads(before) if before is not None else {}
        sources = settings.setdefault("usageLimitSources", {})
        source = sources.get(SOURCE_ID)
        if source is not None and (source.get("kind"), source.get("url")) != ("cliproxy", SOURCE_URL):
            raise ValueError("Usage source ID already in use")
        key_path = state / "key"
        if source is not None and source.get("enabled") is False and not key_path.exists():
            return
        new_key = not key_path.exists()
        if new_key:
            write_private(key_path, secrets.token_urlsafe(32) + "\n")
        key_path.chmod(0o600)
        key = key_path.read_text().strip()
        if not key:
            raise ValueError("The quota source key is empty")
        start_adapter(state, key_path)
        if source is None or new_key or not source.get("managementKey"):
            if (settings_path.read_text() if settings_path.exists() else None) != before:
                raise OSError("T3 settings changed during quota source setup")
            sources[SOURCE_ID] = {
                **(source or {}),
                "kind": "cliproxy",
                "url": SOURCE_URL,
                "label": (source or {}).get("label") or "Magpie subscriptions",
                "managementKey": key,
                "enabled": (source or {}).get("enabled", True),
            }
            write_private(settings_path, json.dumps(settings, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("t3_home", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        setup(args.t3_home)
    except (OSError, ValueError, TypeError, AttributeError) as error:
        print(f"T3 Magpie quota setup failed ({type(error).__name__})", file=sys.stderr)
        sys.exit(1)
