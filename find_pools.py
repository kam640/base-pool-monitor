"""
find_pools.py - discover real Base mainnet pool addresses and write pools.json.

Nothing is typed in from memory. The script:
  1. Asks the Uniswap V3 and Aerodrome Slipstream QUOTER contracts (the same
     addresses your engine_v3.py already uses) for their FACTORY address.
  2. Asks each factory for the pool of every fee tier / tick spacing that
     engine_v3.py scans (UNI 0.01/0.05/0.30%, SLIP 1/50/100/200).
  3. Keeps only pools that exist and hold at least MIN_USDC of USDC.
  4. Writes pools.json for alert_bot.py (an old pools.json is backed up first).

Read-only: no private key, no transactions.

Usage (inside C:\\FlashLoanBot\\alert_bot):
    py find_pools.py
    py find_pools.py --min-usdc 10000      (include smaller pools)
"""

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

from dotenv import load_dotenv
from web3 import Web3

HERE = Path(__file__).resolve().parent
load_dotenv(HERE / ".env")
RPC_URL = os.getenv("BASE_RPC_URL", "https://mainnet.base.org").strip()

# Same addresses as C:\FlashLoanBot\engine_v3.py
USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
WETH = "0x4200000000000000000000000000000000000006"
CBBTC = "0xcbB7C0000aB88B473b1f5aFd9ef808440eed33Bf"
UNI_QUOTER = "0x3d4e44Eb1374240CE5F1B871ab261CD16335B76a"
SLIP_QUOTER = "0x254cF9E1E6e233aa1AC962CB9B05b2cfeAaE15b0"

PAIRS = {"WETH/USDC": (WETH, USDC), "cbBTC/USDC": (CBBTC, USDC)}
UNI_FEES = [100, 500, 3000]          # pips: 0.01%, 0.05%, 0.30%
SLIP_SPACINGS = [1, 50, 100, 200]    # tick spacings

FACTORY_FN = [{"name": "factory", "inputs": [], "outputs": [{"type": "address", "name": ""}],
               "stateMutability": "view", "type": "function"}]


def get_pool_abi(param_type):
    return [{"name": "getPool", "type": "function", "stateMutability": "view",
             "inputs": [{"type": "address", "name": "a"}, {"type": "address", "name": "b"},
                        {"type": param_type, "name": "x"}],
             "outputs": [{"type": "address", "name": ""}]}]


BALANCE_ABI = [{"name": "balanceOf", "type": "function", "stateMutability": "view",
                "inputs": [{"type": "address", "name": "a"}],
                "outputs": [{"type": "uint256", "name": ""}]}]
ZERO = "0x0000000000000000000000000000000000000000"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-usdc", type=float, default=50_000,
                    help="skip pools holding less USDC than this (default 50000)")
    args = ap.parse_args()

    w3 = Web3(Web3.HTTPProvider(RPC_URL, request_kwargs={"timeout": 15}))
    if not w3.is_connected() or w3.eth.chain_id != 8453:
        sys.exit(f"ERROR: could not connect to Base mainnet at {RPC_URL}")
    print(f"Connected to Base mainnet, block {w3.eth.block_number}\n")

    cs = Web3.to_checksum_address
    try:
        uni_factory = w3.eth.contract(address=cs(UNI_QUOTER), abi=FACTORY_FN).functions.factory().call()
        slip_factory = w3.eth.contract(address=cs(SLIP_QUOTER), abi=FACTORY_FN).functions.factory().call()
    except Exception as e:
        sys.exit(f"ERROR: could not read factory from the quoters: {e}")
    print(f"Uniswap V3 factory (from quoter):          {uni_factory}")
    print(f"Aerodrome Slipstream factory (from quoter): {slip_factory}\n")

    uni = w3.eth.contract(address=uni_factory, abi=get_pool_abi("uint24"))
    slip = w3.eth.contract(address=slip_factory, abi=get_pool_abi("int24"))
    usdc = w3.eth.contract(address=cs(USDC), abi=BALANCE_ABI)

    venues = [(f"Uniswap V3 {f / 10000:.2f}%", uni, f) for f in UNI_FEES] + \
             [(f"Slipstream spacing {s}", slip, s) for s in SLIP_SPACINGS]

    out = {"pairs": {}}
    print(f"{'pair':<12}{'venue':<26}{'USDC in pool':>16}  status")
    for pair, (base, quote) in PAIRS.items():
        kept = []
        for name, factory, param in venues:
            try:
                pool = factory.functions.getPool(cs(base), cs(quote), param).call()
            except Exception as e:
                print(f"{pair:<12}{name:<26}{'-':>16}  lookup failed: {str(e)[:60]}")
                continue
            if pool == ZERO:
                print(f"{pair:<12}{name:<26}{'-':>16}  no pool")
                continue
            bal = usdc.functions.balanceOf(pool).call() / 1e6
            ok = bal >= args.min_usdc
            print(f"{pair:<12}{name:<26}{bal:>16,.0f}  {'KEEP' if ok else 'too small'}  {pool}")
            if ok:
                kept.append({"name": name, "address": pool, "usdc_in_pool": round(bal)})
        if len(kept) >= 2:
            out["pairs"][pair] = kept
        else:
            print(f"  -> {pair}: fewer than 2 usable pools, skipped")

    if not out["pairs"]:
        sys.exit("\nNo pair has 2+ usable pools. Try:  py find_pools.py --min-usdc 10000")

    target = HERE / "pools.json"
    if target.exists():
        shutil.copy(target, HERE / "pools.backup.json")
        print("\nOld pools.json backed up to pools.backup.json")
    target.write_text(json.dumps(out, indent=2), encoding="utf-8")
    n = sum(len(v) for v in out["pairs"].values())
    print(f"\nWrote {target.name}: {n} pools across {len(out['pairs'])} pairs.")
    print("Next:  py alert_bot.py --once")


if __name__ == "__main__":
    main()
