# Everyday Expense Tracker

A practical, local-first personal expense tracker written in Python. Record spending, see monthly totals, set a monthly budget, remove entries, and export a month's expenses as CSV.

## Screenshots

### Desktop

![Everyday Expense Tracker desktop view](https://github.com/user-attachments/assets/a7b94df6-c498-403f-8887-e915de62fbb0)

### Mobile

![Everyday Expense Tracker mobile view](https://github.com/user-attachments/assets/d595e294-6175-46e1-8747-a76077c90d17)

## Requirements

- Python 3.10 or newer
- No third-party packages

## Run it

```bash
python3 app.py
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). Stop the app with `Ctrl+C`.

The app listens on `127.0.0.1` only, so it is available to your own device and is not exposed to your network. Data is kept in `expenses.sqlite3` alongside `app.py`. Back up that file to keep your data.

### Options

Set a different currency code or database location before starting:

```bash
EXPENSE_TRACKER_CURRENCY=USD EXPENSE_TRACKER_DB="$HOME/expenses.sqlite3" python3 app.py
```

Currency defaults to INR. Amounts are stored as integer minor units in SQLite to avoid floating-point rounding in saved records.

## Tests

```bash
python3 -m unittest -v
```

## Privacy note

This app does not send expense data to a server or third party. Anyone with access to your device and project folder can access the local database, so use normal device security and keep backups safe.
