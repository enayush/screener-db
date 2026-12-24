"""python3 -m screener_db  login | set-session | logout | run | reparse | show | status"""
import argparse
import datetime as dt
import fcntl
import getpass
import hashlib
import sys
import tomllib
from pathlib import Path
from urllib.parse import quote

from . import client as web
from . import parser, store

ROOT = Path(__file__).resolve().parent.parent
COOLDOWN_HOURS = 24


def now():
    return dt.datetime.now().astimezone()


def log(message):
    print(f"{now():%H:%M:%S} {message}", flush=True)


def load_config():
    with open(ROOT / "config.toml", "rb") as f:
        cfg = tomllib.load(f)
    for key in ("db", "cache_dir", "companies"):
        cfg[key] = ROOT / Path(cfg[key]).expanduser()
    return cfg


def company_list(path):
    names = [line.split("#")[0].strip().upper() for line in path.read_text().splitlines()]
    return list(dict.fromkeys(n for n in names if n))


def fetch_page(client, symbol):
    """-> (html, basis, parsed). Consolidated first, standalone if that has no figures."""
    slug = quote(symbol, safe="&-")
    html = client.get(f"/company/{slug}/consolidated/")
    data = parser.parse(html)
    if any(v["statement"] in ("quarters", "profit_loss") for v in data["statements"]):
        return html, "consolidated", data
    html = client.get(f"/company/{slug}/")
    return html, "standalone", parser.parse(html)


def scrape(db, client, cache, symbol, force=False, offline=False):
    """One company: from cache if fresh, else from the site. -> status text."""
    started = now().isoformat(timespec="seconds")
    cached = cache.load(symbol) if offline else (None if force else cache.fresh(symbol, client.has_session))
    if offline and not cached:
        raise web.NotFound(f"{symbol} is not in the cache")
    if cached:
        html, meta = cached
        basis, logged_in, when = meta["basis"], meta["logged_in"], meta["fetched_at"]
        digest = hashlib.sha256(html.encode()).hexdigest()
        last = db.execute("SELECT content_hash FROM scrapes WHERE symbol=? AND status='ok' "
                          "ORDER BY id DESC LIMIT 1", (symbol,)).fetchone()
        if not offline and last and last[0] == digest:
            return "cached, already stored"
        data = parser.parse(html, dt.date.fromisoformat(when[:10]))
    else:
        html, basis, data = fetch_page(client, symbol)
        logged_in = bool(web.LOGGED_IN.search(html))
        if client.has_session and not logged_in:
            credentials = web.read_private("credentials.json")
            if not credentials:
                raise web.LoginError("session expired: run `python3 -m screener_db login`")
            log("session expired, signing in again")
            client.login(credentials["email"], credentials["password"])
            html, basis, data = fetch_page(client, symbol)
            logged_in = bool(web.LOGGED_IN.search(html))
            if not logged_in:
                raise web.LoginError("signed in, but the page still looks logged out")
        when = started
        cache.save(symbol, html, fetched_at=when, basis=basis, logged_in=logged_in)
        digest = hashlib.sha256(web.scrub(html).encode()).hexdigest()
    counts = store.save(db, symbol, data, basis, when)
    record(db, symbol, started, "ok", basis, logged_in, bool(cached), digest, "")
    custom = sum(r["source"] == "custom" for r in data["ratios"])
    return (f"ok ({basis}, {'logged in' if logged_in else 'logged out'}, {'cache' if cached else 'fetched'}): "
            f"{custom} custom ratios, " + ", ".join(f"{v} {k}" for k, v in counts.items()))


def record(db, symbol, started, status, basis=None, logged_in=None, from_cache=None, digest=None, message=""):
    with db:
        db.execute("INSERT INTO scrapes(symbol, started_at, status, basis, logged_in, from_cache, "
                   "content_hash, message) VALUES(?,?,?,?,?,?,?,?)",
                   (symbol, started, status, basis, logged_in, from_cache, digest, message))


