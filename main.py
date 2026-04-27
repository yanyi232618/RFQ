"""
RFQ Market Making Simulator - Stage 1

Orchestrates the complete lifecycle:
  报价 → 成交 → 风险暴露 → 对冲 → 仓位更新 → PnL 计算

Usage:
  python main.py              # Run with mock data (default)
  python main.py --live       # Run with live Binance data
  python main.py --rounds 20  # Run 20 RFQ rounds
"""

import argparse
import logging
import os
import random
import sys
import time
from datetime import datetime

from core.config import TradingConfig, Side, MockMarketConfig
from core.market_data import MockMarketDataProvider, create_market_data_provider
from core.pricing import PricingEngine
from core.rfq import RFQHandler
from core.hedge import HedgeEngine
from core.position import PositionManager
from core.pnl import PnLCalculator


def setup_logging(log_level: str = "INFO"):
    """Configure logging to console and file."""
    log_format = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    date_format = "%Y-%m-%d %H:%M:%S"

    # Ensure logs directory exists
    os.makedirs("logs", exist_ok=True)

    # Console handler
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(getattr(logging, log_level))
    console_handler.setFormatter(logging.Formatter(log_format, date_format))

    # File handler
    file_handler = logging.FileHandler(
        f"logs/rfq_sim_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(logging.Formatter(log_format, date_format))

    # Root logger
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.DEBUG)
    root_logger.addHandler(console_handler)
    root_logger.addHandler(file_handler)


def simulate_taker_request(round_num: int) -> tuple[Side, float]:
    """
    Simulate a taker's RFQ request.
    Returns (side, quantity) that the taker wants.
    """
    side = random.choice([Side.BUY, Side.SELL])
    # Random quantity between 0.1 and 2.0 BNB
    quantity = round(random.uniform(0.1, 2.0), 4)
    return side, quantity


def print_separator(char: str = "=", width: int = 80):
    print(char * width)


def print_header(text: str):
    print_separator()
    print(f"  {text}")
    print_separator()


