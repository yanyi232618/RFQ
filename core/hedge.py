"""
Hedge Engine: offsets RFQ exposure by placing orders on the hedge venue.

Core logic:
- After MM SELLS base (taker bought), MM is now SHORT → hedge by BUYING on exchange
- After MM BUYS base (taker sold), MM is now LONG → hedge by SELLING on exchange

In Stage 1, hedges are simulated. Stage 2 will upgrade this to real Binance API calls.
"""

import logging
from datetime import datetime
from typing import Optional

from core.config import Side, OrderStatus
from core.models import RFQTrade, HedgeOrder, MarketData

logger = logging.getLogger(__name__)


class HedgeEngine:
    """Manages hedge order generation and execution (simulated in Stage 1)."""

    def __init__(self):
        self.hedge_history: list[HedgeOrder] = []

    def determine_hedge_side(self, rfq_trade: RFQTrade) -> Side:
        """
        Determine which side the hedge order should be.

        The hedge is ALWAYS the same direction as the taker's action,
        because we need to offset the MM's resulting exposure:

        - Taker BUY (MM sold BNB) → MM is short BNB → hedge BUY BNB
        - Taker SELL (MM bought BNB) → MM is long BNB → hedge SELL BNB

        Equivalently: hedge_side == taker_side (or opposite of mm_side)
        """
        if rfq_trade.mm_side == Side.SELL:
            # MM sold base → now short → buy to cover
            return Side.BUY
        else:
            # MM bought base → now long → sell to flatten
            return Side.SELL

    def create_hedge_order(self, rfq_trade: RFQTrade,
                           market: MarketData) -> HedgeOrder:
        """
        Create a hedge order for a given RFQ trade.

        Args:
            rfq_trade: The RFQ trade to hedge
            market: Current market data for price reference

        Returns:
            HedgeOrder (PENDING status)
        """
        hedge_side = self.determine_hedge_side(rfq_trade)

        # Target price is the current exchange price on the relevant side
        if hedge_side == Side.BUY:
            target_price = market.best_ask  # we'd lift the ask
        else:
            target_price = market.best_bid  # we'd hit the bid

        order = HedgeOrder(
            trade_id=rfq_trade.trade_id,
            symbol=rfq_trade.symbol,
            side=hedge_side,
            target_quantity=rfq_trade.quantity,
            target_price=target_price,
        )

        logger.info(
            f"Hedge order created: {hedge_side.value} {rfq_trade.quantity:.4f} "
            f"@ target {target_price:.4f} (for RFQ trade {rfq_trade.trade_id})"
        )
        return order

    def simulate_fill(self, order: HedgeOrder,
                      fill_price: float) -> HedgeOrder:
        """
        Simulate filling a hedge order at a given price.

        In production, this would be replaced by actual exchange execution.
        """
        order.filled_quantity = order.target_quantity
        order.filled_price = fill_price
        order.slippage = fill_price - order.target_price
        if order.side == Side.SELL:
            # For sells, negative slippage is adverse (filled lower than target)
            order.slippage = order.target_price - fill_price
        order.status = OrderStatus.FILLED
        order.timestamp = datetime.utcnow()

        self.hedge_history.append(order)

        logger.info(f"Hedge filled: {order}")
        logger.info(
            f"  Slippage: {order.slippage:.4f} "
            f"({order.slippage / order.target_price * 10000:.2f} bps)"
        )
        return order

    def simulate_failure(self, order: HedgeOrder,
                         reason: str = "Simulated failure") -> HedgeOrder:
        """Simulate a hedge order failure for testing error handling."""
        order.status = OrderStatus.FAILED
        order.response = reason
        order.timestamp = datetime.utcnow()
        self.hedge_history.append(order)

        logger.error(f"Hedge FAILED: {order} reason={reason}")
        return order
