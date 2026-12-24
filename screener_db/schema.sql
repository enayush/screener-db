-- One row per company; everything else hangs off companies.id.
CREATE TABLE IF NOT EXISTS companies(
  id INTEGER PRIMARY KEY,
  symbol TEXT NOT NULL UNIQUE,              -- as written in companies.txt
  name TEXT, bse_code TEXT, nse_symbol TEXT,
  screener_company_id INTEGER, screener_warehouse_id INTEGER,
  basis TEXT,                               -- consolidated | standalone
  website TEXT, about TEXT, key_points TEXT,
  broad_sector TEXT, sector TEXT, broad_industry TEXT, industry TEXT,
  first_seen_at TEXT, updated_at TEXT);

-- Audit trail: one row per attempt.
CREATE TABLE IF NOT EXISTS scrapes(
  id INTEGER PRIMARY KEY, symbol TEXT, started_at TEXT, status TEXT,
  basis TEXT, logged_in INTEGER, from_cache INTEGER, content_hash TEXT, message TEXT);

CREATE TABLE IF NOT EXISTS price_snapshots(
  company_id INTEGER REFERENCES companies(id), price_date TEXT, price REAL, change_pct REAL,
  PRIMARY KEY(company_id, price_date));

-- The ratio box at the top of the page, one snapshot per day, so history builds up.
CREATE TABLE IF NOT EXISTS ratios(
  company_id INTEGER REFERENCES companies(id), as_of TEXT,
  source TEXT CHECK(source IN ('default', 'custom')),  -- custom = added via "Edit ratios"
  position INTEGER, name TEXT,
  value REAL, value_low REAL,               -- value_low only for "High / Low"
  unit TEXT, raw TEXT, fetched_at TEXT,
  PRIMARY KEY(company_id, as_of, source, name));

-- Quarterly results, profit & loss, balance sheet, cash flow and ratios cards.
-- Long format: banks and manufacturers have different row names, so no fixed columns.
CREATE TABLE IF NOT EXISTS statement_values(
  company_id INTEGER REFERENCES companies(id), basis TEXT,
  statement TEXT CHECK(statement IN ('quarters', 'profit_loss', 'balance_sheet', 'cash_flow', 'ratios')),
  period_label TEXT, period_end TEXT,       -- period_end is NULL for TTM
  metric TEXT, metric_order INTEGER, value REAL, raw TEXT,
  first_seen_at TEXT, updated_at TEXT,      -- first_seen_at: when YOU first knew the number
  PRIMARY KEY(company_id, basis, statement, period_label, metric));

-- Restatements: the old number is kept whenever a value changes.
CREATE TABLE IF NOT EXISTS statement_revisions(
  company_id INTEGER, basis TEXT, statement TEXT, period_label TEXT, metric TEXT,
  old_value REAL, new_value REAL, changed_at TEXT);

CREATE TRIGGER IF NOT EXISTS keep_revisions AFTER UPDATE OF value ON statement_values
WHEN OLD.value IS NOT NEW.value
BEGIN
  INSERT INTO statement_revisions VALUES (OLD.company_id, OLD.basis, OLD.statement,
    OLD.period_label, OLD.metric, OLD.value, NEW.value, NEW.updated_at);
END;

-- "Compounded Sales Growth", "Stock Price CAGR", "Return on Equity" boxes.
CREATE TABLE IF NOT EXISTS growth_metrics(
  company_id INTEGER REFERENCES companies(id), basis TEXT, metric TEXT, span TEXT, value REAL,
  updated_at TEXT, PRIMARY KEY(company_id, basis, metric, span));

CREATE TABLE IF NOT EXISTS shareholding(
  company_id INTEGER REFERENCES companies(id), frequency TEXT,  -- quarterly | yearly
  period_label TEXT, period_end TEXT, category TEXT, category_order INTEGER, value REAL,
  updated_at TEXT, PRIMARY KEY(company_id, frequency, period_label, category));

CREATE TABLE IF NOT EXISTS peers(
  company_id INTEGER REFERENCES companies(id), as_of TEXT, position INTEGER,
  peer_name TEXT, peer_symbol TEXT, is_median INTEGER,
  metric TEXT, unit TEXT, value REAL, raw TEXT,
  PRIMARY KEY(company_id, as_of, position, metric));

CREATE TABLE IF NOT EXISTS analysis(
  company_id INTEGER REFERENCES companies(id), kind TEXT CHECK(kind IN ('pro', 'con')),
  position INTEGER, text TEXT, PRIMARY KEY(company_id, kind, position));

CREATE TABLE IF NOT EXISTS documents(
  company_id INTEGER REFERENCES companies(id),
  category TEXT,                            -- announcement | annual_report | credit_rating | concall
  url TEXT, title TEXT, detail TEXT, published_at TEXT, first_seen_at TEXT,
  PRIMARY KEY(company_id, category, url));

CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY, value TEXT);

-- Readable views, one per card.
CREATE VIEW IF NOT EXISTS v_statements AS
  SELECT c.symbol, s.basis, s.statement, s.period_label, s.period_end, s.metric, s.metric_order, s.value
  FROM statement_values s JOIN companies c ON c.id = s.company_id;
CREATE VIEW IF NOT EXISTS v_quarterly_results AS SELECT * FROM v_statements WHERE statement = 'quarters';
CREATE VIEW IF NOT EXISTS v_profit_loss AS SELECT * FROM v_statements WHERE statement = 'profit_loss';
CREATE VIEW IF NOT EXISTS v_balance_sheet AS SELECT * FROM v_statements WHERE statement = 'balance_sheet';
CREATE VIEW IF NOT EXISTS v_cash_flow AS SELECT * FROM v_statements WHERE statement = 'cash_flow';
CREATE VIEW IF NOT EXISTS v_financial_ratios AS SELECT * FROM v_statements WHERE statement = 'ratios';
CREATE VIEW IF NOT EXISTS v_latest_ratios AS
  SELECT c.symbol, r.as_of, r.source, r.position, r.name, r.value, r.value_low, r.unit
  FROM ratios r JOIN companies c ON c.id = r.company_id
  WHERE r.as_of = (SELECT MAX(as_of) FROM ratios x WHERE x.company_id = r.company_id);