def run(db, cfg, client, cache, symbols, force=False, offline=False):
    until = store.get_state(db, "cooldown")
    if not offline and until and until > now().isoformat():
        log(f"paused until {until} because Screener refused a request")
        return 1
    if not offline:
        # least recently stored first, so a long list is covered over several runs
        seen = dict(db.execute("SELECT symbol, MAX(started_at) FROM scrapes GROUP BY symbol"))
        symbols = sorted(symbols, key=lambda s: seen.get(s, ""))[:cfg["max_companies_per_run"]]
        if not client.has_session:
            log("not logged in: only the 9 public ratios will be saved (run `login` for yours)")
    failed = 0
    for symbol in symbols:
        try:
            log(f"{symbol}: {scrape(db, client, cache, symbol, force, offline)}")
        except web.Blocked as e:
            pause = max(e.retry_after or 0, COOLDOWN_HOURS * 3600)
            store.set_state(db, "cooldown", (now() + dt.timedelta(seconds=pause)).isoformat())
            record(db, symbol, now().isoformat(timespec="seconds"), "blocked", message=str(e))
            log(f"{symbol}: {e}; stopping and pausing")
            return 1
        except Exception as e:  # noqa: BLE001 - one bad company must not stop the rest
            failed += 1
            record(db, symbol, now().isoformat(timespec="seconds"), "error", message=f"{type(e).__name__}: {e}")
            log(f"{symbol}: {type(e).__name__}: {e}")
            if isinstance(e, web.LoginError):
                return 1
    return 1 if failed else 0


def show(db, symbol):
    row = db.execute("SELECT id, name, basis, broad_industry, industry, updated_at FROM companies WHERE symbol=?",
                     (symbol,)).fetchone()
    if not row:
        print(f"{symbol} is not in the database")
        return 1
    cid = row[0]
    print(f"{row[1]} [{symbol}] {row[2]} | {row[3]} | {row[4]} | updated {row[5]}")
    print("\nratios:")
    for name, raw, source in db.execute(
            "SELECT name, raw, source FROM ratios WHERE company_id=? AND as_of="
            "(SELECT MAX(as_of) FROM ratios WHERE company_id=?) ORDER BY source DESC, position", (cid, cid)):
        print(f"  {name:24} {raw:20} {source}")
    print("\nstored rows:")
    for table in ("statement_values", "growth_metrics", "shareholding", "peers", "analysis", "documents"):
        print(f"  {table:18} {db.execute(f'SELECT COUNT(*) FROM {table} WHERE company_id=?', (cid,)).fetchone()[0]}")
    return 0


def main():
    args_parser = argparse.ArgumentParser(prog="screener_db")
    sub = args_parser.add_subparsers(dest="command", required=True)
    login = sub.add_parser("login", help="sign in with email and password (asked here, not stored)")
    login.add_argument("--remember", action="store_true",
                       help="also save the password (mode 600) so expired sessions renew themselves")
    sub.add_parser("set-session", help="for Google sign-in: paste your sessionid cookie (hidden)")
    sub.add_parser("logout", help="delete the saved session and password")
    run_p = sub.add_parser("run", help="scrape every company in companies.txt")
    run_p.add_argument("symbols", nargs="*", help="only these, instead of the list")
    run_p.add_argument("--force", action="store_true", help="ignore the cache")
    reparse = sub.add_parser("reparse", help="rebuild rows from cached pages, no network")
    reparse.add_argument("symbols", nargs="*")
    sub.add_parser("show", help="print what is stored for one company").add_argument("symbol")
    sub.add_parser("status")
    args = args_parser.parse_args()
    cfg = load_config()

    if args.command == "logout":
        web.forget()
        return 0
    client = web.Client(cfg["delay_seconds"], cfg["user_agent"])
    if args.command in ("login", "set-session"):
        try:
            if args.command == "login":
                web.prompt_login(client, args.remember)
            else:
                client.use_session(getpass.getpass("sessionid (hidden): ").strip())
        except (web.LoginError, web.Blocked) as e:
            print(f"failed: {e}")
            return 1
        print(f"logged in; session saved in {web.secrets_dir()}")
        return 0

    db = store.connect(cfg["db"])
    if args.command == "show":
        return show(db, args.symbol.upper())
    if args.command == "status":
        print(f"database: {cfg['db']}\nsession: {'saved' if client.has_session else 'none'}")
        for row in db.execute("SELECT started_at, symbol, status, message FROM scrapes ORDER BY id DESC LIMIT 15"):
            print("  " + " | ".join(str(x) for x in row))
        return 0

    lock = open(cfg["db"].with_suffix(".lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("another run is still going; skipping")
        return 0
    cache = web.Cache(cfg["cache_dir"], cfg["cache_hours"])
    symbols = [s.upper() for s in args.symbols] or company_list(cfg["companies"])
    return run(db, cfg, client, cache, symbols,
               force=getattr(args, "force", False), offline=args.command == "reparse")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\ncancelled")
        sys.exit(130)
