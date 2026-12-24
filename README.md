# screener-db

Saves [Screener.in](https://www.screener.in) company pages into a local SQLite database: your ratio
box, the main financial cards, and a history of what changed. Python standard library only, so there
is nothing to `pip install`.

> **Read first.** This is an unofficial project, not affiliated with Screener. Screener's
> [terms](https://www.screener.in/guides/terms/) do not allow copying its data, and a logged-in
> script is tied to your account, which could be closed. Keep use personal and small, and do not
> publish the data you collect.

## Requirements

- Python 3.11 or newer
- Linux or macOS (on Windows, use WSL)
- A Screener account, if you want your own ratios (without one you get the 9 public ones)

## Install

```bash
git clone https://github.com/enayush/screener-db.git
```

```bash
cd screener-db
```

Run every command below from this folder.

## Step 1: choose your companies

Edit `companies.txt`, one symbol per line, as it appears in the page address
`screener.in/company/<SYMBOL>/`. Use the numeric BSE code for BSE-only companies.

```
AARTIPHARM
TCS
M&M
```

## Step 2: sign in

Pick **one**. Type secrets only at these hidden prompts.

**You signed up with email and password:**

```bash
python3 -m screener_db login --remember
```

`--remember` saves your password in plain text (readable only by your user) so an expired session
renews itself. Leave it off to save only the session.

**You sign in with Google:**

```bash
python3 -m screener_db set-session
```

To find your `sessionid`, open Screener in your browser while logged in, press F12, open
**Application** (Chrome) or **Storage** (Firefox) → **Cookies** → `https://www.screener.in`, and copy
the value of `sessionid`. Paste it at the prompt (Ctrl+Shift+V in most Linux terminals). Anyone who
has this value can use your account, so never share or commit it.

Secrets are stored in `~/.config/screener-db/`, outside the project.

## Step 3: choose your ratios

On any company page, use **Edit ratios** and add what you want. The script stores whatever your
ratio box shows. No code change is needed.

## Step 4: run

```bash
python3 -m screener_db run
```

```bash
python3 -m screener_db show AARTIPHARM
```

| Command | Does |
|---|---|
| `run` | every company in the list (25 per run, oldest first) |
| `run TCS INFY` | only these |
| `run --force` | ignore the 12-hour cache |
| `reparse` | rebuild rows from cached pages, without any network |
| `show SYMBOL` | print what is stored for one company |
| `status` | recent attempts and errors |
| `logout` | delete the saved session and password |

## Settings (`config.toml`)

| Key | Default | Meaning |
|---|---|---|
| `db` | `data/screener.sqlite3` | database file |
| `cache_dir` | `cache` | saved pages (compressed) |
| `companies` | `companies.txt` | company list |
| `cache_hours` | `12` | do not fetch a page again within this time |
| `delay_seconds` | `6` | gap between requests (never below 5) |
| `max_companies_per_run` | `25` | limit per run |

## Using the data

```
companies ─┬─ price_snapshots      price and day change, per date
           ├─ ratios               your ratio box, one snapshot per day (default / custom)
           ├─ statement_values     quarters, profit_loss, balance_sheet, cash_flow, ratios
           │     └─ statement_revisions   old value whenever a number is restated
           ├─ growth_metrics       compounded growth, price CAGR, return on equity
           ├─ shareholding         quarterly and yearly
           ├─ peers                one row per peer per column, per date
           ├─ analysis             pros and cons
           └─ documents            announcements, annual reports, credit ratings, concalls
scrapes    every attempt            state    pause timer
```

The full schema is in [`screener_db/schema.sql`](screener_db/schema.sql). Views:
`v_latest_ratios`, `v_quarterly_results`, `v_profit_loss`, `v_balance_sheet`, `v_cash_flow`,
`v_financial_ratios`.

```python
import sqlite3

db = sqlite3.connect("data/screener.sqlite3")
sales = db.execute(
    "SELECT period_label, value FROM v_quarterly_results "
    "WHERE symbol = ? AND metric = 'Sales' ORDER BY period_end", ("AARTIPHARM",)).fetchall()
ratios = db.execute(
    "SELECT name, value, unit FROM v_latest_ratios WHERE symbol = ?", ("AARTIPHARM",)).fetchall()
```

The repository includes `data/screener.sqlite3` with one company, AARTIPHARM, as read on
25 December 2026. Your own runs write to the same file, so `git status` will show it as changed.
Commit it only if you mean to publish what is in it.

For backtesting, `first_seen_at` records when your database first learned each number.

## Behaviour

- At least 5 seconds between requests, and `robots.txt` is obeyed.
- A 403 or 429 stops the run and pauses the script for 24 hours.
- If your session has expired, nothing is overwritten with the logged-out page.
- Cookies are never sent to another host, even on a redirect.
- Cached pages have form tokens and email addresses removed. `cache/` is in `.gitignore`.

## Troubleshooting

| Message | What to do |
|---|---|
| `session expired` | run `set-session` or `login` again |
| `that sessionid is not logged in` | copy the cookie again while logged in |
| `did not accept that email and password` | Google accounts must use `set-session` |
| `paused until ...` | Screener refused a request; wait for the time shown |
| `NotFound` | check the symbol in `companies.txt` |
| `the page layout has probably changed` | Screener changed its HTML; `parser.py` needs updating |

## Not captured

- The "Insights" card (locked on a free account).
- Line items behind expandable rows, named shareholders and price chart history (separate calls;
  the chart one is disallowed by `robots.txt`).

## Development

```bash
python3 -m unittest discover -s tests
```

The tests run offline against a made-up page.

## Credit

Which page sections to read was informed by
[sahiljani/screener-india](https://github.com/sahiljani/screener-india). The code here is new.
