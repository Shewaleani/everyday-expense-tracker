#!/usr/bin/env python3
"""A small local-first expense tracker built with Python's standard library."""

from __future__ import annotations

import csv
import hashlib
import hmac
import html
import io
import json
import os
import re
import secrets
import sqlite3
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse


ROOT = Path(__file__).resolve().parent
DATABASE = Path(os.environ.get("EXPENSE_TRACKER_DB", ROOT / "expenses.sqlite3"))
CURRENCY = os.environ.get("EXPENSE_TRACKER_CURRENCY", "INR").upper()
HOST = "127.0.0.1"
PORT = int(os.environ.get("PORT", "8000"))
CATEGORIES = (
    "Food",
    "Transport",
    "Housing",
    "Utilities",
    "Health",
    "Shopping",
    "Entertainment",
    "Other",
)
MONTH_PATTERN = re.compile(r"^\d{4}-\d{2}$")
PHONE_PATTERN = re.compile(r"^\+[1-9]\d{7,14}$")
PASSWORD_ITERATIONS = 310_000
SESSION_DAYS = 30


def connect() -> sqlite3.Connection:
    DATABASE.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DATABASE)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute(
        """CREATE TABLE IF NOT EXISTS users (
               id INTEGER PRIMARY KEY,
               name TEXT NOT NULL,
               phone TEXT NOT NULL UNIQUE,
               password_hash TEXT NOT NULL,
               whatsapp_opt_in INTEGER NOT NULL DEFAULT 0 CHECK (whatsapp_opt_in IN (0, 1)),
               created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
           )"""
    )
    user_columns = {row["name"] for row in connection.execute("PRAGMA table_info(users)")}
    if "whatsapp_opt_in" not in user_columns:
        connection.execute(
            "ALTER TABLE users ADD COLUMN whatsapp_opt_in INTEGER NOT NULL DEFAULT 0"
        )
    connection.execute(
        """CREATE TABLE IF NOT EXISTS sessions (
               token_hash TEXT PRIMARY KEY,
               user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
               csrf_token TEXT NOT NULL,
               expires_at TEXT NOT NULL
           )"""
    )
    connection.execute(
        """CREATE TABLE IF NOT EXISTS expenses (
               id INTEGER PRIMARY KEY,
               user_id INTEGER REFERENCES users(id),
               spent_on TEXT NOT NULL,
               description TEXT NOT NULL,
               category TEXT NOT NULL,
               amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
               created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
           )"""
    )
    connection.execute(
        """CREATE TABLE IF NOT EXISTS monthly_budgets (
               id INTEGER PRIMARY KEY,
               user_id INTEGER REFERENCES users(id),
               month TEXT NOT NULL,
               amount_cents INTEGER NOT NULL CHECK (amount_cents > 0)
           )"""
    )
    for table in ("expenses", "monthly_budgets"):
        columns = {
            row["name"] for row in connection.execute(f"PRAGMA table_info({table})")
        }
        if "user_id" not in columns:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN user_id INTEGER REFERENCES users(id)")
    budget_columns = connection.execute("PRAGMA table_info(monthly_budgets)").fetchall()
    if next(row for row in budget_columns if row["name"] == "month")["pk"]:
        connection.execute("ALTER TABLE monthly_budgets RENAME TO monthly_budgets_legacy")
        connection.execute(
            """CREATE TABLE monthly_budgets (
                   id INTEGER PRIMARY KEY,
                   user_id INTEGER REFERENCES users(id),
                   month TEXT NOT NULL,
                   amount_cents INTEGER NOT NULL CHECK (amount_cents > 0)
               )"""
        )
        connection.execute(
            """INSERT INTO monthly_budgets (month, amount_cents)
               SELECT month, amount_cents FROM monthly_budgets_legacy"""
        )
        connection.execute("DROP TABLE monthly_budgets_legacy")
    connection.execute(
        "CREATE INDEX IF NOT EXISTS expenses_user_month ON expenses(user_id, spent_on)"
    )
    connection.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS monthly_budgets_user_month "
        "ON monthly_budgets(user_id, month)"
    )
    return connection


