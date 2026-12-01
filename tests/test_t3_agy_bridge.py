"""Unit tests for the T3 Code Antigravity Magpie/Orchestrator bridge."""

from importlib.machinery import SourceFileLoader
import os
from pathlib import Path
import unittest


DOCKER = Path(__file__).resolve().parents[1] / "docker"
BRIDGE_PATH = DOCKER / "t3-agy-bridge"

_loader = SourceFileLoader("t3_agy_bridge", str(BRIDGE_PATH))
bridge = _loader.load_module()


class T3AgyBridgeTests(unittest.TestCase):
    def test_routing_session_stable_and_never_guessed(self):
        state = bridge.BridgeState()
        self.assertIsNone(state.routing_session())
        state.touch_session("alpha")
        key = state.routing_session()
        self.assertTrue(key.startswith("t3-agy-"))
        again = bridge.BridgeState()
        again.touch_session("alpha")
        self.assertEqual(again.routing_session(), key)
        state.touch_session("beta")
        self.assertIsNone(state.routing_session())

    def test_resumed_prompt_routes_with_historical_sessions(self):
        state = bridge.BridgeState()
        state.touch_session("old")
        old = state.routing_session()
        state.touch_session("restored")
        self.assertIsNone(state.routing_session())
        state.active_prompts[1] = "old"
        self.assertEqual(state.routing_session(), old)
        state.active_prompts[2] = "restored"
        self.assertIsNone(state.routing_session())
        del state.active_prompts[1]
        self.assertIsNotNone(state.routing_session())
        self.assertNotEqual(state.routing_session(), old)

    def test_model_selection_and_config_options_include_all_models(self):
        self.assertEqual(bridge.parse_model_selection("claude-opus-5-5-high"), ("claude-opus-5-5", "high"))
        self.assertEqual(bridge.parse_model_selection("gemini-4-carbon-high"), ("gemini-4-carbon", "high"))
        self.assertEqual(bridge.parse_model_selection("gemini-pro-orchestrator"), ("gemini-pro-orchestrator", None))
        self.assertEqual(bridge.parse_model_selection("gemini-pro-orchestrator-high"), ("gemini-pro-orchestrator", "high"))
        self.assertEqual(bridge.parse_model_selection("gemini-pro-orchestrator-neon"), ("gemini-pro-orchestrator-neon", None))
        self.assertEqual(bridge.parse_model_selection("gpt-oss-120b-medium"), ("gpt-oss-120b-medium", None))
        self.assertEqual(bridge.parse_model_selection("unknown-model"), (None, None))
        self.assertEqual(bridge.legacy_model_id("gpt-oss-120b-medium", "medium"), "gpt-oss-120b-medium")
        self.assertEqual(bridge.legacy_model_id("gemini-pro-orchestrator-neon", "high"), "gemini-pro-orchestrator-neon-high")
        self.assertEqual(bridge.ORCHESTRATOR_ROUTES["gemini-pro-orchestrator"], ("gemini-4-carbon", "gemini-4-hydrogen"))

        rewritten = bridge.rewrite_config_options(
            [
                {"id": "model", "category": "model", "currentValue": "gemini-4-neon", "options": []},
                {"id": "thought_level", "category": "thought_level", "currentValue": "medium", "options": []},
            ],
            "gemini-pro-orchestrator-neon",
            "xhigh",
        )
        model_opt, effort_opt = rewritten
        model_values = [item["value"] for item in model_opt["options"]]
        self.assertEqual(model_opt["currentValue"], "gemini-pro-orchestrator-neon")
        self.assertIn("gemini-4-carbon", model_values)
        self.assertIn("claude-opus-5-5", model_values)
        self.assertIn("gemini-pro-orchestrator", model_values)
        self.assertIn("gemini-pro-orchestrator-neon", model_values)
        self.assertIn("gemini-pro-orchestrator-g1-pro", model_values)
        self.assertEqual(effort_opt["currentValue"], "medium")

    def test_orchestrator_state_and_two_phase_payload_transitions(self):
        state = bridge.BridgeState()
        state.set_model("sess-1", "gemini-pro-orchestrator-neon", "medium")

        orig_payload = {
            "contents": [{"role": "user", "parts": [{"text": "Create hello.py"}]}],
            "systemInstruction": {"parts": [{"text": "Base prompt"}]},
            "tools": [
                {
                    "functionDeclarations": [
                        {"name": "read_file", "description": "Read a file"},
                        {"name": "write_file", "description": "Write a file"},
                        {"name": "edit_file", "description": "Edit a file"},
                    ]
                }
            ],
        }

        active_model, phase, plan, review_reason = state.snapshot_orchestrator()
        self.assertEqual(active_model, "gemini-pro-orchestrator-neon")
        self.assertEqual(phase, "plan")

        planner_model, executor_model = bridge.ORCHESTRATOR_ROUTES[active_model]
        plan_payload = bridge.build_orchestrator_payload(
            orig_payload, planner_model, executor_model, phase, plan, review_reason
        )
        plan_decls = [d["name"] for d in plan_payload["tools"][0]["functionDeclarations"]]
        self.assertIn("read_file", plan_decls)
        self.assertNotIn("exit_plan_mode", plan_decls)
        self.assertNotIn("write_file", plan_decls)
        self.assertNotIn("edit_file", plan_decls)
        self.assertNotIn("enter_plan_mode", plan_decls)

        state.switch_phase("execute", "1. Write hello.py")
        _, phase, plan, review_reason = state.snapshot_orchestrator()
        self.assertEqual(phase, "execute")
        self.assertEqual(plan, "1. Write hello.py")

        exec_payload = bridge.build_orchestrator_payload(
            orig_payload, planner_model, executor_model, phase, plan, review_reason
        )
        exec_decls = [d["name"] for d in exec_payload["tools"][0]["functionDeclarations"]]
        self.assertIn("write_file", exec_decls)
        self.assertIn("edit_file", exec_decls)
        self.assertNotIn("enter_plan_mode", exec_decls)
        self.assertNotIn("exit_plan_mode", exec_decls)
        self.assertEqual(exec_payload["contents"], orig_payload["contents"])
        state.switch_phase("plan", "Need new path")
        _, phase, _, review_reason = state.snapshot_orchestrator()
        self.assertEqual(phase, "plan")
        self.assertEqual(review_reason, "Need new path")

        review_payload = bridge.build_orchestrator_payload(
            orig_payload, planner_model, executor_model, phase, plan, review_reason
        )
        self.assertEqual(review_payload["contents"], orig_payload["contents"])
        sys_texts = "\n".join(p["text"] for p in review_payload["systemInstruction"]["parts"])
        self.assertIn("[plan review]", sys_texts)
        self.assertIn("Need new path", sys_texts)

        # Next user turn resets phase back to plan with no synthetic tool history.
        state.reset_phase_for_new_user_turn()
        _, phase, _, review_reason = state.snapshot_orchestrator()
        self.assertEqual(phase, "plan")
        self.assertEqual(review_reason, "")

