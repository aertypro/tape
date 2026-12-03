"""Small shared helpers: HTTP with retries, JSON files, dates. Standard library only."""
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CONFIG = json.loads((Path(__file__).parent / "config.json").read_text())

DEFAULT_UA = "tape-markets-site (GitHub Actions; set SEC_USER_AGENT secret)"


def log(*a):
    print("[tape]", *a, flush=True)


def http_get(url, headers=None, tries=3, timeout=40):
    """GET a URL and return bytes. Retries on network errors and 429/5xx."""
    h = {"User-Agent": os.environ.get("HTTP_USER_AGENT", DEFAULT_UA), "Accept-Encoding": "identity"}
    h.update(headers or {})
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=h)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            last = e
            if e.code not in (429, 500, 502, 503, 504):
                raise
        except (urllib.error.URLError, TimeoutError) as e:
            last = e
        time.sleep(2 * (i + 1))
    raise last


def get_json(url, **kw):
    return json.loads(http_get(url, **kw).decode("utf-8"))


def read_json(name, default=None):
    p = DATA / name
    if not p.exists():
        return default
    return json.loads(p.read_text(encoding="utf-8"))


def write_json(name, obj, indent=None):
    p = DATA / name
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=indent, separators=None if indent else (",", ":")), encoding="utf-8")
    tmp.replace(p)


def today_utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def num(x):
    try:
        if x is None or x == "":
            return None
        return float(str(x).replace(",", "").replace("%", ""))
    except ValueError:
        return None
