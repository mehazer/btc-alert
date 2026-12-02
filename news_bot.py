"""Hourly crypto news intelligence runner."""
import json
import os
from datetime import datetime, timezone

import requests

import news_intelligence
import news_sources
import trending

HISTORY_DIR = "history"


def save_json(name, payload):
    os.makedirs(HISTORY_DIR, exist_ok=True)
    with open(os.path.join(HISTORY_DIR, name), "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


def append_json(name, record):
    os.makedirs(HISTORY_DIR, exist_ok=True)
    path = os.path.join(HISTORY_DIR, name)
    try:
        with open(path, "r", encoding="utf-8") as f:
            rows = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        rows = []
    rows.append(record)
    save_json(name, rows)


def _impact_icon(direction, tier):
    d = (direction or "Neutral").lower()
    t = (tier or "LOW").upper()
    if d.startswith("bull"):
        base = "🟢"
    elif d.startswith("bear"):
        base = "🔴"
    else:
        base = "🟡"
    if t == "HIGH":
        return base + "⚠️"
    return base


def _rank_headlines(intelligence):
    items = []
    seen = set()
    for category in intelligence.get("categories") or []:
        cat = category.get("category") or "General"
        for h in category.get("headlines") or []:
            title = " ".join(str(h.get("headline") or h.get("title") or "").split())
            if not title:
                continue
            key = title.lower()[:120]
            if key in seen:
                continue
            seen.add(key)
            direction = h.get("direction") or h.get("bias") or "Neutral"
            tier = (h.get("impact_tier") or h.get("impact") or "").upper()
            if tier not in {"HIGH", "MEDIUM", "LOW"}:
                if cat in ("Security & Hacks", "Regulation & Politics"):
                    tier = "HIGH"
                elif cat in ("Bitcoin & ETF", "Market & Macro", "Institutional & Exchanges"):
                    tier = "MEDIUM"
                else:
                    tier = "LOW"
            score = {"HIGH": 3, "MEDIUM": 2, "LOW": 1}.get(tier, 1)
            items.append({
                "title": title,
                "category": cat,
                "direction": direction,
                "tier": tier,
                "score": score,
                "impact_note": h.get("impact_note") or h.get("why") or f"Ranked under {cat}.",
            })
    for point in (intelligence.get("ai") or {}).get("key_points") or []:
        clean = " ".join(str(point).split())
        if not clean:
            continue
        key = clean.lower()[:120]
        if key in seen:
            continue
        seen.add(key)
        items.append({
            "title": clean,
            "category": "AI digest",
            "direction": (intelligence.get("ai") or {}).get("tone") or "Neutral",
            "tier": "MEDIUM",
            "score": 2,
            "impact_note": "From AI key points digest.",
        })
    items.sort(key=lambda x: (-x["score"], x["title"]))
    return items


def telegram_news_message(intelligence):
    """Impact-ranked Telegram news."""
    ai = intelligence.get("ai") or {}
    tone = ai.get("tone") or "Mixed"
    tone_icon = "🟢" if str(tone).lower().startswith("bull") else ("🔴" if str(tone).lower().startswith("bear") else "🟡")
    lines = [
        "📰 CRYPTO NEWS UPDATE",
        f"{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')} UTC · {intelligence.get('headline_count', 0)} headlines",
        "",
        f"{tone_icon} Market news tone: {tone}",
        f"🔵 {ai.get('summary', 'Read news with price, volume, OI and funding — not alone.')}",
        "",
        "📌 LAST 24H — top impact",
    ]
    ranked = _rank_headlines(intelligence)
    top = ranked[:5]
    if not top:
        lines.append("• No ranked headlines available this run.")
    for i, item in enumerate(top, 1):
        icon = _impact_icon(item["direction"], item["tier"])
        lines.append(f"{i}. {icon} [{item['tier']}] {item['title'][:160]}")
        lines.append(f"   {item['direction']} · {item['category']}")
        note = (item.get("impact_note") or "")[:140]
        if note:
            lines.append(f"   Why: {note}")
    stocktwits = intelligence.get("stocktwits") or {}
    if stocktwits.get("aggregate_score") is not None:
        lines.append("")
        lines.append(f"StockTwits live score: {stocktwits['aggregate_score']:+.1f} (social, not confirmation)")
    fred = intelligence.get("fred") or {}
    if fred.get("status") in {"ok", "partial"} and fred.get("series"):
        lines.append("")
        lines.append("Macro (FRED):")
        for series_id, row in list(fred["series"].items())[:4]:
            lines.append(f"• {series_id}: {row.get('value')} ({row.get('date')})")
    lines.append("")
    lines.append("📅 LAST 7D — top impact")
    weekly = intelligence.get("weekly_top") or intelligence.get("last_7d") or []
    if weekly:
        for i, item in enumerate(weekly[:5], 1):
            title = item.get("title") or item.get("headline") or str(item)
            lines.append(f"{i}. {title[:180]}")
    else:
        lines.append("• Weekly digest not built this hour — 24h list is authoritative.")
    lines.append("")
    lines.append("Note: Impact tiers are interpretive, not guarantees.")
    return "\n".join(lines)[:3900]


def send_telegram_news(intelligence):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("Telegram news notification skipped: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID is not configured")
        return False
    message = telegram_news_message(intelligence)
    line = trending.format_line(trending.fetch_trending())
    if line:
        room = 4000 - len(line) - 2
        if room > 0:
            message = message[:room].rstrip()
        message = f"{message}\n\n{line}"
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    response = requests.post(
        url,
        json={"chat_id": chat_id, "text": message, "disable_web_page_preview": True},
        timeout=20,
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram API rejected message: {payload}")
    print("Telegram news notification sent")
    return True


def main():
    print("News bot", datetime.now(timezone.utc).isoformat())
    headlines = news_sources.fetch_all_headlines()
    sources = news_sources.list_all_sources()
    ranked = news_intelligence.enrich_and_rank(headlines)
    intelligence = news_intelligence.build_intelligence(headlines, sources, ranked=ranked)

    stocktwits = {"status": "unavailable"}
    try:
        import stocktwits_sentiment
        stocktwits = stocktwits_sentiment.fetch_multi(["BTC", "ETH", "SOL"], limit=20)
    except Exception as exc:
        print(f"StockTwits failed: {type(exc).__name__}: {exc}")
        stocktwits = {"status": "unavailable", "error": f"{type(exc).__name__}: {exc}"}

    fred = {"status": "unavailable"}
    try:
        import fred_macro
        fred = fred_macro.collect()
    except Exception as exc:
        print(f"FRED failed: {type(exc).__name__}: {exc}")
        fred = {"status": "unavailable", "error": f"{type(exc).__name__}: {exc}"}

    intelligence["stocktwits"] = stocktwits
    intelligence["fred"] = fred

    snapshot = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "sources": sources,
        "headline_count": intelligence["headline_count"],
        "headlines": ranked,
        "categories": intelligence["categories"],
        "ai": intelligence["ai"],
        "quality": intelligence.get("quality", {}),
        "stocktwits": stocktwits,
        "fred": fred,
        "method": intelligence["method"] + "; StockTwits live social + optional FRED macro",
    }
    save_json("latest_news.json", snapshot)
    save_json("latest_stocktwits.json", stocktwits)
    save_json("latest_fred.json", fred)
    try:
        # Google Trends is optional. Import lazily so removing/disabling this
        # enrichment source cannot prevent the core news pipeline from running.
        import google_trends
        trends = google_trends.collect_daily()
    except ImportError as exc:
        print(f"Google Trends unavailable (optional dependency/module): {exc}")
        trends = {"status": "unavailable", "reason": "google_trends module is not installed"}
    except Exception as exc:
        print(f"Google Trends failed: {type(exc).__name__}: {exc}")
        trends = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
    append_json("news_runs.json", {
        "run_id": datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
        "updated_at": snapshot["updated_at"],
        "raw_headlines": len(headlines),
        "unique_headlines": intelligence["headline_count"],
        "source_count": len(sources),
        "category_count": len(intelligence["categories"]),
        "ai_status": intelligence["ai"].get("status"),
        "trends_status": trends.get("status"),
        "stocktwits_status": stocktwits.get("status"),
        "stocktwits_score": stocktwits.get("aggregate_score"),
        "fred_status": fred.get("status"),
    })
    try:
        send_telegram_news(intelligence)
    except Exception as exc:
        print(f"Telegram news notification failed (history still saved): {type(exc).__name__}: {exc}")
    print(f"{len(headlines)} raw headlines -> {intelligence['headline_count']} ranked unique headlines")
    print(f"AI news interpretation: {intelligence['ai'].get('status')} ({intelligence['ai'].get('tone', 'n/a')})")
    print(f"StockTwits: {stocktwits.get('status')} score={stocktwits.get('aggregate_score')}")
    print(f"FRED: {fred.get('status')}")
    print("Done.")


if __name__ == "__main__":
    main()
