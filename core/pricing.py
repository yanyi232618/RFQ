"""
Pricing Engine: generates RFQ bid/ask quotes.

Key logic:
1. Start with the reference mid price from the exchange
2. Apply a base spread (our profit margin)
3. Adjust spread based on current inventory (inventory skew)
   - If we're long too much BNB, lower the bid (discourage buying more)
     and lower the ask (encourage selling BNB back to us)
   - Vice versa if we're short BNB
4. Check inventory limits before quoting
"""

import logging
from typing import Optional

from core.config import TradingConfig, Side
from core.models import MarketData, RFQQuote, Position

logger = logging.getLogger(__name__)


class PricingEngine:
    """
    Generates RFQ quotes based on:
    - Reference market mid price
    - Configurable base spread
    - Inventory-aware skew adjustment
    """

    def __init__(self, config: TradingConfig):
        self.config = config

    def generate_quote(self, market: MarketData, position: Position,
                       quantity: float) -> Optional[RFQQuote]:
        """
        Generate a bid/ask quote for the given quantity.

        Returns None if inventory limits would be breached.
        """
        mid = market.mid_price

        # --- Step 1: Base spread ---
        # Half spread on each side of mid
        half_spread_bps = self.config.base_spread_bps / 2
        half_spread = mid * (half_spread_bps / 10000)

        # --- Step 2: Inventory skew adjustment ---
        # net_exposure > 0 means we're long BNB (risk: price drops)
        # net_exposure < 0 means we're short BNB (risk: price rises)
        exposure = position.net_base_exposure
        skew_bps = exposure * self.config.inventory_skew_factor
        skew = mid * (skew_bps / 10000)

        # When long BNB (exposure > 0):
        #   - skew > 0
        #   - bid shifts DOWN more (less willing to buy more BNB)
        #   - ask shifts DOWN (more willing to sell BNB to reduce position)
        # When short BNB (exposure < 0):
        #   - skew < 0 (negative)
        #   - bid shifts UP (more willing to buy BNB to cover short)
        #   - ask shifts UP more (less willing to sell more BNB)

        bid_price = mid - half_spread - skew
        ask_price = mid + half_spread - skew

        # --- Step 3: Inventory limit check ---
        # If taker buys (MM sells), MM exposure decreases
        # If taker sells (MM buys), MM exposure increases
        if exposure + quantity > self.config.max_inventory_long:
            logger.warning(
                f"Inventory limit: buying {quantity} would exceed max long "
                f"({exposure + quantity:.4f} > {self.config.max_inventory_long})"
            )
            # Could choose to not quote, or widen spread dramatically
            # Here we still quote but with a massive penalty on the bid
            bid_price = mid - half_spread * 5

        if exposure - quantity < self.config.max_inventory_short:
            logger.warning(
                f"Inventory limit: selling {quantity} would exceed max short "
                f"({exposure - quantity:.4f} < {self.config.max_inventory_short})"
            )
            ask_price = mid + half_spread * 5

        # Ensure bid < ask (sanity)
        if bid_price >= ask_price:
            logger.error(f"Invalid quote: bid={bid_price:.4f} >= ask={ask_price:.4f}")
            return None

        actual_spread_bps = (ask_price - bid_price) / mid * 10000

        quote = RFQQuote(
            symbol=market.symbol,
            bid_price=round(bid_price, 4),
            ask_price=round(ask_price, 4),
            mid_price=round(mid, 4),
            spread_bps=round(actual_spread_bps, 2),
            quantity=quantity,
        )

        logger.info(f"Generated quote: {quote}")
        logger.debug(
            f"  mid={mid:.4f} half_spread={half_spread:.4f} "
            f"exposure={exposure:.4f} skew={skew:.4f}"
        )
        return quote
