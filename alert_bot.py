"""
alert_bot.py - Base mainnet pool price-gap alert bot.

READ-ONLY. This program never signs or sends transactions and never needs a
private key. It reads concentrated-liquidity pools (Uniswap V3, Aerodrome
Slipstream, PancakeSwap V3 - anything exposing slot0/fee/token0/token1),
computes each pool's mid-price at the SAME block, and posts a Telegram alert
when the gap between the cheapest and most expensive pool, minus both pools'
swap fees, crosses your threshold.

IMPORTANT: an alert is NOT an executable profit. It ignores price impact,
gas, and flash-loan fees. It is a monitoring / showcase tool.

Usage (Windows Command Prompt, inside C:\\FlashLoanBot\\alert_bot):
    py alert_bot.py --once            one scan, print results, exit
    py alert_bot.py --test-telegram   send a test message, exit
    py alert_bot.py                   run continuously
"""

import argparse
import csv
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv
from web3 import Web3

HERE = Path(__file__).resolve().parent
load_dotenv(HERE / ".env")

RPC_URL = os.getenv("BASE_RPC_URL", "https://mainnet.base.org").strip()
TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TG_CHAT = os.getenv("TELEGRAM_CHAT_ID", "").strip()
THRESHOLD_BPS = float(os.getenv("ALERT_THRESHOLD_BPS", "0"))
POLL_SECONDS = float(os.getenv("POLL_SECONDS", "4"))
COOLDOWN_SECONDS = float(os.getenv("COOLDOWN_SECONDS", "300"))
POOLS_FILE = HERE / os.getenv("POOLS_FILE", "pools.json")

PRICES_CSV = HERE / "pool_prices.csv"
SPREADS_CSV = HERE / "spreads.csv"
ALERTS_CSV = HERE / "alerts.csv"

BASE_CHAIN_ID = 8453
Q96 = 2 ** 96


def selector(signature: str) -> str:
    return Web3.to_hex(Web3.keccak(text=signature)[:4])


SEL_SLOT0 = selector("slot0()")
SEL_FEE = selector("fee()")
SEL_TOKEN0 = selector("token0()")
SEL_TOKEN1 = selector("token1()")

ERC20_ABI = [
    {"name": "symbol", "inputs": [], "outputs": [{"type": "string", "name": ""}],
     "stateMutability": "view", "type": "function"},
    {"name": "decimals", "inputs": [], "outputs": [{"type": "uint8", "name": ""}],
     "stateMutability": "view", "type": "function"},
]


# ---------------------------------------------------------------- helpers
def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def append_csv(path: Path, header: list, row: list) -> None:
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(header)
        w.writerow(row)


def raw_call(w3: Web3, address: str, data: str, block="latest") -> bytes:
    return bytes(w3.eth.call({"to": address, "data": data}, block_identifier=block))


def word_to_address(data: bytes) -> str:
    if len(data) < 32:
        raise ValueError("empty return data")
    return Web3.to_checksum_address("0x" + data[12:32].hex())


def sqrt_price_to_price(sqrt_price_x96: int, dec0: int, dec1: int, quote_is_token1: bool) -> float:
    """Price of the BASE token in QUOTE token units (e.g. USDC per WETH)."""
    raw = (sqrt_price_x96 / Q96) ** 2            # token1 per token0, raw units
    token1_per_token0 = raw * (10 ** (dec0 - dec1))
    if token1_per_token0 == 0:
        raise ValueError("zero price")
    return token1_per_token0 if quote_is_token1 else 1 / token1_per_token0


def send_telegram(text: str) -> bool:
    if not TG_TOKEN or not TG_CHAT:
        print("  [telegram not configured - message printed only]")
        print("  " + text.replace("\n", "\n  "))
        return False
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            data={"chat_id": TG_CHAT, "text": text, "parse_mode": "HTML",
                  "disable_web_page_preview": "true"},
            timeout=10,
        )
        if r.status_code != 200:
            print(f"  [telegram error {r.status_code}] {r.text[:200]}")
            return False
        return True
    except requests.RequestException as e:
        print(f"  [telegram request failed] {e}")
        return False


