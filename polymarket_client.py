"""
Polymarket API Client with authentication for the CLOB (Central Limit Order Book).
Handles market data fetching and authenticated order operations.
"""

import hashlib
import hmac
import json
import time
import logging
from datetime import datetime, timezone
from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass
from enum import Enum

import requests
from eth_account import Account
from eth_account.messages import encode_defunct
from web3 import Web3

from config import PolymarketConfig, DEFAULT_CONFIG


logger = logging.getLogger(__name__)


class OrderSide(Enum):
    """Order side enumeration."""
    BUY = "BUY"
    SELL = "SELL"


class OrderType(Enum):
    """Order type enumeration."""
    GTC = "GTC"  # Good Till Cancelled
    GTD = "GTD"  # Good Till Date
    FOK = "FOK"  # Fill Or Kill
    IOC = "IOC"  # Immediate Or Cancel


@dataclass
class OrderBook:
    """Order book data structure."""
    token_id: str
    bids: List[Dict[str, float]]  # [{price, size}, ...]
    asks: List[Dict[str, float]]  # [{price, size}, ...]
    best_bid: float
    best_ask: float
    spread: float
    timestamp: datetime


@dataclass
class Market:
    """Market data structure."""
    condition_id: str
    question: str
    description: str
    outcomes: List[str]
    outcome_prices: List[float]
    token_ids: List[str]
    volume: float
    liquidity: float
    end_date: datetime
    active: bool
    slug: str


@dataclass
class Order:
    """Order data structure."""
    order_id: str
    market_id: str
    token_id: str
    side: OrderSide
    price: float
    size: float
    filled_size: float
    status: str
    created_at: datetime