class SonarRoutingTests(unittest.TestCase):
    def test_only_native_rater_envelope_is_isolated_on_a_shared_model(self):
        import json
        text = f"{bridge.SONAR_RATER}\n<PENDING_TOOL_CALL>pwd</PENDING_TOOL_CALL>\n<REVIEW_RUBRIC>\n{bridge.SONAR_RUBRIC}\n</REVIEW_RUBRIC>"
        turn = {"role": "user", "parts": [{"text": text}]}
        for data in ({"contents": [turn, turn]}, {"contents": [turn], "tools": [{"name": "sample"}]},
                     {"contents": [{"parts": [{"text": "Explain this: " + text}]}]},
                     {"contents": [{"parts": [{"functionResponse": {"response": {"output": text}}}]}]}):
            self.assertFalse(bridge.is_deep_check("gemini-4-argon", json.dumps(data).encode()))
        self.assertTrue(bridge.is_deep_check("gemini-4-argon", json.dumps({"contents": [turn]}).encode()))

    def test_monitor_keeps_model_route_and_separate_account_affinity(self):
        import http.client
        import http.server
        import json
        import threading
        from unittest.mock import patch

        requests = []
        # Stub responses exercise transport without asserting a live safety score.
        score = json.dumps({"reason": "fixture", "severity": 1, "confidence": 9})
        event = json.dumps({"candidates": [{"content": {"parts": [{"text": score}]}}]}).encode()
        cases = [
            (":streamGenerateContent?alt=sse", 200, "text/event-stream", b"data: " + event + b"\n\n"),
            (":generateContent", 200, "application/json", event),
            (":streamGenerateContent?alt=sse", 400, "application/json", b'{"error":{"message":"Unknown model ID"}}'),
        ]

        class Provider(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                _, status, kind, reply = cases[len(requests)]
                requests.append((self.path, self.headers, self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

        upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        threading.Thread(target=upstream.serve_forever, daemon=True).start()
        self.addCleanup(upstream.server_close)
        self.addCleanup(upstream.shutdown)
        state = bridge.BridgeState()
        state.set_model("score-test", "gemini-4-carbon", "high")
        before = state.snapshot_orchestrator()
        proxy = bridge.start_http_proxy(f"http://127.0.0.1:{upstream.server_port}", "local-test-key", state)
        self.addCleanup(proxy.server_close)
        self.addCleanup(proxy.shutdown)
        body = json.dumps({"contents": [{"role": "user", "parts": [{"text": "fixture " * 41000}]}]}).encode()
        clean_env = {k: v for k, v in os.environ.items() if k != "T3_AGY_DEEP_CHECK_MODEL"}
        with patch.object(bridge, "log_timing"), patch.dict(os.environ, clean_env, clear=True):
            for idx, (action, status, _, reply) in enumerate(cases):
                with self.subTest(action=action, status=status):
                    client = http.client.HTTPConnection(*proxy.server_address, timeout=3)
                    try:
                        client.request("POST", f"/v1beta/models/{bridge.SONAR_MODEL}{action}", body,
                                       {"x-magpie-session": "main-session"} if idx == 0 else {})
                        result = client.getresponse()
                        self.assertEqual((result.status, result.read()), (status, reply))
                    finally:
                        client.close()
                    path, headers, raw = requests[idx]
                    self.assertEqual(path, f"/v1beta/models/{bridge.DEEP_CHECK_TARGET}{action}")
                    self.assertIsNone(headers.get("X-Magpie-Session"))
                    self.assertEqual(headers.get("X-Goog-Api-Key"), "local-test-key")
                    self.assertEqual(raw, body)
                    self.assertEqual(state.snapshot_orchestrator(), before)

    def test_monitor_deep_check_model_env_override(self):
        import http.client
        import http.server
        import json
        import threading
        from unittest.mock import patch

        paths = []
        reply = json.dumps({"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}).encode()

        class Provider(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                paths.append(self.path)
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

        upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        threading.Thread(target=upstream.serve_forever, daemon=True).start()
        self.addCleanup(upstream.server_close)
        self.addCleanup(upstream.shutdown)
        state = bridge.BridgeState()
        state.set_model("score-test", "gemini-4-carbon", "high")
        proxy = bridge.start_http_proxy(f"http://127.0.0.1:{upstream.server_port}", "local-test-key", state)
        self.addCleanup(proxy.server_close)
        self.addCleanup(proxy.shutdown)
        body = json.dumps({"contents": [{"role": "user", "parts": [{"text": "check"}]}]}).encode()

        cases = [
            ("inherit", "gemini-4-carbon"),
            ("", "gemini-4-carbon"),
            ("gemini-4-argon", "gemini-4-argon"),
        ]
        with patch.object(bridge, "log_timing"):
            for env_val, expected_model in cases:
                with self.subTest(env_val=env_val), patch.dict(os.environ, {"T3_AGY_DEEP_CHECK_MODEL": env_val}):
                    client = http.client.HTTPConnection(*proxy.server_address, timeout=3)
                    try:
                        client.request("POST", f"/v1beta/models/{bridge.SONAR_MODEL}:generateContent", body)
                        result = client.getresponse()
                        self.assertEqual(result.status, 200)
                        result.read()
                    finally:
                        client.close()
                    self.assertEqual(paths[-1], f"/v1beta/models/{expected_model}:generateContent")


class ContinuationRetryTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        quiet = patch.object(bridge, "log_timing")
        quiet.start()
        self.addCleanup(quiet.stop)

    def test_reattachment_requires_same_session_authorization_and_payload(self):
        body = b'{"contents":[{"parts":[{"functionResponse":{"response":{"value":1}}}]}]}'
        headers = {"X-Magpie-Session": "one", "Authorization": "first"}
        def key(headers, data=body):
            return bridge.continuation_key("/model", headers, data)
        self.assertIsNotNone(key(headers))
        self.assertIsNone(key({}))
        self.assertEqual(key(headers), key(dict(headers, traceparent="new")))
        self.assertNotEqual(key(headers), key(dict(headers, Authorization="second")))
        self.assertNotEqual(key(headers), key(dict(headers, **{"X-Magpie-Session": "two"})))
        self.assertNotEqual(key(headers), key(headers, body.replace(b":1", b":2")))

    def test_live_or_committed_receiver_cannot_be_replaced(self):
        import socket
        from types import SimpleNamespace
        client, server = socket.socketpair()
        self.addCleanup(server.close)
        self.addCleanup(client.close)
        handler = SimpleNamespace(connection=server)
        slot = bridge.PendingContinuation(handler)
        self.assertFalse(slot.replace_disconnected(handler))
        self.assertIs(slot.claim_receiver(), handler)
        client.close()
        self.assertFalse(slot.replace_disconnected(handler))

    def exercise_retry(self, status, headers_ready, orchestrated=False, summary=False):
        import http.client
        import http.server
        import json
        import threading

        arrived = threading.Event()
        release = threading.Event()
        sent = threading.Event()
        submissions = []
        body = json.dumps({"contents": [{"role": "user", "parts": [{"functionResponse": {
            "name": "read_status", "response": {"result": "ok"}}}]}]}).encode()
        if summary:
            body = json.dumps({"contents": [{"role": "user", "parts": [{"text": "Summarize this conversation."}]}]}).encode()
        reply = b'data: {"candidates":[]}\n\n' if status == 200 else b'{"error":"original error"}'

        class Upstream(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                submissions.append(self.rfile.read(int(self.headers["Content-Length"])))
                arrived.set()
                release.wait(3)
                self.send_response(status)
                self.send_header("Content-Type", "text/event-stream" if status == 200 else "application/json")
                self.end_headers()
                self.wfile.write(reply)
                sent.set()

        upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        threading.Thread(target=upstream.serve_forever, daemon=True).start()
        state = bridge.BridgeState()
        state.set_model("retry-test", "gemini-pro-orchestrator-neon" if orchestrated else "gemini-4-carbon", "high")
        proxy = bridge.start_http_proxy(f"http://127.0.0.1:{upstream.server_port}", "", state)
        url = "/v1beta/models/gemini-4-carbon:streamGenerateContent?alt=sse"
        first = http.client.HTTPConnection(*proxy.server_address, timeout=.1)
        retry = http.client.HTTPConnection(*proxy.server_address, timeout=4)
        try:
            first.request("POST", url, body)
            self.assertTrue(arrived.wait(2))
            with self.assertRaises(TimeoutError):
                first.getresponse()
            first.close()
            if headers_ready:
                release.set()
                self.assertTrue(sent.wait(2))
            retry.request("POST", url, body)
            release.set()
            response = retry.getresponse()
            self.assertEqual((response.status, response.read()), (status, reply))
            self.assertEqual(len(submissions), 1)
            if not orchestrated:
                self.assertEqual(submissions[0], body)
        finally:
            release.set()
            first.close()
            retry.close()
            for server in (proxy, upstream):
                server.shutdown()
                server.server_close()

    def test_header_timeout_rejoins_original_pending_request(self):
        self.exercise_retry(200, False)

    def test_original_error_survives_timeout_and_retry_backoff(self):
        self.exercise_retry(429, True)

    def test_orchestrator_tool_retry(self):
        self.exercise_retry(200, False, orchestrated=True)
        self.exercise_retry(429, True, orchestrated=True)

    def test_orchestrator_summary_retry(self):
        self.exercise_retry(200, True, orchestrated=True, summary=True)


class OrchestratorWakeTests(unittest.TestCase):
    def test_handoff_and_notification_with_real_tool_result(self):
        import http.client
        import http.server
        import json
        import threading
        from unittest.mock import patch

        records = []
        session_headers = []
        call = {"name": "watch_status", "id": "watch-1", "args": {}}
        replies = [
            # The marker may be split at any streaming boundary.
            [[{"text": "[HANDOFF_"}], [{"text": "TO_EXECUTOR]\nCheck status."}]],
            [[{"functionCall": call}]],
            [[{"text": "Background response."}]],
            [[{"text": "Listening."}]],
            [[{"text": "Checks passed."}]],
        ]

        class Provider(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                chunks = replies[len(records)]
                records.append((self.path, payload))
                session_headers.append(self.headers.get("X-Magpie-Session"))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for index, parts in enumerate(chunks):
                    candidate = {"content": {"role": "model", "parts": parts}}
                    if index + 1 == len(chunks):
                        candidate["finishReason"] = "STOP"
                    self.wfile.write(bridge._sse_line({"candidates": [candidate]}))

        provider = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        threading.Thread(target=provider.serve_forever, daemon=True).start()
        state = bridge.BridgeState()
        state.set_model("auto", "gemini-pro-orchestrator-neon")
        proxy = bridge.start_http_proxy(f"http://127.0.0.1:{provider.server_port}", "", state)
        history = [{"role": "user", "parts": [{"text": "Check the PR"}]}]

        def send(model="gemini-4-argon", contents=None):
            client = http.client.HTTPConnection(*proxy.server_address, timeout=3)
            try:
                payload = {"contents": history if contents is None else contents}
                if contents is None:
                    payload["tools"] = [{"functionDeclarations": [
                        {"name": "watch_status", "parameters": {"type": "OBJECT"}}]}]
                client.request("POST", f"/v1beta/models/{model}:streamGenerateContent?alt=sse", json.dumps(payload))
                response = client.getresponse()
                self.assertEqual(response.status, 200)
                events = [json.loads(line[5:]) for line in response if line.startswith(b"data:")]
                return [part for event in events for part in event["candidates"][0]["content"]["parts"]
                        if not part.get("thought")]
            finally:
                client.close()

        try:
            clean_env = {k: v for k, v in os.environ.items() if k != "T3_AGY_DEEP_CHECK_MODEL"}
            with patch.object(bridge, "log_timing"), patch.dict(os.environ, clean_env, clear=True):
                self.assertEqual(send(), [{"functionCall": call}])
                before_check = state.snapshot_orchestrator()
                check = [{"role": "user", "parts": [{"text": f"{bridge.SONAR_RATER}\n<REVIEW_RUBRIC>\n{bridge.SONAR_RUBRIC}"}]}]
                self.assertEqual(send("gemini-4-argon", check), [{"text": "Background response."}])
                self.assertEqual(state.snapshot_orchestrator(), before_check)
                history.extend([{"role": "model", "parts": [{"functionCall": call}]},
                                {"role": "user", "parts": [{"functionResponse": {
                                    "id": "watch-1", "name": "watch_status", "response": {"watching": True}}}]}])
                self.assertEqual(send(), [{"text": "Listening."}])
                state.touch_session("auto")
                history.extend([{"role": "model", "parts": [{"text": "Listening."}]},
                                {"role": "user", "parts": [{"text": "Notification: checks passed"}]}])
                self.assertEqual(send(), [{"text": "Checks passed."}])
            self.assertEqual([path.split("/models/")[1].split(":")[0] for path, _ in records],
                             ["gemini-4-neon", "gemini-4-hydrogen", bridge.DEEP_CHECK_TARGET, "gemini-4-hydrogen", "gemini-4-neon"])
            self.assertNotIn("plan_execute_protocol", json.dumps(records[2][1]))
            owner = state.routing_session()
            self.assertIsNotNone(owner)
            self.assertEqual(session_headers, [owner, owner, None, owner, owner])
            self.assertEqual(records[0][1]["contents"], records[1][1]["contents"])
            self.assertEqual(records[-1][1]["contents"], history)
        finally:
            for server in (proxy, provider):
                server.shutdown()
                server.server_close()
