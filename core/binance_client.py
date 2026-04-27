"""
Binance API Client for Stage 2 hedge execution.

Responsibilities:
1. HMAC-SHA256 request signing
2. Fetch and cache symbol filters (tick size, step size, min notional)
3. Place MARKET orders for hedging
4. Handle errors and edge cases from the exchange

Supports both Testnet (https://testnet.binance.vision) and
Production (https://api.binance.com) — controlled by config.
"""

import hashlib
import hmac
import json
import logging
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional
from decimal import Decimal, ROUND_DOWN

from core.config import TradingConfig

logger = logging.getLogger(__name__)


@dataclass
class SymbolFilters:
    """Parsed trading rules for a symbol from GET /api/v3/exchangeInfo."""

    symbol: str = ""

    # LOT_SIZE filter — constrains quantity
    min_qty: Decimal = Decimal("0")
    max_qty: Decimal = Decimal("0")
    step_size: Decimal = Decimal("0")   # quantity must be multiple of this

    # PRICE_FILTER — constrains price (relevant for LIMIT orders)
    min_price: Decimal = Decimal("0")
    max_price: Decimal = Decimal("0")
    tick_size: Decimal = Decimal("0")   # price must be multiple of this

    # NOTIONAL filter — minimum order value (price × quantity)
    min_notional: Decimal = Decimal("0")

    # Precision
    base_asset_precision: int = 8
    quote_asset_precision: int = 8

    def __str__(self) -> str:
        return (f"[Filters {self.symbol}] step_size={self.step_size} "
                f"tick_size={self.tick_size} min_notional={self.min_notional} "
                f"min_qty={self.min_qty}")


