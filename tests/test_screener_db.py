"""Offline tests: python3 -m unittest discover -s tests"""
import datetime as dt
import email.message
import os
import tempfile
import unittest
from pathlib import Path

from screener_db import __main__ as cli
from screener_db import client as web
from screener_db import parser, store


def page(logged_in=True, sales="1,000", custom=True):
    logout = '<nav><form action="/logout/" method="post"></form></nav>' if logged_in else ""
    extra = ('<li data-source="quick-ratio"><span class="name">ROCE</span>'
             '<span class="value"><span class="number">10.7</span> %</span></li>') if custom else ""
    return f"""<html>{logout}<div id="company-info" data-company-id="7" data-warehouse-id="8"></div>
<div id="top"><h1><span>Test Ltd</span></h1><div class="font-size-18"><span>&#8377; 1,216</span>
<span class="down">-2.01%</span><div>24 Dec - close price</div></div>
<input name="csrfmiddlewaretoken" value="SECRET"> me@example.com
<ul id="top-ratios"><li data-source="default"><span class="name">ROCE</span><span class="value"><span class="number">10.7</span> %</span></li>
<li data-source="default"><span class="name">High / Low</span><span class="value">&#8377; <span class="number">1,245</span> / <span class="number">584</span></span></li>{extra}</ul></div>
<section id="analysis"><div class="pros"><ul><li>Good</li></ul></div><div class="cons"><ul><li>Pricey</li></ul></div></section>
<section id="peers"><table><tbody><tr><th>Name</th><th><span class="font-size-12">Rs.</span><span class="underline-link">CMP</span><span class="tooltip">Current Price</span></th></tr>
<tr><td><a href="/company/ABC/consolidated/">Abc</a><span class="tooltip">long note</span></td><td>10</td></tr></tbody>
<tfoot><tr><td>Median: 1 Co.</td><td>10</td></tr></tfoot></table></section>
<section id="profit-loss"><table class="data-table"><thead><tr><th></th><th data-date-key="2026-03-31">Mar 2026</th><th>TTM</th></tr></thead>
<tbody><tr><td><button>Sales&nbsp;<span>+</span></button></td><td>{sales}</td><td>1,100</td></tr></tbody></table>
<table class="ranges-table"><tr><th>Compounded Sales Growth</th></tr><tr><td>3 Years:</td><td>-2%</td></tr></table></section>
<section id="shareholding"><div id="quarterly-shp"><table><thead><tr><th></th><th data-date-key="2026-09-30">Sep 2026</th></tr></thead><tbody><tr><td>Promoters</td><td>39.7%</td></tr></tbody></table></div>
<div id="yearly-shp"><table><thead><tr><th></th><th>Mar 2026</th></tr></thead><tbody><tr><td>Promoters</td><td>43%</td></tr></tbody></table></div></section>
<section id="documents"><div id="company-announcements-tab"><ul><li><a href="https://x/a.pdf">Meeting<div><time datetime="2026-12-18T21:06:41+05:30">18 Dec</time> - note</div></a></li></ul></div>
<div class="documents concalls"><ul><li><div>Nov 2026</div><a href="https://x/t.pdf">Transcript</a></li></ul></div></section></html>"""


class FakeSite:
    def __init__(self, pages=None, status=200):
        self.pages, self.status, self.calls = pages or [], status, []

    def __call__(self, method, url, headers, body):
        path = url.removeprefix(web.BASE)
        self.calls.append((method, path, headers.get("Cookie", ""), body))
        h = email.message.Message()
        if path == "/robots.txt":
            return 200, h, b"User-agent: *\nDisallow: /user/*\n"
        if path == "/login/" and method == "GET":
            h["Set-Cookie"] = "csrftoken=tok; Path=/"
            return 200, h, b'<input name="csrfmiddlewaretoken" value="form-token">'
        if path == "/login/":
            if b"password=right" not in body:
                return 200, h, b"wrong"
            h["Set-Cookie"] = "sessionid=abc; HttpOnly; Path=/"
            h["Location"] = "/"
            return 302, h, b""
        if self.status != 200:
            return self.status, h, b""
        return 200, h, (self.pages.pop(0) if len(self.pages) > 1 else self.pages[0]).encode()


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        os.environ["SCREENER_DB_SECRETS"] = str(self.tmp / "secrets")
        self.addCleanup(os.environ.pop, "SCREENER_DB_SECRETS", None)
        self.db = store.connect(self.tmp / "t.db")
        self.addCleanup(self.db.close)
        self.cache = web.Cache(self.tmp / "cache", 12)
        cli.log, old = (lambda message: None), cli.log
        self.addCleanup(setattr, cli, "log", old)

    def client(self, site):
        client = web.Client(5, "test", site)
        client.delay = 0
        return client

    def one(self, sql):
        return self.db.execute(sql).fetchone()


