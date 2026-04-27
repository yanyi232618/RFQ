"""
Configuration and constants for the RFQ Market Making System.
"""

from dataclasses import dataclass, field
from enum import Enum


class Side(Enum):
    BUY = "BUY"
    SELL = "SELL"


class OrderStatus(Enum):
    PENDING = "PENDING"
    FILLED = "FILLED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


@dataclass
class TradingConfig:
    """Core trading parameters."""

    # Trading pair
    base_asset: str = "BNB"
    quote_asset: str = "USDT"
    symbol: str = "BNBUSDT"

    # Spread parameters (in basis points, 1 bp = 0.01%)
    base_spread_bps: float = 30.0  # 30 bps = 0.30% total spread

    # Inventory-based spread adjustment
    # When inventory is skewed, widen spread on the risky side
    inventory_skew_factor: float = 5.0  # additional bps per unit of inventory imbalance

    # Maximum inventory limits (in base asset units)
    max_inventory_long: float = 10.0   # max BNB long position
    max_inventory_short: float = -10.0  # max BNB short position

    # Hedge settings
    hedge_immediately: bool = True  # hedge right after RFQ fill

    # Initial balances for simulation
    initial_base_balance: float = 5.0     # 5 BNB
    initial_quote_balance: float = 5000.0  # 5000 USDT

    # Binance API (for real market data)
    binance_rest_url: str = "https://api.binance.com"
    use_live_data: bool = False  # start with mock, can switch to live

    # Binance Testnet (Stage 2 - hedge execution)
    binance_testnet_url: str = "https://testnet.binance.vision"
    binance_api_key: str = ""
    binance_api_secret: str = ""
    use_testnet: bool = True  # True = testnet, False = production (use with extreme caution)


@dataclass
class MockMarketConfig:
    """Configuration for mock market data."""
    initial_mid_price: float = 600.0   # BNB/USDT starting price
    volatility: float = 0.002          # per-tick volatility (0.2%)
    tick_interval_ms: int = 1000       # price update interval
    bid_ask_spread_bps: float = 5.0    # exchange-level spread (5 bps)
