"""Company page HTML -> plain dicts. Standard library only; no network."""
import datetime as dt
import re
from html.parser import HTMLParser

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "wbr"}
STATEMENTS = {"quarters": "quarters", "profit-loss": "profit_loss", "balance-sheet": "balance_sheet",
              "cash-flow": "cash_flow", "ratios": "ratios"}


class ParseError(Exception):
    pass


# ---------------------------------------------------------------- tiny DOM

class Node:
    def __init__(self, tag, attrs, parent=None):
        self.tag, self.attrs, self.parent, self.children = tag, dict(attrs), parent, []

    def has_class(self, name):
        return name in (self.attrs.get("class") or "").split()

    def walk(self):
        for child in self.children:
            if isinstance(child, Node):
                yield child
                yield from child.walk()

    def find(self, tag=None, id=None, cls=None):
        for n in self.walk():
            if ((tag is None or n.tag == tag) and (id is None or n.attrs.get("id") == id)
                    and (cls is None or n.has_class(cls))):
                yield n

    def first(self, **kw):
        return next(self.find(**kw), None)

    def text(self, skip_class="tooltip", skip_tag="sup"):
        """Visible text, ignoring hover tooltips and footnote markers."""
        parts = []
        for c in self.children:
            if isinstance(c, str):
                parts.append(c)
            elif c.tag != skip_tag and not (skip_class and c.has_class(skip_class)):
                parts.append(c.text(skip_class, skip_tag))
        return re.sub(r"\s+", " ", " ".join(parts)).strip()


class Tree(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.root = self.here = Node("root", [])
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs, self.here)
        self.here.children.append(node)
        if tag not in VOID:
            self.here = node

    def handle_startendtag(self, tag, attrs):
        self.here.children.append(Node(tag, attrs, self.here))

    def handle_endtag(self, tag):
        node = self.here
        while node.parent and node.tag != tag:
            node = node.parent
        if node.parent:  # ignore stray closing tags
            self.here = node.parent

    def handle_data(self, data):
        if data.strip():
            self.here.children.append(data.strip())


# ---------------------------------------------------------------- helpers

def number(text):
    cleaned = re.sub(r"[₹,%\s]|Cr\.", "", text or "")
    try:
        return float(cleaned)
    except ValueError:
        return None


def clean_name(text):
    return text.replace("\xa0", " ").rstrip("+ ").strip()


def price_date(text, today):
    """'24 Dec - close price' carries no year: take the latest such date not in the future."""
    m = re.search(r"\b(\d{1,2}) ([A-Z][a-z]{2})\b", text)
    if not m:
        return today.isoformat()
    for year in (today.year, today.year - 1):
        day = dt.datetime.strptime(f"{m[1]} {m[2]} {year}", "%d %b %Y").date()
        if day <= today:
            return day.isoformat()
    return today.isoformat()


def table_rows(table):
    """-> (period labels, period end dates, [(metric, [cell text])])"""
    head = table.first(tag="thead")
    ths = list(head.find(tag="th"))[1:] if head else []
    labels = [th.text() for th in ths]
    ends = [th.attrs.get("data-date-key") for th in ths]
    rows = []
    for tr in table.find(tag="tr"):
        cells = list(tr.find(tag="td"))
        if len(cells) < 2:
            continue
        metric = clean_name(cells[0].text())
        if metric != "Raw PDF":
            rows.append((metric, [c.text() for c in cells[1:]]))
    return labels, ends, rows


# ---------------------------------------------------------------- cards

def company_info(root):
    info = {}
    h1 = root.first(tag="h1")
    info["name"] = h1.text() if h1 else None
    ids = root.first(id="company-info")
    if ids:
        info["screener_company_id"] = number(ids.attrs.get("data-company-id"))
        info["screener_warehouse_id"] = number(ids.attrs.get("data-warehouse-id"))
    for a in root.find(tag="a"):
        href = a.attrs.get("href") or ""
        if "bseindia.com/stock-share-price/" in href:
            info["bse_code"] = href.rstrip("/").split("/")[-1]
            first = a.parent.first(tag="a")
            if first is not a and "nseindia" not in first.attrs.get("href", ""):
                info["website"] = first.attrs.get("href")
        elif "nseindia.com/get-quotes/equity" in href:
            info["nse_symbol"] = a.text().replace("NSE:", "").strip()
        elif a.attrs.get("title") in ("Broad Sector", "Sector", "Broad Industry", "Industry"):
            info[a.attrs["title"].lower().replace(" ", "_")] = a.text()
    about = root.first(cls="about")
    info["about"] = about.text() if about else None
    points = root.first(cls="commentary")
    info["key_points"] = points.text() if points else None
    return info


def price(root, today):
    top = root.first(id="top")
    box = top and top.first(tag="div", cls="font-size-18")
    if not box:
        return None
    spans = list(box.find(tag="span"))
    change = next((s for s in spans if s.has_class("up") or s.has_class("down")), None)
    return {"price": number(spans[0].text()) if spans else None,
            "change_pct": number(change.text()) if change else None,
            "price_date": price_date(box.text(), today)}


