"""Synthetic tests for the read-only Magpie → T3 quota adapter.

Fixtures are local. No gateway key, account token, or live quota call.
"""

from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.machinery import SourceFileLoader
import json
import os
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path


ADAPTER_PATH = Path(__file__).resolve().parents[1] / "docker" / "t3-magpie-quota"
adapter = SourceFileLoader("t3_magpie_quota", str(ADAPTER_PATH)).load_module()

KEY = b"synthetic-adapter-key"
USER_A = "person-a@example.test"
USER_B = "person-b@example.test"
RESET_5H = "2026-11-23T18:12:00Z"
RESET_7D = "2026-11-28T00:00:00Z"


def epoch(text):
    parsed = text[:-1] + "+00:00" if text.endswith("Z") else text
    return int(datetime.fromisoformat(parsed).timestamp())


def card(provider, user, windows, kind="subscription", plan=None, **extra):
    document = {
        "provider": provider,
        "name": provider,
        "kind": kind,
        "user": user,
        "windows": windows,
    }
    if plan is not None:
        document["plan"] = plan
    document.update(extra)
    return document


def window(name, used, resets_at=None, **extra):
    document = {"name": name, "used": used, "remaining": None}
    if resets_at is not None:
        document["resetsAt"] = resets_at
    document["remaining"] = None if not isinstance(used, (int, float)) else max(0, 100 - used)
    document.update(extra)
    return document


