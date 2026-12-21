# ⚡ Tech Pulse

A bot that collects the latest news on **AI development, security breaches, jobs, company fraud and trending tech**
and publishes it as a single static page (`docs/index.html`). No server, no API keys.

## How it works

- `bot/feeds.json` – all sources (RSS feeds, Google News queries, GitHub search). Edit to add or remove sources.
- `bot/fetch_news.py` – fetches feeds in parallel, de-duplicates, flags critical security items and fraud cases, writes `docs/data.json` and `docs/index.html`.
- `bot/template.html` – the one-page dashboard (search, category filter, "Critical only", light/dark).
- `.github/workflows/update.yml` – re-runs the bot every 3 hours and commits the result.

## Run locally

```bash
pip install -r requirements.txt
python bot/fetch_news.py
python -m http.server -d docs 8000   # open http://localhost:8000
```

## Publish free on GitHub Pages

1. Push this repo to GitHub.
2. Settings → Pages → Source: **Deploy from a branch** → branch `main`, folder `/docs`.
3. Settings → Actions → General → Workflow permissions: **Read and write**.
4. Actions tab → "Update Tech Pulse" → Run workflow. Your page goes live at `https://<user>.github.io/<repo>/`.

## Publish on Netlify

Netlify uses `netlify.toml` to publish `docs/`, so the dashboard opens at the site root. No build command is needed: the generated files are already committed to the repository.

## Customise

- Change the schedule in the workflow `cron`.
- Tune `CRITICAL_RE` / `FRAUD_RE` in `fetch_news.py` to change what gets flagged.
- Change `max_age_days` and `max_items_per_category` in `feeds.json`.
- The bot logs failed feeds and counts them in the page footer. If every news feed fails, it exits without replacing the published snapshot.
# techpluse
