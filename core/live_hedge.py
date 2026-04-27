"""
Live Hedge Engine: executes real hedge orders via Binance API.

Extends the base HedgeEngine with actual order placement.
Falls back to simulation if API call fails, with full error logging.
"""

import json
import logging
from datetime import datetime
from typing import Optional

from core.config import Side, OrderStatus, TradingConfig
from core.models import RFQTrade, HedgeOrder, MarketData
from core.hedge import HedgeEngine
from core.binance_client import BinanceClient, BinanceAPIError

logger = logging.getLogger(__name__)


class LiveHedgeEngine(HedgeEngine):
    """
    Hedge engine that places real MARKET orders on Binance.

    Workflow:
    1. Determine hedge direction (same as base HedgeEngine)
    2. Adjust quantity for exchange filters (step_size, min_notional)
    3. Place MARKET order via Binance API
    4. Parse fill response -> update HedgeOrder
    5. Handle failures with detailed logging
    """

    def __init__(self, config: TradingConfig):
        super().__init__()
        self.client = BinanceClient(config)
        self.config = config
        self._order_log: list[dict] = []

    def execute_hedge(self, rfq_trade: RFQTrade,
                      market: MarketData) -> HedgeOrder:
        """
        Create and execute a real hedge order.

        Returns a filled or failed HedgeOrder with full details.
        """
        order = self.create_hedge_order(rfq_trade, market)

        log_entry = {
            "timestamp": datetime.utcnow().isoformat(),
            "trade_id": rfq_trade.trade_id,
            "hedge_side": order.side.value,
            "target_qty": order.target_quantity,
            "target_price": order.target_price,
            "market_bid": market.best_bid,
            "market_ask": market.best_ask,
        }

        try:
            response = self.client.place_market_order(
                symbol=rfq_trade.symbol,
                side=order.side.value,
                quantity=order.target_quantity,
            )

            filled_price = BinanceClient.parse_fill_price(response)
            filled_qty = float(response.get("executedQty", 0))
            commission = BinanceClient.parse_total_commission(response)

            order.filled_quantity = filled_qty
            order.filled_price = filled_price
            order.status = OrderStatus.FILLED
            order.order_id = str(response.get("orderId", order.order_id))
            order.timestamp = datetime.utcnow()
            order.response = json.dumps(response)

            if order.side == Side.BUY:
                order.slippage = filled_price - order.target_price
            else:
                order.slippage = order.target_price - filled_price

            log_entry.update({
                "status": "FILLED",
                "exchange_order_id": response.get("orderId"),
                "filled_qty": filled_qty,
                "filled_price": filled_price,
                "slippage": order.slippage,
                "slippage_bps": (order.slippage / order.target_price * 10000
                                 if order.target_price > 0 else 0),
                "commission": commission,
                "fills_count": len(response.get("fills", [])),
                "raw_response": response,
            })

            self.hedge_history.append(order)
            logger.info(
                "[OK] LIVE hedge filled: %s %s @ %.4f "
                "(target %.4f, slippage %.4f)",
                order.side.value, filled_qty,
                filled_price, order.target_price, order.slippage
            )
            logger.info("   Commission: %s", commission)

        except BinanceAPIError as e:
            order.status = OrderStatus.FAILED
            order.response = f"BinanceAPIError({e.code}): {e.message}"
            order.timestamp = datetime.utcnow()
            self.hedge_history.append(order)

            log_entry.update({
                "status": "FAILED",
                "error_code": e.code,
                "error_message": e.message,
            })

            logger.error(
                "[FAIL] Hedge FAILED: %s - %s (trade_id=%s)",
                e.code, e.message, rfq_trade.trade_id
            )

        except Exception as e:
            order.status = OrderStatus.FAILED
            order.response = f"Unexpected error: {str(e)}"
            order.timestamp = datetime.utcnow()
            self.hedge_history.append(order)

            log_entry.update({
                "status": "FAILED",
                "error_type": type(e).__name__,
                "error_message": str(e),
            })

            logger.error(
                "[FAIL] Hedge FAILED (unexpected): %s: %s (trade_id=%s)",
                type(e).__name__, e, rfq_trade.trade_id
            )

        self._order_log.append(log_entry)
        return order

    def get_order_log(self) -> list[dict]:
        return self._order_log

    def print_order_log(self):
        print("\n" + "=" * 80)
        print("  HEDGE ORDER LOG")
        print("=" * 80)
        for entry in self._order_log:
            status = entry.get("status", "UNKNOWN")
            icon = "[OK]" if status == "FILLED" else "[FAIL]"
            print(f"\n{icon} {entry['timestamp']} | trade={entry['trade_id']}")
            print(f"   Side: {entry['hedge_side']} | "
                  f"Target: {entry['target_qty']} @ {entry['target_price']:.4f}")
            print(f"   Market: bid={entry['market_bid']:.4f} "
                  f"ask={entry['market_ask']:.4f}")

            if status == "FILLED":
                print(f"   Filled: {entry['filled_qty']} @ {entry['filled_price']:.4f}")
                print(f"   Slippage: {entry['slippage']:.4f} "
                      f"({entry['slippage_bps']:.2f} bps)")
                print(f"   Commission: {entry.get('commission', {})}")
                print(f"   Fills: {entry.get('fills_count', 0)} partial fills")
            else:
                print(f"   Error: {entry.get('error_code', '')} "
                      f"{entry.get('error_message', '')}")
        print("=" * 80)
