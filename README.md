# ⚡ Tech Pulse

A bot and serverless function that collect the latest news on **AI development, security breaches, jobs, company fraud and trending tech**
and publish it as a dashboard (`docs/index.html`). No server to manage or API keys required.

## How it works

- `bot/feeds.json` – all sources (RSS feeds, Google News queries, GitHub search). Edit to add or remove sources.
- `bot/fetch_news.py` – refreshes the saved news snapshot and writes `docs/data.json` and `docs/index.html`.
- `netlify/functions/news.mjs` – fetches news and live market data when the dashboard loads on Netlify.
- `bot/template.html` – the one-page dashboard (search, category filter, "Critical only", light/dark).
- `.github/workflows/update.yml` – re-runs the bot every 3 hours and commits the result.

## Run locally

```bash
pip install -r requirements.txt
python bot/fetch_news.py
npm install
npx netlify-cli dev                  # open http://localhost:8888
```

The Netlify Function refreshes all news sources on page load (with a short shared cache to limit upstream requests). The saved snapshot is shown if live fetching fails. A plain static server or GitHub Pages cannot run the function and will show the latest committed snapshot instead.

The market section shows the top three NSE daily gainers and losers, USD/INR, and a 24K gold spot equivalent in INR per 10g. The gold conversion excludes Indian duties, GST, and local premiums; it is not a retail quote or personal portfolio P&L.

## Publish free on GitHub Pages

1. Push this repo to GitHub.
2. Settings → Pages → Source: **Deploy from a branch** → branch `main`, folder `/docs`.
3. Settings → Actions → General → Workflow permissions: **Read and write**.
4. Actions tab → "Update Tech Pulse" → Run workflow. Your page goes live at `https://<user>.github.io/<repo>/`.

## Publish on Netlify

Netlify uses `netlify.toml` to publish `docs/` and deploy the news function. The dashboard opens at the site root and refreshes news on load. The scheduled GitHub Action continues updating the static snapshot for GitHub Pages and as a fallback.

## Customise

- Change the schedule in the workflow `cron`.
- Tune `CRITICAL_RE` / `FRAUD_RE` in `fetch_news.py` to change what gets flagged.
- Change `max_age_days` and `max_items_per_category` in `feeds.json`.
- The bot logs failed feeds and counts them in the page footer. If every news feed fails, it exits without replacing the published snapshot.
# techpluse
