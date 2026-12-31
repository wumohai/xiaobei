#!/usr/bin/env python3
"""发布中心小贝客户端的隔离 HTTP 夹具测试。不连接真实后台或媒体平台。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "crews" / "main" / "skills" / "publish-center" / "scripts" / "publish_center.py"
WX_SCRIPT = (
    ROOT
    / "crews"
    / "main"
    / "skills"
    / "expert-wx-mp"
    / "tools"
    / "wx-mp-publisher"
    / "scripts"
    / "publish_wx_mp.py"
)
KEY = "prk_xiaobei_client_test_key_123456"


class MockCenter:
    def __init__(self, responder):
        self.responder = responder
        self.calls = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                try:
                    body = json.loads(raw.decode("utf-8"))
                except Exception:  # noqa: BLE001
                    body = None
                call = {
                    "path": self.path,
                    "authorization": self.headers.get("Authorization"),
                    "body": body,
                }
                outer.calls.append(call)
                status, payload = outer.responder(call)
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format, *args):  # noqa: A002
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def clean_env(extra=None):
    env = {key: value for key, value in os.environ.items() if not key.startswith("PUBLISH_")}
    env["PYTHONUTF8"] = "1"
    if extra:
        env.update(extra)
    return env


class PublishCenterClientTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name)
        self.state = self.work / "state"

    def run_cli(self, args, center_url, key=KEY, extra_env=None):
        env = clean_env(
            {
                "PUBLISH_CENTER_URL": center_url,
                "PUBLISH_CENTER_API_KEY": key,
                "PUBLISH_CENTER_STATE_DIR": str(self.state),
                **(extra_env or {}),
            }
        )
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=self.work,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )

    def test_missing_config_and_unknown_identity_flags_fail_closed(self):
        missing = subprocess.run(
            [sys.executable, str(SCRIPT), "accounts", "--space", "company"],
            cwd=self.work,
            env=clean_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )
        self.assertEqual(missing.returncode, 1)
        self.assertEqual(json.loads(missing.stderr)["error"]["code"], "PUBLISH_CENTER_NOT_CONFIGURED")

        calls = []
        with MockCenter(lambda call: (calls.append(call) or (200, []))) as center:
            rejected = self.run_cli(
                ["accounts", "--space", "company", "--user", "spoofed"],
                center.url,
            )
        self.assertEqual(rejected.returncode, 1)
        self.assertEqual(json.loads(rejected.stderr)["error"]["code"], "INVALID_INPUT")
        self.assertEqual(calls, [])

        bad_url = self.run_cli(["accounts", "--space", "company"], "http://center.example.test")
        self.assertEqual(bad_url.returncode, 1)
        self.assertEqual(json.loads(bad_url.stderr)["error"]["code"], "PUBLISH_CENTER_URL_INVALID")

    def test_upload_sends_only_selected_image_to_company(self):
        image = self.work / "private.png"
        image.write_bytes(b"\x89PNG\r\n\x1a\n")
        with MockCenter(lambda _: (200, {"id": "img_a"})) as center:
            args = ["upload", "--file", str(image), "--space"]
            ok = self.run_cli([*args, "company"], center.url)
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertEqual(json.loads(ok.stdout), {"id": "img_a"})
            self.assertEqual(self.run_cli([*args, "brand:abc"], center.url).returncode, 1)
            image.write_bytes(b"not an image")
            self.assertEqual(self.run_cli([*args, "company"], center.url).returncode, 1)
            image.write_bytes(b"\xff\xd8\xff" + bytes(1024 * 1024))
            self.assertEqual(self.run_cli([*args, "company"], center.url).returncode, 1)
        self.assertEqual(len(center.calls), 1)
        self.assertEqual(center.calls[0]["path"], "/api/publish/v1/upload")
        self.assertEqual(center.calls[0]["authorization"], f"Bearer {KEY}")
        self.assertEqual(center.calls[0]["body"], {"spaceId": "company", "dataUrl": "data:image/png;base64,iVBORw0KGgo="})

    def test_accounts_uses_personal_key_and_never_echoes_it(self):
        calls = []

        def responder(call):
            calls.append(call)
            if call["authorization"] != f"Bearer {KEY}":
                return 401, {"error": {"code": "UNAUTHORIZED"}}
            return 200, [{"id": "acc-wx-1", "platform": "wechat", "liveEnabled": False}]

        with MockCenter(responder) as center:
            result = self.run_cli(["accounts", "--space", "company"], center.url)
            denied = self.run_cli(["accounts", "--space", "company"], center.url, key="wrong_key_long_enough")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)[0]["id"], "acc-wx-1")
        self.assertNotIn(KEY, result.stdout + result.stderr)
        self.assertEqual(calls[0]["path"], "/api/publish/v1/accounts")
        self.assertEqual(calls[0]["body"], {"spaceId": "company"})
        self.assertEqual(denied.returncode, 1)
        self.assertEqual(json.loads(denied.stderr)["error"]["code"], "UNAUTHORIZED")

    def test_prepare_submit_retry_and_independent_receipts(self):
        article = {"title": "同一篇成品", "body": "正文\n第二行", "media": []}
        targets = [
            {"accountId": "acc-1", "action": "publish", "article": article},
            {"accountId": "acc-2", "action": "publish", "article": article},
        ]
        targets_file = self.work / "targets.json"
        targets_file.write_text(json.dumps(targets, ensure_ascii=False), encoding="utf-8")
        batch = {
            "batchId": "batch-1",
            "targets": [
                {"targetId": "target-1", "accountId": "acc-1", "versionId": "ver-1"},
                {"targetId": "target-2", "accountId": "acc-2", "versionId": "ver-2"},
            ],
        }
        nonces = {}
        submit_bodies = []
        status_counts = {}

        def responder(call):
            path = call["path"].rsplit("/", 1)[-1]
            body = call["body"]
            if path == "prepare":
                return 200, {"mode": "simulation", "confirmation": "conf-token-1234567890", "targets": []}
            if path == "submit":
                submit_bodies.append(body)
                nonce = body["idempotencyKey"]
                if nonce not in nonces:
                    nonces[nonce] = batch
                return 200, nonces[nonce]
            if path == "status":
                target = body["targetId"]
                status_counts[target] = status_counts.get(target, 0) + 1
                if target == "target-1" and status_counts[target] == 1:
                    return 200, {
                        "targetId": target,
                        "state": "published",
                        "workId": "work-1",
                        "link": "https://media.example.test/article/1",
                        "availability": "public",
                        "observedAt": 111,
                        "completedAt": 222,
                    }
                if target == "target-1":
                    return 200, {"targetId": target, "state": "unknown", "reason": "late-check"}
                return 200, {
                    "targetId": target,
                    "state": "accepted",
                    "workId": "work-2",
                    "observedAt": 333,
                }
            return 404, {"error": {"code": "NOT_FOUND"}}

        with MockCenter(responder) as center:
            prepared = self.run_cli(["prepare", "--space", "company", "--targets", str(targets_file)], center.url)
            self.assertEqual(prepared.returncode, 0, prepared.stderr)
            confirmation_id = json.loads(prepared.stdout)["confirmationId"]
            self.assertRegex(confirmation_id, r"^[a-f0-9]{24}$")

            submitted = self.run_cli(["submit", "--confirmation-id", confirmation_id], center.url)
            retried = self.run_cli(["submit", "--confirmation-id", confirmation_id], center.url)
            self.assertEqual(submitted.returncode, 0, submitted.stderr)
            self.assertEqual(retried.returncode, 0, retried.stderr)
            self.assertEqual(json.loads(submitted.stdout)["batchId"], "batch-1")
            self.assertEqual(json.loads(retried.stdout)["batchId"], "batch-1")
            self.assertEqual(len(submit_bodies), 2)
            self.assertEqual(submit_bodies[0]["targets"], targets)
            self.assertEqual(submit_bodies[1], submit_bodies[0])
            self.assertEqual(submit_bodies[0]["confirmation"], "conf-token-1234567890")

            receipt_files = list((self.state / "receipts").glob("*.json"))
            self.assertEqual(len(receipt_files), 2)
            self.assertEqual(
                {json.loads(path.read_text(encoding="utf-8"))["targetId"] for path in receipt_files},
                {"target-1", "target-2"},
            )

            first = self.run_cli(["status", "--space", "company", "--target", "target-1"], center.url)
            self.assertEqual(first.returncode, 0, first.stderr)
            first_receipt = json.loads(first.stdout)
            self.assertEqual(first_receipt["receipt"]["link"], "https://media.example.test/article/1")

            synced = self.run_cli(
                ["receipts", "--space", "company", "--confirmation-id", confirmation_id, "--refresh"],
                center.url,
            )
            self.assertEqual(synced.returncode, 0, synced.stderr)
            records = {item["targetId"]: item for item in json.loads(synced.stdout)}
            self.assertEqual(records["target-1"]["latestStatus"]["state"], "unknown")
            self.assertEqual(records["target-1"]["receipt"]["link"], "https://media.example.test/article/1")
            self.assertEqual(records["target-1"]["receipt"]["workId"], "work-1")
            self.assertEqual(records["target-2"]["latestStatus"]["state"], "accepted")
            self.assertGreaterEqual(len(records["target-1"]["observations"]), 2)

            cached = self.run_cli(["receipts", "--space", "company"], center.url)
            self.assertEqual(cached.returncode, 0, cached.stderr)
            self.assertEqual(len(json.loads(cached.stdout)), 2)
            self.assertFalse((self.work / "db" / "published_track.db").exists())

    def test_export_edit_save_roundtrip_and_no_overwrite(self):
        saved = []
        version = {
            "id": "ver-9",
            "articleId": "article-9",
            "title": "标题: 含冒号",
            "body": "# 小标题\n\n正文第一版",
            "media": ["media-1", "media-2"],
        }

        def responder(call):
            path = call["path"].rsplit("/", 1)[-1]
            if path == "read":
                return 200, version
            if path == "save":
                saved.append(call["body"])
                return 200, {"id": "ver-10", "articleId": "article-9", "versionNumber": 2}
            return 404, {"error": {"code": "NOT_FOUND"}}

        with MockCenter(responder) as center:
            output = self.work / "exports" / "article.md"
            exported = self.run_cli(
                ["export-article", "--space", "company", "--version", "ver-9", "--output", str(output)],
                center.url,
            )
            self.assertEqual(exported.returncode, 0, exported.stderr)
            text = output.read_text(encoding="utf-8")
            self.assertIn('title: "标题: 含冒号"', text)
            self.assertIn('media:\n  - "media-1"\n  - "media-2"', text)
            self.assertTrue(text.endswith("正文第一版\n"))

            again = self.run_cli(
                ["export-article", "--space", "company", "--version", "ver-9", "--output", str(output)],
                center.url,
            )
            self.assertEqual(again.returncode, 1)
            self.assertEqual(json.loads(again.stderr)["error"]["code"], "CONFLICT")
            self.assertEqual(output.read_text(encoding="utf-8"), text)

            edited = text.replace("正文第一版", "正文第二版\n\n新增段落")
            output.write_text(edited, encoding="utf-8")
            result = self.run_cli(
                ["save", "--space", "company", "--file", str(output), "--previous", "ver-9"],
                center.url,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(len(saved), 1)
            article = saved[0]["article"]
            self.assertEqual(saved[0]["previousVersionId"], "ver-9")
            self.assertEqual(article["title"], "标题: 含冒号")
            self.assertIn("正文第二版", article["body"])
            self.assertEqual(article["media"], ["media-1", "media-2"])

    def test_route_is_explicit_per_request_and_never_sends_or_changes_defaults(self):
        with MockCenter(lambda call: (500, {})) as center:
            for args, url, key, expected in [
                ([], "", "", "native"),
                (["--via", "center"], "", "", "PUBLISH_CENTER_NOT_CONFIGURED"),
                ([], center.url, KEY, "PUBLISH_ROUTE_REQUIRED"),
                (["--via", "native"], center.url, KEY, "native"),
                (["--via", "center"], center.url, KEY, "center"),
                ([], center.url, KEY, "PUBLISH_ROUTE_REQUIRED"),
                ([], center.url, "", "PUBLISH_ROUTE_REQUIRED"),
                ([], "", KEY, "PUBLISH_ROUTE_REQUIRED"),
                (["--via", "center"], center.url, "", "PUBLISH_CENTER_KEY_MISSING"),
                (["--via", "center"], "http://example.test", KEY, "PUBLISH_CENTER_URL_INVALID"),
                (["--via", "native"], "http://example.test", "", "native"),
                (["--via", "both"], center.url, KEY, "INVALID_INPUT"),
                (["--via", "center", "--via", "native"], center.url, KEY, "INVALID_INPUT"),
            ]:
                with self.subTest(args=args, url=url, expected=expected):
                    result = self.run_cli(["route", *args], url, key)
                    self.assertNotIn(KEY, result.stdout + result.stderr)
                    if expected in ("native", "center"):
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(json.loads(result.stdout)["via"], expected)
                    else:
                        self.assertEqual(result.returncode, 1)
                        self.assertEqual(json.loads(result.stderr)["error"]["code"], expected)
            self.assertEqual(center.calls, [])
            self.assertFalse(self.state.exists())

    def test_original_wx_draft_requires_explicit_native_only_when_center_present(self):
        markdown = self.work / "article.md"
        markdown.write_text("---\ntitle: 测试\n---\n\n正文\n", encoding="utf-8")
        credentials = self.work / ".openclaw" / "wx-mp-publisher" / "accounts.json"
        credentials.parent.mkdir(parents=True)
        credentials.write_text(json.dumps({"accounts": [
            {"alias": "test", "appId": "fake-id", "appSecret": "fake-secret"},
        ]}), encoding="utf-8")

        def responder(call):
            return 200, {"success": True, "data": {"media_id": "test-draft"}}

        with MockCenter(responder) as relay, MockCenter(lambda call: (500, {})) as center:
            def invoke(config, *flags):
                result = subprocess.run(
                    [sys.executable, str(WX_SCRIPT), str(markdown), "--account", "test", *flags],
                    cwd=self.work,
                    env=clean_env({
                        "HOME": str(self.work), "USERPROFILE": str(self.work),
                        "RELAY_BASE_URL": relay.url, "OFB_KEY": "fake-key", **config,
                    }),
                    capture_output=True, text=True, encoding="utf-8", timeout=20,
                )
                self.assertNotIn(KEY, result.stdout + result.stderr)
                return result

            both = {"PUBLISH_CENTER_URL": center.url, "PUBLISH_CENTER_API_KEY": KEY}
            for config in (both, {"PUBLISH_CENTER_URL": center.url}, {"PUBLISH_CENTER_API_KEY": KEY}):
                result = invoke(config)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("--native", result.stderr)
            self.assertEqual(relay.calls, [])
            for config, flags in (({}, []), (both, ["--native"])):
                result = invoke(config, *flags)
                self.assertEqual(result.returncode, 0, result.stderr)
                receipt = json.loads(result.stdout.splitlines()[-1])
                self.assertEqual(receipt["status"], "draft_created")
                self.assertFalse(receipt["published"])
            self.assertNotEqual(invoke(both).returncode, 0)
            self.assertEqual([c["path"] for c in relay.calls], ["/api/v1/wx-mp/publish"] * 2)
            self.assertEqual(center.calls, [])


if __name__ == "__main__":
    unittest.main()