def top_ratios(root):
    ul = root.first(id="top-ratios")
    out = []
    for position, li in enumerate(ul.find(tag="li") if ul else [], 1):
        name, value = li.first(cls="name"), li.first(cls="value")
        if not (name and value):
            continue
        numbers = [number(n.text()) for n in value.find(cls="number")]
        unit = re.sub(r"[₹\d,.\-/\s]|Cr\.", "", value.text()) or ("Cr." if "Cr." in value.text() else "")
        out.append({"position": position, "name": name.text(),
                    "source": "default" if li.attrs.get("data-source") == "default" else "custom",
                    "value": numbers[0] if numbers else None,
                    "value_low": numbers[1] if len(numbers) > 1 else None,
                    "unit": unit, "raw": value.text()})
    return out


def statements(root):
    values, growth = [], []
    for section_id, statement in STATEMENTS.items():
        section = root.first(tag="section", id=section_id)
        table = section and section.first(tag="table", cls="data-table")
        if table:
            labels, ends, rows = table_rows(table)
            for order, (metric, cells) in enumerate(rows, 1):
                for label, end, raw in zip(labels, ends, cells):
                    if raw:
                        values.append({"statement": statement, "period_label": label, "period_end": end,
                                       "metric": metric, "metric_order": order,
                                       "value": number(raw), "raw": raw})
        for box in section.find(tag="table", cls="ranges-table") if section else []:
            title = box.first(tag="th")
            for tr in box.find(tag="tr"):
                cells = [c.text() for c in tr.find(tag="td")]
                if title and len(cells) == 2:
                    growth.append({"metric": title.text(), "span": cells[0].rstrip(":"),
                                   "value": number(cells[1])})
    return values, growth


def shareholding(root):
    out = []
    for frequency in ("quarterly", "yearly"):
        block = root.first(id=f"{frequency}-shp")
        table = block and block.first(tag="table")
        if not table:
            continue
        labels, ends, rows = table_rows(table)
        for order, (category, cells) in enumerate(rows, 1):
            out += [{"frequency": frequency, "period_label": label, "period_end": end,
                     "category": category, "category_order": order, "value": number(raw)}
                    for label, end, raw in zip(labels, ends, cells) if raw]
    return out


def peers(root):
    section = root.first(tag="section", id="peers")
    table = section and section.first(tag="table")
    if not table:
        return []
    columns = []
    for th in table.find(tag="th"):
        label = th.first(cls="underline-link")
        unit = th.first(cls="font-size-12")
        columns.append((label.text() if label else th.text(), unit.text() if unit else ""))
    out, position = [], 0
    for tr in table.find(tag="tr"):
        cells = list(tr.find(tag="td"))
        if len(cells) < 2:
            continue
        link = cells[0].first(tag="a")
        name = link.text() if link else cells[0].text()
        median = name.startswith("Median")
        symbol = re.match(r"/company/(?:id/)?([^/]+)/", link.attrs.get("href", "")) if link else None
        position = 0 if median else position + 1
        for (metric, unit), cell in zip(columns[1:], cells[1:]):
            raw = cell.text()
            out.append({"position": position, "peer_name": name,
                        "peer_symbol": symbol[1] if symbol else None, "is_median": int(median),
                        "metric": metric, "unit": unit, "value": number(raw), "raw": raw})
    return out


def analysis(root):
    section = root.first(tag="section", id="analysis")
    out = []
    for kind in ("pro", "con"):
        box = section and section.first(cls=f"{kind}s")
        for position, li in enumerate(box.find(tag="li") if box else [], 1):
            out.append({"kind": kind, "position": position, "text": li.text()})
    return out


def documents(root):
    section = root.first(tag="section", id="documents")
    out = []
    if not section:
        return out

    def add(category, a, title, detail=None, published=None):
        url = a.attrs.get("href")
        if url and url != "#":
            out.append({"category": category, "url": url, "title": title,
                        "detail": detail, "published_at": published})

    announcements = section.first(id="company-announcements-tab")
    for li in announcements.find(tag="li") if announcements else []:
        a = li.first(tag="a")
        if a:
            note, when = a.first(tag="div"), a.first(tag="time")
            title = " ".join(c for c in a.children if isinstance(c, str))
            add("announcement", a, re.sub(r"\s+", " ", title).strip(),
                note.text() if note else None, when.attrs.get("datetime") if when else None)
    for category, cls in (("annual_report", "annual-reports"), ("credit_rating", "credit-ratings")):
        block = section.first(cls=cls)
        for li in block.find(tag="li") if block else []:
            a = li.first(tag="a")
            if not a:
                continue
            note = li.first(cls="smaller")
            title = " ".join(c for c in a.children if isinstance(c, str)).strip()
            add(category, a, title, note.text() if note else None)
    concalls = section.first(cls="concalls")
    for li in concalls.find(tag="li") if concalls else []:
        month = li.first(tag="div")
        for a in li.find(tag="a"):
            add("concall", a, f"{month.text() if month else ''} {a.text()}".strip())
    return out


def parse(html, today=None):
    root = Tree(html).root
    today = today or dt.date.today()
    values, growth = statements(root)
    data = {"info": company_info(root), "price": price(root, today), "ratios": top_ratios(root),
            "statements": values, "growth": growth, "shareholding": shareholding(root),
            "peers": peers(root), "analysis": analysis(root), "documents": documents(root)}
    if not data["ratios"] or not data["info"]["name"]:
        raise ParseError("no company name or ratios: the page layout has probably changed")
    return data