class Parser(unittest.TestCase):
    def test_every_card(self):
        data = parser.parse(page(), dt.date(2026, 12, 25))
        self.assertEqual(data["info"]["name"], "Test Ltd")
        self.assertEqual(data["price"], {"price": 1216.0, "change_pct": -2.01, "price_date": "2026-12-24"})
        self.assertEqual([r["source"] for r in data["ratios"]], ["default", "default", "custom"])
        self.assertEqual((data["ratios"][1]["value"], data["ratios"][1]["value_low"]), (1245.0, 584.0))
        self.assertEqual(data["statements"][0]["metric"], "Sales")
        self.assertEqual(data["growth"], [{"metric": "Compounded Sales Growth", "span": "3 Years", "value": -2.0}])
        self.assertEqual({s["frequency"] for s in data["shareholding"]}, {"quarterly", "yearly"})
        self.assertEqual([(p["peer_name"], p["metric"], p["is_median"]) for p in data["peers"]],
                         [("Abc", "CMP", 0), ("Median: 1 Co.", "CMP", 1)])
        self.assertEqual([d["category"] for d in data["documents"]], ["announcement", "concall"])
        self.assertEqual(data["documents"][0]["title"], "Meeting")

    def test_date_without_year_rolls_back(self):
        self.assertEqual(parser.price_date("31 Dec - close", dt.date(2027, 1, 2)), "2026-12-31")


class Login(Base):
    def test_login_saves_only_the_session_privately(self):
        self.client(FakeSite()).login("a@b.c", "right")
        path = web.secrets_dir() / "session.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertIn("abc", path.read_text())
        self.assertNotIn("right", path.read_text())

    def test_wrong_password(self):
        with self.assertRaises(web.LoginError):
            self.client(FakeSite()).login("a@b.c", "nope")
        self.assertIsNone(web.read_private("session.json"))

    def test_expired_session_does_not_overwrite_data(self):
        web.write_private("session.json", {"sessionid": "old"})
        with self.assertRaises(web.LoginError):
            cli.scrape(self.db, self.client(FakeSite([page(logged_in=False)])), self.cache, "TEST")
        self.assertEqual(self.one("SELECT COUNT(*) FROM ratios"), (0,))

    def test_expired_session_renews_with_saved_password(self):
        web.write_private("session.json", {"sessionid": "old"})
        web.write_private("credentials.json", {"email": "a@b.c", "password": "right"})
        site = FakeSite([page(logged_in=False), page()])
        self.assertIn("1 custom ratios", cli.scrape(self.db, self.client(site), self.cache, "TEST"))

    def test_cookie_never_follows_a_redirect_to_another_host(self):
        def site(method, url, headers, body):
            h = email.message.Message()
            if url.endswith("robots.txt"):
                return 200, h, b""
            h["Location"] = "https://evil.example/"
            return 302, h, b""
        with self.assertRaises(OSError):
            self.client(site).get("/company/X/")


class Pipeline(Base):
    def test_cache_stops_a_second_request_and_is_scrubbed(self):
        site = FakeSite([page(logged_in=False, custom=False)])
        cli.scrape(self.db, self.client(site), self.cache, "TEST")
        before = len(site.calls)
        self.assertEqual(cli.scrape(self.db, self.client(site), self.cache, "TEST"), "cached, already stored")
        self.assertEqual(len(site.calls), before)
        saved = self.cache.load("TEST")[0]
        self.assertNotIn("SECRET", saved)
        self.assertNotIn("me@example.com", saved)

    def test_rerun_no_duplicates_and_restatements_are_kept(self):
        data = parser.parse(page(), dt.date(2026, 12, 25))
        store.save(self.db, "TEST", data, "consolidated", "2026-12-25T10:00:00+05:30")
        store.save(self.db, "TEST", data, "consolidated", "2026-12-25T11:00:00+05:30")
        self.assertEqual(self.one("SELECT COUNT(*) FROM statement_values"), (2,))
        self.assertEqual(self.one("SELECT COUNT(*) FROM statement_revisions"), (0,))
        store.save(self.db, "TEST", parser.parse(page(sales="999")), "consolidated", "2027-01-01T10:00:00+05:30")
        self.assertEqual(self.one("SELECT old_value, new_value FROM statement_revisions"), (1000.0, 999.0))

    def test_logged_out_page_keeps_custom_ratios(self):
        when = "2026-12-25T10:00:00+05:30"
        store.save(self.db, "TEST", parser.parse(page()), "consolidated", when)
        store.save(self.db, "TEST", parser.parse(page(custom=False)), "consolidated", when)
        self.assertEqual(self.one("SELECT COUNT(*) FROM ratios WHERE source='custom'"), (1,))

    def test_refusal_stops_the_run_and_pauses(self):
        site = FakeSite(status=429)
        cfg = {"max_companies_per_run": 25}
        self.assertEqual(cli.run(self.db, cfg, self.client(site), self.cache, ["A", "B"]), 1)
        calls = len(site.calls)
        cli.run(self.db, cfg, self.client(site), self.cache, ["A", "B"])
        self.assertEqual(len(site.calls), calls)


if __name__ == "__main__":
    unittest.main()
