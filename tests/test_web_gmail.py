import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from biztogmail_app import relay_state
from biztogmail_app.db import connect, reset_engine
from biztogmail_web.app import app


class FakeFlow:
    def __init__(self, refresh_token="refresh-1", granted="https://www.googleapis.com/auth/gmail.modify openid"):
        # credentials.scopes は要求したスコープ。実際に許可されたものは token 応答の scope。
        self.credentials = SimpleNamespace(
            token="access", refresh_token=refresh_token, scopes=["https://www.googleapis.com/auth/gmail.modify"]
        )
        self.oauth2session = SimpleNamespace(token={"scope": granted})
        self.code_verifier = None

    def authorization_url(self, **kwargs):
        self.kwargs = kwargs
        return "https://accounts.example/consent", "state-1"

    def fetch_token(self, authorization_response):
        pass


class GmailWebTests(unittest.TestCase):
    def setUp(self):
        reset_engine()
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DATABASE_URL"] = f"sqlite:///{Path(self.tmp.name, 'web.db').as_posix()}"
        self.client = TestClient(app, follow_redirects=False)
        self.user = {"email": "signed-in@gmail.com", "name": "T"}

    def tearDown(self):
        reset_engine()
        os.environ.pop("DATABASE_URL", None)
        self.tmp.cleanup()

    def stored(self, email):
        con = connect()
        try:
            return relay_state.get_credentials(con, email)
        finally:
            con.close()

    def test_connect_and_status_require_login(self):
        self.assertEqual(self.client.get("/gmail/connect").status_code, 401)
        self.assertEqual(self.client.get("/gmail/status").status_code, 401)

    def test_connect_requests_offline_gmail_modify_consent(self):
        flow = FakeFlow()
        with patch("biztogmail_web.app.get_google_user", return_value=self.user), \
                patch("biztogmail_web.auth.get_google_user", return_value=self.user), \
                patch("biztogmail_web.app.build_google_flow", return_value=flow) as build:
            response = self.client.get("/gmail/connect")

        self.assertEqual(response.status_code, 307)
        self.assertIn("https://www.googleapis.com/auth/gmail.modify", build.call_args.kwargs["scopes"])
        self.assertEqual(flow.kwargs["access_type"], "offline")
        self.assertEqual(flow.kwargs["prompt"], "consent")

    def _run_connect_then_callback(self, userinfo_email, refresh_token="refresh-1", granted=None):
        # 実際のセッションで connect -> callback を通す。ログイン状態は session に直接入れる。
        flow = FakeFlow(refresh_token) if granted is None else FakeFlow(refresh_token, granted)
        import biztogmail_web.app as web
        with patch.object(web, "require_google_user", return_value=self.user), \
                patch.object(web, "build_google_flow", return_value=flow), \
                patch.object(web, "fetch_google_userinfo", return_value={"email": userinfo_email}), \
                patch.object(web, "get_google_user", return_value=self.user):
            self.client.get("/gmail/connect")
            return self.client.get("/auth/callback?code=x&state=state-1")

    def test_callback_stores_refresh_token_for_logged_in_user(self):
        response = self._run_connect_then_callback("signed-in@gmail.com")

        self.assertEqual(response.status_code, 307)
        self.assertEqual(self.stored("signed-in@gmail.com")["refresh_token"], "refresh-1")
        with patch("biztogmail_web.app.require_google_user", return_value=self.user):
            self.assertTrue(self.client.get("/gmail/status").json()["connected"])

    def test_callback_rejects_consent_from_a_different_google_account(self):
        response = self._run_connect_then_callback("intruder@gmail.com")

        self.assertEqual(response.status_code, 403)
        self.assertIsNone(self.stored("intruder@gmail.com"))
        self.assertIsNone(self.stored("signed-in@gmail.com"))

    def test_callback_without_refresh_token_stores_nothing(self):
        response = self._run_connect_then_callback("signed-in@gmail.com", refresh_token=None)

        self.assertEqual(response.status_code, 400)
        self.assertIsNone(self.stored("signed-in@gmail.com"))

    def test_callback_without_gmail_modify_grant_stores_nothing(self):
        response = self._run_connect_then_callback("signed-in@gmail.com", granted="openid email")

        self.assertEqual(response.status_code, 400)
        self.assertIsNone(self.stored("signed-in@gmail.com"))

    def test_status_requires_gmail_modify_in_stored_scopes(self):
        con = connect()
        relay_state.save_credentials(con, "signed-in@gmail.com", "t", "openid email")
        con.close()
        with patch("biztogmail_web.app.require_google_user", return_value=self.user):
            self.assertFalse(self.client.get("/gmail/status").json()["connected"])
            con = connect()
            relay_state.save_credentials(con, "signed-in@gmail.com", "t", "openid https://www.googleapis.com/auth/gmail.modify")
            con.close()
            self.assertTrue(self.client.get("/gmail/status").json()["connected"])


if __name__ == "__main__":
    unittest.main()
