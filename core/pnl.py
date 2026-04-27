"""
PnL Calculator: computes realized and unrealized profit/loss.

PnL has two conceptually distinct sources:
1. Trading PnL: profits/losses from market making activity itself.
   = Spread Income − Hedge Cost (per round-trip)
   This is what the strategy earns.

2. Inventory PnL: mark-to-market changes on un-hedged base asset exposure.
   = net_base_exposure × (current_mark − entry_price)
   This is directional risk the MM is carrying.

Realized PnL: the USDT profit/loss locked in by each completed RFQ + hedge
round-trip. Computed as the cash-flow difference between the two legs.

Portfolio Value: base_balance × mark + quote_balance. This is the bottom-line
number; it captures everything including the initial inventory.
"""

import logging
from datetime import datetime
from typing import List

from core.config import Side
from core.models import (
    RFQTrade, HedgeOrder, Position, PnLSnapshot, MarketData
)

logger = logging.getLogger(__name__)


class PnLCalculator:
    """Tracks and calculates PnL from RFQ market making."""

    def __init__(self, initial_base: float, initial_quote: float):
        self._initial_base = initial_base
        self._initial_quote = initial_quote

        # Cumulative tracking
        self._total_spread_income: float = 0.0
        self._total_hedge_cost: float = 0.0
        self._realized_pnl: float = 0.0

        # Track cost basis of un-hedged exposure for unrealized PnL
        # Weighted average entry price of net exposure from RFQ trades
        self._exposure_cost_basis: float = 0.0  # total USDT cost of net exposure
        self._net_exposure_qty: float = 0.0     # should track position.net_base_exposure

        # Trade-level records for detailed analysis
        self._trade_pnl_records: list[dict] = []

    def record_rfq_spread(self, trade: RFQTrade, mid_price: float) -> float:
        """
        Record the spread income from an RFQ trade.

        Spread income = |exec_price - mid_price| * quantity
        This is what MM earns by quoting wider than mid.
        """
        if trade.mm_side == Side.SELL:
            # MM sold at ask (above mid) → positive spread
            spread_per_unit = trade.price - mid_price
        else:
            # MM bought at bid (below mid) → positive spread
            spread_per_unit = mid_price - trade.price

        spread_income = spread_per_unit * trade.quantity
        self._total_spread_income += spread_income

        logger.info(
            f"Spread income: {spread_income:.4f} USDT "
            f"({spread_per_unit:.4f}/unit × {trade.quantity:.4f})"
        )
        return spread_income

    def record_hedge_cost(self, hedge: HedgeOrder, rfq_mid_price: float) -> float:
        """
        Record the cost of hedging (slippage from the SAME mid price used
        for spread income, ensuring consistent accounting).

        Hedge cost = adverse price movement from mid to fill.
        A positive value means the hedge was more expensive than mid.
        """
        if hedge.side == Side.BUY:
            # Bought higher than mid → cost
            cost_per_unit = hedge.filled_price - rfq_mid_price
        else:
            # Sold lower than mid → cost
            cost_per_unit = rfq_mid_price - hedge.filled_price

        hedge_cost = cost_per_unit * hedge.filled_quantity
        self._total_hedge_cost += hedge_cost

        logger.info(
            f"Hedge cost: {hedge_cost:.4f} USDT "
            f"({cost_per_unit:.4f}/unit × {hedge.filled_quantity:.4f})"
        )
        return hedge_cost

    def record_round_trip(self, trade: RFQTrade, hedge: HedgeOrder):
        """
        Record a completed round-trip (RFQ + hedge) and compute realized PnL.

        IMPORTANT: Only the HEDGED portion is realized. If hedge.filled_quantity
        < trade.quantity (due to step_size rounding), the residual quantity
        remains as unrealized exposure.

        Realized PnL uses hedge.filled_quantity (not trade.quantity):
        - MM SELL then hedge BUY:
          realized = (rfq_sell_price - hedge_buy_price) x hedged_qty
        - MM BUY then hedge SELL:
          realized = (hedge_sell_price - rfq_buy_price) x hedged_qty
        """
        hedged_qty = hedge.filled_quantity
        residual_qty = trade.quantity - hedged_qty

        if trade.mm_side == Side.SELL:
            pnl = (trade.price - hedge.filled_price) * hedged_qty
        else:
            pnl = (hedge.filled_price - trade.price) * hedged_qty

        self._realized_pnl += pnl
        self._trade_pnl_records.append({
            "trade_id": trade.trade_id,
            "hedge_id": hedge.order_id,
            "mm_side": trade.mm_side.value,
            "rfq_price": trade.price,
            "hedge_price": hedge.filled_price,
            "rfq_quantity": trade.quantity,
            "hedged_quantity": hedged_qty,
            "residual_quantity": round(residual_qty, 8),
            "pnl": round(pnl, 4),
        })

        if residual_qty > 1e-8:
            logger.warning(
                f"Partial hedge: {hedged_qty:.6f}/{trade.quantity:.6f} hedged, "
                f"residual={residual_qty:.6f} remains as open exposure"
            )

        logger.info(
            f"Round-trip PnL: {pnl:.4f} USDT "
            f"(RFQ @ {trade.price:.4f} x {hedged_qty:.6f} -> "
            f"Hedge @ {hedge.filled_price:.4f})"
        )

    def calculate_snapshot(self, position: Position,
                           market: MarketData) -> PnLSnapshot:
        """
        Generate a full PnL snapshot at the current market price.

        Key insight: when all trades are hedged (net_exposure ≈ 0),
        realized_pnl should equal quote_balance change, and unrealized ≈ 0.
        The portfolio value change relative to initial also includes the
        mark-to-market of the BASE inventory the MM started with — this is
        NOT part of trading PnL, so we separate it clearly.
        """
        mark = market.mid_price

        # Portfolio value at current mark
        portfolio_value = position.base_balance * mark + position.quote_balance

        # Initial portfolio value at CURRENT mark (not historical mark)
        # This way, changes in base asset price on the initial inventory
        # don't contaminate trading PnL.
        initial_value_at_mark = self._initial_base * mark + self._initial_quote

        # Trading PnL = portfolio change that's attributable to trading activity
        # = current_portfolio - what_portfolio_would_be_without_any_trading
        trading_pnl = portfolio_value - initial_value_at_mark

        # Unrealized = trading PnL that hasn't been locked in by round-trips
        unrealized = trading_pnl - self._realized_pnl

        snapshot = PnLSnapshot(
            mark_price=mark,
            realized_pnl=round(self._realized_pnl, 4),
            unrealized_pnl=round(unrealized, 4),
            total_pnl=round(trading_pnl, 4),
            total_spread_income=round(self._total_spread_income, 4),
            total_hedge_cost=round(self._total_hedge_cost, 4),
            net_trading_pnl=round(self._total_spread_income - self._total_hedge_cost, 4),
            portfolio_value=round(portfolio_value, 2),
        )

        logger.info(f"PnL snapshot: {snapshot}")
        return snapshot

    def get_trade_records(self) -> list[dict]:
        return self._trade_pnl_records