class PolymarketClient:
    """
    Polymarket API client for fetching market data and placing orders.

    Supports both unauthenticated (market data) and authenticated (trading) operations.
    """

    def __init__(self, config: PolymarketConfig = None):
        """Initialize the Polymarket client."""
        self.config = config or DEFAULT_CONFIG.polymarket
        self.session = requests.Session()
        self.session.headers.update({
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "PolymarketArbitrageBot/1.0"
        })

        # Initialize Web3 for signing if private key is available
        self.web3 = Web3()
        self.account = None
        if self.config.private_key:
            try:
                self.account = Account.from_key(self.config.private_key)
                logger.info(f"Wallet initialized: {self.account.address}")
            except Exception as e:
                logger.warning(f"Failed to initialize wallet: {e}")

    # ==================== Authentication ====================

    def _create_signature(self, timestamp: int, method: str, path: str, body: str = "") -> str:
        """Create HMAC signature for authenticated requests."""
        message = f"{timestamp}{method}{path}{body}"
        signature = hmac.new(
            self.config.api_secret.encode(),
            message.encode(),
            hashlib.sha256
        ).hexdigest()
        return signature

    def _create_l1_signature(self, message: str) -> str:
        """Create L1 (Ethereum) signature for order signing."""
        if not self.account:
            raise ValueError("Private key not configured")

        message_hash = encode_defunct(text=message)
        signed = self.account.sign_message(message_hash)
        return signed.signature.hex()

    def _auth_headers(self, method: str, path: str, body: str = "") -> Dict[str, str]:
        """Generate authentication headers for CLOB API requests."""
        timestamp = int(time.time() * 1000)
        signature = self._create_signature(timestamp, method, path, body)

        return {
            "POLY_ADDRESS": self.config.wallet_address,
            "POLY_SIGNATURE": signature,
            "POLY_TIMESTAMP": str(timestamp),
            "POLY_NONCE": str(timestamp),
            "POLY_API_KEY": self.config.api_key,
            "POLY_PASSPHRASE": self.config.api_passphrase
        }

    # ==================== Market Data (Unauthenticated) ====================

    def get_markets(self, limit: int = 100, offset: int = 0,
                    active: bool = True) -> List[Dict[str, Any]]:
        """Fetch list of markets from Gamma API."""
        try:
            params = {
                "limit": limit,
                "offset": offset,
                "active": str(active).lower()
            }
            response = self.session.get(
                f"{self.config.gamma_api_url}/markets",
                params=params
            )
            response.raise_for_status()
            return response.json()
        except requests.RequestException as e:
            logger.error(f"Failed to fetch markets: {e}")
            return []

    def get_event_by_slug(self, slug: str) -> Optional[Dict[str, Any]]:
        """Fetch event by slug from Gamma API."""
        try:
            response = self.session.get(
                f"{self.config.gamma_api_url}/events",
                params={"slug": slug}
            )
            response.raise_for_status()
            data = response.json()
            if data and len(data) > 0:
                return data[0]
        except requests.RequestException as e:
            logger.error(f"Failed to fetch event {slug}: {e}")
        return None

    def get_market(self, condition_id: str) -> Optional[Dict[str, Any]]:
        """Fetch single market by condition ID."""
        try:
            response = self.session.get(
                f"{self.config.gamma_api_url}/markets/{condition_id}"
            )
            response.raise_for_status()
            return response.json()
        except requests.RequestException as e:
            logger.error(f"Failed to fetch market {condition_id}: {e}")
            return None

    def get_price(self, token_id: str, side: str = "buy") -> float:
        """
        Get price for a token from CLOB.

        Args:
            token_id: The token ID to get price for
            side: 'buy' for ask price, 'sell' for bid price

        Returns:
            Price as float, or default (1.0 for buy, 0.0 for sell) on error
        """
        try:
            response = self.session.get(
                f"{self.config.clob_api_url}/price",
                params={"token_id": token_id, "side": side}
            )
            response.raise_for_status()
            data = response.json()
            return float(data.get("price", 0))
        except requests.RequestException as e:
            logger.debug(f"Failed to get price for {token_id}: {e}")
            return 1.0 if side == "buy" else 0.0

    def get_order_book(self, token_id: str) -> Optional[OrderBook]:
        """Fetch order book for a token."""
        try:
            response = self.session.get(
                f"{self.config.clob_api_url}/book",
                params={"token_id": token_id}
            )
            response.raise_for_status()
            data = response.json()

            bids = [{"price": float(b["price"]), "size": float(b["size"])}
                    for b in data.get("bids", [])]
            asks = [{"price": float(a["price"]), "size": float(a["size"])}
                    for a in data.get("asks", [])]

            best_bid = bids[0]["price"] if bids else 0.0
            best_ask = asks[0]["price"] if asks else 1.0

            return OrderBook(
                token_id=token_id,
                bids=bids,
                asks=asks,
                best_bid=best_bid,
                best_ask=best_ask,
                spread=best_ask - best_bid,
                timestamp=datetime.now(timezone.utc)
            )
        except requests.RequestException as e:
            logger.error(f"Failed to fetch order book for {token_id}: {e}")
            return None

    def get_midpoint(self, token_id: str) -> float:
        """Get midpoint price for a token."""
        try:
            response = self.session.get(
                f"{self.config.clob_api_url}/midpoint",
                params={"token_id": token_id}
            )
            response.raise_for_status()
            data = response.json()
            return float(data.get("mid", 0.5))
        except requests.RequestException as e:
            logger.debug(f"Failed to get midpoint for {token_id}: {e}")
            return 0.5

    def get_spread(self, token_id: str) -> Tuple[float, float]:
        """Get bid/ask spread for a token. Returns (bid, ask)."""
        order_book = self.get_order_book(token_id)
        if order_book:
            return (order_book.best_bid, order_book.best_ask)
        return (0.0, 1.0)

    # ==================== 15-Minute Crypto Markets ====================

    def get_15min_crypto_markets(self, cryptos: List[str] = None) -> Dict[str, Dict[str, Any]]:
        """
        Fetch current 15-minute crypto prediction markets.

        Args:
            cryptos: List of crypto symbols ['btc', 'eth', 'sol', 'xrp']

        Returns:
            Dictionary mapping crypto symbol to market data
        """
        if cryptos is None:
            cryptos = ['btc', 'eth', 'sol', 'xrp']

        now = datetime.now(timezone.utc)
        results = {}

        # Calculate current 15-min timestamp boundary
        current_ts = int(time.time())
        base_ts = (current_ts // 900) * 900  # Round to 15-min boundary

        # Check current and upcoming windows
        for offset in range(0, 8):
            ts = base_ts + (offset * 900)

            for crypto in cryptos:
                if crypto in results:
                    continue

                slug = f'{crypto}-updown-15m-{ts}'
                event = self.get_event_by_slug(slug)

                if event:
                    markets = event.get('markets', [])
                    if markets:
                        m = markets[0]
                        end_str = m.get('endDate', '')

                        if end_str:
                            try:
                                if end_str.endswith('Z'):
                                    end_str = end_str[:-1] + '+00:00'
                                end_time = datetime.fromisoformat(end_str)

                                if end_time > now:
                                    token_ids = m.get('clobTokenIds', '[]')
                                    if isinstance(token_ids, str):
                                        token_ids = json.loads(token_ids)

                                    prices = m.get('outcomePrices', '[]')
                                    if isinstance(prices, str):
                                        prices = json.loads(prices)

                                    results[crypto] = {
                                        'title': event.get('title'),
                                        'question': m.get('question', ''),
                                        'condition_id': m.get('conditionId'),
                                        'end_time': end_time,
                                        'volume': float(m.get('volume', 0) or 0),
                                        'liquidity': float(m.get('liquidity', 0) or 0),
                                        'prices': prices,
                                        'slug': slug,
                                        'token_ids': token_ids,
                                        'outcomes': ['UP', 'DOWN'],
                                        'best_ask': float(m.get('bestAsk', 1) or 1),
                                        'best_bid': float(m.get('bestBid', 0) or 0),
                                    }
                            except (ValueError, TypeError) as e:
                                logger.debug(f"Failed to parse market {slug}: {e}")

        return results

    # ==================== Trading (Authenticated) ====================

    def get_api_keys(self) -> Optional[Dict[str, Any]]:
        """Get API keys info (requires authentication)."""
        if not self.config.api_key:
            logger.warning("API key not configured")
            return None

        try:
            path = "/auth/api-keys"
            headers = self._auth_headers("GET", path)
            self.session.headers.update(headers)

            response = self.session.get(f"{self.config.clob_api_url}{path}")
            response.raise_for_status()
            return response.json()
        except requests.RequestException as e:
            logger.error(f"Failed to get API keys: {e}")
            return None

    def get_balance(self) -> Optional[Dict[str, float]]:
        """Get account balance (requires authentication)."""
        if not self.config.api_key:
            logger.warning("API key not configured")
            return None

        try:
            path = "/balance"
            headers = self._auth_headers("GET", path)
            self.session.headers.update(headers)

            response = self.session.get(f"{self.config.clob_api_url}{path}")
            response.raise_for_status()
            return response.json()
        except requests.RequestException as e:
            logger.error(f"Failed to get balance: {e}")
            return None

    def create_order(
        self,
        token_id: str,
        side: OrderSide,
        price: float,
        size: float,
        order_type: OrderType = OrderType.GTC,
        expiration: int = None
    ) -> Optional[Dict[str, Any]]:
        """
        Create a new order on the CLOB.

        Args:
            token_id: The token to trade
            side: BUY or SELL
            price: Order price (0-1)
            size: Number of shares
            order_type: GTC, GTD, FOK, or IOC
            expiration: Expiration timestamp for GTD orders

        Returns:
            Order response or None on failure
        """
        if not self.account:
            logger.error("Private key not configured - cannot create orders")
            return None

        try:
            # Build order payload
            order_payload = {
                "tokenID": token_id,
                "price": str(price),
                "size": str(size),
                "side": side.value,
                "feeRateBps": "0",
                "nonce": str(int(time.time() * 1000)),
                "expiration": str(expiration) if expiration else "0",
                "taker": "0x0000000000000000000000000000000000000000",
                "maker": self.account.address,
                "signatureType": 0
            }

            # Sign the order
            order_message = json.dumps(order_payload, separators=(',', ':'))
            signature = self._create_l1_signature(order_message)
            order_payload["signature"] = signature

            # Submit order
            path = "/order"
            body = json.dumps(order_payload)
            headers = self._auth_headers("POST", path, body)
            self.session.headers.update(headers)

            response = self.session.post(
                f"{self.config.clob_api_url}{path}",
                data=body
            )
            response.raise_for_status()

            result = response.json()
            logger.info(f"Order created: {result.get('orderID', 'unknown')}")
            return result

        except requests.RequestException as e:
            logger.error(f"Failed to create order: {e}")
            return None

    def cancel_order(self, order_id: str) -> bool:
        """Cancel an existing order."""
        if not self.config.api_key:
            logger.error("API key not configured")
            return False

        try:
            path = f"/order/{order_id}"
            headers = self._auth_headers("DELETE", path)
            self.session.headers.update(headers)

            response = self.session.delete(f"{self.config.clob_api_url}{path}")
            response.raise_for_status()

            logger.info(f"Order cancelled: {order_id}")
            return True

        except requests.RequestException as e:
            logger.error(f"Failed to cancel order {order_id}: {e}")
            return False

    def cancel_all_orders(self) -> bool:
        """Cancel all open orders."""
        if not self.config.api_key:
            logger.error("API key not configured")
            return False

        try:
            path = "/orders"
            headers = self._auth_headers("DELETE", path)
            self.session.headers.update(headers)

            response = self.session.delete(f"{self.config.clob_api_url}{path}")
            response.raise_for_status()

            logger.info("All orders cancelled")
            return True

        except requests.RequestException as e:
            logger.error(f"Failed to cancel all orders: {e}")
            return False

    def get_orders(self, market: str = None, status: str = "open") -> List[Dict[str, Any]]:
        """Get orders for account."""
        if not self.config.api_key:
            logger.warning("API key not configured")
            return []

        try:
            path = "/orders"
            params = {"status": status}
            if market:
                params["market"] = market

            headers = self._auth_headers("GET", path)
            self.session.headers.update(headers)

            response = self.session.get(
                f"{self.config.clob_api_url}{path}",
                params=params
            )
            response.raise_for_status()
            return response.json()

        except requests.RequestException as e:
            logger.error(f"Failed to get orders: {e}")
            return []

    def get_trades(self, market: str = None) -> List[Dict[str, Any]]:
        """Get trade history."""
        if not self.config.api_key:
            logger.warning("API key not configured")
            return []

        try:
            path = "/trades"
            params = {}
            if market:
                params["market"] = market

            headers = self._auth_headers("GET", path)
            self.session.headers.update(headers)

            response = self.session.get(
                f"{self.config.clob_api_url}{path}",
                params=params
            )
            response.raise_for_status()
            return response.json()

        except requests.RequestException as e:
            logger.error(f"Failed to get trades: {e}")
            return []

    # ==================== Utility Methods ====================

    def is_authenticated(self) -> bool:
        """Check if client has authentication configured."""
        return bool(self.config.api_key and self.config.private_key)

    def health_check(self) -> bool:
        """Check API connectivity."""
        try:
            response = self.session.get(f"{self.config.clob_api_url}/")
            return response.status_code == 200
        except:
            return False
