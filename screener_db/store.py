"""Writing parsed pages into SQLite. Re-running is always safe."""
import sqlite3
from pathlib import Path

SCHEMA = Path(__file__).with_name("schema.sql")


def connect(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript(SCHEMA.read_text())
    return db


def insert(db, table, rows, conflict=""):
    if rows:
        cols = list(rows[0])
        db.executemany(f"INSERT INTO {table}({', '.join(cols)}) VALUES({', '.join(':' + c for c in cols)}) "
                       f"{conflict}", rows)


def company_id(db, symbol, info, basis, when):
    row = {k: info.get(k) for k in (
        "name", "bse_code", "nse_symbol", "screener_company_id", "screener_warehouse_id", "website",
        "about", "key_points", "broad_sector", "sector", "broad_industry", "industry")}
    row.update(symbol=symbol, basis=basis, first_seen_at=when, updated_at=when)
    updates = ", ".join(f"{c}=excluded.{c}" for c in row if c not in ("symbol", "first_seen_at"))
    insert(db, "companies", [row], f"ON CONFLICT(symbol) DO UPDATE SET {updates}")
    return db.execute("SELECT id FROM companies WHERE symbol=?", (symbol,)).fetchone()[0]


def save_ratios(db, cid, ratios, when):
    """Replace today's snapshot, but only for the kinds present: a logged-out page
    must not delete the custom ratios saved earlier the same day."""
    day = when[:10]
    for source in {r["source"] for r in ratios}:
        db.execute("DELETE FROM ratios WHERE company_id=? AND as_of=? AND source=?", (cid, day, source))
    insert(db, "ratios", [dict(r, company_id=cid, as_of=day, fetched_at=when) for r in ratios],
           "ON CONFLICT DO NOTHING")


def save(db, symbol, data, basis, when):
    """Store one parsed page in a single transaction. -> row counts per card."""
    day = when[:10]
    with db:
        cid = company_id(db, symbol, data["info"], basis, when)
        base = {"company_id": cid}
        if data["price"]:
            insert(db, "price_snapshots", [dict(base, **data["price"])],
                   "ON CONFLICT DO UPDATE SET price=excluded.price, change_pct=excluded.change_pct")
        save_ratios(db, cid, data["ratios"], when)

        insert(db, "statement_values",
               [dict(base, **v, basis=basis, first_seen_at=when, updated_at=when) for v in data["statements"]],
               "ON CONFLICT(company_id, basis, statement, period_label, metric) DO UPDATE SET "
               "value=excluded.value, raw=excluded.raw, metric_order=excluded.metric_order, "
               "period_end=excluded.period_end, "
               "updated_at=CASE WHEN value IS NOT excluded.value THEN excluded.updated_at ELSE updated_at END")
        insert(db, "growth_metrics",
               [dict(base, **g, basis=basis, updated_at=when) for g in data["growth"]],
               "ON CONFLICT DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at")
        insert(db, "shareholding", [dict(base, **s, updated_at=when) for s in data["shareholding"]],
               "ON CONFLICT DO UPDATE SET value=excluded.value, category_order=excluded.category_order, "
               "updated_at=excluded.updated_at")

        db.execute("DELETE FROM peers WHERE company_id=? AND as_of=?", (cid, day))
        insert(db, "peers", [dict(base, **p, as_of=day) for p in data["peers"]], "ON CONFLICT DO NOTHING")
        db.execute("DELETE FROM analysis WHERE company_id=?", (cid,))
        insert(db, "analysis", [dict(base, **a) for a in data["analysis"]])
        insert(db, "documents", [dict(base, **d, first_seen_at=when) for d in data["documents"]],
               "ON CONFLICT DO UPDATE SET title=excluded.title, detail=excluded.detail")
    return {k: len(data[k]) for k in (
        "ratios", "statements", "growth", "shareholding", "peers", "analysis", "documents")}


def get_state(db, key):
    row = db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def set_state(db, key, value):
    with db:
        db.execute("INSERT INTO state VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                   (key, value))
