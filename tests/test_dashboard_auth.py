import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import dashboard


class InvalidSessionCookieError(Exception):
    pass


class InvalidIdTokenError(Exception):
    pass


class FakeFirebaseError(Exception):
    pass


class FakeAuth:
    InvalidSessionCookieError = InvalidSessionCookieError
    InvalidIdTokenError = InvalidIdTokenError

    def __init__(self):
        self.uid = "user-one"

    def verify_id_token(self, token, check_revoked):
        if token != "id-token":
            raise InvalidIdTokenError()
        return {"uid": self.uid}

    def create_session_cookie(self, token, expires_in):
        return "session-token"

    def verify_session_cookie(self, token, check_revoked):
        if token != "session-token":
            raise InvalidSessionCookieError()
        return {"uid": self.uid}


class DashboardAuthTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_data_dir = dashboard.DATA_DIR
        dashboard.DATA_DIR = Path(self.temp_dir.name)
        self.auth = FakeAuth()
        self.firebase_admin = SimpleNamespace(
            exceptions=SimpleNamespace(FirebaseError=FakeFirebaseError)
        )
        self.firebase_patch = patch(
            "dashboard._firebase_admin_modules",
            return_value=(self.firebase_admin, self.auth),
        )
        self.firebase_patch.start()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.DashboardHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = "http://127.0.0.1:{}".format(self.server.server_address[1])

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.firebase_patch.stop()
        dashboard.DATA_DIR = self.original_data_dir
        self.temp_dir.cleanup()

    def request(self, path, method="GET", headers=None, body=None):
        request = Request(
            self.base_url + path,
            data=body,
            headers=headers or {},
            method=method,
        )
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, response.headers, response.read()
        except HTTPError as error:
            status, headers, body = error.code, error.headers, error.read()
            error.close()
            return status, headers, body

    def test_dashboard_and_data_routes_require_a_session(self):
        status, _, body = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn(b"Continue with Google", body)
        self.assertNotIn(b"Agmarknet market charts", body)

        for path in (
            "/api/live-prices",
            "/api/watchlist",
            "/api/chat",
            "/api/refresh-live",
            "/api/csv/private.csv",
            "/results/private.csv",
        ):
            status, _, _ = self.request(path)
            self.assertEqual(status, 401, path)

        status, _, body = self.request("/results/private.csv", method="HEAD")
        self.assertEqual(status, 401)
        self.assertEqual(body, b"")

    def test_firebase_token_exchange_issues_http_only_session(self):
        status, _, _ = self.request("/api/session", method="POST")
        self.assertEqual(status, 401)

        status, headers, body = self.request(
            "/api/session",
            method="POST",
            headers={"Authorization": "Bearer id-token"},
        )
        self.assertEqual(status, 204)
        self.assertEqual(body, b"")
        cookie = headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertIn("Max-Age=432000", cookie)

        status, _, body = self.request(
            "/",
            headers={"Cookie": "agri_session=session-token"},
        )
        self.assertEqual(status, 200)
        self.assertIn(b"Agmarknet market charts", body)

        status, headers, _ = self.request("/api/logout", method="POST")
        self.assertEqual(status, 204)
        self.assertIn("Max-Age=0", headers["Set-Cookie"])

    def test_watchlist_is_scoped_to_the_verified_firebase_user(self):
        headers = {"Cookie": "agri_session=session-token"}
        status, _, body = self.request("/api/watchlist", headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["items"], [])

        status, _, body = self.request(
            "/api/watchlist",
            method="POST",
            headers={"Cookie": headers["Cookie"], "Content-Type": "application/json"},
            body=json.dumps({"action": "save", "crop": "Wheat", "mandi": "Ludhiana"}).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            json.loads(body)["items"],
            [{"crop": "Wheat", "mandi": "Ludhiana"}],
        )

        self.auth.uid = "user-two"
        status, _, body = self.request("/api/watchlist", headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["items"], [])

    def test_watchlist_limit_and_removal(self):
        for index in range(20):
            items = dashboard._update_watchlist(
                "user-one", "save", "Crop {}".format(index), "Mandi"
            )
        self.assertEqual(len(items), 20)
        with self.assertRaises(ValueError):
            dashboard._update_watchlist("user-one", "save", "Extra crop", "Mandi")

        items = dashboard._update_watchlist(
            "user-one", "remove", "Crop 0", "Mandi"
        )
        self.assertEqual(len(items), 19)


if __name__ == "__main__":
    unittest.main()
