"""
RFQ Market Making Simulator - Stage 2

Upgrades Stage 1 by replacing simulated hedges with real Binance API calls.
Uses Binance Spot Testnet by default.

Key additions over Stage 1:
- Real-time market data from Binance bookTicker
- Symbol filters: tick_size, step_size, min_notional
- MARKET order placement for hedging
- Full order logging (request -> response -> fills)
- Error handling for real exchange failures

Usage:
  # First, set your API credentials via environment or .env:
  export BINANCE_TESTNET_API_KEY="your_key_here"
  export BINANCE_TESTNET_API_SECRET="your_secret_here"

  # Run with testnet:
  python main_stage2.py --rounds 3

  # Run with higher spread for safety:
  python main_stage2.py --rounds 5 --spread 50

  # Dry-run: use live market data but simulated hedge (no real orders)
  python main_stage2.py --rounds 5 --dry-run
"""

import argparse
import json
import logging
import os
import random
import sys
import time
from datetime import datetime

from core.config import TradingConfig, Side
from core.market_data import BinanceMarketDataProvider, MockMarketDataProvider
from core.pricing import PricingEngine
from core.rfq import RFQHandler
from core.hedge import HedgeEngine
from core.live_hedge import LiveHedgeEngine
from core.position import PositionManager
from core.pnl import PnLCalculator
from core.binance_client import BinanceClient, BinanceAPIError
from core.models import MarketData


def setup_logging(log_level: str = "INFO"):
    """Configure logging to console and file."""
    log_format = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    date_format = "%Y-%m-%d %H:%M:%S"

    os.makedirs("logs", exist_ok=True)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(getattr(logging, log_level))
    console_handler.setFormatter(logging.Formatter(log_format, date_format))

    file_handler = logging.FileHandler(
        f"logs/stage2_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(logging.Formatter(log_format, date_format))

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.DEBUG)
    root_logger.addHandler(console_handler)
    root_logger.addHandler(file_handler)


def print_separator(char="=", width=80):
    print(char * width)


def print_header(text):
    print_separator()
    print(f"  {text}")
    print_separator()


def preflight_checks(config: TradingConfig, dry_run: bool) -> dict:
    """
    Run pre-flight checks before starting the simulation.
    Verifies API connectivity, credentials, and symbol filters.

    Returns a dict with real account balances if available,
    or empty dict on failure / dry-run.
    """
    print_header("PRE-FLIGHT CHECKS")
    logger = logging.getLogger("Preflight")
    result = {"ok": False, "balances": {}}

    # 1. Check API credentials
    if not dry_run:
        if not config.binance_api_key or not config.binance_api_secret:
            print("[FAIL] API credentials not set!")
            print("   Set BINANCE_TESTNET_API_KEY and BINANCE_TESTNET_API_SECRET")
            print("   environment variables, or pass --dry-run to skip real orders.")
            return result
        print(f"[OK] API key loaded: {config.binance_api_key[:8]}...")
    else:
        print("[INFO] Dry-run mode: no real orders will be placed")

    # 2. Check market data connectivity
    try:
        md_provider = BinanceMarketDataProvider(config)
        ticker = md_provider.get_ticker(config.symbol)
        if ticker:
            print(f"[OK] Market data: {ticker}")
        else:
            print("[FAIL] Failed to fetch market data from Binance")
            return result
    except Exception as e:
        print(f"[FAIL] Market data error: {e}")
        return result

    # 3. Check exchange info & symbol filters
    if not dry_run:
        try:
            client = BinanceClient(config)
            server_time = client.get_server_time()
            local_time = int(time.time() * 1000)
            time_diff = abs(server_time - local_time)
            print(f"[OK] Server time: {server_time} (diff={time_diff}ms)")
            if time_diff > 5000:
                print(f"[WARN] Clock skew > 5s! May cause signature errors.")

            filters = client.get_symbol_filters(config.symbol)
            print(f"[OK] Symbol filters: {filters}")

            # 4. Fetch real account balances and sync to config
            try:
                account = client.get_account()
                balances = {b["asset"]: float(b["free"])
                            for b in account.get("balances", [])
                            if float(b["free"]) > 0}
                relevant = {k: v for k, v in balances.items()
                            if k in [config.base_asset, config.quote_asset]}
                print(f"[OK] Account balances: {relevant}")
                result["balances"] = relevant
            except BinanceAPIError as e:
                print(f"[WARN] Could not fetch account: {e}")

        except BinanceAPIError as e:
            print(f"[FAIL] API error: {e}")
            return result
        except Exception as e:
            print(f"[FAIL] Unexpected error: {e}")
            return result

    print_separator()
    result["ok"] = True
    return result


def simulate_taker_request() -> tuple[Side, float]:
    """Simulate a taker's RFQ request with small quantities for safety."""
    side = random.choice([Side.BUY, Side.SELL])
    # Use small quantities for testnet safety (0.05 to 0.3 BNB)
    quantity = round(random.uniform(0.05, 0.3), 4)
    return side, quantity


