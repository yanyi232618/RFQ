"""
RFQ Handler: manages the quote → trade lifecycle.

Simulates the taker's interaction:
1. Taker requests a quote for a given quantity
2. MM generates bid/ask
3. Taker decides to buy or sell at the quoted price
4. Trade is recorded
"""

import logging
from datetime import datetime

from core.config import Side
from core.models import RFQQuote, RFQTrade

logger = logging.getLogger(__name__)


class RFQHandler:
    """Handles RFQ quote requests and trade execution."""

    def __init__(self):
        self.trade_history: list[RFQTrade] = []

    def execute_trade(self, quote: RFQQuote, taker_side: Side,
                      quantity: float) -> RFQTrade:
        """
        Execute an RFQ trade against a quote.

        Args:
            quote: The quote to trade against
            taker_side: BUY or SELL from the taker's perspective
            quantity: Amount of base asset to trade

        Returns:
            RFQTrade with execution details

        Key insight:
            - Taker BUY → taker lifts the ask → MM SELLS base asset
            - Taker SELL → taker hits the bid → MM BUYS base asset
        """
        if quantity > quote.quantity:
            raise ValueError(
                f"Requested quantity {quantity} exceeds quote quantity {quote.quantity}"
            )

        if taker_side == Side.BUY:
            # Taker buys at the ask price, MM sells
            exec_price = quote.ask_price
            mm_side = Side.SELL
        else:
            # Taker sells at the bid price, MM buys
            exec_price = quote.bid_price
            mm_side = Side.BUY

        trade = RFQTrade(
            quote_id=quote.quote_id,
            symbol=quote.symbol,
            taker_side=taker_side,
            mm_side=mm_side,
            price=exec_price,
            quantity=quantity,
            notional=round(exec_price * quantity, 4),
        )

        self.trade_history.append(trade)

        logger.info(f"RFQ trade executed: {trade}")
        logger.info(
            f"  Taker {taker_side.value} {quantity:.4f} {quote.symbol} "
            f"@ {exec_price:.4f} → MM {mm_side.value}"
        )

        return trade
