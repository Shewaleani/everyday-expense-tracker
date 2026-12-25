import http.cookiejar
import re
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, Request, build_opener
from http.server import ThreadingHTTPServer
from unittest.mock import patch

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

    def create_user(self, name="Test User", phone="+14155552671"):
        with app.connect() as db:
            cursor = db.execute(
                """INSERT INTO users (name, phone, password_hash, whatsapp_opt_in)
                   VALUES (?, ?, ?, 1)""",
                (name, phone, app.password_digest("correct-horse-battery")),
            )
        return cursor.lastrowid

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
        first_user = self.create_user()
        second_user = self.create_user("Second User", "+14155552672")
        with app.connect() as db:
            db.execute(
                "INSERT INTO monthly_budgets (user_id, month, amount_cents) VALUES (?, ?, ?)",
                (first_user, "2026-12", 10000),
            )
            db.execute(
                """INSERT INTO monthly_budgets (user_id, month, amount_cents) VALUES (?, ?, ?)
                   ON CONFLICT(user_id, month) DO UPDATE SET amount_cents = excluded.amount_cents""",
                (first_user, "2026-12", 12500),
            )
            db.execute(
                "INSERT INTO monthly_budgets (user_id, month, amount_cents) VALUES (?, ?, ?)",
                (second_user, "2026-12", 5000),
            )
            result = db.execute(
                "SELECT amount_cents FROM monthly_budgets WHERE user_id = ? AND month = ?",
                (first_user, "2026-12"),
            ).fetchone()
            other_result = db.execute(
                "SELECT amount_cents FROM monthly_budgets WHERE user_id = ? AND month = ?",
                (second_user, "2026-12"),
            ).fetchone()
        self.assertEqual(result["amount_cents"], 12500)
        self.assertEqual(other_result["amount_cents"], 5000)

    def test_page_escapes_user_controlled_content(self):
        user_id = self.create_user()
        with app.connect() as db:
            db.execute(
                """INSERT INTO expenses (spent_on, description, category, amount_cents)
                   VALUES (?, ?, ?, ?)""",
                ("2026-12-01", "<script>alert(1)</script>", "Food", 100),
            )
            db.execute("UPDATE expenses SET user_id = ?", (user_id,))
        rendered = app.page(user_id, "csrf", "2026-12")
        self.assertNotIn("<script>alert(1)</script>", rendered)
        self.assertIn("&lt;script&gt;", rendered)

    def test_password_hash_and_phone_format(self):
        stored = app.password_digest("correct-horse-battery")
        self.assertTrue(app.verify_password("correct-horse-battery", stored))
        self.assertFalse(app.verify_password("wrong-password", stored))
        self.assertRegex("+14155552671", app.PHONE_PATTERN)
        self.assertNotRegex("4155552671", app.PHONE_PATTERN)

    def test_budget_alert_only_sends_when_crossing_threshold(self):
        self.create_user()
        with app.connect() as db:
            user = db.execute(
                "SELECT name, phone, whatsapp_opt_in FROM users"
            ).fetchone()
        with patch.object(app, "send_whatsapp_message") as send:
            sent_message = app.maybe_send_budget_alert(
                user, "2026-12", 9000, 10001, 10000, 10000
            )
            no_repeat = app.maybe_send_budget_alert(
                user, "2026-12", 10001, 12000, 10000, 10000
            )
        send.assert_called_once()
        self.assertIn("alert sent", sent_message)
        self.assertEqual(no_repeat, "")

    def test_existing_database_migrates_budget_key_for_multiple_accounts(self):
        legacy_path = Path(self.temp_dir.name) / "legacy.sqlite3"
        with sqlite3.connect(legacy_path) as db:
            db.execute(
                """CREATE TABLE expenses (
                       id INTEGER PRIMARY KEY, spent_on TEXT NOT NULL, description TEXT NOT NULL,
                       category TEXT NOT NULL, amount_cents INTEGER NOT NULL,
                       created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                   )"""
            )
            db.execute(
                """CREATE TABLE monthly_budgets (
                       month TEXT PRIMARY KEY, amount_cents INTEGER NOT NULL
                   )"""
            )
            db.execute(
                "INSERT INTO monthly_budgets (month, amount_cents) VALUES (?, ?)",
                ("2026-12", 10000),
            )
        with patch.object(app, "DATABASE", legacy_path):
            with app.connect() as db:
                budget = db.execute("SELECT month, amount_cents, user_id FROM monthly_budgets").fetchone()
                columns = {row["name"] for row in db.execute("PRAGMA table_info(expenses)")}
        self.assertEqual((budget["month"], budget["amount_cents"], budget["user_id"]), ("2026-12", 10000, None))
        self.assertIn("user_id", columns)

    def test_register_login_and_budget_notification(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), app.ExpenseHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base_url = f"http://127.0.0.1:{server.server_port}"
        cookie_jar = http.cookiejar.CookieJar()
        opener = build_opener(HTTPCookieProcessor(cookie_jar))
        try:
            register_form = opener.open(base_url + "/register").read().decode()
            register_csrf = re.search(
                r'name="csrf_token" value="([^"]+)"', register_form
            ).group(1)
            register = Request(
                base_url + "/register",
                data=urlencode(
                    {
                        "name": "First User",
                        "phone": "+14155552671",
                        "password": "correct-horse-battery",
                        "whatsapp_opt_in": "1",
                        "csrf_token": register_csrf,
                    }
                ).encode(),
                method="POST",
            )
            dashboard = opener.open(register).read().decode()
            self.assertIn("Signed in as First User", dashboard)
            self.assertTrue(any(cookie.has_nonstandard_attr("HttpOnly") for cookie in cookie_jar))
            csrf_token = re.search(
                r'name="csrf_token" value="([^"]+)"', dashboard
            ).group(1)
            month = app.date.today().strftime("%Y-%m")
            today = app.date.today().isoformat()
            with patch.object(app, "send_whatsapp_message") as send:
                budget_request = Request(
                    base_url + "/budget",
                    data=urlencode(
                        {"month": month, "amount": "10", "csrf_token": csrf_token}
                    ).encode(),
                    method="POST",
                )
                opener.open(budget_request).read()
                expense_request = Request(
                    base_url + "/add",
                    data=urlencode(
                        {
                            "month": month,
                            "csrf_token": csrf_token,
                            "description": "Crossing test",
                            "amount": "11",
                            "category": "Food",
                            "spent_on": today,
                        }
                    ).encode(),
                    method="POST",
                )
                updated_dashboard = opener.open(expense_request).read().decode()
                send.assert_called_once()
                self.assertIn("WhatsApp budget alert sent.", updated_dashboard)

            second_opener = build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()))
            second_register_form = second_opener.open(base_url + "/register").read().decode()
            second_register_csrf = re.search(
                r'name="csrf_token" value="([^"]+)"', second_register_form
            ).group(1)
            second_register = Request(
                base_url + "/register",
                data=urlencode(
                    {
                        "name": "Second User",
                        "phone": "+14155552672",
                        "password": "correct-horse-battery",
                        "whatsapp_opt_in": "1",
                        "csrf_token": second_register_csrf,
                    }
                ).encode(),
                method="POST",
            )
            second_dashboard = second_opener.open(second_register).read().decode()
            self.assertIn("Signed in as Second User", second_dashboard)
            self.assertNotIn("Crossing test", second_dashboard)
            self.assertIn("INR 0.00", second_dashboard)

            login_opener = build_opener(
                HTTPCookieProcessor(http.cookiejar.CookieJar())
            )
            login_form = login_opener.open(base_url + "/login").read().decode()
            login_csrf = re.search(
                r'name="csrf_token" value="([^"]+)"', login_form
            ).group(1)
            login_request = Request(
                base_url + "/login",
                data=urlencode(
                    {
                        "phone": "+14155552671",
                        "password": "correct-horse-battery",
                        "csrf_token": login_csrf,
                    }
                ).encode(),
                method="POST",
            )
            login_dashboard = login_opener.open(login_request).read().decode()
            self.assertIn("Signed in as First User", login_dashboard)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()
