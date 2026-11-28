# Base Pool Price Monitor

Built by **Base Watch Labs** · [@BaseWatchLabs](https://x.com/BaseWatchLabs) · Live alerts: [t.me/base_pool_alerts_kamil](https://t.me/base_pool_alerts_kamil)

A read-only bot that watches liquidity pools on **Base mainnet** (Uniswap V3, Aerodrome Slipstream, PancakeSwap V3). It reads every pool at the **same block** and posts a **Telegram alert** when the price gap between pools, after swap fees, crosses a threshold. A **live dashboard** shows prices, spreads and alert history.

- Never signs transactions and never needs a private key
- Validates every pool on-chain at startup: right chain, real contract, correct tokens (catches USDC vs USDbC mix-ups)
- All prices for a scan are read at one pinned block, so the comparison is consistent
- Parallel RPC reads, a cooldown so alerts don't spam, and automatic back-off on RPC errors
- CSV history (`pool_prices.csv`, `spreads.csv`, `alerts.csv`) for analysis

> An alert is a **mid-price signal**, not executable profit. It leaves out price impact, gas and flash-loan fees.

## First results: one night on Base (27 Nov 2026)

![Overnight price gaps](overnight_gaps.png)

The bot ran from 01:26 to 11:35 IST (about 10 hours) across 7 pools: Uniswap V3 at 0.01%, 0.05% and 0.30%, and Aerodrome Slipstream. It made 14,150 same-block comparisons and sent 34 Telegram alerts.

| | WETH/USDC | cbBTC/USDC |
|---|---|---|
| Scans where the gap after pool fees was positive | 1.99% | 0.04% |
| Typical (median) gap after fees | −1.92 bps | −8.50 bps |
| Best gap after fees | +7.26 bps | +12.75 bps |

**What it means:** most of the time pools sit within their fees of each other. The best WETH gap was worth about $7 on $10,000, and a 5 bps flash-loan fee leaves about $2 of that before price impact and gas. The chain advanced about 182,000 blocks over the run while the bot polled roughly every 26th block, so gaps that last only a block or two are invisible to polling. Catching those needs block-by-block streaming.

## Files

| File | Purpose |
|---|---|
| `alert_bot.py` | The monitor and Telegram alerts |
| `dashboard.py` | Streamlit dashboard reading the CSV history |
| `find_pools.py` | Finds real pool addresses on-chain and writes `pools.json` |
| `digest.py` | Daily plain-English digest of the data, posted to Telegram (free template, or AI-written with an API key) |
| `pools.example.json` | Template list of pools (if you'd rather fill it in by hand) |
| `env.example.txt` | Template settings file |

## Setup (Windows Command Prompt)

**1. Get the code:** download this repo (Code → Download ZIP), unzip it, and open Command Prompt in that folder.

**2. Install the libraries:**

```
py -m pip install web3 requests pandas python-dotenv streamlit
```

**3. Create your settings and pool list:**

```
copy env.example.txt .env
py find_pools.py
```

`find_pools.py` gets the Uniswap V3 and Aerodrome Slipstream factory addresses from their quoter contracts. It then looks up the real pools for each fee tier on-chain, keeps those holding at least $50,000 of USDC, and writes `pools.json`. No addresses are typed in by hand.

**4. Test one scan** (Telegram not needed yet):

```
py alert_bot.py --once
```

Expected output:

```
Connecting to https://mainnet.base.org ...
Connected to Base mainnet. Latest block 2xxxxxxx.
Validating pools:
  OK  WETH/USDC    Uniswap V3 0.05%             fee 0.050%  0x...
  OK  WETH/USDC    Aerodrome Slipstream         fee 0.0xx%  0x...
  block 2xxxxxxx WETH/USDC    gross    1.84 bps  net   -6.16 bps  buy ... -> sell ...
```

A negative net gap is normal. Most of the time pools stay within their fees of each other.

**5. Connect Telegram:**

1. In Telegram, message **@BotFather**, send `/newbot`, and follow the prompts. Copy the token it gives you.
2. Create a **public channel** (e.g. `@base_pool_alerts_yourname`) and add your bot as an **administrator**.
3. In `.env` (`notepad .env`), set `TELEGRAM_BOT_TOKEN=` to the token and `TELEGRAM_CHAT_ID=@your_channel_name`.
4. Test it:

```
py alert_bot.py --test-telegram
```

Expected output: `Telegram test: SENT`, and the message appears in your channel.

**6. Run it continuously:**

```
py alert_bot.py
```

**7. Open the dashboard** (in a second Command Prompt window, in the same folder):

```
py -m streamlit run dashboard.py
```

Your browser opens at http://localhost:8501.

## Daily digest (AI optional)

`digest.py` reads the last 24 hours of data and posts a short plain-English summary to your Telegram channel: price moves, how often pools were mispriced after fees, the best gap, alerts sent, and whether the monitor was stopped for part of the day.

```
py digest.py --dry-run
py digest.py
```

The first command only prints the digest. The second posts it.

- **Free mode (default):** a built-in template.
- **AI mode:** add `ANTHROPIC_API_KEY=` to `.env` and Claude writes the digest from the same numbers. It is told to use only the measured figures.

To post it every morning at 9:00 on Windows:

```
schtasks /create /tn "BaseWatchDigest" /tr "py C:\path\to\digest.py" /sc daily /st 09:00
```

## Settings (`.env`)

| Setting | Default | Meaning |
|---|---|---|
| `ALERT_THRESHOLD_BPS` | `0` | Alert when the gap after fees is at least this many bps (1 bp = 0.01%) |
| `POLL_SECONDS` | `4` | How often to check for a new block |
| `COOLDOWN_SECONDS` | `300` | Minimum time between alerts for the same pair |

If you get no alerts for a few hours, try `ALERT_THRESHOLD_BPS=-2` so you can see the alert flow working. If alerts are too noisy, raise the threshold.

## Troubleshooting

| Problem | Fix |
|---|---|
| `cannot connect to RPC` | Check your internet connection. The public RPC is sometimes rate-limited, so try again or use a free RPC key from Alchemy or Infura in `BASE_RPC_URL`. |
| `has no contract code` | The address is wrong or isn't on Base mainnet. |
| `holds X/Y, but is listed under ...` | The pool is for different tokens (often USDbC rather than USDC). |
| `does not look like a V3-style pool` | It's a V2/classic pool, which this version doesn't support. |
| `telegram error 400 chat not found` | The bot isn't an admin of the channel, or the chat ID is missing its `@`. |
| `telegram error 401` | The token is wrong. Copy it again from @BotFather. |
| `'streamlit' is not recognized` | Use `py -m streamlit run dashboard.py`. |
| Repeated `[error] ... 429` | Rate limited. Set `POLL_SECONDS=8` or use your own RPC key. |

## Status

Tested on Base mainnet: it ran continuously overnight on 27 Nov 2026 (results above). Read-only, provided as is, and not financial advice.
