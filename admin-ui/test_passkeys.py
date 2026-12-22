import base64
import hashlib
from http.cookies import SimpleCookie
import http.client
import json
from pathlib import Path
import tempfile
import threading
import types
import unittest
from unittest import mock

import backend
import passkeys
import plugins_manager
import server


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class PasskeysAndWorkBuddyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.orig_data = backend.DATA
        self.orig_cred = backend.ADMIN_CREDENTIAL
        self.orig_key_file = backend.KEY_FILE
        self.orig_session_db = server.SESSION_DB
        self.orig_passkey_db = passkeys.PASSKEY_DB
        self.orig_origin = server.ORIGIN
        self.orig_secure = server.SECURE
        self.orig_cookie = server.COOKIE

        backend.DATA = self.root
        backend.ADMIN_CREDENTIAL = self.root / "admin-credential.json"
        backend.KEY_FILE = self.root / "management-key"
        backend.KEY_FILE.write_text("super-secret-mgmt-key\n", encoding="utf-8")
        salt = b"0123456789abcdef"
        key_hash = hashlib.pbkdf2_hmac("sha256", b"test-pass", salt, 1000, 32)
        backend.ADMIN_CREDENTIAL.write_text(
            json.dumps({
                "salt": base64.b64encode(salt).decode(),
                "keyHash": base64.b64encode(key_hash).decode(),
                "iterations": 1000,
            }),
            encoding="utf-8",
        )
        server.SESSION_DB = self.root / "sessions.sqlite"
        passkeys.PASSKEY_DB = self.root / "passkeys.sqlite"
        server.ORIGIN = "https://hg.test"
        server.SECURE = True
        server.COOKIE = "__Host-hge"
        server.ATTEMPTS.clear()

        self.httpd = server.Server(("127.0.0.1", 0), server.Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        backend.DATA = self.orig_data
        backend.ADMIN_CREDENTIAL = self.orig_cred
        backend.KEY_FILE = self.orig_key_file
        server.SESSION_DB = self.orig_session_db
        passkeys.PASSKEY_DB = self.orig_passkey_db
        server.ORIGIN = self.orig_origin
        server.SECURE = self.orig_secure
        server.COOKIE = self.orig_cookie
        server.ATTEMPTS.clear()
        self.tmp.cleanup()

    def req(self, path, method="GET", body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        h = {"Host": "hg.test"}
        raw = None
        if body is not None:
            raw = json.dumps(body).encode() if isinstance(body, (dict, list)) else body
            h["Content-Type"] = "application/json"
            h["Origin"] = "https://hg.test"
        if headers:
            h.update(headers)
        conn.request(method, path, body=raw, headers=h)
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = dict(resp.getheaders())
        conn.close()
        return resp.status, resp_headers, data

    def login_with_password(self):
        st, hdrs, _ = self.req("/api/login", "POST", {"password": "test-pass"})
        self.assertEqual(st, 200)
        cookie = SimpleCookie()
        cookie.load(hdrs["Set-Cookie"])
        token = cookie["__Host-hge"].value
        sess = server.session_load(token, touch=False)
        return f"__Host-hge={token}", sess["csrf"]

    def test_workbuddy_registered_in_providers_and_plugins(self):
        self.assertIn("workbuddy", backend.PROVIDERS)
        self.assertIn("workbuddy-ai", backend.PROVIDERS)
        self.assertIn("workbuddy", backend.QUOTA_PROVIDERS)
        self.assertEqual(plugins_manager.KNOWN_PLUGIN_REPOS.get("cpa-workbuddy"), "ygq-future/cpa-workbuddy")

    def test_passkey_full_lifecycle_and_password_fallback(self):
        # 1. Public status before registration
        st, _, raw = self.req("/api/passkeys/status")
        self.assertEqual(st, 200)
        info = json.loads(raw)
        self.assertTrue(info["available"])
        self.assertFalse(info["has_passkeys"])
        self.assertEqual(info["count"], 0)

        # 2. Unauthenticated passkey list rejected
        st, _, _ = self.req("/api/passkeys")
        self.assertEqual(st, 401)

        # 3. Password login still works as fallback
        cookie_hdr, csrf = self.login_with_password()
        auth_headers = {"Cookie": cookie_hdr, "X-HG-CSRF": csrf}

        # 4. Register options + verify
        st, _, raw = self.req("/api/passkeys/register/options", "POST", {}, auth_headers)
        self.assertEqual(st, 200)
        reg_opt = json.loads(raw)
        self.assertIn("challenge_id", reg_opt)
        self.assertEqual(reg_opt["options"]["rp"]["id"], "hg.test")

        cred_id = b"test-cred-id-123456"
        pub_key = b"fake-cose-pubkey"
        fake_reg = types.SimpleNamespace(credential_id=cred_id, credential_public_key=pub_key, sign_count=1)
        with mock.patch.object(passkeys, "verify_registration_response", return_value=fake_reg) as m_reg:
            st, _, raw = self.req(
                "/api/passkeys/register/verify",
                "POST",
                {"challenge_id": reg_opt["challenge_id"], "credential": {"id": _b64u(cred_id)}, "name": "Mac · Chrome"},
                auth_headers,
            )
            self.assertEqual(st, 200)
            m_reg.assert_called_once()
        reg_res = json.loads(raw)
        self.assertEqual(reg_res["item"]["name"], "Mac · Chrome")
        self.assertEqual(reg_res["passkeys"]["count"], 1)
        pk_id = reg_res["item"]["id"]

        # Replay of consumed register challenge fails
        with mock.patch.object(passkeys, "verify_registration_response", return_value=fake_reg):
            st, _, _ = self.req(
                "/api/passkeys/register/verify",
                "POST",
                {"challenge_id": reg_opt["challenge_id"], "credential": {"id": _b64u(cred_id)}, "name": "Replay"},
                auth_headers,
            )
            self.assertEqual(st, 400)

        # 5. Public status now reflects registered passkey
        st, _, raw = self.req("/api/passkeys/status")
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(raw)["has_passkeys"])

        # 6. Wrong origin rejected on passkey login
        st, _, _ = self.req("/api/passkeys/login/options", "POST", {}, {"Origin": "https://evil.test"})
        self.assertEqual(st, 403)

        # 7. Passkey login options + verify issues working session cookie
        st, _, raw = self.req("/api/passkeys/login/options", "POST", {})
        self.assertEqual(st, 200)
        login_opt = json.loads(raw)
        self.assertEqual(login_opt["options"]["rpId"], "hg.test")

        fake_auth = types.SimpleNamespace(new_sign_count=2)
        with mock.patch.object(passkeys, "verify_authentication_response", return_value=fake_auth) as m_auth:
            st, hdrs, raw = self.req(
                "/api/passkeys/login/verify",
                "POST",
                {"challenge_id": login_opt["challenge_id"], "credential": {"rawId": _b64u(cred_id)}},
            )
            self.assertEqual(st, 200)
            m_auth.assert_called_once()
        self.assertIn("__Host-hge=", hdrs.get("Set-Cookie", ""))
        self.assertEqual(json.loads(raw)["device"], "Mac · Chrome")

        # Verify new passkey session can access protected /api/passkeys
        pk_cookie = SimpleCookie()
        pk_cookie.load(hdrs["Set-Cookie"])
        pk_token = pk_cookie["__Host-hge"].value
        pk_csrf = server.session_load(pk_token, touch=False)["csrf"]
        st, _, raw = self.req("/api/passkeys", headers={"Cookie": f"__Host-hge={pk_token}"})
        self.assertEqual(st, 200)
        listed = json.loads(raw)
        self.assertEqual(listed["count"], 1)
        self.assertIsNotNone(listed["items"][0]["last_used_at"])

        # 8. Delete passkey works (password fallback remains)
        st, _, raw = self.req(
            "/api/passkeys/delete",
            "POST",
            {"id": pk_id},
            {"Cookie": f"__Host-hge={pk_token}", "X-HG-CSRF": pk_csrf},
        )
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["passkeys"]["count"], 0)

    def test_plugin_panel_proxy_auth_rewrite_and_security(self):
        # Unauthenticated HTML redirects to /login; API returns 401
        st, hdrs, _ = self.req("/api/plugin-panel/cpa-workbuddy")
        self.assertEqual(st, 303)
        self.assertEqual(hdrs.get("Location"), "/login")
        st, _, _ = self.req("/api/plugin-panel/cpa-workbuddy/api/config")
        self.assertEqual(st, 401)

        cookie_hdr, _ = self.login_with_password()

        # Unknown plugin rejected with 404
        st, _, _ = self.req("/api/plugin-panel/other-plugin", headers={"Cookie": cookie_hdr})
        self.assertEqual(st, 404)

        # Path traversal rejected with 400
        st, _, _ = self.req("/api/plugin-panel/cpa-workbuddy/api/..%2Fsecret", headers={"Cookie": cookie_hdr})
        # Raw path with literal ..
        st2, _, _ = self.req("/api/plugin-panel/cpa-workbuddy/api/../secret", headers={"Cookie": cookie_hdr})
        self.assertEqual(st2, 400)

        # Authenticated HTML panel rewrites MGMT_BASE cleanly
        fake_html = b"<script>const MGMT_BASE = \"/v0/management/plugins/cpa-workbuddy\";</script>"
        fake_resp = mock.MagicMock()
        fake_resp.read.return_value = fake_html
        fake_resp.__enter__.return_value = fake_resp
        with mock.patch("urllib.request.urlopen", return_value=fake_resp):
            st, hdrs, raw = self.req("/api/plugin-panel/cpa-workbuddy", headers={"Cookie": cookie_hdr})
        self.assertEqual(st, 200)
        self.assertIn(b"\"/api/plugin-panel/cpa-workbuddy/api\"", raw)
        self.assertNotIn(b"super-secret-mgmt-key", raw)
        self.assertIn("unsafe-inline", hdrs.get("Content-Security-Policy", ""))

        # Authenticated API GET & PUT proxy attaches server-side management key & enforces Origin on mutations
        st, _, _ = self.req(
            "/api/plugin-panel/cpa-workbuddy/api/config",
            "PUT",
            {"auto_checkin_enabled": False},
            {"Cookie": cookie_hdr, "Origin": "https://evil.test"},
        )
        self.assertEqual(st, 403)

        captured = {}
        def fake_urlopen(req, timeout=40):
            captured["url"] = req.full_url
            captured["method"] = req.get_method()
            captured["auth"] = req.get_header("Authorization")
            captured["mkey"] = req.get_header("X-management-key")
            r = mock.MagicMock()
            r.status = 200
            r.read.return_value = b"{\"ok\":true}"
            r.headers = {"Content-Type": "application/json"}
            r.__enter__.return_value = r
            return r

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            st, _, raw = self.req(
                "/api/plugin-panel/cpa-workbuddy/api/config?site=intl",
                "PATCH",
                {"auto_checkin_enabled": False},
                {"Cookie": cookie_hdr},
            )
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw), {"ok": True})
        self.assertEqual(captured["method"], "PATCH")
        self.assertEqual(captured["url"], backend.BASE_URL + "/v0/management/plugins/cpa-workbuddy/config?site=intl")
        self.assertEqual(captured["auth"], "Bearer super-secret-mgmt-key")
        self.assertEqual(captured["mkey"], "super-secret-mgmt-key")


if __name__ == "__main__":
    unittest.main()
