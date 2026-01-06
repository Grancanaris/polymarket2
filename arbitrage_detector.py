"""
Arbitrage Detector for Polymarket.
Identifies arbitrage opportunities in binary prediction markets.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, List, Optional, Any
from dataclasses import dataclass, field
from enum import Enum

from polymarket_client import PolymarketClient
from config import TradingConfig, DEFAULT_CONFIG


logger = logging.getLogger(__name__)


class ArbitrageType(Enum):
    """Types of arbitrage opportunities."""
    BINARY_UNDERPRICED = "binary_underpriced"  # UP + DOWN < 1.00
    BINARY_OVERPRICED = "binary_overpriced"    # UP + DOWN > 1.00 (rare, for selling)
    CROSS_MARKET = "cross_market"              # Same outcome, different markets


@dataclass
class ArbitrageOpportunity:
    """Represents a detected arbitrage opportunity."""

    # Market identification
    crypto: str
    market_title: str
    slug: str
    condition_id: str

    # Token information
    token_ids: List[str]
    outcomes: List[str]

    # Pricing
    up_ask: float          # Ask price for UP token
    down_ask: float        # Ask price for DOWN token
    total_cost: float      # up_ask + down_ask
    profit_per_share: float  # 1.0 - total_cost

    # Profit metrics
    profit_cents: float    # Profit in cents per share pair
    profit_percentage: float  # ROI percentage

    # Market metadata
    end_time: datetime
    time_remaining_seconds: int
    volume: float
    liquidity: float

    # Order book depth
    up_ask_size: float = 0.0
    down_ask_size: float = 0.0
    max_executable_size: float = 0.0

    # Type classification
    arb_type: ArbitrageType = ArbitrageType.BINARY_UNDERPRICED

    # Timestamps
    detected_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __str__(self) -> str:
        return (
            f"[ARB] {self.crypto.upper()}: "
            f"UP={self.up_ask:.4f} + DOWN={self.down_ask:.4f} = {self.total_cost:.4f} "
            f"| Profit: {self.profit_cents:.2f}c ({self.profit_percentage:.2f}%) "
            f"| {self.time_remaining_seconds}s remaining"
        )

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            "crypto": self.crypto,
            "market_title": self.market_title,
            "slug": self.slug,
            "condition_id": self.condition_id,
            "token_ids": self.token_ids,
            "outcomes": self.outcomes,
            "up_ask": self.up_ask,
            "down_ask": self.down_ask,
            "total_cost": self.total_cost,
            "profit_per_share": self.profit_per_share,
            "profit_cents": self.profit_cents,
            "profit_percentage": self.profit_percentage,
            "end_time": self.end_time.isoformat(),
            "time_remaining_seconds": self.time_remaining_seconds,
            "volume": self.volume,
            "liquidity": self.liquidity,
            "up_ask_size": self.up_ask_size,
            "down_ask_size": self.down_ask_size,
            "max_executable_size": self.max_executable_size,
            "arb_type": self.arb_type.value,
            "detected_at": self.detected_at.isoformat()
        }


class ArbitrageDetector:
    """
    Detects arbitrage opportunities in Polymarket prediction markets.

    For binary markets (UP/DOWN), arbitrage exists when:
    - The sum of buying both outcomes < $1.00 (guaranteed profit)

    This is possible because one outcome MUST pay out $1.00 per share.
    """

    def __init__(
        self,
        client: PolymarketClient = None,
        config: TradingConfig = None
    ):
        """
        Initialize the arbitrage detector.

        Args:
            client: Polymarket API client
            config: Trading configuration
        """
        self.client = client or PolymarketClient()
        self.config = config or DEFAULT_CONFIG.trading

        # Track detected opportunities
        self.opportunities: List[ArbitrageOpportunity] = []
        self.history: List[ArbitrageOpportunity] = []

    def scan_15min_crypto_markets(self) -> List[ArbitrageOpportunity]:
        """
        Scan 15-minute crypto markets for arbitrage opportunities.

        Returns:
            List of detected arbitrage opportunities
        """
        logger.info("Scanning 15-minute crypto markets for arbitrage...")

        markets = self.client.get_15min_crypto_markets(self.config.cryptos)
        opportunities = []

        for crypto, market_data in markets.items():
            opp = self._analyze_binary_market(crypto, market_data)
            if opp and opp.profit_cents >= self.config.min_profit_cents:
                opportunities.append(opp)
                logger.info(f"Arbitrage detected: {opp}")

        # Sort by profit (highest first)
        opportunities.sort(key=lambda x: x.profit_cents, reverse=True)

        # Update tracked opportunities
        self.opportunities = opportunities
        self.history.extend(opportunities)

        return opportunities

    def _analyze_binary_market(
        self,
        crypto: str,
        market_data: Dict[str, Any]
    ) -> Optional[ArbitrageOpportunity]:
        """
        Analyze a binary market for arbitrage opportunity.

        Args:
            crypto: Cryptocurrency symbol
            market_data: Market data dictionary

        Returns:
            ArbitrageOpportunity if found, None otherwise
        """
        token_ids = market_data.get('token_ids', [])
        if len(token_ids) < 2:
            logger.debug(f"Skipping {crypto}: insufficient token IDs")
            return None

        # Get ask prices from CLOB
        up_token_id = token_ids[0]
        down_token_id = token_ids[1]

        up_ask = self.client.get_price(up_token_id, 'buy')
        down_ask = self.client.get_price(down_token_id, 'buy')

        total_cost = up_ask + down_ask

        # Only interested if total < 1.00 (arbitrage exists)
        if total_cost >= 1.0:
            logger.debug(f"{crypto}: No arbitrage (total={total_cost:.4f})")
            return None

        # Calculate profit metrics
        profit_per_share = 1.0 - total_cost
        profit_cents = profit_per_share * 100
        profit_percentage = (profit_per_share / total_cost) * 100 if total_cost > 0 else 0

        # Get order book depth
        up_book = self.client.get_order_book(up_token_id)
        down_book = self.client.get_order_book(down_token_id)

        up_ask_size = 0.0
        down_ask_size = 0.0

        if up_book and up_book.asks:
            up_ask_size = sum(a['size'] for a in up_book.asks if a['price'] <= up_ask + 0.01)

        if down_book and down_book.asks:
            down_ask_size = sum(a['size'] for a in down_book.asks if a['price'] <= down_ask + 0.01)

        # Max executable is limited by the smaller side
        max_executable = min(up_ask_size, down_ask_size)

        # Calculate time remaining
        end_time = market_data.get('end_time')
        now = datetime.now(timezone.utc)
        time_remaining = max(0, int((end_time - now).total_seconds())) if end_time else 0

        return ArbitrageOpportunity(
            crypto=crypto,
            market_title=market_data.get('title', ''),
            slug=market_data.get('slug', ''),
            condition_id=market_data.get('condition_id', ''),
            token_ids=token_ids,
            outcomes=['UP', 'DOWN'],
            up_ask=up_ask,
            down_ask=down_ask,
            total_cost=total_cost,
            profit_per_share=profit_per_share,
            profit_cents=profit_cents,
            profit_percentage=profit_percentage,
            end_time=end_time,
            time_remaining_seconds=time_remaining,
            volume=market_data.get('volume', 0),
            liquidity=market_data.get('liquidity', 0),
            up_ask_size=up_ask_size,
            down_ask_size=down_ask_size,
            max_executable_size=max_executable,
            arb_type=ArbitrageType.BINARY_UNDERPRICED
        )

    def scan_all_binary_markets(self, limit: int = 100) -> List[ArbitrageOpportunity]:
        """
        Scan all active binary markets for arbitrage.

        Args:
            limit: Maximum number of markets to scan

        Returns:
            List of detected arbitrage opportunities
        """
        logger.info(f"Scanning up to {limit} binary markets for arbitrage...")

        markets = self.client.get_markets(limit=limit, active=True)
        opportunities = []

        for market in markets:
            # Only analyze binary markets (2 outcomes)
            token_ids_raw = market.get('clobTokenIds', '[]')
            if isinstance(token_ids_raw, str):
                import json
                try:
                    token_ids = json.loads(token_ids_raw)
                except:
                    continue
            else:
                token_ids = token_ids_raw

            if len(token_ids) != 2:
                continue

            # Build market data structure
            market_data = {
                'title': market.get('question', ''),
                'slug': market.get('slug', ''),
                'condition_id': market.get('conditionId', ''),
                'token_ids': token_ids,
                'volume': float(market.get('volume', 0) or 0),
                'liquidity': float(market.get('liquidity', 0) or 0),
                'end_time': None
            }

            # Parse end time
            end_str = market.get('endDate', '')
            if end_str:
                try:
                    if end_str.endswith('Z'):
                        end_str = end_str[:-1] + '+00:00'
                    market_data['end_time'] = datetime.fromisoformat(end_str)
                except:
                    continue

            # Analyze market
            opp = self._analyze_binary_market(
                market.get('slug', 'unknown')[:10],
                market_data
            )

            if opp and opp.profit_cents >= self.config.min_profit_cents:
                opportunities.append(opp)

        # Sort by profit
        opportunities.sort(key=lambda x: x.profit_cents, reverse=True)

        logger.info(f"Found {len(opportunities)} arbitrage opportunities")
        return opportunities

    def get_best_opportunity(self) -> Optional[ArbitrageOpportunity]:
        """Get the best current arbitrage opportunity."""
        if not self.opportunities:
            self.scan_15min_crypto_markets()

        return self.opportunities[0] if self.opportunities else None

    def filter_opportunities(
        self,
        min_profit: float = None,
        min_size: float = None,
        min_time_remaining: int = 60,
        cryptos: List[str] = None
    ) -> List[ArbitrageOpportunity]:
        """
        Filter opportunities based on criteria.

        Args:
            min_profit: Minimum profit in cents
            min_size: Minimum executable size
            min_time_remaining: Minimum seconds until market closes
            cryptos: List of cryptos to include

        Returns:
            Filtered list of opportunities
        """
        filtered = []

        for opp in self.opportunities:
            if min_profit and opp.profit_cents < min_profit:
                continue
            if min_size and opp.max_executable_size < min_size:
                continue
            if opp.time_remaining_seconds < min_time_remaining:
                continue
            if cryptos and opp.crypto not in cryptos:
                continue

            filtered.append(opp)

        return filtered

    def is_opportunity_valid(self, opp: ArbitrageOpportunity) -> bool:
        """
        Verify if an opportunity is still valid (prices haven't changed).

        Args:
            opp: The opportunity to verify

        Returns:
            True if still valid, False otherwise
        """
        if len(opp.token_ids) < 2:
            return False

        # Re-fetch current prices
        up_ask = self.client.get_price(opp.token_ids[0], 'buy')
        down_ask = self.client.get_price(opp.token_ids[1], 'buy')
        total_cost = up_ask + down_ask

        # Check if still profitable
        if total_cost >= 1.0:
            logger.info(f"Opportunity no longer valid: {opp.crypto} total={total_cost:.4f}")
            return False

        # Check if profit is still above threshold
        new_profit_cents = (1.0 - total_cost) * 100
        if new_profit_cents < self.config.min_profit_cents:
            logger.info(f"Opportunity below threshold: {opp.crypto} profit={new_profit_cents:.2f}c")
            return False

        # Check time remaining
        now = datetime.now(timezone.utc)
        time_remaining = int((opp.end_time - now).total_seconds())
        if time_remaining < 30:  # Need at least 30 seconds
            logger.info(f"Opportunity expiring: {opp.crypto} {time_remaining}s remaining")
            return False

        return True

    def display_opportunities(self):
        """Display all current opportunities in a formatted table."""
        if not self.opportunities:
            print("\nNo arbitrage opportunities detected.")
            return

        print("\n" + "=" * 80)
        print("  ARBITRAGE OPPORTUNITIES")
        print("=" * 80)

        for i, opp in enumerate(self.opportunities, 1):
            mins = opp.time_remaining_seconds // 60
            secs = opp.time_remaining_seconds % 60

            print(f"\n  #{i} {opp.crypto.upper()} - {opp.market_title[:50]}")
            print(f"  {'-' * 70}")
            print(f"  UP Ask:   ${opp.up_ask:.4f}    (size: {opp.up_ask_size:.1f})")
            print(f"  DOWN Ask: ${opp.down_ask:.4f}    (size: {opp.down_ask_size:.1f})")
            print(f"  Total:    ${opp.total_cost:.4f}")
            print(f"  Profit:   {opp.profit_cents:.2f} cents ({opp.profit_percentage:.2f}%)")
            print(f"  Max Size: {opp.max_executable_size:.1f} shares")
            print(f"  Time:     {mins}:{secs:02d} remaining")
            print(f"  Volume:   ${opp.volume:,.0f}")

        print("\n" + "=" * 80)


def main():
    """Test the arbitrage detector."""
    import sys

    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )

    print("Polymarket Arbitrage Detector")
    print("=" * 40)

    detector = ArbitrageDetector()

    try:
        while True:
            opportunities = detector.scan_15min_crypto_markets()
            detector.display_opportunities()

            print(f"\nScanning again in 10 seconds... (Ctrl+C to exit)")
            import time
            time.sleep(10)

    except KeyboardInterrupt:
        print("\n\nExiting.")
        sys.exit(0)


if __name__ == "__main__":
    main()
