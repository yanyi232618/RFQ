"""
Hedge Failure Test Script

Deliberately triggers various hedge failure scenarios to verify
the system's error handling. Run this after setting up your .env
with testnet credentials.

Usage:
    python test_hedge_failures.py

This will attempt:
1. MIN_NOTIONAL violation (quantity too small for order value to reach minimum)
2. Quantity below min_qty
3. Invalid signature (wrong API secret)
"""

import json
import logging
import os
import sys
import time

# Setup path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.config import TradingConfig
from core.binance_client import BinanceClient, BinanceAPIError


def load_dotenv():
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if os.path.exists(env_path):
        with open(env_path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" in line:
                    key, _, value = line.partition("=")
                    if key.strip() not in os.environ:
                        os.environ[key.strip()] = value.strip()


def setup_logging():
    os.makedirs("logs", exist_ok=True)
    fmt = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    logging.basicConfig(
        level=logging.DEBUG,
        format=fmt,
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(
                f"logs/failure_test_{int(time.time())}.log"
            ),
        ],
    )


def test_min_notional_failure(client: BinanceClient):
    """
    Test 1: Order value below MIN_NOTIONAL.
    BNBUSDT min_notional = 5 USDT. Trying to sell 0.001 BNB
    at ~637 USDT/BNB = 0.637 USDT notional -> should be rejected.
    """
    print("\n" + "=" * 60)
    print("  TEST 1: MIN_NOTIONAL violation")
    print("=" * 60)

    filters = client.get_symbol_filters("BNBUSDT")
    print(f"  min_notional = {filters.min_notional}")
    print(f"  Attempting to sell 0.001 BNB (~0.64 USDT notional)")

    try:
        response = client.place_market_order("BNBUSDT", "SELL", 0.001)
        print(f"  [UNEXPECTED] Order succeeded: {response}")
    except BinanceAPIError as e:
        print(f"  [EXPECTED FAILURE] code={e.code} msg={e.message}")
        return {"test": "MIN_NOTIONAL", "status": "CAUGHT", "code": e.code,
                "message": e.message}
    except Exception as e:
        print(f"  [CAUGHT] {type(e).__name__}: {e}")
        return {"test": "MIN_NOTIONAL", "status": "CAUGHT",
                "error": str(e)}

    return {"test": "MIN_NOTIONAL", "status": "UNEXPECTED_SUCCESS"}


def test_below_min_qty(client: BinanceClient):
    """
    Test 2: Quantity below min_qty after adjustment.
    Trying 0.0001 BNB when min_qty = 0.001.
    """
    print("\n" + "=" * 60)
    print("  TEST 2: Below min_qty")
    print("=" * 60)

    filters = client.get_symbol_filters("BNBUSDT")
    print(f"  min_qty = {filters.min_qty}, step_size = {filters.step_size}")
    print(f"  Attempting to sell 0.0001 BNB (below min_qty)")

    try:
        response = client.place_market_order("BNBUSDT", "SELL", 0.0001)
        print(f"  [UNEXPECTED] Order succeeded: {response}")
    except BinanceAPIError as e:
        print(f"  [EXPECTED FAILURE] code={e.code} msg={e.message}")
        return {"test": "BELOW_MIN_QTY", "status": "CAUGHT", "code": e.code,
                "message": e.message}
    except Exception as e:
        print(f"  [CAUGHT] {type(e).__name__}: {e}")
        return {"test": "BELOW_MIN_QTY", "status": "CAUGHT",
                "error": str(e)}

    return {"test": "BELOW_MIN_QTY", "status": "UNEXPECTED_SUCCESS"}


def test_invalid_signature(config: TradingConfig):
    """
    Test 3: Invalid API secret -> signature mismatch.
    """
    print("\n" + "=" * 60)
    print("  TEST 3: Invalid signature (wrong secret)")
    print("=" * 60)

    bad_config = TradingConfig(
        binance_api_key=config.binance_api_key,
        binance_api_secret="WRONG_SECRET_FOR_TESTING",
        use_testnet=True,
    )
    bad_client = BinanceClient(bad_config)

    print(f"  Using correct API key but wrong secret")
    print(f"  Attempting to query account...")

    try:
        account = bad_client.get_account()
        print(f"  [UNEXPECTED] Account query succeeded")
    except BinanceAPIError as e:
        print(f"  [EXPECTED FAILURE] code={e.code} msg={e.message}")
        return {"test": "INVALID_SIGNATURE", "status": "CAUGHT",
                "code": e.code, "message": e.message}
    except Exception as e:
        print(f"  [CAUGHT] {type(e).__name__}: {e}")
        return {"test": "INVALID_SIGNATURE", "status": "CAUGHT",
                "error": str(e)}

    return {"test": "INVALID_SIGNATURE", "status": "UNEXPECTED_SUCCESS"}


def main():
    load_dotenv()
    setup_logging()

    api_key = os.environ.get("BINANCE_TESTNET_API_KEY", "")
    api_secret = os.environ.get("BINANCE_TESTNET_API_SECRET", "")

    if not api_key or not api_secret:
        print("[FAIL] Set BINANCE_TESTNET_API_KEY/SECRET in .env first")
        return

    config = TradingConfig(
        binance_api_key=api_key,
        binance_api_secret=api_secret,
        use_testnet=True,
    )
    client = BinanceClient(config)

    # Verify connectivity
    try:
        st = client.get_server_time()
        print(f"[OK] Connected to testnet (serverTime={st})")
    except Exception as e:
        print(f"[FAIL] Cannot connect: {e}")
        return

    results = []
    results.append(test_min_notional_failure(client))
    results.append(test_below_min_qty(client))
    results.append(test_invalid_signature(config))

    # Summary
    print("\n" + "=" * 60)
    print("  FAILURE TEST SUMMARY")
    print("=" * 60)
    for r in results:
        status = r["status"]
        icon = "[OK]" if status == "CAUGHT" else "[??]"
        detail = r.get("message", r.get("error", ""))
        print(f"  {icon} {r['test']}: {status} - {detail}")
    print("=" * 60)

    all_caught = all(r["status"] == "CAUGHT" for r in results)
    if all_caught:
        print("\n  All failure cases properly caught and handled.")
    else:
        print("\n  Some tests had unexpected results - review above.")


if __name__ == "__main__":
    main()
