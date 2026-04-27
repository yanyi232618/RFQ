"""
Tests for Stage 2 components: BinanceClient and LiveHedgeEngine.

These tests cover:
- Quantity/price adjustment to comply with exchange filters
- Notional validation
- Fill price parsing from order responses
- Commission extraction
- Error handling
"""

import unittest
import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from decimal import Decimal
from core.binance_client import BinanceClient, BinanceAPIError, SymbolFilters
from core.config import TradingConfig


class TestSymbolFilters(unittest.TestCase):
    """Test quantity and price adjustment logic."""

    def setUp(self):
        self.config = TradingConfig(
            binance_api_key="test",
            binance_api_secret="test",
            use_testnet=True,
        )
        self.client = BinanceClient(self.config)

        # Manually inject cached filters (avoid real API call)
        self.client._filters_cache["BNBUSDT"] = SymbolFilters(
            symbol="BNBUSDT",
            min_qty=Decimal("0.01"),
            max_qty=Decimal("9000"),
            step_size=Decimal("0.01"),
            min_price=Decimal("0.10"),
            max_price=Decimal("100000"),
            tick_size=Decimal("0.10"),
            min_notional=Decimal("10"),
            base_asset_precision=8,
            quote_asset_precision=8,
        )

    def test_adjust_quantity_rounds_down(self):
        """Quantity should round DOWN to step_size, not round nearest."""
        qty = self.client.adjust_quantity("BNBUSDT", 1.2345)
        self.assertEqual(qty, Decimal("1.23"))  # not 1.24

    def test_adjust_quantity_exact(self):
        qty = self.client.adjust_quantity("BNBUSDT", 1.23)
        self.assertEqual(qty, Decimal("1.23"))

    def test_adjust_quantity_below_min(self):
        """Below min_qty should return 0."""
        qty = self.client.adjust_quantity("BNBUSDT", 0.005)
        self.assertEqual(qty, Decimal("0"))

    def test_adjust_quantity_at_min(self):
        qty = self.client.adjust_quantity("BNBUSDT", 0.01)
        self.assertEqual(qty, Decimal("0.01"))

    def test_adjust_price_rounds_to_tick(self):
        price = self.client.adjust_price("BNBUSDT", 600.45)
        self.assertEqual(price, Decimal("600.4"))  # tick_size=0.10

    def test_adjust_price_exact_tick(self):
        price = self.client.adjust_price("BNBUSDT", 600.50)
        self.assertEqual(price, Decimal("600.5"))

    def test_check_notional_pass(self):
        # 1.0 BNB * 600 USDT = 600 > min_notional 10
        self.assertTrue(self.client.check_notional("BNBUSDT", Decimal("1.0"), 600.0))

    def test_check_notional_fail(self):
        # 0.01 BNB * 600 USDT = 6 < min_notional 10
        self.assertFalse(self.client.check_notional("BNBUSDT", Decimal("0.01"), 600.0))

    def test_step_size_precision_edge_case(self):
        """Test with very fine step size like 0.001."""
        self.client._filters_cache["TESTUSDT"] = SymbolFilters(
            symbol="TESTUSDT",
            min_qty=Decimal("0.001"),
            max_qty=Decimal("9000"),
            step_size=Decimal("0.001"),
            tick_size=Decimal("0.01"),
            min_notional=Decimal("5"),
        )
        qty = self.client.adjust_quantity("TESTUSDT", 1.23456)
        self.assertEqual(qty, Decimal("1.234"))

    def test_step_size_integer(self):
        """Test with integer step size (like some tokens)."""
        self.client._filters_cache["XRPUSDT"] = SymbolFilters(
            symbol="XRPUSDT",
            min_qty=Decimal("1"),
            max_qty=Decimal("9000000"),
            step_size=Decimal("1"),
            tick_size=Decimal("0.0001"),
            min_notional=Decimal("5"),
        )
        qty = self.client.adjust_quantity("XRPUSDT", 15.7)
        self.assertEqual(qty, Decimal("15"))


class TestFillParsing(unittest.TestCase):
    """Test order response parsing."""

    def test_single_fill(self):
        response = {
            "executedQty": "1.0",
            "fills": [
                {"price": "600.50", "qty": "1.0",
                 "commission": "0.001", "commissionAsset": "BNB"}
            ]
        }
        price = BinanceClient.parse_fill_price(response)
        self.assertAlmostEqual(price, 600.50)

    def test_multiple_fills_vwap(self):
        """Multi-fill should return volume-weighted average price."""
        response = {
            "executedQty": "3.0",
            "fills": [
                {"price": "600.00", "qty": "1.0",
                 "commission": "0.001", "commissionAsset": "BNB"},
                {"price": "601.00", "qty": "2.0",
                 "commission": "0.002", "commissionAsset": "BNB"},
            ]
        }
        price = BinanceClient.parse_fill_price(response)
        expected = (600.0 * 1.0 + 601.0 * 2.0) / 3.0  # 600.6667
        self.assertAlmostEqual(price, expected, places=4)

    def test_no_fills_fallback(self):
        """Without fills array, fallback to cummulativeQuoteQty / executedQty."""
        response = {
            "executedQty": "2.0",
            "cummulativeQuoteQty": "1201.0",
            "fills": []
        }
        price = BinanceClient.parse_fill_price(response)
        self.assertAlmostEqual(price, 600.50)

    def test_commission_parsing(self):
        response = {
            "fills": [
                {"price": "600", "qty": "1.0",
                 "commission": "0.001", "commissionAsset": "BNB"},
                {"price": "601", "qty": "1.0",
                 "commission": "0.601", "commissionAsset": "USDT"},
                {"price": "602", "qty": "1.0",
                 "commission": "0.002", "commissionAsset": "BNB"},
            ]
        }
        commission = BinanceClient.parse_total_commission(response)
        self.assertAlmostEqual(commission["BNB"], 0.003)
        self.assertAlmostEqual(commission["USDT"], 0.601)


class TestBinanceAPIError(unittest.TestCase):
    def test_error_formatting(self):
        err = BinanceAPIError(-1013, "Filter failure: MIN_NOTIONAL")
        self.assertEqual(err.code, -1013)
        self.assertIn("MIN_NOTIONAL", str(err))

    def test_common_error_codes(self):
        """Document common Binance error codes for reference."""
        errors = {
            -1013: "Filter failure (LOT_SIZE, MIN_NOTIONAL, etc)",
            -1021: "Timestamp outside recvWindow",
            -1022: "Invalid signature",
            -2010: "Insufficient balance",
            -1100: "Illegal characters in parameter",
        }
        for code, desc in errors.items():
            err = BinanceAPIError(code, desc)
            self.assertEqual(err.code, code)


class TestCredentialValidation(unittest.TestCase):
    def test_signed_request_without_credentials(self):
        """Signed request without API key should raise clear error."""
        config = TradingConfig(binance_api_key="", binance_api_secret="")
        client = BinanceClient(config)
        with self.assertRaises(BinanceAPIError) as ctx:
            client._request("GET", "/api/v3/account", signed=True)
        self.assertIn("API key and secret required", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
