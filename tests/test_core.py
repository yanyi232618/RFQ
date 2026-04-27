"""
Unit tests for the RFQ Market Making System.
"""

import unittest
import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core.config import TradingConfig, Side, MockMarketConfig
from core.models import MarketData, Position, RFQQuote, RFQTrade, HedgeOrder
from core.market_data import MockMarketDataProvider
from core.pricing import PricingEngine
from core.rfq import RFQHandler
from core.hedge import HedgeEngine
from core.position import PositionManager
from core.pnl import PnLCalculator


class TestMarketData(unittest.TestCase):
    def test_mid_price(self):
        md = MarketData(symbol="BNBUSDT", best_bid=599.0, best_ask=601.0)
        self.assertAlmostEqual(md.mid_price, 600.0)
        self.assertAlmostEqual(md.spread, 2.0)

    def test_mock_provider_returns_valid_data(self):
        provider = MockMarketDataProvider()
        md = provider.get_ticker()
        self.assertIsNotNone(md)
        self.assertGreater(md.best_bid, 0)
        self.assertGreater(md.best_ask, md.best_bid)


class TestPricingEngine(unittest.TestCase):
    def setUp(self):
        self.config = TradingConfig(base_spread_bps=30.0, inventory_skew_factor=5.0)
        self.engine = PricingEngine(self.config)
        self.market = MarketData(symbol="BNBUSDT", best_bid=599.85, best_ask=600.15)
        self.flat_position = Position(base_balance=5.0, quote_balance=5000.0,
                                      net_base_exposure=0.0)

    def test_symmetric_quote_at_zero_exposure(self):
        """With zero inventory, bid and ask should be symmetric around mid."""
        quote = self.engine.generate_quote(self.market, self.flat_position, 1.0)
        self.assertIsNotNone(quote)
        mid = self.market.mid_price
        bid_offset = mid - quote.bid_price
        ask_offset = quote.ask_price - mid
        # Should be approximately equal (symmetric)
        self.assertAlmostEqual(bid_offset, ask_offset, places=2)

    def test_spread_is_at_least_base_spread(self):
        quote = self.engine.generate_quote(self.market, self.flat_position, 1.0)
        self.assertGreaterEqual(quote.spread_bps, self.config.base_spread_bps - 0.5)

    def test_long_inventory_skews_quote_down(self):
        """When long BNB, bid should be lower (discourage more buying)."""
        long_position = Position(base_balance=8.0, quote_balance=3000.0,
                                  net_base_exposure=3.0)
        quote_flat = self.engine.generate_quote(self.market, self.flat_position, 1.0)
        quote_long = self.engine.generate_quote(self.market, long_position, 1.0)
        # Both bid and ask should shift down when long
        self.assertLess(quote_long.bid_price, quote_flat.bid_price)
        self.assertLess(quote_long.ask_price, quote_flat.ask_price)

    def test_short_inventory_skews_quote_up(self):
        """When short BNB, ask should be higher (discourage more selling)."""
        short_position = Position(base_balance=2.0, quote_balance=7000.0,
                                   net_base_exposure=-3.0)
        quote_flat = self.engine.generate_quote(self.market, self.flat_position, 1.0)
        quote_short = self.engine.generate_quote(self.market, short_position, 1.0)
        self.assertGreater(quote_short.bid_price, quote_flat.bid_price)
        self.assertGreater(quote_short.ask_price, quote_flat.ask_price)

    def test_bid_always_less_than_ask(self):
        """Quote must always have bid < ask."""
        for exposure in [-5, -2, 0, 2, 5]:
            pos = Position(net_base_exposure=exposure)
            quote = self.engine.generate_quote(self.market, pos, 1.0)
            if quote is not None:
                self.assertLess(quote.bid_price, quote.ask_price,
                                f"bid >= ask at exposure {exposure}")


