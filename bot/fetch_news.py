#!/usr/bin/env python3
"""Tech Pulse bot: collect news from RSS/APIs and render a one-page dashboard.

Usage:  python bot/fetch_news.py
Output: docs/data.json and docs/index.html
"""
import calendar
import html
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from threading import Lock

import feedparser

ROOT = Path(__file__).resolve().parent.parent
CONFIG = json.loads((ROOT / "bot" / "feeds.json").read_text())
TEMPLATE = (ROOT / "bot" / "template.html").read_text()
OUT = ROOT / "docs"
UA = "TechPulseBot/1.0 (+https://github.com/)"

CRITICAL_RE = re.compile(
    r"zero[- ]day|actively exploited|ransomware|data breach|breached|critical (?:flaw|vulnerability)|"
    r"remote code execution|\bRCE\b|supply[- ]chain attack|CVE-\d{4}-\d+|leaked|exposed",
    re.I,
)
FRAUD_RE = re.compile(r"fraud|ponzi|scam|embezzl|insider trading|misled investors|charged|indict|SEC charges", re.I)
TAG_RE = re.compile(r"<[^>]+>")


def clean(text: str, limit: int = 260) -> str:
    text = html.unescape(TAG_RE.sub(" ", text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"


def entry_time(e) -> datetime | None:
    for key in ("published_parsed", "updated_parsed"):
        t = e.get(key)
        if t:
            return datetime.fromtimestamp(calendar.timegm(t), tz=timezone.utc)
    return None


def retry_delay(error: Exception, attempt: int) -> float | None:
    delay = 2 ** attempt
    if isinstance(error, urllib.error.HTTPError):
        if error.code not in {429, 500, 502, 503, 504}:
            return None
        retry_after = error.headers.get("Retry-After", "").strip() if error.headers else ""
        if retry_after.isdecimal():
            return int(retry_after)
        if retry_after:
            try:
                retry_at = parsedate_to_datetime(retry_after)
                return max(0, retry_at.timestamp() - time.time())
            except (TypeError, ValueError, OverflowError):
                pass
        return delay
    reason = error.reason if isinstance(error, urllib.error.URLError) else error
    return delay if isinstance(reason, (TimeoutError, ConnectionError)) else None


def fetch_feed(url: str):
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=20) as response:
                parsed = feedparser.parse(response.read())
            if not parsed.version or (parsed.bozo and not parsed.entries):
                return url, "", [], "Response was not a readable RSS or Atom feed"
            source = clean(parsed.feed.get("title", urllib.parse.urlparse(url).netloc), 60)
            return url, source, parsed.entries, None
        except Exception as exc:  # one bad feed must never kill the run
            delay = retry_delay(exc, attempt)
            if isinstance(exc, urllib.error.HTTPError):
                exc.close()
            if attempt == 2 or delay is None or delay > 10:
                return url, "", [], str(exc) or type(exc).__name__
            time.sleep(delay)


def collect_category(name: str, cfg: dict, cutoff: datetime):
    items, seen, errors = [], set(), []
    now = datetime.now(timezone.utc)
    host_locks = {urllib.parse.urlsplit(url).netloc: Lock() for url in cfg["feeds"]}

    def fetch_serialized(url: str):
        with host_locks[urllib.parse.urlsplit(url).netloc]:
            return fetch_feed(url)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(fetch_serialized, cfg["feeds"]))
    for url, source, entries, err in results:
        if err:
            errors.append(f"{url}: {err}")
            continue
        for e in entries:
            link, title = e.get("link"), clean(e.get("title", ""), 200)
            when = entry_time(e)
            if not link or not title or (when and (when < cutoff or when > now)):
                continue
            key = re.sub(r"\W+", "", title.lower())[:80]
            if key in seen:
                continue
            seen.add(key)
            # Google News titles end with " - Publisher"; use that as the source.
            src = source
            if "news.google.com" in url and " - " in title:
                title, src = title.rsplit(" - ", 1)
            item = {
                "title": title,
                "url": link,
                "source": src,
                "time": (when or datetime.now(timezone.utc)).isoformat(),
                "summary": clean(e.get("summary", "")),
                "flag": None,
            }
            text = f"{title} {item['summary']}"
            if name == "security" and CRITICAL_RE.search(text):
                item["flag"] = "critical"
            if name == "fraud" and FRAUD_RE.search(text):
                item["flag"] = "fraud"
            items.append(item)
    items.sort(key=lambda i: (i["flag"] is None, i["time"]), reverse=False)
    # newest first, flagged items floated by recency within the top group
    items.sort(key=lambda i: i["time"], reverse=True)
    return items[: CONFIG["max_items_per_category"]], errors


