"""
Position Manager: tracks MM's inventory, balances, and exposure.

After each RFQ trade and hedge, the position is updated to reflect
the new state of the MM's holdings.
"""

import logging
from core.config import Side, TradingConfig
from core.models import Position, RFQTrade, HedgeOrder

logger = logging.getLogger(__name__)


class PositionManager:
    """Manages the MM's position state across RFQ trades and hedges."""

    def __init__(self, config: TradingConfig):
        self.position = Position(
            base_balance=config.initial_base_balance,
            quote_balance=config.initial_quote_balance,
        )
        self._initial_base = config.initial_base_balance
        self._initial_quote = config.initial_quote_balance

    def apply_rfq_trade(self, trade: RFQTrade) -> Position:
        """
        Update position after an RFQ trade.

        MM side determines the inventory change:
        - MM BUY:  base_balance increases, quote_balance decreases
        - MM SELL: base_balance decreases, quote_balance increases
        """
        if trade.mm_side == Side.BUY:
            # MM bought BNB from taker → +BNB, -USDT
            self.position.base_balance += trade.quantity
            self.position.quote_balance -= trade.notional
            self.position.net_base_exposure += trade.quantity
            self.position.total_rfq_buy_qty += trade.quantity
        else:
            # MM sold BNB to taker → -BNB, +USDT
            self.position.base_balance -= trade.quantity
            self.position.quote_balance += trade.notional
            self.position.net_base_exposure -= trade.quantity
            self.position.total_rfq_sell_qty += trade.quantity

        self.position.total_rfq_trades += 1

        logger.info(f"Position after RFQ: {self.position}")
        return self.position

    def apply_hedge(self, hedge: HedgeOrder) -> Position:
        """
        Update position after a hedge fill.

        Hedge orders offset the exposure created by RFQ trades:
        - Hedge BUY:  base_balance increases, quote decreases, exposure flattens
        - Hedge SELL: base_balance decreases, quote increases, exposure flattens
        """
        if hedge.side == Side.BUY:
            self.position.base_balance += hedge.filled_quantity
            self.position.quote_balance -= hedge.filled_quantity * hedge.filled_price
            self.position.net_base_exposure += hedge.filled_quantity
        else:
            self.position.base_balance -= hedge.filled_quantity
            self.position.quote_balance += hedge.filled_quantity * hedge.filled_price
            self.position.net_base_exposure -= hedge.filled_quantity

        self.position.total_hedge_orders += 1

        logger.info(f"Position after hedge: {self.position}")
        return self.position

    def get_position(self) -> Position:
        return self.position