# ---------------------------------------------------------------- setup
def connect() -> Web3:
    w3 = Web3(Web3.HTTPProvider(RPC_URL, request_kwargs={"timeout": 15}))
    if not w3.is_connected():
        sys.exit(f"ERROR: cannot connect to RPC {RPC_URL}")
    chain_id = w3.eth.chain_id
    if chain_id != BASE_CHAIN_ID:
        sys.exit(f"ERROR: RPC is chain {chain_id}, expected Base mainnet ({BASE_CHAIN_ID}).")
    return w3


def load_pools(w3: Web3) -> list:
    if not POOLS_FILE.exists():
        sys.exit(f"ERROR: {POOLS_FILE.name} not found. Copy pools.example.json to pools.json and fill it in.")
    cfg = json.loads(POOLS_FILE.read_text(encoding="utf-8"))
    token_cache = {}

    def token_info(addr):
        if addr not in token_cache:
            c = w3.eth.contract(address=addr, abi=ERC20_ABI)
            token_cache[addr] = (c.functions.symbol().call(), c.functions.decimals().call())
        return token_cache[addr]

    pools = []
    for pair, entries in cfg.get("pairs", {}).items():
        base_sym, quote_sym = [s.strip().upper() for s in pair.split("/")]
        for e in entries:
            name, addr_text = e["name"], e["address"]
            try:
                addr = Web3.to_checksum_address(addr_text)
            except ValueError:
                sys.exit(f"ERROR: '{name}' has an invalid address: {addr_text}")
            if len(w3.eth.get_code(addr)) == 0:
                sys.exit(f"ERROR: '{name}' {addr} has no contract code on Base mainnet.")
            try:
                t0 = word_to_address(raw_call(w3, addr, SEL_TOKEN0))
                t1 = word_to_address(raw_call(w3, addr, SEL_TOKEN1))
                fee_pips = int.from_bytes(raw_call(w3, addr, SEL_FEE)[:32], "big")
            except Exception as ex:
                sys.exit(f"ERROR: '{name}' {addr} does not look like a V3-style pool ({ex}).")
            s0, d0 = token_info(t0)
            s1, d1 = token_info(t1)
            syms = {s0.upper(), s1.upper()}
            if syms != {base_sym, quote_sym}:
                sys.exit(f"ERROR: '{name}' holds {s0}/{s1}, but is listed under {pair}. "
                         f"Check the address (e.g. USDbC is not USDC).")
            pools.append({
                "pair": pair, "name": name, "address": addr,
                "dec0": d0, "dec1": d1,
                "quote_is_token1": s1.upper() == quote_sym,
                "fee_bps": fee_pips / 100.0,   # 500 pips = 0.05% = 5 bps
            })
            print(f"  OK  {pair:<12} {name:<28} fee {fee_pips / 10000:.3f}%  {addr}")
    if not pools:
        sys.exit("ERROR: pools.json contains no pools.")
    return pools


# ---------------------------------------------------------------- scanning
def read_price(w3: Web3, pool: dict, block: int):
    try:
        data = raw_call(w3, pool["address"], SEL_SLOT0, block)
        sqrt_p = int.from_bytes(data[:32], "big")
        return sqrt_price_to_price(sqrt_p, pool["dec0"], pool["dec1"], pool["quote_is_token1"])
    except Exception as e:
        print(f"  [read failed] {pool['name']}: {e}")
        return None


def best_spread(quotes: list):
    """quotes: [(pool, price)]. Check every buy/sell pool combination and return
    the one with the best gap AFTER both pools' fees (the widest raw gap is often
    just a high-fee pool that nobody can profitably arbitrage)."""
    best = None
    for buy in quotes:
        for sell in quotes:
            if buy is sell or sell[1] <= buy[1]:
                continue
            gross = (sell[1] / buy[1] - 1) * 10_000
            net = gross - buy[0]["fee_bps"] - sell[0]["fee_bps"]
            if best is None or net > best["net_bps"]:
                best = {"buy": buy, "sell": sell, "gross_bps": gross, "net_bps": net}
    return best