class BinanceClient:
    """
    Low-level Binance REST API client with HMAC-SHA256 signing.

    Usage:
        client = BinanceClient(config)
        filters = client.get_symbol_filters("BNBUSDT")
        response = client.place_market_order("BNBUSDT", "BUY", 0.5)
    """

    def __init__(self, config: TradingConfig):
        self.config = config
        if config.use_testnet:
            self._base_url = config.binance_testnet_url
        else:
            self._base_url = config.binance_rest_url
        self._api_key = config.binance_api_key
        self._api_secret = config.binance_api_secret

        # Cached symbol filters
        self._filters_cache: dict[str, SymbolFilters] = {}

        logger.info(f"BinanceClient initialized: base_url={self._base_url} "
                     f"testnet={config.use_testnet}")

    # ── Request Infrastructure ──────────────────────────────────────

    def _sign(self, query_string: str) -> str:
        """Generate HMAC-SHA256 signature for signed endpoints."""
        return hmac.new(
            self._api_secret.encode("utf-8"),
            query_string.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def _request(self, method: str, path: str, params: dict = None,
                 signed: bool = False) -> dict:
        """
        Send an HTTP request to Binance API.

        Args:
            method: "GET" or "POST"
            path: API endpoint path (e.g., "/api/v3/order")
            params: Query parameters
            signed: Whether to add timestamp + signature

        Returns:
            Parsed JSON response

        Raises:
            BinanceAPIError: On non-200 responses
        """
        params = params or {}

        if signed:
            if not self._api_key or not self._api_secret:
                raise BinanceAPIError(
                    -1, "API key and secret required for signed requests. "
                    "Set binance_api_key and binance_api_secret in config."
                )
            params["timestamp"] = int(time.time() * 1000)
            # Percent-encode before signing (required since 2025-12-17 on testnet)
            query_string = urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
            signature = self._sign(query_string)
            query_string += f"&signature={signature}"
        else:
            query_string = urllib.parse.urlencode(params) if params else ""

        url = f"{self._base_url}{path}"
        if query_string:
            if method == "GET":
                url += f"?{query_string}"
                body = None
            else:
                body = query_string.encode("utf-8")
        else:
            body = None

        headers = {"X-MBX-APIKEY": self._api_key} if self._api_key else {}
        if method == "POST":
            headers["Content-Type"] = "application/x-www-form-urlencoded"

        logger.debug(f"API request: {method} {url}")

        req = urllib.request.Request(url, data=body, headers=headers, method=method)

        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode())
                logger.debug(f"API response: {json.dumps(data)[:500]}")
                return data
        except urllib.error.HTTPError as e:
            error_body = e.read().decode()
            try:
                error_data = json.loads(error_body)
                code = error_data.get("code", e.code)
                msg = error_data.get("msg", error_body)
            except json.JSONDecodeError:
                code = e.code
                msg = error_body
            logger.error(f"Binance API error: code={code} msg={msg}")
            raise BinanceAPIError(code, msg)
        except Exception as e:
            logger.error(f"Request failed: {e}")
            raise

    # ── Public Endpoints ────────────────────────────────────────────

    def get_server_time(self) -> int:
        """GET /api/v3/time — useful for checking connectivity."""
        data = self._request("GET", "/api/v3/time")
        return data["serverTime"]

    def get_book_ticker(self, symbol: str) -> dict:
        """GET /api/v3/ticker/bookTicker — best bid/ask for a symbol."""
        return self._request("GET", "/api/v3/ticker/bookTicker",
                             params={"symbol": symbol})

    def get_symbol_filters(self, symbol: str,
                           force_refresh: bool = False) -> SymbolFilters:
        """
        Fetch and parse symbol trading rules from exchangeInfo.

        Caches the result to avoid repeated API calls.
        These filters determine:
        - step_size: quantity precision (e.g., 0.01 means qty must be like 1.23)
        - tick_size: price precision (e.g., 0.10 means price must be like 600.10)
        - min_notional: minimum order value in quote asset
        - min_qty / max_qty: quantity bounds
        """
        if symbol in self._filters_cache and not force_refresh:
            return self._filters_cache[symbol]

        data = self._request("GET", "/api/v3/exchangeInfo",
                             params={"symbol": symbol})

        if not data.get("symbols"):
            raise BinanceAPIError(-1, f"Symbol {symbol} not found in exchangeInfo")

        sym_info = data["symbols"][0]
        filters = SymbolFilters(
            symbol=symbol,
            base_asset_precision=sym_info.get("baseAssetPrecision", 8),
            quote_asset_precision=sym_info.get("quoteAssetPrecision", 8),
        )

        for f in sym_info.get("filters", []):
            filter_type = f["filterType"]

            if filter_type == "LOT_SIZE":
                filters.min_qty = Decimal(f["minQty"])
                filters.max_qty = Decimal(f["maxQty"])
                filters.step_size = Decimal(f["stepSize"])

            elif filter_type == "PRICE_FILTER":
                filters.min_price = Decimal(f["minPrice"])
                filters.max_price = Decimal(f["maxPrice"])
                filters.tick_size = Decimal(f["tickSize"])

            elif filter_type == "NOTIONAL":
                filters.min_notional = Decimal(f.get("minNotional", "0"))

            elif filter_type == "MIN_NOTIONAL":
                # Older format, some symbols still use this
                filters.min_notional = Decimal(f.get("minNotional", "0"))

        self._filters_cache[symbol] = filters
        logger.info(f"Loaded symbol filters: {filters}")
        return filters

    # ── Quantity/Price Adjustment ───────────────────────────────────

    def adjust_quantity(self, symbol: str, raw_qty: float) -> Decimal:
        """
        Adjust quantity to comply with LOT_SIZE filter.

        Rounds DOWN to the nearest step_size. We round down (not nearest)
        because rounding up could exceed our intended exposure.

        Example: step_size=0.01, raw_qty=1.2345 → 1.23
        """
        filters = self.get_symbol_filters(symbol)
        qty = Decimal(str(raw_qty))

        if filters.step_size > 0:
            # Floor to step size
            qty = (qty / filters.step_size).to_integral_value(
                rounding=ROUND_DOWN
            ) * filters.step_size

        # Clamp to [min_qty, max_qty]
        if qty < filters.min_qty:
            logger.warning(
                f"Quantity {qty} below min_qty {filters.min_qty} for {symbol}"
            )
            return Decimal("0")

        if filters.max_qty > 0 and qty > filters.max_qty:
            qty = filters.max_qty
            logger.warning(f"Quantity clamped to max_qty {qty}")

        return qty

    def adjust_price(self, symbol: str, raw_price: float) -> Decimal:
        """Adjust price to comply with PRICE_FILTER tick_size."""
        filters = self.get_symbol_filters(symbol)
        price = Decimal(str(raw_price))

        if filters.tick_size > 0:
            price = (price / filters.tick_size).to_integral_value(
                rounding=ROUND_DOWN
            ) * filters.tick_size

        return price

    def check_notional(self, symbol: str, qty: Decimal,
                       price: float) -> bool:
        """Check if order meets minimum notional requirement."""
        filters = self.get_symbol_filters(symbol)
        notional = qty * Decimal(str(price))
        if notional < filters.min_notional:
            logger.warning(
                f"Notional {notional} below min {filters.min_notional} "
                f"for {symbol}"
            )
            return False
        return True

    # ── Trading Endpoints ───────────────────────────────────────────

    def place_market_order(self, symbol: str, side: str,
                           quantity: float) -> dict:
        """
        Place a MARKET order on Binance.

        Uses MARKET type for immediate execution at best available price.
        The response type is FULL to get fill details including actual
        execution price and any commission.

        Args:
            symbol: Trading pair (e.g., "BNBUSDT")
            side: "BUY" or "SELL"
            quantity: Amount of base asset to trade

        Returns:
            Full order response from Binance

        Raises:
            BinanceAPIError: On order rejection or API failure
        """
        # Adjust quantity to comply with exchange rules
        adj_qty = self.adjust_quantity(symbol, quantity)
        if adj_qty <= 0:
            raise BinanceAPIError(
                -1100, f"Adjusted quantity is zero or negative. "
                f"Raw: {quantity}, Adjusted: {adj_qty}"
            )

        # Get current price for notional check
        ticker = self.get_book_ticker(symbol)
        ref_price = float(ticker["askPrice"]) if side == "BUY" else float(ticker["bidPrice"])
        if not self.check_notional(symbol, adj_qty, ref_price):
            raise BinanceAPIError(
                -1013, f"Order notional ({adj_qty * Decimal(str(ref_price))}) "
                f"below minimum. Increase quantity."
            )

        params = {
            "symbol": symbol,
            "side": side,
            "type": "MARKET",
            "quantity": str(adj_qty),
            "newOrderRespType": "FULL",
        }

        logger.info(
            f"Placing MARKET order: {side} {adj_qty} {symbol} "
            f"(raw_qty={quantity})"
        )

        response = self._request("POST", "/api/v3/order",
                                  params=params, signed=True)

        logger.info(
            f"Order response: orderId={response.get('orderId')} "
            f"status={response.get('status')} "
            f"executedQty={response.get('executedQty')} "
            f"fills={len(response.get('fills', []))}"
        )
        return response

    def get_account(self) -> dict:
        """GET /api/v3/account — fetch account balances (signed)."""
        return self._request("GET", "/api/v3/account", signed=True)

    # ── Utility ─────────────────────────────────────────────────────

    @staticmethod
    def parse_fill_price(order_response: dict) -> float:
        """
        Calculate the volume-weighted average fill price from an order response.

        A single MARKET order can be filled across multiple price levels
        in the order book. This computes the effective average price.
        """
        fills = order_response.get("fills", [])
        if not fills:
            # Fallback: use cummulativeQuoteQty / executedQty
            exec_qty = float(order_response.get("executedQty", 0))
            cum_quote = float(order_response.get("cummulativeQuoteQty", 0))
            if exec_qty > 0:
                return cum_quote / exec_qty
            return 0.0

        total_qty = sum(float(f["qty"]) for f in fills)
        total_cost = sum(float(f["qty"]) * float(f["price"]) for f in fills)

        if total_qty > 0:
            return total_cost / total_qty
        return 0.0

    @staticmethod
    def parse_total_commission(order_response: dict) -> dict[str, float]:
        """Extract total commission by asset from fill details."""
        commissions: dict[str, float] = {}
        for f in order_response.get("fills", []):
            asset = f["commissionAsset"]
            amount = float(f["commission"])
            commissions[asset] = commissions.get(asset, 0) + amount
        return commissions


class BinanceAPIError(Exception):
    """Custom exception for Binance API errors."""

    def __init__(self, code: int, message: str):
        self.code = code
        self.message = message
        super().__init__(f"BinanceAPIError({code}): {message}")
