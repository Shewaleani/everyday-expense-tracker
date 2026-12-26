import base64
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode
from wsgiref.util import setup_testing_defaults

import app


class ExpenseTrackerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.sqlite3"
        self.database_override = patch.object(app, "DATABASE", self.db_path)
        self.database_override.start()
        app.connect().close()

    def tearDown(self):
        self.database_override.stop()
        self.temp_dir.cleanup()

    def request(self, method="GET", path="/", body=b"", authorization=""):
        environ = {}
        setup_testing_defaults(environ)
        environ["REQUEST_METHOD"] = method
        environ["PATH_INFO"], _, environ["QUERY_STRING"] = path.partition("?")
        environ["wsgi.input"] = io.BytesIO(body)
        environ["CONTENT_LENGTH"] = str(len(body))
        if authorization:
            environ["HTTP_AUTHORIZATION"] = authorization
        result = {}

        def start_response(status, headers):
            result["status"] = status
            result["headers"] = dict(headers)

        result["body"] = b"".join(app.application(environ, start_response))
        return result

    def test_amounts_are_stored_as_rounded_cents(self):
        self.assertEqual(app.parse_amount("12.345"), 1235)
        self.assertEqual(app.parse_amount("0.01"), 1)

    def test_rejects_non_positive_and_malformed_amounts(self):
        for value in ("0", "-1", "abc", "NaN", "Infinity"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                app.parse_amount(value)

    def test_month_validation_rejects_invalid_values(self):
        self.assertEqual(app.valid_month("2026-12"), "2026-12")
        for value in ("2026-13", "2026-2", "not-a-month"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                app.valid_month(value)

    def test_budget_upsert_changes_existing_month(self):
        with app.connect() as db:
            db.execute(
                "INSERT INTO monthly_budgets (month, amount_cents) VALUES (?, ?)",
                ("2026-12", 10000),
            )
            db.execute(
                """INSERT INTO monthly_budgets (month, amount_cents) VALUES (?, ?)
                   ON CONFLICT(month) DO UPDATE SET amount_cents = excluded.amount_cents""",
                ("2026-12", 12500),
            )
            result = db.execute(
                "SELECT amount_cents FROM monthly_budgets WHERE month = ?", ("2026-12",)
            ).fetchone()
        self.assertEqual(result["amount_cents"], 12500)

    def test_page_escapes_user_controlled_content(self):
        with app.connect() as db:
            db.execute(
                """INSERT INTO expenses (spent_on, description, category, amount_cents)
                   VALUES (?, ?, ?, ?)""",
                ("2026-12-01", "<script>alert(1)</script>", "Food", 100),
            )
        rendered = app.page("2026-12")
        self.assertNotIn("<script>alert(1)</script>", rendered)
        self.assertIn("&lt;script&gt;", rendered)

    def test_password_authentication(self):
        credentials = base64.b64encode(b"expense:secret").decode("ascii")
        self.assertTrue(app.is_authorized(f"Basic {credentials}", "secret"))
        self.assertFalse(app.is_authorized(f"Basic {credentials}", "wrong"))
        self.assertFalse(app.is_authorized("Basic malformed", "secret"))
        self.assertFalse(app.is_authorized("", "secret"))
        self.assertTrue(app.is_authorized("", ""))

    def test_wsgi_requires_authentication_for_reads_and_writes(self):
        auth = "Basic " + base64.b64encode(b"expense:secret").decode("ascii")
        with patch.object(app, "AUTH_PASSWORD", "secret"):
            unauthenticated_get = self.request()
            unauthenticated_post = self.request("POST", "/add", b"amount=1")
            authenticated_get = self.request(authorization=auth)

        self.assertTrue(unauthenticated_get["status"].startswith("401"))
        self.assertTrue(unauthenticated_post["status"].startswith("401"))
        self.assertTrue(authenticated_get["status"].startswith("200"))
        self.assertIn("WWW-Authenticate", unauthenticated_get["headers"])
        self.assertEqual(authenticated_get["headers"]["Referrer-Policy"], "no-referrer")
        self.assertEqual(authenticated_get["headers"]["Cache-Control"], "no-store")

    def test_wsgi_adds_expense_and_exports_csv(self):
        auth = "Basic " + base64.b64encode(b"expense:secret").decode("ascii")
        form = urlencode(
            {
                "month": "2026-12",
                "description": "Groceries",
                "amount": "12.50",
                "category": "Food",
                "spent_on": "2026-12-01",
            }
        ).encode("utf-8")
        with patch.object(app, "AUTH_PASSWORD", "secret"):
            added = self.request("POST", "/add", form, auth)
            exported = self.request("GET", "/export?month=2026-12", authorization=auth)

        self.assertTrue(added["status"].startswith("303"))
        self.assertIn("text/csv", exported["headers"]["Content-Type"])
        self.assertIn(b"2026-12-01,Groceries,Food,12.50", exported["body"])

    def test_wsgi_hosting_fails_closed_without_password(self):
        with patch.object(app, "AUTH_PASSWORD", ""):
            response = self.request()
        self.assertTrue(response["status"].startswith("503"))
        self.assertIn(b"EXPENSE_TRACKER_PASSWORD", response["body"])


if __name__ == "__main__":
    unittest.main()