class MappingTests(unittest.TestCase):
    def test_codex_windows_units_and_weekly_only(self):
        accounts = adapter.accounts_from_cards([
            card("codex", USER_A, [
                window("5 hours", 62, RESET_5H),
                window("7 days", 41.5, RESET_7D),
                window("Image generation", 0, lane="images", text=True),
                window("30 days", 10, RESET_7D),
            ], plan="plus"),
        ])
        self.assertEqual(len(accounts), 1)
        usage = adapter.codex_usage(accounts[0])
        self.assertEqual(usage["plan_type"], "plus")
        primary = usage["rate_limit"]["primary_window"]
        secondary = usage["rate_limit"]["secondary_window"]
        self.assertEqual(primary["used_percent"], 62.0)
        self.assertEqual(primary["limit_window_seconds"], 18000)
        self.assertEqual(primary["reset_at"], epoch(RESET_5H))
        self.assertEqual(secondary["used_percent"], 41.5)
        self.assertEqual(secondary["limit_window_seconds"], 604800)
        self.assertEqual(secondary["reset_at"], epoch(RESET_7D))

        weekly = adapter.accounts_from_cards([
            card("codex", USER_B, [window("weekly", 15, RESET_7D)]),
        ])
        weekly_usage = adapter.codex_usage(weekly[0])
        self.assertNotIn("plan_type", weekly_usage)
        self.assertNotIn("primary_window", weekly_usage["rate_limit"])
        self.assertEqual(weekly_usage["rate_limit"]["secondary_window"]["used_percent"], 15.0)
        self.assertEqual(
            weekly_usage["rate_limit"]["secondary_window"]["limit_window_seconds"],
            604800,
        )

    def test_malformed_windows_are_ignored_and_never_invented(self):
        accounts = adapter.accounts_from_cards([
            card("codex", USER_A, [
                window("5 hours", True, RESET_5H),
                window("5 hours", "0", RESET_5H),
                window("5 hours", -1, RESET_5H),
                window("5 hours", 101, RESET_5H),
                window("5 hours", float("nan")),
                window("7 days", 0, "tomorrow"),
                window("7 days", 0, "2026-11-28T00:00:00"),
            ]),
        ])
        usage = adapter.codex_usage(accounts[0])
        self.assertNotIn("primary_window", usage["rate_limit"])
        secondary = usage["rate_limit"]["secondary_window"]
        self.assertEqual(secondary["used_percent"], 0.0)
        self.assertNotIn("reset_at", secondary)
        self.assertIsNone(adapter.codex_usage({
            "provider": "codex",
            "plan": None,
            "windows": [],
            "auth_index": "x",
        }))

    def test_agy_buckets_fractions_and_no_invented_reset(self):
        accounts = adapter.accounts_from_cards([
            card("antigravity-bridge", USER_A, [
                window("Gemini · 5 hours", 25, RESET_5H, pool="Gemini"),
                window("Gemini · 7 days", 10, pool="Gemini"),
                window("Gemini 4 Argon · 5 hours", 80, pool="Gemini 4 Argon"),
                window("Claude & GPT · weekly", 0, pool="Claude & GPT"),
                window("mystery", 50),
            ]),
            card("agy-cli", USER_A, [
                window("Gemini · 5 hours", 99, pool="Gemini"),
            ]),
        ])
        self.assertEqual(len(accounts), 1)
        self.assertEqual(accounts[0]["provider"], "antigravity")
        summary = adapter.agy_summary(accounts[0])
        groups = {group["displayName"]: group for group in summary["groups"]}
        self.assertEqual(set(groups), {"Gemini", "Gemini 4 Argon", "Claude & GPT"})

        gemini = groups["Gemini"]["buckets"]
        self.assertEqual([item["window"] for item in gemini], ["5h", "weekly"])
        self.assertTrue(all(item["bucketId"].startswith("gemini-") for item in gemini))
        self.assertTrue(all(not item["bucketId"].startswith("gemini-argon-") for item in gemini))
        self.assertAlmostEqual(gemini[0]["remainingFraction"], 0.75)
        self.assertEqual(gemini[0]["resetTime"], RESET_5H)
        self.assertNotIn("resetTime", gemini[1])

        argon = groups["Gemini 4 Argon"]["buckets"][0]
        self.assertTrue(argon["bucketId"].startswith("gemini-argon-"))
        self.assertEqual(argon["window"], "5h")
        self.assertAlmostEqual(argon["remainingFraction"], 0.2)
        self.assertNotIn("resetTime", argon)

        third = groups["Claude & GPT"]["buckets"][0]
        self.assertTrue(third["bucketId"].startswith("3p-"))
        self.assertEqual(third["window"], "weekly")
        self.assertAlmostEqual(third["remainingFraction"], 1.0)
        self.assertNotIn("resetTime", third)
        self.assertEqual(len({item["bucketId"] for group in summary["groups"] for item in group["buckets"]}), 4)

    def test_files_hide_identity_and_drop_grok_and_balances(self):
        accounts = adapter.accounts_from_cards([
            card("codex", USER_A, [window("5 hours", 1, RESET_5H)], plan="pro"),
            card("codex", USER_A.upper(), [window("5 hours", 2, RESET_5H)], plan="pro"),
            card("grok", USER_A, [window("5 hours", 90, RESET_5H)], plan="super"),
            card("codex", USER_B, [window("5 hours", 3)], kind="balance"),
            card("claude", USER_B, [window("5 hours", 4, RESET_5H)]),
            card("agy-cli", "second@example.test", [window("Gemini · 5 hours", 5, pool="Gemini")]),
            card("antigravity-bridge", "remote@example.test", [window("Gemini · 5 hours", 6, pool="Gemini")], **{"from": "other-magpie"}),
        ])
        document = adapter.auth_files(accounts)
        rendered = json.dumps(document)
        self.assertNotIn("example.test", rendered)
        self.assertNotIn("@", rendered)
        self.assertEqual([item["provider"] for item in document["files"]], ["codex", "antigravity"])
        codex, agy = document["files"]
        self.assertEqual(codex["id"], "Codex")
        self.assertEqual(agy["id"], "AGY")
        self.assertEqual(codex["id_token"], {"plan_type": "pro"})
        self.assertNotIn("email", codex)
        self.assertNotIn("project_id", codex)
        self.assertEqual(agy["project_id"], "magpie-readonly")
        self.assertNotIn("email", agy)
        self.assertNotIn("id_token", agy)
        again = adapter.accounts_from_cards([
            card("codex", USER_A, [window("5 hours", 1)]),
        ])
        self.assertEqual(again[0]["auth_index"], codex["auth_index"])

    def test_display_names_follow_aliases_without_changing_lookup_ids(self):
        cards = [
            card("codex", USER_A, [window("5 hours", 10)], alias=" 中文昵称 "),
            card("codex", USER_B, [window("5 hours", 40)], alias="中文昵称"),
            card("antigravity-bridge", USER_A, []),
            card("antigravity-bridge", USER_B, []),
            card("agy-cli", USER_B, [window("Gemini · 5 hours", 20)], alias="工作账号"),
        ]
        def files(rows):
            return adapter.auth_files(adapter.accounts_from_cards(rows))["files"]

        original = files(cards)
        self.assertCountEqual([entry["id"] for entry in original],
                              ["中文昵称", "中文昵称 (2)", "AGY", "工作账号"])
        self.assertCountEqual(files(cards[::-1]), original)
        cards[0]["alias"] = "新昵称"
        renamed = files(cards)
        self.assertEqual(renamed[0]["id"], "新昵称")
        self.assertEqual(renamed[0]["auth_index"], original[0]["auth_index"])

    def test_allowlist_matches_account_method_and_url(self):
        accounts = adapter.accounts_from_cards([
            card("codex", USER_A, [window("5 hours", 12, RESET_5H)]),
            card("agy-cli", USER_B, []),
        ])
        codex_id = accounts[0]["auth_index"]
        agy_id = accounts[1]["auth_index"]

        status, denied = adapter.api_result(accounts, {
            "auth_index": agy_id,
            "method": "GET",
            "url": "https://www.googleapis.com/oauth2/v2/userinfo",
            "header": {"Authorization": "raw-secret"},
        })
        self.assertEqual(status, 403)
        self.assertNotIn("raw-secret", json.dumps(denied))

        status, usage = adapter.api_result(accounts, {
            "auth_index": codex_id,
            "method": "GET",
            "url": adapter.CODEX_USAGE_URL,
            "header": {"Authorization": "raw-secret"},
        })
        self.assertEqual(status, 200)
        self.assertEqual(usage["status_code"], 200)
        self.assertIsInstance(usage["body"], str)
        self.assertEqual(json.loads(usage["body"])["rate_limit"]["primary_window"]["used_percent"], 12.0)
        self.assertNotIn("raw-secret", usage["body"])

        status, credits = adapter.api_result(accounts, {
            "auth_index": codex_id,
            "method": "GET",
            "url": adapter.CODEX_CREDITS_URL,
        })
        self.assertEqual(json.loads(credits["body"]), {"credits": []})

        status, crossed = adapter.api_result(accounts, {
            "auth_index": codex_id,
            "method": "POST",
            "url": adapter.AGY_QUOTA_URL,
        })
        self.assertEqual((status, crossed), (403, {"error": "denied"}))

        status, empty = adapter.api_result(accounts, {
            "auth_index": agy_id,
            "method": "POST",
            "url": adapter.AGY_QUOTA_URL,
        })
        self.assertEqual(status, 200)
        self.assertEqual(empty["status_code"], 502)
        self.assertNotIn("used_percent", empty["body"])
        self.assertNotIn("remainingFraction", empty["body"])