def parse_amount(value: str) -> int:
    try:
        amount = Decimal(value.strip())
    except (InvalidOperation, AttributeError):
        raise ValueError("Enter a valid amount.") from None
    if not amount.is_finite() or amount <= 0:
        raise ValueError("Amount must be greater than zero.")
    cents = (amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    if cents > 999_999_999_999:
        raise ValueError("That amount is too large.")
    return int(cents)


def money(cents: int) -> str:
    return f"{CURRENCY} {cents / 100:,.2f}"


def valid_month(value: str) -> str:
    if not MONTH_PATTERN.fullmatch(value):
        raise ValueError("Choose a valid month.")
    try:
        date.fromisoformat(f"{value}-01")
    except ValueError:
        raise ValueError("Choose a valid month.") from None
    return value


def escape(value: object) -> str:
    return html.escape(str(value), quote=True)


def password_digest(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS
    )
    return f"{salt.hex()}:{digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt_hex, digest_hex = stored.split(":", 1)
        expected = bytes.fromhex(digest_hex)
        actual = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), PASSWORD_ITERATIONS
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def send_whatsapp_message(phone: str, message: str) -> None:
    access_token = os.environ.get("WHATSAPP_ACCESS_TOKEN", "").strip()
    phone_number_id = os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "").strip()
    api_version = os.environ.get("WHATSAPP_API_VERSION", "v23.0").strip()
    template_name = os.environ.get("WHATSAPP_TEMPLATE_NAME", "").strip()
    template_language = os.environ.get("WHATSAPP_TEMPLATE_LANGUAGE", "en_US").strip()
    if not access_token or not phone_number_id:
        raise RuntimeError(
            "WhatsApp is not configured. Set WHATSAPP_ACCESS_TOKEN and "
            "WHATSAPP_PHONE_NUMBER_ID to enable alerts."
        )
    if not re.fullmatch(r"v\d+\.\d+", api_version):
        raise RuntimeError("WHATSAPP_API_VERSION must look like v23.0.")

    url = f"https://graph.facebook.com/{api_version}/{phone_number_id}/messages"
    body = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": phone.lstrip("+"),
    }
    if template_name:
        body.update(
            {
                "type": "template",
                "template": {
                    "name": template_name,
                    "language": {"code": template_language},
                    "components": [
                        {
                            "type": "body",
                            "parameters": [{"type": "text", "text": message}],
                        }
                    ],
                },
            }
        )
    else:
        body.update(
            {
                "type": "text",
                "text": {"preview_url": False, "body": message},
            }
        )
    payload = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            if response.status >= 300:
                raise RuntimeError(f"WhatsApp API returned HTTP {response.status}.")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"WhatsApp API returned HTTP {exc.code}.") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise RuntimeError("Could not connect to the WhatsApp API.") from None


def maybe_send_budget_alert(
    user: sqlite3.Row,
    month: str,
    spent_before: int,
    spent_after: int,
    budget_before: int | None,
    budget_after: int,
) -> str:
    was_over = budget_before is not None and spent_before > budget_before
    is_over = spent_after > budget_after
    if was_over or not is_over:
        return ""
    if not user["whatsapp_opt_in"]:
        return " WhatsApp alert not sent: enable alerts in your account settings."
    message = (
        f"Hi {user['name']}, your {month} expense total has crossed your monthly "
        f"budget. Spent: {money(spent_after)}; budget: {money(budget_after)}."
    )
    try:
        send_whatsapp_message(user["phone"], message)
    except RuntimeError as exc:
        return f" Budget alert could not be sent: {exc}"
    return " WhatsApp budget alert sent."


