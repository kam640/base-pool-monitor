"""
dashboard.py - live dashboard for alert_bot.py data.

Run (Windows Command Prompt, inside C:\\FlashLoanBot\\alert_bot):
    py -m streamlit run dashboard.py
Then open http://localhost:8501 in your browser.
"""

import time
from pathlib import Path

import pandas as pd
import streamlit as st

HERE = Path(__file__).resolve().parent

st.set_page_config(page_title="Base Pool Monitor", layout="wide")
st.title("Base Pool Price Monitor")
st.caption(
    "Read-only data from Base mainnet pools, read at the same block. "
    "Spreads are mid-price gaps minus pool swap fees. They are NOT executable "
    "profit: price impact, gas and flash-loan fees are excluded."
)


def load(name: str) -> pd.DataFrame:
    path = HERE / name
    if not path.exists():
        return pd.DataFrame()
    df = pd.read_csv(path)
    if not df.empty:
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    return df


prices = load("pool_prices.csv")
spreads = load("spreads.csv")
alerts = load("alerts.csv")

if prices.empty:
    st.warning("No data yet. Start the bot first:  py alert_bot.py")
    st.stop()

hours = st.sidebar.slider("Hours of history", 1, 72, 6)
pair = st.sidebar.selectbox("Pair", sorted(prices["pair"].unique()))
auto = st.sidebar.checkbox("Auto-refresh every 15 s", value=True)

cutoff = pd.Timestamp.now(tz="UTC") - pd.Timedelta(hours=hours)
p = prices[(prices["pair"] == pair) & (prices["timestamp"] >= cutoff)]
s = spreads[(spreads["pair"] == pair) & (spreads["timestamp"] >= cutoff)] if not spreads.empty else spreads
a = alerts[alerts["timestamp"] >= cutoff] if not alerts.empty else alerts

last_ts = prices["timestamp"].max()
age = (pd.Timestamp.now(tz="UTC") - last_ts).total_seconds()

c1, c2, c3, c4 = st.columns(4)
c1.metric("Latest block", f"{int(prices['block'].max()):,}")
c2.metric("Pools monitored", prices["pool"].nunique())
c3.metric("Data age", f"{age:.0f} s", delta="stale" if age > 60 else "fresh",
          delta_color="inverse" if age > 60 else "normal")
c4.metric(f"Alerts (last {hours} h)", len(a))

st.subheader(f"Latest prices: {pair}")
latest = p.sort_values("timestamp").groupby("pool").tail(1)[["pool", "price", "fee_bps", "block"]]
st.dataframe(latest.sort_values("price"), hide_index=True, use_container_width=True)

st.subheader("Price by pool")
if not p.empty:
    st.line_chart(p.pivot_table(index="timestamp", columns="pool", values="price"))

st.subheader("Best gap between pools (bps)")
if not s.empty:
    st.line_chart(s.set_index("timestamp")[["gross_bps", "net_bps"]])
    st.caption(f"Net gap was positive in {(s['net_bps'] > 0).mean():.1%} of scans in this window.")

st.subheader("Alerts")
if a.empty:
    st.write("No alerts in this window.")
else:
    st.dataframe(a.sort_values("timestamp", ascending=False), hide_index=True, use_container_width=True)

if auto:
    time.sleep(15)
    st.rerun()
