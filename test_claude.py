"""Credential and API fixtures only; never use real user login files."""
import base64
import json
import os
import tempfile
import time
import unittest
import urllib.error
from unittest.mock import patch

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import claude_desktop
import collector


class DesktopCredentialsTests(unittest.TestCase):
    def test_active_account_scope_expiry_and_v2_precedence(self):
        key = b"k" * 32
        def encrypt(data):
            nonce = b"n" * 12
            raw = b"v10" + nonce + AESGCM(key).encrypt(nonce, json.dumps(data).encode(), None)
            return base64.b64encode(raw).decode()
        def entry(token, expires=None):
            return {"token": token, "expiresAt": expires or (time.time() + 3600) * 1000}
        suffix = ":https://api.anthropic.com:user:inference user:profile"
        active = "acct:active|client" + suffix
        v2 = {active: entry("fixture-current"),
              "acct:other|client" + suffix: entry("fixture-other"),
              "acct:active|no-profile:https://api.anthropic.com:user:inference": entry("fixture-no-profile"),
              "acct:active|expired" + suffix: entry("fixture-expired", 1),
              "acct:active|other-host:https://example.com:user:profile": entry("fixture-wrong-host")}
        with tempfile.TemporaryDirectory() as directory:
            config = {"lastKnownAccountUuid": "active", "oauth:tokenCacheV2": encrypt(v2),
                      "oauth:tokenCache": encrypt({active: entry("fixture-legacy"), "legacy" + suffix: entry("fixture-unscoped")})}
            for name, data in (("config.json", config), ("Local State", {"os_crypt": {
                    "encrypted_key": base64.b64encode(b"DPAPIfixture").decode()}})):
                with open(os.path.join(directory, name), "w", encoding="utf-8") as f:
                    json.dump(data, f)
            with patch.object(claude_desktop, "_profile_dirs", return_value=[directory]), \
                 patch.object(claude_desktop, "_unprotect", return_value=key):
                result = claude_desktop.read_oauth(directory)
            self.assertEqual([o["accessToken"] for o in result], ["fixture-current"])
            with open(os.path.join(directory, "config.json"), encoding="utf-8") as f:
                self.assertEqual(json.load(f), config)


class FetchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        config = patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.tmp.name})
        config.start()
        self.addCleanup(config.stop)
        # 이 PC 의 실제 Desktop 사용률 기록·요금제 조회가 끼어들지 않게 격리
        for p in (patch.object(claude_desktop, "read_history", return_value=None),
                  patch.object(collector, "_claude_plan", return_value=None)):
            p.start()
            self.addCleanup(p.stop)

    def test_missing_code_oauth_uses_desktop(self):
        with open(os.path.join(self.tmp.name, ".credentials.json"), "w") as f:
            json.dump({"mcpOAuth": {}}, f)
        with patch.object(claude_desktop, "read_oauth", return_value=[{"accessToken": "fixture-desktop"}]), \
             patch.object(collector, "_http_json", return_value={"five_hour": {"utilization": 14}, "seven_day": {"utilization": 41}}) as api:
            result = collector.fetch_claude()
        self.assertEqual([w["remaining"] for w in result["windows"]], [86, 59])
        self.assertEqual(result["note"], "Claude Desktop 로그인 기준")
        self.assertEqual(api.call_args.args[1]["Authorization"], "Bearer fixture-desktop")

    def test_unauthorized_token_tries_next_candidate(self):
        tokens = [{"accessToken": "fixture-one"}, {"accessToken": "fixture-two"}]
        err = urllib.error.HTTPError("https://api.anthropic.com/api/oauth/usage", 401, "Unauthorized", {}, None)
        with patch.object(claude_desktop, "read_oauth", return_value=tokens), \
             patch.object(collector, "_http_json", side_effect=[err, {}]) as api:
            self.assertTrue(collector.fetch_claude()["ok"])
            self.assertEqual(api.call_count, 2)

    def test_rate_limit_does_not_cycle_tokens(self):
        err = urllib.error.HTTPError("https://api.anthropic.com/api/oauth/usage", 429, "Rate limited", {}, None)
        with patch.object(claude_desktop, "read_oauth", return_value=[{"accessToken": "fixture-one"}, {"accessToken": "fixture-two"}]), \
             patch.object(collector, "_http_json", side_effect=err) as api:
            with self.assertRaisesRegex(PermissionError, "429"):
                collector.fetch_claude()
            self.assertEqual(api.call_count, 1)

    def test_missing_login_has_actionable_message(self):
        with patch.object(claude_desktop, "read_oauth", return_value=[]):
            with self.assertRaisesRegex(PermissionError, "Claude 로그인 정보 없음"):
                collector.fetch_claude()


if __name__ == "__main__":
    unittest.main()