def run_stage2(config: TradingConfig, num_rounds: int = 3,
               dry_run: bool = False, real_balances: dict = None):
    """
    Run Stage 2 simulation with live market data and hedge execution.

    Args:
        real_balances: dict like {"BNB": 1.0, "USDT": 10000.0} from preflight.
                       If provided, overrides config defaults so the internal
                       ledger matches the real testnet account.
    """
    logger = logging.getLogger("Stage2")

    # Sync initial balances from real account if available
    if real_balances and not dry_run:
        base_bal = real_balances.get(config.base_asset, config.initial_base_balance)
        quote_bal = real_balances.get(config.quote_asset, config.initial_quote_balance)
        config.initial_base_balance = base_bal
        config.initial_quote_balance = quote_bal
        logger.info(f"Synced initial balances from account: "
                     f"{base_bal} {config.base_asset} + {quote_bal} {config.quote_asset}")

    # Initialize components
    market_provider = BinanceMarketDataProvider(config)
    pricing_engine = PricingEngine(config)
    rfq_handler = RFQHandler()

    if dry_run:
        hedge_engine = HedgeEngine()  # simulated
    else:
        hedge_engine = LiveHedgeEngine(config)  # real orders

    position_mgr = PositionManager(config)
    pnl_calc = PnLCalculator(config.initial_base_balance,
                              config.initial_quote_balance)

    print_header("RFQ Market Making - Stage 2 (Live Hedge)")
    print(f"  Trading pair: {config.symbol}")
    print(f"  Base spread:  {config.base_spread_bps} bps")
    print(f"  Hedge mode:   {'DRY RUN (simulated)' if dry_run else 'LIVE (real orders)'}")
    env_label = "Testnet" if config.use_testnet else "!! PRODUCTION !!"
    print(f"  Environment:  {env_label}")
    print(f"  Rounds:       {num_rounds}")
    print(f"  Initial:      {config.initial_base_balance} {config.base_asset} + "
          f"{config.initial_quote_balance} {config.quote_asset}")
    print_separator()
    print()

    for round_num in range(1, num_rounds + 1):
        print_separator("-", 70)
        print(f"  ROUND {round_num}/{num_rounds}")
        print_separator("-", 70)

        # Step 1: Get LIVE market data
        market = market_provider.get_ticker(config.symbol)
        if market is None:
            logger.error("Failed to get market data, skipping round")
            time.sleep(1)
            continue
        print(f"\n[Market] Market Data: {market}")

        # Step 2: Simulate taker request
        taker_side, quantity = simulate_taker_request()
        print(f"\n[Taker] Taker Request: {taker_side.value} {quantity:.4f} {config.base_asset}")

        # Step 3: Generate quote
        position = position_mgr.get_position()
        quote = pricing_engine.generate_quote(market, position, quantity)
        if quote is None:
            print("[FAIL] Could not generate valid quote, skipping")
            continue
        print(f"\n[Quote] MM Quote: {quote}")

        # Step 4: Execute RFQ trade (simulated taker acceptance)
        trade = rfq_handler.execute_trade(quote, taker_side, quantity)
        print(f"\n[OK] Trade Executed: {trade}")

        rfq_mid_price = market.mid_price
        spread_income = pnl_calc.record_rfq_spread(trade, rfq_mid_price)
        print(f"   Spread income: {spread_income:.4f} USDT")

        # Step 5: Update position after RFQ
        position = position_mgr.apply_rfq_trade(trade)
        print(f"\n[Position] Position (post-RFQ): {position}")
        print(f"   [WARN]  Net exposure: {position.net_base_exposure:+.4f} BNB")

        # Step 6: Execute hedge (LIVE or dry-run)
        print(f"\n[Hedge] Hedging {'(DRY RUN)' if dry_run else '(LIVE)'}...")

        # Get fresh market data for hedge
        hedge_market = market_provider.get_ticker(config.symbol)
        if hedge_market is None:
            hedge_market = market

        if dry_run:
            # Simulated hedge (same as Stage 1)
            hedge_order = hedge_engine.create_hedge_order(trade, hedge_market)
            # Simulate fill with small slippage
            if hedge_order.side == Side.BUY:
                fill_price = hedge_market.best_ask * 1.0002
            else:
                fill_price = hedge_market.best_bid * 0.9998
            hedge_order = hedge_engine.simulate_fill(
                hedge_order, round(fill_price, 4)
            )
        else:
            # Real hedge execution
            hedge_order = hedge_engine.execute_hedge(trade, hedge_market)

        print(f"   Hedge: {hedge_order}")

        if hedge_order.status.value == "FAILED":
            print(f"   [WARN]  HEDGE FAILED: {hedge_order.response}")
            print(f"   [WARN]  Position remains un-hedged!")
            # Still record as a data point but skip position update
            continue

        # Record hedge cost and round-trip PnL
        hedge_cost = pnl_calc.record_hedge_cost(hedge_order, rfq_mid_price)
        pnl_calc.record_round_trip(trade, hedge_order)
        print(f"   Hedge cost: {hedge_cost:.4f} USDT")

        # Step 7: Update position after hedge
        position = position_mgr.apply_hedge(hedge_order)
        print(f"\n[Position] Position (post-hedge): {position}")

        # Step 8: PnL snapshot
        pnl = pnl_calc.calculate_snapshot(position, hedge_market)
        print(f"\n[PnL] {pnl}")
        print()

        # Small delay between rounds to avoid rate limiting
        if not dry_run and round_num < num_rounds:
            time.sleep(1)

    # === Final Summary ===
    print_header("STAGE 2 COMPLETE - FINAL SUMMARY")

    final_market = market_provider.get_ticker(config.symbol)
    if final_market is None:
        final_market = market  # fallback
    final_position = position_mgr.get_position()
    final_pnl = pnl_calc.calculate_snapshot(final_position, final_market)

    print(f"\n[Position] Final Position:")
    print(f"   {final_position}")
    print(f"   Net base exposure: {final_position.net_base_exposure:+.4f} BNB")

    print(f"\n[PnL] Final PnL:")
    print(f"   Realized PnL:     {final_pnl.realized_pnl:+.4f} USDT")
    print(f"   Unrealized PnL:   {final_pnl.unrealized_pnl:+.4f} USDT")
    print(f"   Total PnL:        {final_pnl.total_pnl:+.4f} USDT")
    print(f"   Spread income:    {final_pnl.total_spread_income:+.4f} USDT")
    print(f"   Hedge cost:       {final_pnl.total_hedge_cost:+.4f} USDT")
    print(f"   Net trading PnL:  {final_pnl.net_trading_pnl:+.4f} USDT")
    print(f"   Portfolio value:  {final_pnl.portfolio_value:.2f} USDT")

    print(f"\n[Trades] Trade-level PnL:")
    for rec in pnl_calc.get_trade_records():
        hedged = rec.get('hedged_quantity', rec.get('quantity', 0))
        rfq_qty = rec.get('rfq_quantity', rec.get('quantity', 0))
        residual = rec.get('residual_quantity', 0)
        res_note = f" (residual={residual:.6f})" if residual > 1e-8 else ""
        print(f"   Trade {rec['trade_id']}: MM {rec['mm_side']} "
              f"RFQ@{rec['rfq_price']:.4f} -> Hedge@{rec['hedge_price']:.4f} "
              f"qty={hedged:.4f}/{rfq_qty:.4f} -> PnL={rec['pnl']:+.4f} USDT"
              f"{res_note}")

    # Print hedge order log if live
    if not dry_run and isinstance(hedge_engine, LiveHedgeEngine):
        hedge_engine.print_order_log()

    print_separator()


