# Everyday Expense Tracker

A practical, local-first personal expense tracker written in Python. Create an account with your name and WhatsApp number, sign in, record spending, track monthly budgets, and export a month's expenses as CSV. When spending first exceeds a monthly budget, the app can send a WhatsApp alert.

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

Open [http://127.0.0.1:8000](http://127.0.0.1:8000), create an account using an international-format WhatsApp number (for example, `+14155552671`), and choose a password of at least 10 characters. Stop the app with `Ctrl+C`.

The app listens on `127.0.0.1` only, so it is available to your own device and is not exposed to your network. Accounts, sessions, expenses, and budgets are kept in `expenses.sqlite3` alongside `app.py`; passwords are stored as salted PBKDF2 hashes and sessions use HTTP-only cookies. Back up that file to keep your data.

### Options

Set a different currency code or database location before starting:

```bash
EXPENSE_TRACKER_CURRENCY=USD EXPENSE_TRACKER_DB="$HOME/expenses.sqlite3" python3 app.py
```

Currency defaults to INR. Amounts are stored as integer minor units in SQLite to avoid floating-point rounding in saved records.

### WhatsApp budget alerts

Alerts use Meta's WhatsApp Cloud API. During signup, opt in to alerts (or enable them in the signed-in dashboard). Create/configure a WhatsApp Business app, obtain an access token and phone number ID, then start the tracker with:

```bash
WHATSAPP_ACCESS_TOKEN="your-access-token" \
WHATSAPP_PHONE_NUMBER_ID="your-phone-number-id" \
python3 app.py
```

The app sends an alert only when spending crosses from at-or-below the budget to above it (including when you save a budget below existing spending). If credentials are missing or the API rejects the message, the expense/budget is still saved and the dashboard reports that delivery failed. Keep the access token private.

By default the API sends a free-form text message, which WhatsApp permits only during an active customer-service window. For alerts outside that window, configure an approved WhatsApp message template with one body text parameter and set its exact name and language:

```bash
WHATSAPP_ACCESS_TOKEN="your-access-token" \
WHATSAPP_PHONE_NUMBER_ID="your-phone-number-id" \
WHATSAPP_TEMPLATE_NAME="budget_crossed" \
WHATSAPP_TEMPLATE_LANGUAGE="en_US" \
python3 app.py
```

The account phone number must be able to receive WhatsApp messages, and the account holder must opt in to receive messages from your business. Change the default Graph API version with `WHATSAPP_API_VERSION` if needed.

## Tests

```bash
python3 -m unittest -v
```

## Privacy note

Expense data stays in the local SQLite database. When configured, budget-crossing alerts share the account name and monthly spent/budget totals with Meta's WhatsApp Cloud API. Anyone with access to your device and project folder can access the local database, so use normal device security and keep backups safe.
