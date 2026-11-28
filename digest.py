"""
digest.py - daily plain-English summary of the alert bot's data, posted to Telegram.

Reads pool_prices.csv, spreads.csv and alerts.csv (written by alert_bot.py),
works out the key numbers for the last N hours, and posts a short digest.

  * No API key      -> a clear template summary (free).
  * ANTHROPIC_API_KEY set in .env -> Claude writes the summary from the same
    numbers (costs a fraction of a cent per digest on a small model).

Read-only: never trades, never needs a wallet key.

Usage (inside C:\\FlashLoanBot\\alert_bot):
    py digest.py --dry-run          print the digest, don't post it
    py digest.py                    post the last 24 hours to Telegram
    py digest.py --hours 12         a different window
"""

import argparse
import json
import os
import sys
from datetime import timedelta
from pathlib import Path

import pandas as pd
import requests
from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
load_dotenv(HERE / ".env")

TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TG_CHAT = os.getenv("TELEGRAM_CHAT_ID", "").strip()
AI_KEY = os.getenv("ANTHROPIC_API_KEY", "").strip()
AI_MODEL = os.getenv("DIGEST_MODEL", "claude-haiku-5-5").strip()
BRAND = os.getenv("BRAND_NAME", "Base Watch Labs").strip()
IST = "Asia/Kolkata"


def load(name: str) -> pd.DataFrame:
    path = HERE / name
    if not path.exists():
        return pd.DataFrame()
    df = pd.read_csv(path)
    if not df.empty:
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    return df


def ist(ts) -> str:
    return ts.tz_convert(IST).strftime("%d %b %H:%M IST")


def collect_facts(hours: float, end=None) -> dict:
    prices, spreads, alerts = load("pool_prices.csv"), load("spreads.csv"), load("alerts.csv")
    if spreads.empty or prices.empty:
        sys.exit("No data yet. Run alert_bot.py first.")

    now = pd.Timestamp.now(tz="UTC") if end is None else pd.Timestamp(end, tz="UTC")
    start = now - timedelta(hours=hours)
    s = spreads[(spreads.timestamp > start) & (spreads.timestamp <= now)]
    p = prices[(prices.timestamp > start) & (prices.timestamp <= now)]
    a = alerts[(alerts.timestamp > start) & (alerts.timestamp <= now)] if not alerts.empty else alerts

    latest = spreads.timestamp.max()
    facts = {
        "window": f"{ist(start)} to {ist(now)} ({hours:g} h)",
        "latest_data": ist(latest),
        "bot_stale_minutes": round((now - latest).total_seconds() / 60),
        "alerts_sent": int(len(a)),
        "pairs": [],
    }
    if s.empty:
        return facts

    first_block, last_block = int(s.block.min()), int(s.block.max())
    facts["blocks_covered"] = last_block - first_block
    facts["data_covers_hours"] = round((s.timestamp.max() - s.timestamp.min()).total_seconds() / 3600, 1)

    for pair, g in s.groupby("pair"):
        net = g.net_bps
        best = g.loc[net.idxmax()]
        route = g.groupby(["buy_pool", "sell_pool"]).size().idxmax()
        pp = p[p.pair == pair]
        move = None
        if not pp.empty:
            # median price across pools at the first and last scan of the window
            t0, t1 = pp.timestamp.min(), pp.timestamp.max()
            p0 = pp[pp.timestamp == t0].price.median()
            p1 = pp[pp.timestamp == t1].price.median()
            move = {"start": round(float(p0), 2), "end": round(float(p1), 2),
                    "change_pct": round((p1 / p0 - 1) * 100, 2)}
        # busiest hour = highest average gap after fees
        hourly = g.set_index("timestamp").net_bps.resample("1h").mean().dropna()
        peak_hour = ist(hourly.idxmax()) if not hourly.empty else None
        facts["pairs"].append({
            "pair": pair,
            "scans": int(len(g)),
            "positive_after_fees_pct": round(float((net > 0).mean() * 100), 2),
            "median_gap_after_fees_bps": round(float(net.median()), 2),
            "best_gap_after_fees_bps": round(float(best.net_bps), 2),
            "best_gap_time": ist(best.timestamp),
            "best_route": f"buy {best.buy_pool} -> sell {best.sell_pool}",
            "most_common_route": f"{route[0]} -> {route[1]}",
            "liveliest_hour": peak_hour,
            "price_move": move,
            "best_gap_usd_on_10k": round(float(best.net_bps), 2),  # 1 bp of $10k = $1
        })
    return facts


