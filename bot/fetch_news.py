#!/usr/bin/env python3
"""Tech Pulse bot: collect news from RSS/APIs and render a one-page dashboard.

Usage:  python bot/fetch_news.py
Output: docs/data.json and docs/index.html
"""
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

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
            return datetime.fromtimestamp(time.mktime(t), tz=timezone.utc)
    return None


def fetch_feed(url: str):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=20) as r:
            parsed = feedparser.parse(r.read())
        source = clean(parsed.feed.get("title", urllib.parse.urlparse(url).netloc), 60)
        return url, source, parsed.entries, None
    except Exception as exc:  # one bad feed must never kill the run
        return url, "", [], str(exc)


def collect_category(name: str, cfg: dict, cutoff: datetime):
    items, seen, errors = [], set(), []
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(fetch_feed, cfg["feeds"]))
    for url, source, entries, err in results:
        if err:
            errors.append(f"{url}: {err}")
            continue
        for e in entries:
            link, title = e.get("link"), clean(e.get("title", ""), 200)
            when = entry_time(e)
            if not link or not title or (when and when < cutoff):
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


def main() -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(days=CONFIG["max_age_days"])
    data = {"generated": datetime.now(timezone.utc).isoformat(), "categories": {}, "errors": []}
    for name, cfg in CONFIG["categories"].items():
        items, errs = collect_category(name, cfg, cutoff)
        data["categories"][name] = {"label": cfg["label"], "items": items}
        data["errors"] += errs
        print(f"{name:9s} {len(items):3d} items, {len(errs)} feed errors")
    repos, errs = github_trending()
    data["categories"]["repos"] = {"label": "Trending Repos", "items": repos}
    data["errors"] += errs
    print(f"repos     {len(repos):3d} items, {len(errs)} errors")

    total = sum(len(c["items"]) for c in data["categories"].values())
    if total == 0:
        print("No items fetched at all; refusing to overwrite output.", file=sys.stderr)
        return 1

    OUT.mkdir(exist_ok=True)
    (OUT / "data.json").write_text(json.dumps(data, indent=1, ensure_ascii=False))
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    (OUT / "index.html").write_text(TEMPLATE.replace("/*__DATA__*/null", payload))
    print(f"Wrote {total} items to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
