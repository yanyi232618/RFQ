"""
Market data provider: mock random walk and live Binance ticker.
"""

import random
import time
import logging
from datetime import datetime
from typing import Optional

from core.config import MockMarketConfig, TradingConfig
from core.models import MarketData

logger = logging.getLogger(__name__)


class MockMarketDataProvider:
    """
    Simulates a reference exchange's best bid/ask using a random walk.
    Useful for testing without network dependency.
    """

    def __init__(self, config: MockMarketConfig = MockMarketConfig()):
        self.config = config
        self._mid_price = config.initial_mid_price
        self._tick_count = 0

    def get_ticker(self, symbol: str = "BNBUSDT") -> MarketData:
        """Generate a simulated bid/ask around a random-walking mid price."""
        # Random walk: mid_price changes by a small percentage each tick
        change_pct = random.gauss(0, self.config.volatility)
        self._mid_price *= (1 + change_pct)
        self._tick_count += 1

        # Build bid/ask around mid with the configured exchange spread
        half_spread = self._mid_price * (self.config.bid_ask_spread_bps / 10000 / 2)
        best_bid = self._mid_price - half_spread
        best_ask = self._mid_price + half_spread

        md = MarketData(
            symbol=symbol,
            best_bid=round(best_bid, 4),
            best_ask=round(best_ask, 4),
            timestamp=datetime.utcnow(),
        )
        logger.debug(f"Mock tick #{self._tick_count}: {md}")
        return md

    def get_simulated_fill_price(self, side: str, quantity: float,
                                 current_md: MarketData) -> float:
        """
        Simulate the price at which a hedge order fills on the exchange.
        Includes realistic slippage based on side and a small random component.
        """
        # For a BUY hedge, we lift the ask; for SELL, we hit the bid
        if side == "BUY":
            base_price = current_md.best_ask
            # Small random slippage (0 to 3 bps adverse)
            slippage_bps = random.uniform(0, 3)
            fill_price = base_price * (1 + slippage_bps / 10000)
        else:
            base_price = current_md.best_bid
            slippage_bps = random.uniform(0, 3)
            fill_price = base_price * (1 - slippage_bps / 10000)

        return round(fill_price, 4)


class BinanceMarketDataProvider:
    """
    Fetches real-time BNB/USDT best bid/ask from Binance REST API.
    Uses the /api/v3/ticker/bookTicker endpoint for minimal latency.
    """

    def __init__(self, config: TradingConfig = TradingConfig()):
        self.config = config
        self._base_url = config.binance_rest_url

    def get_ticker(self, symbol: str = "BNBUSDT") -> Optional[MarketData]:
        """Fetch best bid/ask from Binance."""
        try:
            import urllib.request
            import json

            url = f"{self._base_url}/api/v3/ticker/bookTicker?symbol={symbol}"
            req = urllib.request.Request(url)
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode())

            md = MarketData(
                symbol=data["symbol"],
                best_bid=float(data["bidPrice"]),
                best_ask=float(data["askPrice"]),
                timestamp=datetime.utcnow(),
            )
            logger.info(f"Binance ticker: {md}")
            return md

        except Exception as e:
            logger.error(f"Failed to fetch Binance ticker: {e}")
            return None


def create_market_data_provider(config: TradingConfig):
    """Factory: return mock or live provider based on config."""
    if config.use_live_data:
        logger.info("Using LIVE Binance market data")
        return BinanceMarketDataProvider(config)
    else:
        logger.info("Using MOCK market data")
        return MockMarketDataProvider()