def template_digest(f: dict) -> str:
    lines = [f"<b>{BRAND} daily digest</b>", f"{f['window']}"]
    cov = f.get("data_covers_hours")
    if cov is not None and cov < 0.9 * float(f["window"].split("(")[1].split(" h")[0]):
        lines.append(f"(The monitor ran for about {cov:g} h of this window.)")
    lines.append("")
    if f["bot_stale_minutes"] > 30:
        lines.append(f"Note: the monitor's latest data is from {f['latest_data']}, so it may be stopped.\n")
    if not f["pairs"]:
        lines.append("No scans in this window.")
        return "\n".join(lines)
    for x in f["pairs"]:
        mv = x["price_move"]
        move = f"{mv['change_pct']:+.2f}% ({mv['start']:,} to {mv['end']:,})" if mv else "n/a"
        lines += [
            f"<b>{x['pair']}</b>: price {move}",
            f"Pools were mispriced beyond their fees in {x['positive_after_fees_pct']}% of {x['scans']:,} scans "
            f"(typical gap {x['median_gap_after_fees_bps']} bps).",
            (f"Best gap: {x['best_gap_after_fees_bps']} bps at {x['best_gap_time']} ({x['best_route']}), "
             f"worth about {x['best_gap_usd_on_10k']} USD on a 10k USD trade, before price impact, gas and loan fees."
             if x['best_gap_after_fees_bps'] > 0 else
             f"No gap beat the pool fees; the closest was {x['best_gap_after_fees_bps']} bps."),
            "",
        ]
    lines.append(f"Alerts sent: {f['alerts_sent']}. Blocks covered: {f.get('blocks_covered', 0):,}.")
    lines.append("<i>Mid-price signals from same-block reads. Not trading advice.</i>")
    return "\n".join(lines)


def ai_digest(f: dict) -> str:
    prompt = (
        "You write a short daily Telegram digest for a Base (Ethereum L2) DEX price monitor run by "
        f"{BRAND}. Use ONLY the numbers in the JSON below; never invent figures. Plain English for "
        "crypto-curious readers. Max 900 characters. Start with one headline sentence about the most "
        "interesting thing. Then 2-4 short lines, one per pair. Mention if the monitor looks stopped "
        "(bot_stale_minutes > 30). No hype, no predictions, no advice. Telegram HTML only: <b> and <i>. "
        "End with: <i>Mid-price signals from same-block reads. Not trading advice.</i>\n\n"
        + json.dumps(f, indent=1)
    )
    r = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={"x-api-key": AI_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"},
        json={"model": AI_MODEL, "max_tokens": 600, "messages": [{"role": "user", "content": prompt}]},
        timeout=60,
    )
    if r.status_code != 200:
        raise RuntimeError(f"AI request failed ({r.status_code}): {r.text[:200]}")
    text = "".join(b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text").strip()
    if not text:
        raise RuntimeError("AI returned no text")
    return f"<b>{BRAND} daily digest</b>\n{text}"


def send_telegram(text: str) -> bool:
    if not TG_TOKEN or not TG_CHAT:
        print("[telegram not configured]")
        return False
    r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                      data={"chat_id": TG_CHAT, "text": text, "parse_mode": "HTML",
                            "disable_web_page_preview": "true"}, timeout=15)
    if r.status_code != 200:
        print(f"[telegram error {r.status_code}] {r.text[:200]}")
        return False
    return True


def main():
    ap = argparse.ArgumentParser(description="Daily plain-English digest of the monitor's data")
    ap.add_argument("--hours", type=float, default=24, help="window length in hours (default 24)")
    ap.add_argument("--dry-run", action="store_true", help="print only, don't post")
    ap.add_argument("--end", help="window end in UTC, e.g. 2026-11-27T06:00 (for testing)")
    ap.add_argument("--no-ai", action="store_true", help="use the template even if an API key is set")
    args = ap.parse_args()

    facts = collect_facts(args.hours, args.end)
    if AI_KEY and not args.no_ai:
        try:
            text, mode = ai_digest(facts), f"AI ({AI_MODEL})"
        except Exception as e:
            print(f"[AI failed, using template] {e}")
            text, mode = template_digest(facts), "template"
    else:
        text, mode = template_digest(facts), "template"

    print(f"--- digest ({mode}) ---\n{text}\n----------------------")
    if not args.dry_run:
        print("Telegram:", "SENT" if send_telegram(text) else "NOT SENT")


if __name__ == "__main__":
    main()