def scan(w3: Web3, pools: list, pool_exec: ThreadPoolExecutor, block: int) -> dict:
    prices = list(pool_exec.map(lambda p: read_price(w3, p, block), pools))
    ts = now_utc()
    by_pair = {}
    for pool, price in zip(pools, prices):
        if price is None:
            continue
        append_csv(PRICES_CSV, ["timestamp", "block", "pair", "pool", "price", "fee_bps"],
                   [ts, block, pool["pair"], pool["name"], f"{price:.8f}", pool["fee_bps"]])
        by_pair.setdefault(pool["pair"], []).append((pool, price))

    results = {}
    for pair, quotes in by_pair.items():
        s = best_spread(quotes)
        if s:
            append_csv(SPREADS_CSV,
                       ["timestamp", "block", "pair", "buy_pool", "sell_pool", "gross_bps", "net_bps"],
                       [ts, block, pair, s["buy"][0]["name"], s["sell"][0]["name"],
                        f"{s['gross_bps']:.3f}", f"{s['net_bps']:.3f}"])
            results[pair] = s
    return results


def format_alert(pair: str, s: dict, block: int) -> str:
    bp, bprice = s["buy"]
    sp, sprice = s["sell"]
    return (
        f"<b>Price gap: {pair}</b> (block {block})\n"
        f"Cheaper: {bp['name']} @ {bprice:,.4f}\n"
        f"Higher:  {sp['name']} @ {sprice:,.4f}\n"
        f"Gap: {s['gross_bps']:.2f} bps | after pool fees: {s['net_bps']:.2f} bps\n"
        f"<i>Mid-price signal only - excludes price impact, gas and loan fees.</i>"
    )


def print_results(results: dict, block: int) -> None:
    for pair, s in results.items():
        print(f"  block {block} {pair:<12} gross {s['gross_bps']:7.2f} bps  net {s['net_bps']:7.2f} bps  "
              f"buy {s['buy'][0]['name']} -> sell {s['sell'][0]['name']}")


# ---------------------------------------------------------------- main
def main() -> None:
    ap = argparse.ArgumentParser(description="Read-only Base pool price-gap alert bot")
    ap.add_argument("--once", action="store_true", help="run one scan and exit")
    ap.add_argument("--test-telegram", action="store_true", help="send a test Telegram message and exit")
    args = ap.parse_args()

    if args.test_telegram:
        ok = send_telegram("Test message from alert_bot.py - Telegram is configured correctly.")
        print("Telegram test:", "SENT" if ok else "NOT SENT")
        return

    print(f"Connecting to {RPC_URL} ...")
    w3 = connect()
    print(f"Connected to Base mainnet. Latest block {w3.eth.block_number}.")
    print("Validating pools:")
    pools = load_pools(w3)

    pool_exec = ThreadPoolExecutor(max_workers=min(16, len(pools)))
    last_alert = {}
    last_block = None

    if args.once:
        block = w3.eth.block_number
        print_results(scan(w3, pools, pool_exec, block), block)
        return

    pairs = sorted({p["pair"] for p in pools})
    send_telegram(f"Monitor started: {len(pools)} pools, pairs {', '.join(pairs)}. "
                  f"Alert threshold {THRESHOLD_BPS} bps after pool fees.")
    print(f"Running. Threshold {THRESHOLD_BPS} bps net, poll {POLL_SECONDS}s. Ctrl+C to stop.")

    backoff = POLL_SECONDS
    while True:
        try:
            block = w3.eth.block_number
            if block != last_block:
                last_block = block
                results = scan(w3, pools, pool_exec, block)
                print_results(results, block)
                for pair, s in results.items():
                    if s["net_bps"] >= THRESHOLD_BPS and time.time() - last_alert.get(pair, 0) >= COOLDOWN_SECONDS:
                        sent = send_telegram(format_alert(pair, s, block))
                        last_alert[pair] = time.time()
                        append_csv(ALERTS_CSV,
                                   ["timestamp", "block", "pair", "buy_pool", "sell_pool",
                                    "gross_bps", "net_bps", "telegram_sent"],
                                   [now_utc(), block, pair, s["buy"][0]["name"], s["sell"][0]["name"],
                                    f"{s['gross_bps']:.3f}", f"{s['net_bps']:.3f}", sent])
            backoff = POLL_SECONDS
            time.sleep(POLL_SECONDS)
        except KeyboardInterrupt:
            print("\nStopped by user.")
            break
        except Exception as e:
            backoff = min(backoff * 2, 60)
            print(f"  [error] {type(e).__name__}: {e} - retrying in {backoff:.0f}s")
            time.sleep(backoff)


if __name__ == "__main__":
    main()
