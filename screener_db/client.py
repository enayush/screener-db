"""Talking to screener.in: login, session, politeness and the page cache.

Secrets live in ~/.config/screener-db (mode 600), never in the project folder.
"""
import datetime as dt
import getpass
import gzip
import http.cookies
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote, urlencode, urljoin, urlsplit

BASE = "https://www.screener.in"
HOST = "www.screener.in"
LOGGED_IN = re.compile(r'<form[^>]+action="/logout')


class NotFound(Exception):
    pass


class Blocked(Exception):
    """403 or 429. We stop and cool down; we never work around it."""

    def __init__(self, status, retry_after=None):
        super().__init__(f"HTTP {status}: Screener refused the request")
        self.retry_after = retry_after


class LoginError(Exception):
    pass


# ---------------------------------------------------------------- secrets

def secrets_dir():
    return Path(os.environ.get("SCREENER_DB_SECRETS") or Path.home() / ".config" / "screener-db")


def write_private(name, data):
    folder = secrets_dir()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(folder / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        os.chmod(folder / name, 0o600)
        json.dump(data, f)


def read_private(name):
    path = secrets_dir() / name
    return json.loads(path.read_text()) if path.exists() else None


def forget():
    for name in ("session.json", "credentials.json"):
        (secrets_dir() / name).unlink(missing_ok=True)


# ---------------------------------------------------------------- HTTP

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # we follow by hand so cookies never leave screener.in


_opener = urllib.request.build_opener(_NoRedirect)


def urllib_transport(method, url, headers, body):
    """-> (status, headers, body). Redirects and HTTP errors are returned, not raised."""
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with _opener.open(request, timeout=30) as resp:
            return resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def cookies_from(headers):
    jar = {}
    for line in headers.get_all("Set-Cookie") or []:
        parsed = http.cookies.SimpleCookie()
        parsed.load(line)
        jar.update({k: v.value for k, v in parsed.items()})
    return jar


def disallowed_patterns(robots_txt):
    patterns, applies, last_was_agent = [], False, False
    for line in robots_txt.splitlines():
        key, _, value = line.split("#")[0].partition(":")
        key, value = key.strip().lower(), value.strip()
        if key == "user-agent":
            applies = value == "*" or (applies and last_was_agent)
        elif key == "disallow" and applies and value:
            patterns.append(re.compile(re.escape(value).replace(r"\*", ".*").replace(r"\$", "$")))
        if key:
            last_was_agent = key == "user-agent"
    return patterns


class Client:
    def __init__(self, delay, user_agent, transport=urllib_transport):
        self.delay, self.user_agent, self.transport = max(5.0, delay), user_agent, transport
        self.cookies = read_private("session.json") or {}
        self._last, self._rules = 0.0, None

    @property
    def has_session(self):
        return "sessionid" in self.cookies

    def _send(self, method, path, body=None, extra=None):
        headers = {"User-Agent": self.user_agent, **(extra or {})}
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        attempts = 3 if method == "GET" else 1
        for attempt in range(1, attempts + 1):
            time.sleep(max(0.0, self._last + self.delay - time.monotonic()))
            self._last = time.monotonic()
            try:
                status, resp_headers, data = self.transport(method, BASE + path, headers, body)
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                if attempt == attempts:
                    raise
            else:
                if status in (403, 429):
                    after = resp_headers.get("Retry-After", "")
                    raise Blocked(status, int(after) if after.isdigit() else None)
                if status < 500:
                    return status, resp_headers, data
                if attempt == attempts:
                    raise OSError(f"HTTP {status} from {path}")
            time.sleep(2 ** attempt)

    def _allowed(self, path):
        if self._rules is None:
            status, _, data = self._send("GET", "/robots.txt")
            if status != 200:
                raise OSError(f"could not read robots.txt (HTTP {status})")
            self._rules = disallowed_patterns(data.decode())
        return not any(rule.match(path) for rule in self._rules)

    def get(self, path):
        for _ in range(5):
            if not self._allowed(path):
                raise PermissionError(f"robots.txt disallows {path}")
            status, headers, data = self._send("GET", path)
            if status == 200:
                return data.decode("utf-8", "replace")
            if status == 404:
                raise NotFound(path)
            if status not in (301, 302, 303, 307, 308):
                raise OSError(f"HTTP {status} from {path}")
            target = urlsplit(urljoin(BASE + path, headers.get("Location", "")))
            if target.netloc != HOST:
                raise OSError(f"refusing redirect to {target.netloc}")
            path = target.path + (f"?{target.query}" if target.query else "")
            if path.startswith(("/register", "/login")):
                raise LoginError("this page needs a login")
        raise OSError("too many redirects")

    # ------------------------------------------------------------ login

    def login(self, email, password):
        """Sign in like the web form does and keep only the session cookie."""
        self.cookies = {}
        status, headers, data = self._send("GET", "/login/")
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', data.decode("utf-8", "replace"))
        if status != 200 or not token:
            raise LoginError("could not read the login form")
        self.cookies = cookies_from(headers)
        form = urlencode({"csrfmiddlewaretoken": token[1], "username": email,
                          "password": password, "next": ""}).encode()
        status, headers, _ = self._send("POST", "/login/", form, {
            "Referer": BASE + "/login/", "Content-Type": "application/x-www-form-urlencoded"})
        jar = cookies_from(headers)
        if status != 302 or "sessionid" not in jar:
            raise LoginError("Screener did not accept that email and password")
        self.cookies.update(jar)
        write_private("session.json", self.cookies)

    def use_session(self, sessionid):
        """For Google sign-in users: take a sessionid copied from the browser."""
        self.cookies = {"sessionid": sessionid}
        if not LOGGED_IN.search(self.get("/")):
            self.cookies = {}
            raise LoginError("that sessionid is not logged in")
        write_private("session.json", self.cookies)


def prompt_login(client, remember):
    email = input("Screener email: ").strip()
    password = getpass.getpass("Screener password (hidden): ")
    client.login(email, password)
    if remember:
        write_private("credentials.json", {"email": email, "password": password})


# ---------------------------------------------------------------- cache

def scrub(html):
    """Don't keep form tokens or email addresses on disk."""
    html = re.sub(r'(name="csrfmiddlewaretoken" value=")[^"]*', r"\1", html)
    return re.sub(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", "[email]", html)


class Cache:
    def __init__(self, folder, ttl_hours):
        self.folder, self.ttl = Path(folder), dt.timedelta(hours=ttl_hours)

    def _paths(self, symbol):
        stem = quote(symbol, safe="&-")
        return self.folder / f"{stem}.html.gz", self.folder / f"{stem}.json"

    def load(self, symbol):
        """-> (html, meta) whatever its age, or None."""
        page, meta = self._paths(symbol)
        if not (page.exists() and meta.exists()):
            return None
        with gzip.open(page, "rt", encoding="utf-8") as f:
            return f.read(), json.loads(meta.read_text())

    def fresh(self, symbol, need_login):
        found = self.load(symbol)
        if not found:
            return None
        meta = found[1]
        age = dt.datetime.now().astimezone() - dt.datetime.fromisoformat(meta["fetched_at"])
        return found if age < self.ttl and (meta["logged_in"] or not need_login) else None

    def save(self, symbol, html, **meta):
        self.folder.mkdir(parents=True, exist_ok=True)
        page, meta_path = self._paths(symbol)
        tmp = page.with_suffix(".tmp")
        with gzip.open(tmp, "wt", encoding="utf-8") as f:
            f.write(scrub(html))
        tmp.replace(page)
        meta_path.write_text(json.dumps(meta))