def run_simulation(config: TradingConfig, num_rounds: int = 10):
    """Run the full RFQ simulation."""

    logger = logging.getLogger("Simulator")

    # Initialize components
    market_provider = create_market_data_provider(config)
    pricing_engine = PricingEngine(config)
    rfq_handler = RFQHandler()
    hedge_engine = HedgeEngine()
    position_mgr = PositionManager(config)
    pnl_calc = PnLCalculator(config.initial_base_balance,
                              config.initial_quote_balance)

    print_header("RFQ Market Making Simulator - Stage 1")
    print(f"  Trading pair: {config.symbol}")
    print(f"  Base spread:  {config.base_spread_bps} bps")
    print(f"  Skew factor:  {config.inventory_skew_factor} bps/unit")
    print(f"  Data source:  {'LIVE Binance' if config.use_live_data else 'Mock'}")
    print(f"  Rounds:       {num_rounds}")
    print(f"  Initial:      {config.initial_base_balance} BNB + "
          f"{config.initial_quote_balance} USDT")
    print_separator()
    print()

    for round_num in range(1, num_rounds + 1):
        print_separator("-", 70)
        print(f"  ROUND {round_num}/{num_rounds}")
        print_separator("-", 70)

        # Step 1: Get market data
        market = market_provider.get_ticker(config.symbol)
        if market is None:
            logger.error("Failed to get market data, skipping round")
            continue
        print(f"\n📊 Market Data: {market}")

        # Step 2: Simulate taker request
        taker_side, quantity = simulate_taker_request(round_num)
        print(f"\n📩 Taker Request: {taker_side.value} {quantity:.4f} {config.base_asset}")

        # Step 3: Generate quote
        position = position_mgr.get_position()
        quote = pricing_engine.generate_quote(market, position, quantity)
        if quote is None:
            print("❌ Could not generate valid quote, skipping")
            continue
        print(f"\n💰 MM Quote: {quote}")

        # Step 4: Execute RFQ trade (simulated taker acceptance)
        trade = rfq_handler.execute_trade(quote, taker_side, quantity)
        print(f"\n✅ Trade Executed: {trade}")

        # Record spread income (relative to RFQ-time mid price)
        rfq_mid_price = market.mid_price  # save for consistent hedge cost calc
        spread_income = pnl_calc.record_rfq_spread(trade, rfq_mid_price)
        print(f"   Spread income: {spread_income:.4f} USDT")

        # Step 5: Update position after RFQ
        position = position_mgr.apply_rfq_trade(trade)
        print(f"\n📦 Position (post-RFQ): {position}")
        print(f"   ⚠️  Net exposure: {position.net_base_exposure:+.4f} BNB")

        # Step 6: Generate and execute hedge
        print(f"\n🔄 Hedging...")

        # Get fresh market data for hedge (price may have moved)
        hedge_market = market_provider.get_ticker(config.symbol)
        if hedge_market is None:
            hedge_market = market  # fallback

        hedge_order = hedge_engine.create_hedge_order(trade, hedge_market)

        # Simulate hedge fill (with slippage)
        if isinstance(market_provider, MockMarketDataProvider):
            fill_price = market_provider.get_simulated_fill_price(
                hedge_order.side.value, hedge_order.target_quantity, hedge_market
            )
        else:
            # For live data, simulate small slippage from current price
            if hedge_order.side == Side.BUY:
                fill_price = hedge_market.best_ask * 1.0001
            else:
                fill_price = hedge_market.best_bid * 0.9999

        hedge_order = hedge_engine.simulate_fill(hedge_order, round(fill_price, 4))
        print(f"   Hedge: {hedge_order}")

        # Record hedge cost using the SAME mid price as spread income
        # This ensures spread_income - hedge_cost = round-trip PnL
        # (If we used hedge_market.mid_price, the two baselines would differ
        # and the decomposition would be inconsistent.)
        hedge_cost = pnl_calc.record_hedge_cost(hedge_order, rfq_mid_price)
        pnl_calc.record_round_trip(trade, hedge_order)
        print(f"   Hedge cost: {hedge_cost:.4f} USDT")

        # Step 7: Update position after hedge
        position = position_mgr.apply_hedge(hedge_order)
        print(f"\n📦 Position (post-hedge): {position}")

        # Step 8: PnL snapshot
        pnl = pnl_calc.calculate_snapshot(position, hedge_market)
        print(f"\n📈 {pnl}")
        print()

    # === Final Summary ===
    print_header("SIMULATION COMPLETE - FINAL SUMMARY")

    final_market = market_provider.get_ticker(config.symbol)
    final_position = position_mgr.get_position()
    final_pnl = pnl_calc.calculate_snapshot(final_position, final_market)

    print(f"\n📦 Final Position:")
    print(f"   {final_position}")
    print(f"   Net base exposure: {final_position.net_base_exposure:+.4f} BNB")

    print(f"\n📈 Final PnL:")
    print(f"   Realized PnL:     {final_pnl.realized_pnl:+.4f} USDT")
    print(f"   Unrealized PnL:   {final_pnl.unrealized_pnl:+.4f} USDT")
    print(f"   Total PnL:        {final_pnl.total_pnl:+.4f} USDT")
    print(f"   Spread income:    {final_pnl.total_spread_income:+.4f} USDT")
    print(f"   Hedge cost:       {final_pnl.total_hedge_cost:+.4f} USDT")
    print(f"   Net trading PnL:  {final_pnl.net_trading_pnl:+.4f} USDT")
    print(f"   Portfolio value:  {final_pnl.portfolio_value:.2f} USDT")

    print(f"\n📋 Trade-level PnL:")
    for rec in pnl_calc.get_trade_records():
        hedged = rec.get('hedged_quantity', rec.get('quantity', 0))
        rfq_qty = rec.get('rfq_quantity', rec.get('quantity', 0))
        print(f"   Trade {rec['trade_id']}: MM {rec['mm_side']} "
              f"RFQ@{rec['rfq_price']:.4f} -> Hedge@{rec['hedge_price']:.4f} "
              f"qty={hedged:.4f} -> PnL={rec['pnl']:+.4f} USDT")

    print_separator()
    return final_pnl


def main():
    parser = argparse.ArgumentParser(description="RFQ Market Making Simulator")
    parser.add_argument("--live", action="store_true",
                        help="Use live Binance market data")
    parser.add_argument("--rounds", type=int, default=10,
                        help="Number of RFQ simulation rounds (default: 10)")
    parser.add_argument("--spread", type=float, default=30.0,
                        help="Base spread in bps (default: 30)")
    parser.add_argument("--log-level", default="INFO",
                        choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    parser.add_argument("--seed", type=int, default=None,
                        help="Random seed for reproducibility")
    args = parser.parse_args()

    # Set random seed if specified
    if args.seed is not None:
        random.seed(args.seed)

    setup_logging(args.log_level)

    config = TradingConfig(
        use_live_data=args.live,
        base_spread_bps=args.spread,
    )

    run_simulation(config, num_rounds=args.rounds)


if __name__ == "__main__":
    main()