def github_trending():
    cfg = CONFIG["github_trending"]
    since = (datetime.now(timezone.utc) - timedelta(days=cfg["days"])).strftime("%Y-%m-%d")
    headers = {"User-Agent": UA, "Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    repos, seen, errors = [], set(), []
    for q in cfg["queries"]:
        params = urllib.parse.urlencode(
            {"q": f"{q} created:>{since}", "sort": "stars", "order": "desc", "per_page": cfg["per_query"]}
        )
        try:
            req = urllib.request.Request(f"https://api.github.com/search/repositories?{params}", headers=headers)
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.load(r)
        except Exception as exc:
            errors.append(f"github {q}: {exc}")
            continue
        for repo in data.get("items", []):
            if repo["full_name"] in seen:
                continue
            seen.add(repo["full_name"])
            repos.append(
                {
                    "title": repo["full_name"],
                    "url": repo["html_url"],
                    "source": f"★ {repo['stargazers_count']:,}" + (f" · {repo['language']}" if repo.get("language") else ""),
                    "time": repo["created_at"],
                    "summary": clean(repo.get("description") or "", 200),
                    "flag": None,
                }
            )
    repos.sort(key=lambda r: int(re.sub(r"\D", "", r["source"].split("·")[0]) or 0), reverse=True)
    return repos, errors


def fetch_market_data():
    now = datetime.now(timezone.utc)
    categories = {
        "market_gainers": {
            "label": "Top Indian Gainers",
            "items": [],
            "emptyMessage": "Live NSE data is unavailable.",
        },
        "market_losers": {
            "label": "Top Indian Losers",
            "items": [],
            "emptyMessage": "Live NSE data is unavailable.",
        },
        "market_prices": {
            "label": "Gold & Currency",
            "items": [],
            "emptyMessage": "Live price data is unavailable.",
        },
    }
    errors = []
    nse_headers = {
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.nseindia.com/market-data/top-gainers-loosers",
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
    }

    def read_json(url: str, headers: dict | None = None):
        req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
        with urllib.request.urlopen(req, timeout=15) as response:
            return json.load(response)

    for key, index, reverse in (
        ("market_gainers", "gainers", True),
        ("market_losers", "loosers", False),
    ):
        try:
            url = f"https://www.nseindia.com/api/live-analysis-variations?index={index}"
            rows = read_json(url, nse_headers).get("allSec", {}).get("data", [])
            quotes = []
            for row in rows:
                try:
                    symbol = row["symbol"]
                    price = float(row["ltp"])
                    change = float(row["perChange"])
                except (KeyError, TypeError, ValueError):
                    continue
                if (reverse and change <= 0) or (not reverse and change >= 0):
                    continue
                quotes.append((symbol, price, change))
            quotes.sort(key=lambda quote: quote[2], reverse=reverse)
            if not quotes:
                raise ValueError("No current equity quotes were returned")
            categories[key]["items"] = [
                {
                    "title": symbol,
                    "url": f"https://www.nseindia.com/get-quotes/equity?symbol={urllib.parse.quote(symbol)}",
                    "source": f"{change:+.2f}% · ₹{price:,.2f}",
                    "time": now.isoformat(),
                    "summary": "Daily price change on NSE",
                    "flag": None,
                }
                for symbol, price, change in quotes[:3]
            ]
        except Exception as exc:
            errors.append(f"{key}: {exc}")

    gold = None
    fx = None
    try:
        gold = read_json("https://api.gold-api.com/price/XAU")
    except Exception as exc:
        errors.append(f"gold price: {exc}")
    try:
        fx = read_json(
            "https://query1.finance.yahoo.com/v8/finance/chart/USDINR=X?range=1d&interval=1m"
        )["chart"]["result"][0]
    except Exception as exc:
        errors.append(f"USD/INR: {exc}")

    if fx:
        try:
            usd_inr = float(fx["meta"]["regularMarketPrice"])
            fx_timestamp = float(fx["meta"]["regularMarketTime"])
            if not math.isfinite(usd_inr) or usd_inr <= 0 or not math.isfinite(fx_timestamp):
                raise ValueError("Invalid USD/INR quote")
            categories["market_prices"]["items"].append(
                {
                    "title": "USD/INR",
                    "url": "https://finance.yahoo.com/quote/USDINR=X/",
                    "source": f"₹{usd_inr:,.2f} per US$1",
                    "time": datetime.fromtimestamp(fx_timestamp, tz=timezone.utc).isoformat(),
                    "summary": "Latest USD to Indian rupee quote.",
                    "flag": None,
                }
            )
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            errors.append(f"USD/INR: {exc}")
            fx = None

    if gold and fx:
        try:
            gold_usd = float(gold["price"])
            gold_time = datetime.fromisoformat(gold["updatedAt"].replace("Z", "+00:00"))
            if not math.isfinite(gold_usd) or gold_usd <= 0:
                raise ValueError("Invalid gold quote")
            gold_inr_per_10g = gold_usd * usd_inr * 10 / 31.1034768
            categories["market_prices"]["items"].insert(
                0,
                {
                    "title": "24K Gold (₹/10g)",
                    "url": "https://api.gold-api.com/price/XAU",
                    "source": f"₹{gold_inr_per_10g:,.0f} / 10g",
                    "time": gold_time.astimezone(timezone.utc).isoformat(),
                    "summary": "Global spot equivalent; excludes Indian duties, GST, and local premiums.",
                    "flag": None,
                },
            )
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            errors.append(f"gold price: {exc}")

    return categories, errors


def main() -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(days=CONFIG["max_age_days"])
    data = {"generated": datetime.now(timezone.utc).isoformat(), "categories": {}, "errors": []}
    successful_feeds = 0
    for name, cfg in CONFIG["categories"].items():
        items, errs = collect_category(name, cfg, cutoff)
        data["categories"][name] = {"label": cfg["label"], "items": items}
        data["errors"] += errs
        successful_feeds += len(cfg["feeds"]) - len(errs)
        print(f"{name:9s} {len(items):3d} items, {len(errs)} feed errors")
        for error in errs:
            print(error, file=sys.stderr)
    if successful_feeds == 0:
        print("No RSS or Atom feeds could be read; refusing to overwrite output.", file=sys.stderr)
        return 1

    repos, errs = github_trending()
    data["categories"]["repos"] = {"label": "Trending Repos", "items": repos}
    data["errors"] += errs
    print(f"repos     {len(repos):3d} items, {len(errs)} errors")

    markets, errs = fetch_market_data()
    data["categories"].update(markets)
    data["errors"] += errs
    print(f"markets   {sum(len(category['items']) for category in markets.values()):3d} items, {len(errs)} errors")
    for error in errs:
        print(error, file=sys.stderr)

    total = sum(len(c["items"]) for c in data["categories"].values())
    if total == 0:
        print("No items fetched at all; refusing to overwrite output.", file=sys.stderr)
        return 1

    OUT.mkdir(exist_ok=True)
    data["generated"] = datetime.now(timezone.utc).isoformat()
    (OUT / "data.json").write_text(json.dumps(data, indent=1, ensure_ascii=False))
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    (OUT / "index.html").write_text(TEMPLATE.replace("/*__DATA__*/null", payload))
    print(f"Wrote {total} items to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
