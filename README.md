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

The app listens on `127.0.0.1` only by default, so it is available to your own device and is not exposed to your network. Data is kept in `expenses.sqlite3` alongside `app.py`. Back up that file to keep your data.

### Hosting it on PythonAnywhere

The app exposes a WSGI application for PythonAnywhere. A hosted instance has its own database; it does not share data with this computer.

1. Create a PythonAnywhere account and open a Bash console.
2. Clone this repository: `git clone https://github.com/Shewaleani/everyday-expense-tracker.git`
3. Create a web app using a manual configuration with Python 3.10 or newer.
4. In the web app's WSGI configuration file, set the project path and private settings before importing the application:

   ```python
   import os
   import sys

   project_path = "/home/YOUR_USERNAME/everyday-expense-tracker"
   sys.path.insert(0, project_path)
   os.environ["EXPENSE_TRACKER_DB"] = "/home/YOUR_USERNAME/expenses.sqlite3"
   os.environ["EXPENSE_TRACKER_PASSWORD"] = "replace-with-a-long-unique-password"

   from app import application
   ```

   Replace `YOUR_USERNAME` and use a strong password. Keep these settings in the host's WSGI configuration, not in this repository.
5. Reload the web app. Use the HTTPS URL shown on the PythonAnywhere Web tab from your other device. Sign in with username `expense` and the password you set.

The WSGI app fails closed with a setup error if imported without `EXPENSE_TRACKER_PASSWORD`. Your SQLite database should live in your persistent home directory; back it up regularly. Free account features and limits are controlled by PythonAnywhere and may change.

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

The app does not send expense data to third parties. When hosted, expenses are stored in the SQLite database on the hosting account; anyone with access to that account can access the data. Use a unique password and keep database backups safe.