class UpstreamFixture(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    response_status = 200
    response_body = b""
    redirect_to = None
    hits = 0
    paths = []
    headers_seen = []

    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        type(self).hits += 1
        type(self).paths.append(self.path)
        type(self).headers_seen.append({key.lower(): value for key, value in self.headers.items()})
        if self.redirect_to:
            self.send_response(302)
            self.send_header("Location", self.redirect_to)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = self.response_body
        self.send_response(self.response_status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.do_GET()


def start_server(server):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return thread


def request(port, method, path, key=KEY, body=None, headers=None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        "http://127.0.0.1:%d%s" % (port, path),
        data=data,
        method=method,
    )
    if key is not None:
        req.add_header("Authorization", "Bearer " + key.decode("ascii"))
    if headers:
        for name, value in headers.items():
            req.add_header(name, value)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=3) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        raw = error.read().decode("utf-8")
        return error.code, json.loads(raw) if raw else {}


class HttpTests(unittest.TestCase):
    def setUp(self):
        self.upstream_cls = type("Fixture", (UpstreamFixture,), {
            "hits": 0,
            "paths": [],
            "headers_seen": [],
            "redirect_to": None,
            "response_status": 200,
            "response_body": json.dumps({
                "object": "list",
                "data": [
                    card("codex", USER_A, [
                        window("5 hours", 20, RESET_5H),
                        window("7 days", 80, RESET_7D),
                    ], plan="plus"),
                    card("antigravity-bridge", USER_B, [
                        window("Gemini · 5 hours", 40, pool="Gemini"),
                        window("Claude & GPT · 7 days", 5, RESET_7D, pool="Claude & GPT"),
                    ]),
                    card("grok", USER_A, [window("5 hours", 99, RESET_5H)]),
                ],
            }).encode("utf-8"),
        })
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), self.upstream_cls)
        start_server(self.upstream)
        self.cache = adapter.QuotaCache(self.upstream.server_address[1], ttl=30)
        self.adapter_server = adapter.Adapter(0, self.cache, KEY)
        start_server(self.adapter_server)
        self.port = self.adapter_server.server_address[1]
        self.assertEqual(self.adapter_server.server_address[0], "127.0.0.1")

    def tearDown(self):
        self.adapter_server.shutdown()
        self.adapter_server.server_close()
        self.upstream.shutdown()
        self.upstream.server_close()

    def test_auth_allowlist_and_synthetic_upstream(self):
        status, _ = request(self.port, "GET", "/v0/management/auth-files", key=None)
        self.assertEqual(status, 401)
        status, _ = request(self.port, "GET", "/v0/management/auth-files", key=b"nope")
        self.assertEqual(status, 401)
        self.assertEqual(self.upstream_cls.hits, 0)

        status, files = request(self.port, "GET", "/v0/management/auth-files")
        self.assertEqual(status, 200)
        self.assertEqual([item["provider"] for item in files["files"]], ["codex", "antigravity"])
        rendered = json.dumps(files)
        self.assertNotIn(USER_A, rendered)
        self.assertNotIn(USER_B, rendered)
        self.assertNotIn("example.test", rendered)
        codex = files["files"][0]
        agy = files["files"][1]
        self.assertEqual(agy["project_id"], "magpie-readonly")
        self.assertEqual(self.upstream_cls.paths, ["/v1/magpie/quotas"])
        self.assertNotIn("authorization", self.upstream_cls.headers_seen[0])

        status, usage = request(self.port, "POST", "/v0/management/api-call", body={
            "auth_index": codex["auth_index"],
            "method": "GET",
            "url": adapter.CODEX_USAGE_URL,
            "header": {"Authorization": "raw-secret", "Cookie": "session=raw"},
            "data": {"token": "raw-secret"},
        })
        self.assertEqual(status, 200)
        payload = json.loads(usage["body"])
        self.assertEqual(usage["status_code"], 200)
        self.assertEqual(payload["plan_type"], "plus")
        self.assertEqual(payload["rate_limit"]["primary_window"]["used_percent"], 20.0)
        self.assertEqual(payload["rate_limit"]["primary_window"]["limit_window_seconds"], 18000)
        self.assertEqual(payload["rate_limit"]["primary_window"]["reset_at"], epoch(RESET_5H))
        self.assertEqual(payload["rate_limit"]["secondary_window"]["limit_window_seconds"], 604800)
        self.assertNotIn("raw-secret", json.dumps(usage))

        status, credits = request(self.port, "POST", "/v0/management/api-call", body={
            "auth_index": codex["auth_index"],
            "method": "GET",
            "url": adapter.CODEX_CREDITS_URL,
        })
        self.assertEqual(json.loads(credits["body"]), {"credits": []})

        status, summary = request(self.port, "POST", "/v0/management/api-call", body={
            "auth_index": agy["auth_index"],
            "method": "POST",
            "url": adapter.AGY_QUOTA_URL,
            "header": {"Authorization": "raw-secret"},
        })
        groups = json.loads(summary["body"])["groups"]
        ids = [bucket["bucketId"] for group in groups for bucket in group["buckets"]]
        self.assertTrue(any(item.startswith("gemini-") and not item.startswith("gemini-argon-") for item in ids))
        self.assertTrue(any(item.startswith("3p-") for item in ids))
        gemini = groups[0]["buckets"][0]
        self.assertEqual(gemini["window"], "5h")
        self.assertAlmostEqual(gemini["remainingFraction"], 0.6)
        self.assertNotIn("resetTime", gemini)

        status, denied = request(self.port, "POST", "/v0/management/api-call", body={
            "auth_index": agy["auth_index"],
            "method": "GET",
            "url": "https://www.googleapis.com/oauth2/v2/userinfo",
        })
        self.assertEqual(status, 403)

        status, missing = request(self.port, "POST", "/v0/management/api-call", body={
            "auth_index": codex["auth_index"],
            "method": "POST",
            "url": adapter.CODEX_USAGE_URL,
        })
        self.assertEqual(status, 403)
        status, _ = request(self.port, "GET", "/v0/management/api-call")
        self.assertEqual(status, 404)
        status, _ = request(self.port, "POST", "/v1/magpie/quotas", body={})
        self.assertEqual(status, 404)
        self.assertEqual(set(self.upstream_cls.paths), {"/v1/magpie/quotas"})
        self.assertEqual(self.upstream_cls.hits, 1)

    def test_upstream_failure_redirect_and_proxy_are_closed(self):
        self.upstream_cls.response_status = 500
        self.cache._cards = None
        status, body = request(self.port, "GET", "/v0/management/auth-files")
        self.assertEqual(status, 502)
        self.assertNotIn("files", body)

        closed_socket = __import__("socket").socket()
        closed_socket.bind(("127.0.0.1", 0))
        closed_port = closed_socket.getsockname()[1]
        closed_socket.close()
        with self.assertRaises(adapter.Unavailable):
            adapter.fetch_upstream(closed_port, timeout=0.5)

        decoy_hits = {"n": 0}

        class Decoy(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                decoy_hits["n"] += 1
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

        decoy = ThreadingHTTPServer(("127.0.0.1", 0), Decoy)
        start_server(decoy)
        self.upstream_cls.redirect_to = "http://127.0.0.1:%d/stolen" % decoy.server_address[1]
        self.upstream_cls.response_status = 200
        try:
            with self.assertRaises(adapter.Unavailable):
                adapter.fetch_upstream(self.upstream.server_address[1])
            self.assertEqual(decoy_hits["n"], 0)
        finally:
            decoy.shutdown()
            decoy.server_close()

        previous = {name: os.environ.get(name) for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")}
        os.environ["http_proxy"] = "http://127.0.0.1:9"
        os.environ["https_proxy"] = "http://127.0.0.1:9"
        os.environ["HTTP_PROXY"] = "http://127.0.0.1:9"
        os.environ["HTTPS_PROXY"] = "http://127.0.0.1:9"
        os.environ["all_proxy"] = "http://127.0.0.1:9"
        os.environ["ALL_PROXY"] = "http://127.0.0.1:9"
        self.upstream_cls.redirect_to = None
        try:
            cards = adapter.fetch_upstream(self.upstream.server_address[1])
        finally:
            for name, value in previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
        self.assertEqual(cards[0]["provider"], "codex")
        self.assertGreater(len(b"x" * (adapter.UPSTREAM_MAX_BYTES + 1)), adapter.UPSTREAM_MAX_BYTES)
        self.upstream_cls.response_body = b"x" * 80
        with self.assertRaises(adapter.Unavailable):
            adapter.fetch_upstream(self.upstream.server_address[1], max_bytes=40)

    def test_cache_coalesces_parallel_reads(self):
        gate = threading.Event()
        started = threading.Event()
        state = {"n": 0}

        def slow(port):
            state["n"] += 1
            started.set()
            self.assertTrue(gate.wait(2))
            return [{"provider": "codex", "kind": "subscription", "user": USER_A, "windows": []}]

        cache = adapter.QuotaCache(9, ttl=30, fetcher=slow)
        errors = []

        def read():
            try:
                cache.cards()
            except Exception as exc:
                errors.append(exc)

        first = threading.Thread(target=read)
        first.start()
        self.assertTrue(started.wait(2))
        second = threading.Thread(target=read)
        second.start()
        time.sleep(0.05)
        gate.set()
        first.join(2)
        second.join(2)
        self.assertEqual(errors, [])
        self.assertEqual(state["n"], 1)

    def test_key_file_must_be_non_empty(self):
        import tempfile
        handle = tempfile.NamedTemporaryFile(prefix="t3-magpie-quota-", delete=False)
        try:
            handle.write(b"\n")
            handle.close()
            with self.assertRaises(SystemExit):
                adapter.load_key(handle.name)
            with open(handle.name, "wb") as out:
                out.write(b"local-only-key\n")
            self.assertEqual(adapter.load_key(handle.name), b"local-only-key")
        finally:
            os.unlink(handle.name)


if __name__ == "__main__":
    unittest.main()
