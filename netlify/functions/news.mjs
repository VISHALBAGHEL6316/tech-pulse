import Parser from "rss-parser";
import config from "../../bot/feeds.json" with { type: "json" };

const USER_AGENT = "TechPulseBot/1.0 (+https://github.com/)";
const parser = new Parser();
const criticalPattern =
  /zero[- ]day|actively exploited|ransomware|data breach|breached|critical (?:flaw|vulnerability)|remote code execution|\bRCE\b|supply[- ]chain attack|CVE-\d{4}-\d+|leaked|exposed/i;
const fraudPattern = /fraud|ponzi|scam|embezzl|insider trading|misled investors|charged|indict|SEC charges/i;

function clean(value, limit = 260) {
  const text = String(value ?? "")
    .replace(/<[^>]+>/g, " ")
    .replace(/&nbsp;|&#160;/gi, " ")
    .replace(/&amp;/gi, "&")
    .replace(/&lt;/gi, "<")
    .replace(/&gt;/gi, ">")
    .replace(/&quot;/gi, '"')
    .replace(/&#39;|&apos;/gi, "'")
    .replace(/\s+/g, " ")
    .trim();
  return text.length <= limit ? text : `${text.slice(0, limit - 1).replace(/\s+\S*$/, "")}…`;
}

async function fetchText(url, headers = {}) {
  const response = await fetch(url, {
    headers: { "User-Agent": USER_AGENT, ...headers },
    signal: AbortSignal.timeout(8000),
  });
  if (!response.ok) {
    throw new Error(`HTTP ${response.status} ${response.statusText}`.trim());
  }
  return response.text();
}

async function fetchFeed(url) {
  try {
    const parsed = await parser.parseString(await fetchText(url));
    if (!Array.isArray(parsed.items)) {
      throw new Error("Response was not a readable RSS or Atom feed");
    }
    return {
      url,
      source: clean(parsed.title || new URL(url).hostname, 60),
      entries: parsed.items,
      error: null,
    };
  } catch (error) {
    return { url, source: "", entries: [], error: String(error) };
  }
}

function collectCategory(name, category, results, now) {
  const items = [];
  const errors = [];
  const seen = new Set();
  const cutoff = now.getTime() - config.max_age_days * 24 * 60 * 60 * 1000;

  for (const url of category.feeds) {
    const result = results.get(url);
    if (result.error) {
      errors.push(`${url}: ${result.error}`);
      continue;
    }

    for (const entry of result.entries) {
      let title = clean(entry.title, 200);
      if (!entry.link || !title) continue;

      const parsedTime = Date.parse(entry.isoDate || entry.pubDate || "");
      if (Number.isFinite(parsedTime) && (parsedTime < cutoff || parsedTime > now.getTime())) continue;

      const key = title.toLowerCase().replace(/\W+/g, "").slice(0, 80);
      if (seen.has(key)) continue;
      seen.add(key);

      let source = result.source;
      if (url.includes("news.google.com") && title.includes(" - ")) {
        const split = title.lastIndexOf(" - ");
        source = title.slice(split + 3);
        title = title.slice(0, split);
      }

      const summary = clean(entry.contentSnippet || entry.content || entry.summary || "");
      const text = `${title} ${summary}`;
      const itemTime = Number.isFinite(parsedTime) ? new Date(parsedTime) : now;
      items.push({
        title,
        url: entry.link,
        source,
        time: itemTime.toISOString(),
        summary,
        flag: name === "security" && criticalPattern.test(text)
          ? "critical"
          : name === "fraud" && fraudPattern.test(text)
            ? "fraud"
            : null,
      });
    }
  }

  items.sort((a, b) => b.time.localeCompare(a.time));
  return { label: category.label, items: items.slice(0, config.max_items_per_category) };
}

async function fetchTrendingRepos() {
  const options = config.github_trending;
  const since = new Date(Date.now() - options.days * 24 * 60 * 60 * 1000)
    .toISOString()
    .slice(0, 10);
  const headers = { Accept: "application/vnd.github+json" };
  if (process.env.GITHUB_TOKEN) {
    headers.Authorization = `Bearer ${process.env.GITHUB_TOKEN}`;
  }

  const repos = [];
  const seen = new Set();
  const errors = [];
  const results = await Promise.all(options.queries.map(async (query) => {
    const params = new URLSearchParams({
      q: `${query} created:>${since}`,
      sort: "stars",
      order: "desc",
      per_page: String(options.per_query),
    });
    try {
      const data = JSON.parse(await fetchText(
        `https://api.github.com/search/repositories?${params}`,
        headers,
      ));
      return { query, items: data.items || [], error: null };
    } catch (error) {
      return { query, items: [], error: String(error) };
    }
  }));

  for (const result of results) {
    if (result.error) {
      errors.push(`github ${result.query}: ${result.error}`);
      continue;
    }
    for (const repo of result.items) {
      if (seen.has(repo.full_name)) continue;
      seen.add(repo.full_name);
      repos.push({
        title: repo.full_name,
        url: repo.html_url,
        source: `★ ${repo.stargazers_count.toLocaleString()}${repo.language ? ` · ${repo.language}` : ""}`,
        time: repo.created_at,
        summary: clean(repo.description, 200),
        flag: null,
      });
    }
  }

  repos.sort((a, b) => {
    const starsA = Number(a.source.match(/[\d,]+/)?.[0].replaceAll(",", "") || 0);
    const starsB = Number(b.source.match(/[\d,]+/)?.[0].replaceAll(",", "") || 0);
    return starsB - starsA;
  });
  return { category: { label: "Trending Repos", items: repos }, errors };
}

async function fetchMarketMovers(index, gainers, now) {
  const url = `https://www.nseindia.com/api/live-analysis-variations?index=${index}`;
  const data = JSON.parse(await fetchText(url, {
    Accept: "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    Referer: "https://www.nseindia.com/market-data/top-gainers-loosers",
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
  }));
  const quotes = (data.allSec?.data || [])
    .map((quote) => ({
      symbol: quote.symbol,
      price: Number(quote.ltp),
      change: Number(quote.perChange),
    }))
    .filter((quote) => quote.symbol && Number.isFinite(quote.price) && Number.isFinite(quote.change))
    .filter((quote) => gainers ? quote.change > 0 : quote.change < 0)
    .sort((a, b) => gainers ? b.change - a.change : a.change - b.change)
    .slice(0, 3);

  if (!quotes.length) throw new Error("No current equity quotes were returned");

  return quotes.map((quote) => ({
    title: quote.symbol,
    url: `https://www.nseindia.com/get-quotes/equity?symbol=${encodeURIComponent(quote.symbol)}`,
    source: `${quote.change >= 0 ? "+" : ""}${quote.change.toFixed(2)}% · ₹${quote.price.toLocaleString("en-IN", { maximumFractionDigits: 2 })}`,
    time: now.toISOString(),
    summary: "Daily price change on NSE",
    flag: null,
  }));
}

async function fetchMarketData(now) {
  const categories = {
    market_gainers: {
      label: "Top Indian Gainers",
      items: [],
      emptyMessage: "Live NSE data is unavailable.",
    },
    market_losers: {
      label: "Top Indian Losers",
      items: [],
      emptyMessage: "Live NSE data is unavailable.",
    },
    market_prices: {
      label: "Gold & Currency",
      items: [],
      emptyMessage: "Live price data is unavailable.",
    },
  };
  const errors = [];
  const [gainers, losers, goldResult, fxResult] = await Promise.all([
    fetchMarketMovers("gainers", true, now)
      .then((items) => ({ items, error: null }))
      .catch((error) => ({ items: [], error: `market gainers: ${String(error)}` })),
    fetchMarketMovers("loosers", false, now)
      .then((items) => ({ items, error: null }))
      .catch((error) => ({ items: [], error: `market losers: ${String(error)}` })),
    fetchText("https://api.gold-api.com/price/XAU")
      .then((body) => ({ value: JSON.parse(body), error: null }))
      .catch((error) => ({ value: null, error: `gold price: ${String(error)}` })),
    fetchText("https://query1.finance.yahoo.com/v8/finance/chart/USDINR=X?range=1d&interval=1m")
      .then((body) => ({ value: JSON.parse(body).chart.result[0], error: null }))
      .catch((error) => ({ value: null, error: `USD/INR: ${String(error)}` })),
  ]);
  categories.market_gainers.items = gainers.items;
  categories.market_losers.items = losers.items;
  if (gainers.error) errors.push(gainers.error);
  if (losers.error) errors.push(losers.error);
  if (goldResult.error) errors.push(goldResult.error);
  if (fxResult.error) errors.push(fxResult.error);

  const gold = goldResult.value;
  const fx = fxResult.value;
  let usdInr = null;
  let fxTime = null;
  if (fx) {
    usdInr = Number(fx.meta?.regularMarketPrice);
    fxTime = Number(fx.meta?.regularMarketTime) * 1000;
    if (!Number.isFinite(usdInr) || usdInr <= 0 || !Number.isFinite(fxTime)) {
      errors.push("USD/INR: invalid quote data");
      usdInr = null;
    }
  }
  if (gold && usdInr !== null) {
    const goldUsd = Number(gold.price);
    const goldTime = Date.parse(gold.updatedAt);
    if (Number.isFinite(goldUsd) && goldUsd > 0 && Number.isFinite(goldTime)) {
      categories.market_prices.items.push({
        title: "24K Gold (₹/10g)",
        url: "https://api.gold-api.com/price/XAU",
        source: `₹${(goldUsd * usdInr * 10 / 31.1034768).toLocaleString("en-IN", { maximumFractionDigits: 0 })} / 10g`,
        time: new Date(goldTime).toISOString(),
        summary: "Global spot equivalent; excludes Indian duties, GST, and local premiums.",
        flag: null,
      });
    } else {
      errors.push("gold and USD/INR: invalid quote data");
    }
  }
  if (usdInr !== null) {
    categories.market_prices.items.push({
      title: "USD/INR",
      url: "https://finance.yahoo.com/quote/USDINR=X/",
      source: `₹${usdInr.toLocaleString("en-IN", { maximumFractionDigits: 2 })} per US$1`,
      time: new Date(fxTime).toISOString(),
      summary: "Latest USD to Indian rupee quote.",
      flag: null,
    });
  }

  return { categories, errors };
}

export default async function handler() {
  const now = new Date();
  const feeds = [...new Set(Object.values(config.categories).flatMap(({ feeds }) => feeds))];
  const results = await Promise.all(feeds.map(fetchFeed));
  const feedResults = new Map(results.map((result) => [result.url, result]));
  const categories = {};
  const errors = [];
  let successfulFeeds = 0;

  for (const [name, category] of Object.entries(config.categories)) {
    categories[name] = collectCategory(name, category, feedResults, now);
    const categoryErrors = category.feeds.filter((url) => feedResults.get(url).error);
    successfulFeeds += category.feeds.length - categoryErrors.length;
    errors.push(...categoryErrors.map((url) => `${url}: ${feedResults.get(url).error}`));
  }

  if (successfulFeeds === 0) {
    return Response.json(
      { error: "No RSS or Atom feeds could be read" },
      { status: 503 },
    );
  }

  const [{ category: repos, errors: repoErrors }, markets] = await Promise.all([
    fetchTrendingRepos(),
    fetchMarketData(now),
  ]);
  categories.repos = repos;
  errors.push(...repoErrors);
  Object.assign(categories, markets.categories);
  errors.push(...markets.errors);

  if (Object.values(categories).every(({ items }) => items.length === 0)) {
    return Response.json({ error: "No news items were fetched" }, { status: 503 });
  }

  return Response.json(
    { generated: new Date().toISOString(), categories, errors },
    {
      headers: {
        "Netlify-CDN-Cache-Control": "public, durable, max-age=60, stale-while-revalidate=300",
      },
    },
  );
}
