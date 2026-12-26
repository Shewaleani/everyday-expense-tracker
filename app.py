#!/usr/bin/env python3
"""A small local-first expense tracker built with Python's standard library."""

from __future__ import annotations

import base64
import csv
import hmac
import html
import io
import os
import re
import sqlite3
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from http import HTTPStatus
from pathlib import Path
from urllib.parse import parse_qs, urlencode
from wsgiref.simple_server import make_server


ROOT = Path(__file__).resolve().parent
DATABASE = Path(os.environ.get("EXPENSE_TRACKER_DB", ROOT / "expenses.sqlite3"))
CURRENCY = os.environ.get("EXPENSE_TRACKER_CURRENCY", "INR").upper()
HOST = os.environ.get("EXPENSE_TRACKER_HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8000"))
AUTH_PASSWORD = os.environ.get("EXPENSE_TRACKER_PASSWORD", "")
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


def connect() -> sqlite3.Connection:
    DATABASE.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DATABASE)
    connection.row_factory = sqlite3.Row
    connection.execute(
        """CREATE TABLE IF NOT EXISTS expenses (
               id INTEGER PRIMARY KEY,
               spent_on TEXT NOT NULL,
               description TEXT NOT NULL,
               category TEXT NOT NULL,
               amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
               created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
           )"""
    )
    connection.execute(
        """CREATE TABLE IF NOT EXISTS monthly_budgets (
               month TEXT PRIMARY KEY,
               amount_cents INTEGER NOT NULL CHECK (amount_cents > 0)
           )"""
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


def is_authorized(header: str, password: str) -> bool:
    if not password:
        return True
    scheme, separator, credentials = header.partition(" ")
    if not separator or scheme.lower() != "basic":
        return False
    try:
        decoded = base64.b64decode(credentials, validate=True)
    except ValueError:
        return False
    return hmac.compare_digest(decoded, b"expense:" + password.encode("utf-8"))


def page(month: str, message: str = "", error: bool = False) -> str:
    with connect() as db:
        expenses = db.execute(
            """SELECT id, spent_on, description, category, amount_cents
               FROM expenses WHERE substr(spent_on, 1, 7) = ?
               ORDER BY spent_on DESC, id DESC""",
            (month,),
        ).fetchall()
        budget_row = db.execute(
            "SELECT amount_cents FROM monthly_budgets WHERE month = ?", (month,)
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
  <p class="intro">A simple, private place to keep track of your spending.</p>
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
      <input type="hidden" name="month" value="{escape(month)}">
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
      <input type="hidden" name="month" value="{escape(month)}">
      <label>Budget for {escape(month)} ({escape(CURRENCY)})
        <input name="amount" type="number" min="0.01" step="0.01" placeholder="e.g. 25000.00" value="{budget / 100 if budget else ''}" required>
      </label>
      <button type="submit">Save budget</button>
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
  <footer>Data is stored in this app's SQLite database. Currency: {escape(CURRENCY)}.</footer>
</main>
</body>
</html>"""


def respond(start_response, status: int, body: str | bytes, content_type: str = "text/html; charset=utf-8", headers: tuple[tuple[str, str], ...] = ()):
    encoded = body.encode("utf-8") if isinstance(body, str) else body
    response_headers = [
        ("Content-Type", content_type),
        ("Content-Length", str(len(encoded))),
        ("X-Content-Type-Options", "nosniff"),
        ("Referrer-Policy", "no-referrer"),
        ("Cache-Control", "no-store"),
        ("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"),
        *headers,
    ]
    start_response(f"{status} {HTTPStatus(status).phrase}", response_headers)
    return [encoded]


def redirect(start_response, month: str, message: str = "", error: bool = False):
    query = {"month": month}
    if message:
        query["message"] = message
    if error:
        query["error"] = "1"
    return respond(start_response, 303, b"", headers=(("Location", "/?" + urlencode(query)),))


def application(environ, start_response):
    if not AUTH_PASSWORD and __name__ != "__main__":
        return respond(
            start_response,
            503,
            "<h1>Hosting setup required</h1><p>Set EXPENSE_TRACKER_PASSWORD in the host configuration.</p>",
        )
    if not is_authorized(environ.get("HTTP_AUTHORIZATION", ""), AUTH_PASSWORD):
        return respond(
            start_response,
            401,
            b"",
            headers=(("WWW-Authenticate", 'Basic realm="Everyday Expense Tracker"'),),
        )

    method = environ.get("REQUEST_METHOD", "GET")
    path = environ.get("PATH_INFO", "/")
    if method == "GET":
        query = parse_qs(environ.get("QUERY_STRING", ""))
        month = query.get("month", [date.today().strftime("%Y-%m")])[0]
        try:
            month = valid_month(month)
        except ValueError as exc:
            return respond(start_response, 400, f"<h1>Bad request</h1><p>{escape(exc)}</p>")

        if path == "/":
            return respond(
                start_response,
                200,
                page(month, query.get("message", [""])[0], query.get("error", [""])[0] == "1"),
            )
        if path == "/export":
            with connect() as db:
                expenses = db.execute(
                    """SELECT spent_on, description, category, amount_cents
                       FROM expenses WHERE substr(spent_on, 1, 7) = ?
                       ORDER BY spent_on, id""",
                    (month,),
                ).fetchall()
            output = io.StringIO(newline="")
            writer = csv.writer(output)
            writer.writerow(["Date", "Description", "Category", f"Amount ({CURRENCY})"])
            for row in expenses:
                writer.writerow(
                    [row["spent_on"], row["description"], row["category"], f'{row["amount_cents"] / 100:.2f}']
                )
            return respond(
                start_response,
                200,
                output.getvalue().encode("utf-8"),
                "text/csv; charset=utf-8",
                (("Content-Disposition", f'attachment; filename="expenses-{month}.csv"'),),
            )
        return respond(start_response, 404, "<h1>Not found</h1>")

    if method != "POST":
        return respond(start_response, 405, "<h1>Method not allowed</h1>", headers=(("Allow", "GET, POST"),))
    try:
        length = int(environ.get("CONTENT_LENGTH") or "0")
    except ValueError:
        return respond(start_response, 400, "<h1>Bad request</h1>")
    if length < 0:
        return respond(start_response, 400, "<h1>Bad request</h1>")
    if length > 16_384:
        return respond(start_response, 413, "<h1>Request too large</h1>")
    try:
        fields = parse_qs(environ["wsgi.input"].read(length).decode("utf-8"), keep_blank_values=True)
    except UnicodeDecodeError:
        return respond(start_response, 400, "<h1>Bad request</h1>")
    get = lambda key: fields.get(key, [""])[0].strip()
    try:
        month = valid_month(get("month") or date.today().strftime("%Y-%m"))
        if path == "/add":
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
                db.execute(
                    """INSERT INTO expenses (spent_on, description, category, amount_cents)
                       VALUES (?, ?, ?, ?)""",
                    (spent_on.isoformat(), description, category, cents),
                )
            return redirect(start_response, spent_on.strftime("%Y-%m"), "Expense added.")
        if path == "/budget":
            cents = parse_amount(get("amount"))
            with connect() as db:
                db.execute(
                    """INSERT INTO monthly_budgets (month, amount_cents) VALUES (?, ?)
                       ON CONFLICT(month) DO UPDATE SET amount_cents = excluded.amount_cents""",
                    (month, cents),
                )
            return redirect(start_response, month, "Monthly budget saved.")
        if path == "/delete":
            expense_id = int(get("id"))
            with connect() as db:
                db.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))
            return redirect(start_response, month, "Expense deleted.")
        return respond(start_response, 404, "<h1>Not found</h1>")
    except (ValueError, sqlite3.Error) as exc:
        return redirect(start_response, month if "month" in locals() else date.today().strftime("%Y-%m"), str(exc), True)


def main() -> None:
    if HOST not in ("127.0.0.1", "localhost", "::1") and not AUTH_PASSWORD:
        raise SystemExit("Set EXPENSE_TRACKER_PASSWORD before binding to a non-local address.")
    connect().close()
    server = make_server(HOST, PORT, application)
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