class TestRFQHandler(unittest.TestCase):
    def test_taker_buy_maps_to_mm_sell(self):
        quote = RFQQuote(symbol="BNBUSDT", bid_price=599.0,
                         ask_price=601.0, quantity=1.0)
        handler = RFQHandler()
        trade = handler.execute_trade(quote, Side.BUY, 1.0)
        self.assertEqual(trade.taker_side, Side.BUY)
        self.assertEqual(trade.mm_side, Side.SELL)
        self.assertEqual(trade.price, 601.0)  # taker buys at ask

    def test_taker_sell_maps_to_mm_buy(self):
        quote = RFQQuote(symbol="BNBUSDT", bid_price=599.0,
                         ask_price=601.0, quantity=1.0)
        handler = RFQHandler()
        trade = handler.execute_trade(quote, Side.SELL, 1.0)
        self.assertEqual(trade.taker_side, Side.SELL)
        self.assertEqual(trade.mm_side, Side.BUY)
        self.assertEqual(trade.price, 599.0)  # taker sells at bid

    def test_quantity_exceeds_quote(self):
        quote = RFQQuote(symbol="BNBUSDT", bid_price=599.0,
                         ask_price=601.0, quantity=1.0)
        handler = RFQHandler()
        with self.assertRaises(ValueError):
            handler.execute_trade(quote, Side.BUY, 2.0)


class TestHedgeEngine(unittest.TestCase):
    def test_hedge_direction_after_mm_sell(self):
        """MM sold (taker bought) → MM is short → hedge BUY."""
        engine = HedgeEngine()
        trade = RFQTrade(mm_side=Side.SELL, taker_side=Side.BUY,
                         quantity=1.0, symbol="BNBUSDT")
        self.assertEqual(engine.determine_hedge_side(trade), Side.BUY)

    def test_hedge_direction_after_mm_buy(self):
        """MM bought (taker sold) → MM is long → hedge SELL."""
        engine = HedgeEngine()
        trade = RFQTrade(mm_side=Side.BUY, taker_side=Side.SELL,
                         quantity=1.0, symbol="BNBUSDT")
        self.assertEqual(engine.determine_hedge_side(trade), Side.SELL)


class TestPositionManager(unittest.TestCase):
    def setUp(self):
        self.config = TradingConfig(initial_base_balance=5.0,
                                     initial_quote_balance=5000.0)
        self.mgr = PositionManager(self.config)

    def test_rfq_buy_increases_base(self):
        trade = RFQTrade(mm_side=Side.BUY, quantity=1.0,
                         price=600.0, notional=600.0)
        pos = self.mgr.apply_rfq_trade(trade)
        self.assertAlmostEqual(pos.base_balance, 6.0)
        self.assertAlmostEqual(pos.quote_balance, 4400.0)
        self.assertAlmostEqual(pos.net_base_exposure, 1.0)

    def test_rfq_sell_decreases_base(self):
        trade = RFQTrade(mm_side=Side.SELL, quantity=1.0,
                         price=600.0, notional=600.0)
        pos = self.mgr.apply_rfq_trade(trade)
        self.assertAlmostEqual(pos.base_balance, 4.0)
        self.assertAlmostEqual(pos.quote_balance, 5600.0)
        self.assertAlmostEqual(pos.net_base_exposure, -1.0)

    def test_hedge_flattens_exposure(self):
        """After RFQ sell + hedge buy, exposure should return to ~0."""
        rfq = RFQTrade(mm_side=Side.SELL, quantity=1.0,
                       price=601.0, notional=601.0)
        self.mgr.apply_rfq_trade(rfq)

        hedge = HedgeOrder(side=Side.BUY, filled_quantity=1.0,
                           filled_price=600.5)
        pos = self.mgr.apply_hedge(hedge)
        self.assertAlmostEqual(pos.net_base_exposure, 0.0)


class TestPnLCalculator(unittest.TestCase):
    def test_round_trip_profit(self):
        """MM sells high, hedges by buying low → profit."""
        calc = PnLCalculator(5.0, 5000.0)
        trade = RFQTrade(mm_side=Side.SELL, price=601.0, quantity=1.0)
        hedge = HedgeOrder(side=Side.BUY, filled_price=600.0,
                           filled_quantity=1.0)
        calc.record_round_trip(trade, hedge)
        records = calc.get_trade_records()
        self.assertEqual(len(records), 1)
        self.assertAlmostEqual(records[0]["pnl"], 1.0)

    def test_round_trip_loss(self):
        """MM sells low, hedges by buying high → loss."""
        calc = PnLCalculator(5.0, 5000.0)
        trade = RFQTrade(mm_side=Side.SELL, price=600.0, quantity=1.0)
        hedge = HedgeOrder(side=Side.BUY, filled_price=601.0,
                           filled_quantity=1.0)
        calc.record_round_trip(trade, hedge)
        records = calc.get_trade_records()
        self.assertAlmostEqual(records[0]["pnl"], -1.0)


if __name__ == "__main__":
    unittest.main()