def auth_page(
    form: str, csrf_token: str, message: str = "", error: bool = False
) -> str:
    is_register = form == "register"
    title = "Create your account" if is_register else "Welcome back"
    notice = (
        f'<p class="notice {"error" if error else ""}" role="status">{escape(message)}</p>'
        if message
        else ""
    )
    name_field = (
        '<label>Name<input name="name" maxlength="80" autocomplete="name" required></label>'
        if is_register
        else ""
    )
    opt_in_field = (
        '<label class="checkbox"><input name="whatsapp_opt_in" type="checkbox" value="1">'
        "I agree to receive budget-crossing alerts by WhatsApp.</label>"
        if is_register
        else ""
    )
    phone_label = "WhatsApp number (international format, e.g. +14155552671)"
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#101812"><title>{title} — Everyday</title>
<style>
:root {{ color-scheme:dark;font-family:system-ui,sans-serif;background:#101812;color:#f3f5ef; }}
* {{ box-sizing:border-box; }} body {{ margin:0;padding:32px 18px; }}
main {{ width:min(100%,480px);margin:8vh auto; }} h1 {{ letter-spacing:-.05em; }}
h1 span {{ color:#a3e635; }} .card {{ padding:24px;border:1px solid #2e3a30;border-radius:16px;background:#172019; }}
form {{ display:grid;gap:14px; }} label {{ display:grid;gap:6px;color:#c7d0c4;font-size:.85rem; }}
label.checkbox {{ display:flex;align-items:center;gap:8px; }} label.checkbox input {{ min-height:0; }}
input,button {{ min-height:42px;padding:9px 11px;border:1px solid #3b493d;border-radius:9px;background:#101812;color:#f3f5ef;font:inherit; }}
button {{ border:0;background:#a3e635;color:#172019;font-weight:800;cursor:pointer; }}
a {{ color:#c6f47b; }} .notice {{ padding:11px 14px;border-radius:9px;background:#263b22;color:#d9f99d; }}
.notice.error {{ background:#462722;color:#ffd2c9; }} .muted {{ color:#a4afa2; }}
</style></head><body><main><h1>Everyday<span>.</span></h1>
<section class="card"><h2>{title}</h2>{notice}
<form method="post" action="/{form}">
<input type="hidden" name="csrf_token" value="{escape(csrf_token)}">
{name_field}
<label>{phone_label}<input name="phone" type="tel" autocomplete="tel" placeholder="+14155552671" required></label>
<label>Password<input name="password" type="password" minlength="10" maxlength="1024" autocomplete="{'new-password' if is_register else 'current-password'}" required></label>
{opt_in_field}
<button type="submit">{"Create account" if is_register else "Log in"}</button>
</form><p class="muted">{"Already registered? <a href='/login'>Log in</a>." if is_register else "New here? <a href='/register'>Create an account</a>."}</p>
</section></main></body></html>"""


def page(user_id: int, csrf_token: str, month: str, message: str = "", error: bool = False) -> str:
    with connect() as db:
        expenses = db.execute(
            """SELECT id, spent_on, description, category, amount_cents
               FROM expenses WHERE user_id = ? AND substr(spent_on, 1, 7) = ?
               ORDER BY spent_on DESC, id DESC""",
            (user_id, month),
        ).fetchall()
        budget_row = db.execute(
            "SELECT amount_cents FROM monthly_budgets WHERE user_id = ? AND month = ?",
            (user_id, month),
        ).fetchone()
        user = db.execute(
            "SELECT name, phone, whatsapp_opt_in FROM users WHERE id = ?", (user_id,)
        ).fetchone()

    total = sum(row["amount_cents"] for row in expenses)
    budget = budget_row["amount_cents"] if budget_row else 0
    percent = min(100, round(total * 100 / budget)) if budget else 0
    remaining = max(0, budget - total)
    notice = (
        f'<p class="notice {"error" if error else ""}" role="status">{escape(message)}</p>'
        if message
        else ""
    )
    rows = "".join(
        f"""<tr>
          <td>{escape(row["spent_on"])}</td>
          <td>{escape(row["description"])}</td>
          <td><span class="tag">{escape(row["category"])}</span></td>
          <td class="amount">{money(row["amount_cents"])}</td>
          <td><form method="post" action="/delete" onsubmit="return confirm('Delete this expense?')">
            <input type="hidden" name="id" value="{row["id"]}">
            <input type="hidden" name="month" value="{escape(month)}">
            <input type="hidden" name="csrf_token" value="{escape(csrf_token)}">
            <button class="delete" type="submit" aria-label="Delete {escape(row["description"])}">Delete</button>
          </form></td>
        </tr>"""
        for row in expenses
    )
    if not rows:
        rows = '<tr><td class="empty" colspan="5">No expenses for this month yet. Add one above.</td></tr>'

    budget_details = (
        f"""<div class="budget-row"><span>Monthly budget</span><strong>{money(budget)}</strong></div>
            <div class="progress" role="progressbar" aria-label="Monthly budget used"
              aria-valuenow="{percent}" aria-valuemin="0" aria-valuemax="100">
              <span style="width:{percent}%"></span></div>
            <p class="muted">{money(total)} spent · {money(remaining)} remaining</p>"""
        if budget
        else '<p class="muted">Set a monthly budget to track your spending.</p>'
    )
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="theme-color" content="#101812">
  <title>Everyday — Expense Tracker</title>
  <style>
    :root {{ color-scheme: dark; font-family: system-ui, sans-serif; background:#101812; color:#f3f5ef; }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; padding:32px 18px 56px; }}
    main {{ width:min(100%, 980px); margin:auto; }}
    h1 {{ margin:0; font-size:clamp(2rem, 7vw, 3rem); letter-spacing:-.05em; }}
    h1 span {{ color:#a3e635; }}
    .intro,.muted {{ color:#a4afa2; }}
    .intro {{ margin:6px 0 24px; }}
    .topbar {{ display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px; }}
    .topbar .intro {{ margin:6px 0; }}
    .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(230px,1fr)); gap:14px; }}
    .card {{ padding:20px; border:1px solid #2e3a30; border-radius:16px; background:#172019; }}
    .label {{ color:#a4afa2; font-size:.78rem; font-weight:700; letter-spacing:.1em; text-transform:uppercase; }}
    .value {{ margin:7px 0 0; font-size:1.75rem; font-weight:800; }}
    section {{ margin-top:18px; }}
    h2 {{ margin:0 0 15px; font-size:1.2rem; }}
    form.fields {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:12px; align-items:end; }}
    label {{ display:grid; gap:6px; color:#c7d0c4; font-size:.85rem; }}
    input,select,button,.button {{ min-height:42px; padding:9px 11px; border:1px solid #3b493d; border-radius:9px; background:#101812; color:#f3f5ef; font:inherit; }}
    button,.button {{ display:inline-flex; align-items:center; justify-content:center; border:0; background:#a3e635; color:#172019; font-weight:800; cursor:pointer; text-decoration:none; }}
    button:hover,.button:hover {{ background:#bef264; }}
    .month-form {{ display:flex; flex-wrap:wrap; gap:10px; align-items:end; margin:18px 0 0; }}
    .budget-row {{ display:flex; justify-content:space-between; gap:12px; }}
    .progress {{ height:9px; margin-top:12px; overflow:hidden; border-radius:9px; background:#303a31; }}
    .progress span {{ display:block; height:100%; border-radius:inherit; background:#a3e635; }}
    .table-wrap {{ overflow-x:auto; }}
    table {{ width:100%; border-collapse:collapse; text-align:left; }}
    th,td {{ padding:12px 10px; border-bottom:1px solid #2e3a30; white-space:nowrap; }}
    th {{ color:#a4afa2; font-size:.75rem; text-transform:uppercase; letter-spacing:.07em; }}
    td:nth-child(2) {{ white-space:normal; }}
    .tag {{ padding:4px 8px; border-radius:99px; background:#28352a; color:#c6f47b; font-size:.8rem; }}
    .amount {{ font-variant-numeric:tabular-nums; font-weight:700; }}
    .delete {{ min-height:32px; padding:5px 9px; background:#382424; color:#ffb4a9; }}
    .delete:hover {{ background:#56302d; }}
    .empty {{ padding:26px 10px; color:#a4afa2; text-align:center; }}
    .notice {{ padding:11px 14px; border-radius:9px; background:#263b22; color:#d9f99d; }}
    .notice.error {{ background:#462722; color:#ffd2c9; }}
    .export {{ margin-top:12px; }}
    footer {{ margin-top:24px; color:#7e8a7d; font-size:.8rem; }}
    @media(max-width:520px) {{ body {{ padding:22px 12px 40px; }} .card {{ padding:16px; }} }}
  </style>
</head>
<body>
<main>
  <h1>Everyday<span>.</span></h1>
  <div class="topbar"><p class="intro">A simple, private place to keep track of your spending. Signed in as {escape(user["name"])} ({escape(user["phone"])}).</p>
  <form method="post" action="/logout"><input type="hidden" name="csrf_token" value="{escape(csrf_token)}"><button type="submit">Log out</button></form></div>
  {notice}
  <div class="grid">
    <article class="card"><div class="label">Spent in {escape(month)}</div><p class="value">{money(total)}</p></article>
    <article class="card"><div class="label">Expenses this month</div><p class="value">{len(expenses)}</p></article>
    <article class="card">{budget_details}</article>
  </div>
  <form class="month-form" method="get" action="/">
    <label>View month<input type="month" name="month" value="{escape(month)}"></label>
    <button type="submit">Show month</button>
  </form>
  <section class="card">
    <h2>Add an expense</h2>
    <form class="fields" method="post" action="/add">
      <input type="hidden" name="month" value="{escape(month)}"><input type="hidden" name="csrf_token" value="{escape(csrf_token)}">
      <label>Description<input name="description" maxlength="100" placeholder="Groceries" required></label>
      <label>Amount ({escape(CURRENCY)})<input name="amount" type="number" min="0.01" step="0.01" placeholder="0.00" required></label>
      <label>Category<select name="category">{''.join(f'<option>{escape(category)}</option>' for category in CATEGORIES)}</select></label>
      <label>Date<input name="spent_on" type="date" value="{date.today().isoformat()}" required></label>
      <button type="submit">Add expense</button>
    </form>
  </section>
  <section class="card">
    <h2>Monthly budget</h2>
    <form class="fields" method="post" action="/budget">
      <input type="hidden" name="month" value="{escape(month)}"><input type="hidden" name="csrf_token" value="{escape(csrf_token)}">
      <label>Budget for {escape(month)} ({escape(CURRENCY)})
        <input name="amount" type="number" min="0.01" step="0.01" placeholder="e.g. 25000.00" value="{budget / 100 if budget else ''}" required>
      </label>
      <button type="submit">Save budget</button>
    </form>
  </section>
  <section class="card">
    <h2>WhatsApp alerts</h2>
    <form method="post" action="/notifications">
      <input type="hidden" name="csrf_token" value="{escape(csrf_token)}">
      <label><input name="whatsapp_opt_in" type="checkbox" value="1" {"checked" if user["whatsapp_opt_in"] else ""}>
        Send me a WhatsApp message when spending crosses my monthly budget.</label>
      <button type="submit">Save alert preference</button>
    </form>
  </section>
  <section class="card">
    <h2>Expenses</h2>
    <div class="table-wrap"><table>
      <thead><tr><th>Date</th><th>Description</th><th>Category</th><th>Amount</th><th></th></tr></thead>
      <tbody>{rows}</tbody>
    </table></div>
    <a class="button export" href="/export?month={escape(month)}">Download CSV for {escape(month)}</a>
  </section>
  <footer>Data stays on this device in a local SQLite database. Currency: {escape(CURRENCY)}.</footer>
</main>
</body>
</html>"""


class ExpenseHandler(BaseHTTPRequestHandler):
    def respond(
        self,
        status: int,
        body: str,
        content_type: str = "text/html; charset=utf-8",
        set_cookie: str = "",
    ) -> None:
        encoded = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        if set_cookie:
            self.send_header("Set-Cookie", set_cookie)
        self.end_headers()
        self.wfile.write(encoded)

    def redirect(self, month: str, message: str = "", error: bool = False) -> None:
        query = {"month": month}
        if message:
            query["message"] = message
        if error:
            query["error"] = "1"
        self.send_response(303)
        self.send_header("Location", "/?" + urlencode(query))
        self.end_headers()

    def redirect_to(self, path: str, message: str = "", error: bool = False) -> None:
        query = {}
        if message:
            query["message"] = message
        if error:
            query["error"] = "1"
        self.send_response(303)
        self.send_header("Location", path + (("?" + urlencode(query)) if query else ""))
        self.end_headers()

    def current_session(self) -> tuple[sqlite3.Row, str] | None:
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
            token = cookie["expense_session"].value
        except (KeyError, ValueError):
            return None
        token_hash = hashlib.sha256(token.encode("ascii", errors="ignore")).hexdigest()
        with connect() as db:
            session = db.execute(
                """SELECT users.id AS user_id, users.name, users.phone,
                          sessions.csrf_token, sessions.expires_at
                   FROM sessions JOIN users ON users.id = sessions.user_id
                   WHERE sessions.token_hash = ?""",
                (token_hash,),
            ).fetchone()
            if not session:
                return None
            if session["expires_at"] <= datetime.now(timezone.utc).isoformat():
                db.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
                return None
        return session, token_hash

    def start_session(self, user_id: int) -> str:
        token = secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(32)
        expires_at = (datetime.now(timezone.utc) + timedelta(days=SESSION_DAYS)).isoformat()
        with connect() as db:
            db.execute(
                "INSERT INTO sessions (token_hash, user_id, csrf_token, expires_at) VALUES (?, ?, ?, ?)",
                (hashlib.sha256(token.encode("ascii")).hexdigest(), user_id, csrf_token, expires_at),
            )
        self.send_response(303)
        self.send_header("Location", "/")
        self.send_header(
            "Set-Cookie",
            f"expense_session={token}; HttpOnly; SameSite=Lax; Path=/; Max-Age={SESSION_DAYS * 86400}",
        )
        self.send_header(
            "Set-Cookie", "expense_auth_csrf=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"
        )
        self.end_headers()
        return csrf_token

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        if parsed.path in ("/login", "/register"):
            if self.current_session():
                self.redirect_to("/")
                return
            csrf_token = secrets.token_urlsafe(32)
            self.respond(
                200,
                auth_page(
                    parsed.path[1:],
                    csrf_token,
                    query.get("message", [""])[0],
                    query.get("error", [""])[0] == "1",
                ),
                set_cookie=(
                    f"expense_auth_csrf={csrf_token}; HttpOnly; SameSite=Strict; "
                    "Path=/; Max-Age=600"
                ),
            )
            return
        session = self.current_session()
        if not session:
            self.redirect_to("/login")
            return
        user, _ = session
        month = query.get("month", [date.today().strftime("%Y-%m")])[0]
        try:
            month = valid_month(month)
        except ValueError as exc:
            self.respond(400, f"<h1>Bad request</h1><p>{escape(exc)}</p>")
            return

        if parsed.path == "/":
            self.respond(
                200,
                page(
                    user["user_id"],
                    user["csrf_token"],
                    month,
                    query.get("message", [""])[0],
                    query.get("error", [""])[0] == "1",
                ),
            )
        elif parsed.path == "/export":
            with connect() as db:
                expenses = db.execute(
                    """SELECT spent_on, description, category, amount_cents
                       FROM expenses WHERE user_id = ? AND substr(spent_on, 1, 7) = ?
                       ORDER BY spent_on, id""",
                    (user["user_id"], month),
                ).fetchall()
            output = io.StringIO(newline="")
            writer = csv.writer(output)
            writer.writerow(["Date", "Description", "Category", f"Amount ({CURRENCY})"])
            for row in expenses:
                writer.writerow(
                    [row["spent_on"], row["description"], row["category"], f'{row["amount_cents"] / 100:.2f}']
                )
            data = output.getvalue().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="expenses-{month}.csv"')
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)
        else:
            self.respond(404, "<h1>Not found</h1>")

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        if length > 16_384:
            self.respond(413, "<h1>Request too large</h1>")
            return
        try:
            fields = parse_qs(self.rfile.read(length).decode("utf-8"), keep_blank_values=True)
        except UnicodeDecodeError:
            self.respond(400, "<h1>Invalid form data</h1>")
            return
        get = lambda key: fields.get(key, [""])[0].strip()
        path = urlparse(self.path).path
        if path in ("/register", "/login"):
            auth_cookie = SimpleCookie()
            try:
                auth_cookie.load(self.headers.get("Cookie", ""))
                auth_token = auth_cookie["expense_auth_csrf"].value
            except (KeyError, ValueError):
                auth_token = ""
            if not auth_token or not hmac.compare_digest(get("csrf_token"), auth_token):
                self.respond(403, "<h1>Request verification failed</h1><p>Reload the form and try again.</p>")
                return
            try:
                phone = get("phone")
                password = get("password")
                if not PHONE_PATTERN.fullmatch(phone):
                    raise ValueError("Enter a WhatsApp number in international format, such as +14155552671.")
                if not 10 <= len(password) <= 1024:
                    raise ValueError("Password must be between 10 and 1024 characters.")
                with connect() as db:
                    if path == "/register":
                        name = get("name")
                        if not name or len(name) > 80:
                            raise ValueError("Name must be between 1 and 80 characters.")
                        db.execute("BEGIN IMMEDIATE")
                        is_first_user = db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
                        cursor = db.execute(
                            """INSERT INTO users (name, phone, password_hash, whatsapp_opt_in)
                               VALUES (?, ?, ?, ?)""",
                            (
                                name,
                                phone,
                                password_digest(password),
                                int(get("whatsapp_opt_in") == "1"),
                            ),
                        )
                        user_id = cursor.lastrowid
                        if is_first_user:
                            db.execute("UPDATE expenses SET user_id = ? WHERE user_id IS NULL", (user_id,))
                            db.execute(
                                "UPDATE monthly_budgets SET user_id = ? WHERE user_id IS NULL",
                                (user_id,),
                            )
                    else:
                        user = db.execute(
                            "SELECT id, password_hash FROM users WHERE phone = ?", (phone,)
                        ).fetchone()
                        if not user or not verify_password(password, user["password_hash"]):
                            raise ValueError("The WhatsApp number or password is incorrect.")
                        user_id = user["id"]
                self.start_session(user_id)
            except ValueError as exc:
                self.redirect_to(path, str(exc), True)
            except sqlite3.IntegrityError:
                self.redirect_to(path, "An account with that WhatsApp number already exists.", True)
            except sqlite3.Error:
                self.redirect_to(path, "The account could not be saved. Please try again.", True)
            return

        session = self.current_session()
        if not session:
            self.redirect_to("/login", "Please log in to continue.", True)
            return
        user, token_hash = session
        if not hmac.compare_digest(get("csrf_token"), user["csrf_token"]):
            self.respond(403, "<h1>Request verification failed</h1><p>Reload the page and try again.</p>")
            return
        try:
            month = valid_month(get("month") or date.today().strftime("%Y-%m"))
            if path == "/logout":
                with connect() as db:
                    db.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
                self.send_response(303)
                self.send_header(
                    "Set-Cookie", "expense_session=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0"
                )
                self.send_header("Location", "/login")
                self.end_headers()
            elif path == "/notifications":
                with connect() as db:
                    db.execute(
                        "UPDATE users SET whatsapp_opt_in = ? WHERE id = ?",
                        (int(get("whatsapp_opt_in") == "1"), user["user_id"]),
                    )
                self.redirect(month, "WhatsApp alert preference saved.")
            elif path == "/add":
                description = get("description")
                category = get("category")
                spent_on = date.fromisoformat(get("spent_on"))
                if not description or len(description) > 100:
                    raise ValueError("Description must be between 1 and 100 characters.")
                if category not in CATEGORIES:
                    raise ValueError("Choose one of the listed categories.")
                if spent_on > date.today():
                    raise ValueError("Expense date cannot be in the future.")
                cents = parse_amount(get("amount"))
                with connect() as db:
                    db.execute("BEGIN IMMEDIATE")
                    user_record = db.execute(
                        "SELECT id, name, phone, whatsapp_opt_in FROM users WHERE id = ?",
                        (user["user_id"],),
                    ).fetchone()
                    budget_row = db.execute(
                        "SELECT amount_cents FROM monthly_budgets WHERE user_id = ? AND month = ?",
                        (user["user_id"], spent_on.strftime("%Y-%m")),
                    ).fetchone()
                    budget = budget_row["amount_cents"] if budget_row else None
                    spent_before = db.execute(
                        """SELECT COALESCE(SUM(amount_cents), 0) FROM expenses
                           WHERE user_id = ? AND substr(spent_on, 1, 7) = ?""",
                        (user["user_id"], spent_on.strftime("%Y-%m")),
                    ).fetchone()[0]
                    db.execute(
                        """INSERT INTO expenses (user_id, spent_on, description, category, amount_cents)
                           VALUES (?, ?, ?, ?, ?)""",
                        (user["user_id"], spent_on.isoformat(), description, category, cents),
                    )
                    spent_after = spent_before + cents
                alert_result = (
                    maybe_send_budget_alert(
                        user_record,
                        spent_on.strftime("%Y-%m"),
                        spent_before,
                        spent_after,
                        budget,
                        budget,
                    )
                    if budget is not None
                    else ""
                )
                self.redirect(spent_on.strftime("%Y-%m"), "Expense added." + alert_result)
            elif path == "/budget":
                cents = parse_amount(get("amount"))
                with connect() as db:
                    db.execute("BEGIN IMMEDIATE")
                    user_record = db.execute(
                        "SELECT id, name, phone, whatsapp_opt_in FROM users WHERE id = ?",
                        (user["user_id"],),
                    ).fetchone()
                    prior_budget = db.execute(
                        "SELECT amount_cents FROM monthly_budgets WHERE user_id = ? AND month = ?",
                        (user["user_id"], month),
                    ).fetchone()
                    spent = db.execute(
                        """SELECT COALESCE(SUM(amount_cents), 0) FROM expenses
                           WHERE user_id = ? AND substr(spent_on, 1, 7) = ?""",
                        (user["user_id"], month),
                    ).fetchone()[0]
                    db.execute(
                        """INSERT INTO monthly_budgets (user_id, month, amount_cents)
                           VALUES (?, ?, ?)
                           ON CONFLICT(user_id, month)
                           DO UPDATE SET amount_cents = excluded.amount_cents""",
                        (user["user_id"], month, cents),
                    )
                alert_result = maybe_send_budget_alert(
                    user_record,
                    month,
                    spent,
                    spent,
                    prior_budget["amount_cents"] if prior_budget else None,
                    cents,
                )
                self.redirect(month, "Monthly budget saved." + alert_result)
            elif path == "/delete":
                expense_id = int(get("id"))
                with connect() as db:
                    db.execute(
                        "DELETE FROM expenses WHERE id = ? AND user_id = ?",
                        (expense_id, user["user_id"]),
                    )
                self.redirect(month, "Expense deleted.")
            else:
                self.respond(404, "<h1>Not found</h1>")
        except (ValueError, sqlite3.Error) as exc:
            self.redirect(month if "month" in locals() else date.today().strftime("%Y-%m"), str(exc), True)

    def log_message(self, format: str, *args: object) -> None:
        print(f"{self.address_string()} - {format % args}")


def main() -> None:
    connect().close()
    server = ThreadingHTTPServer((HOST, PORT), ExpenseHandler)
    print(f"Expense tracker running at http://{HOST}:{PORT}")
    print(f"Database: {DATABASE}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping expense tracker.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