def _load_dotenv(filename: str = ".env"):
    """
    Simple .env file loader - no external dependency needed.
    Sets environment variables from KEY=VALUE lines in the file.
    """
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), filename)
    if not os.path.exists(env_path):
        return
    with open(env_path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                key, _, value = line.partition("=")
                key = key.strip()
                value = value.strip()
                # Don't override existing env vars
                if key not in os.environ:
                    os.environ[key] = value


def main():
    parser = argparse.ArgumentParser(
        description="RFQ Market Making - Stage 2 (Live Hedge)"
    )
    parser.add_argument("--rounds", type=int, default=3,
                        help="Number of RFQ rounds (default: 3)")
    parser.add_argument("--spread", type=float, default=30.0,
                        help="Base spread in bps (default: 30)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Use live market data but simulate hedges")
    parser.add_argument("--production", action="store_true",
                        help="Use production Binance (DANGEROUS)")
    parser.add_argument("--log-level", default="INFO",
                        choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    parser.add_argument("--seed", type=int, default=None,
                        help="Random seed for taker simulation")
    parser.add_argument("--api-key", default=None,
                        help="Binance API key (or set BINANCE_TESTNET_API_KEY env)")
    parser.add_argument("--api-secret", default=None,
                        help="Binance API secret (or set BINANCE_TESTNET_API_SECRET env)")
    args = parser.parse_args()

    if args.seed is not None:
        random.seed(args.seed)

    setup_logging(args.log_level)

    # Load API credentials from .env file, args, or environment
    _load_dotenv()
    api_key = args.api_key or os.environ.get("BINANCE_TESTNET_API_KEY", "")
    api_secret = args.api_secret or os.environ.get("BINANCE_TESTNET_API_SECRET", "")

    config = TradingConfig(
        base_spread_bps=args.spread,
        use_live_data=True,  # Stage 2 always uses live market data
        binance_api_key=api_key,
        binance_api_secret=api_secret,
        use_testnet=not args.production,
    )

    if args.production:
        print("\n[WARN]  WARNING: PRODUCTION MODE - REAL MONEY AT RISK [WARN]")
        print("   Press Ctrl+C within 5 seconds to cancel...")
        try:
            time.sleep(5)
        except KeyboardInterrupt:
            print("\nCancelled.")
            return

    # Pre-flight checks
    preflight = preflight_checks(config, dry_run=args.dry_run)
    if not preflight["ok"]:
        print("\n[FAIL] Pre-flight checks failed. Fix issues above and retry.")
        return

    # Run simulation with real balances from preflight
    run_stage2(config, num_rounds=args.rounds, dry_run=args.dry_run,
               real_balances=preflight.get("balances"))


if __name__ == "__main__":
    main()
