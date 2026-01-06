"""
Position Tracker for Polymarket Arbitrage Bot.
Tracks positions, calculates P&L, and manages portfolio exposure.
"""

import json
import logging
from datetime import datetime, timezone
from typing import Dict, List, Optional, Any
from dataclasses import dataclass, field, asdict
from pathlib import Path
from enum import Enum

from order_executor import ArbitrageExecution, ExecutionStatus
from config import TradingConfig, DEFAULT_CONFIG


logger = logging.getLogger(__name__)


class PositionStatus(Enum):
    """Position status."""
    OPEN = "open"           # Active, awaiting resolution
    RESOLVED = "resolved"   # Market resolved, payout received
    CLOSED = "closed"       # Manually closed/sold


@dataclass
class Position:
    """Represents a position in a market."""
    position_id: str
    crypto: str
    market_slug: str
    condition_id: str

    # Token holdings
    up_token_id: str
    down_token_id: str
    up_shares: float
    down_shares: float

    # Cost basis
    up_cost: float      # Total cost of UP tokens
    down_cost: float    # Total cost of DOWN tokens
    total_cost: float   # up_cost + down_cost

    # Average prices
    up_avg_price: float
    down_avg_price: float

    # Expected outcome (for arbitrage, we expect profit)
    expected_payout: float      # Should be min(up_shares, down_shares) * $1.00
    expected_profit: float      # expected_payout - total_cost

    # Actual P&L (after resolution)
    actual_payout: float = 0.0
    actual_profit: float = 0.0
    resolution_outcome: str = ""  # "UP" or "DOWN" after resolution

    # Status tracking
    status: PositionStatus = PositionStatus.OPEN
    opened_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    closed_at: Optional[datetime] = None
    market_end_time: Optional[datetime] = None

    # Source execution
    execution_id: str = ""

    def __str__(self) -> str:
        return (
            f"{self.crypto.upper()} | "
            f"UP: {self.up_shares:.1f}@{self.up_avg_price:.3f} | "
            f"DOWN: {self.down_shares:.1f}@{self.down_avg_price:.3f} | "
            f"Cost: ${self.total_cost:.2f} | "
            f"Expected P&L: ${self.expected_profit:.2f}"
        )

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for serialization."""
        data = asdict(self)
        data['status'] = self.status.value
        data['opened_at'] = self.opened_at.isoformat()
        data['closed_at'] = self.closed_at.isoformat() if self.closed_at else None
        data['market_end_time'] = self.market_end_time.isoformat() if self.market_end_time else None
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'Position':
        """Create position from dictionary."""
        data['status'] = PositionStatus(data['status'])
        data['opened_at'] = datetime.fromisoformat(data['opened_at'])
        if data.get('closed_at'):
            data['closed_at'] = datetime.fromisoformat(data['closed_at'])
        if data.get('market_end_time'):
            data['market_end_time'] = datetime.fromisoformat(data['market_end_time'])
        return cls(**data)


@dataclass
class PortfolioStats:
    """Portfolio statistics."""
    total_positions: int = 0
    open_positions: int = 0
    resolved_positions: int = 0

    total_invested: float = 0.0
    total_expected_profit: float = 0.0
    total_realized_profit: float = 0.0
    total_unrealized_profit: float = 0.0

    win_count: int = 0
    loss_count: int = 0
    win_rate: float = 0.0

    largest_win: float = 0.0
    largest_loss: float = 0.0
    average_profit: float = 0.0

    current_exposure: float = 0.0
    max_exposure_used: float = 0.0


class PositionTracker:
    """
    Tracks positions and calculates P&L for arbitrage trades.

    For binary arbitrage, positions work as follows:
    - We hold equal shares of both UP and DOWN tokens
    - When market resolves, one pays $1.00, other pays $0.00
    - Our profit = $1.00 * shares - total_cost
    """

    def __init__(
        self,
        config: TradingConfig = None,
        persist_path: str = None
    ):
        """
        Initialize position tracker.

        Args:
            config: Trading configuration
            persist_path: Path to persist positions (optional)
        """
        self.config = config or DEFAULT_CONFIG.trading
        self.persist_path = Path(persist_path) if persist_path else Path("positions.json")

        # Position storage
        self.positions: Dict[str, Position] = {}
        self.closed_positions: List[Position] = []

        # Statistics
        self.stats = PortfolioStats()

        # Load persisted positions
        self._load_positions()

    def _load_positions(self):
        """Load positions from disk."""
        if self.persist_path.exists():
            try:
                with open(self.persist_path, 'r') as f:
                    data = json.load(f)

                for pos_data in data.get('open', []):
                    pos = Position.from_dict(pos_data)
                    self.positions[pos.position_id] = pos

                for pos_data in data.get('closed', []):
                    pos = Position.from_dict(pos_data)
                    self.closed_positions.append(pos)

                logger.info(f"Loaded {len(self.positions)} open positions, {len(self.closed_positions)} closed")
            except Exception as e:
                logger.error(f"Failed to load positions: {e}")

    def _save_positions(self):
        """Persist positions to disk."""
        try:
            data = {
                'open': [p.to_dict() for p in self.positions.values()],
                'closed': [p.to_dict() for p in self.closed_positions[-100:]]  # Keep last 100
            }
            with open(self.persist_path, 'w') as f:
                json.dump(data, f, indent=2)
        except Exception as e:
            logger.error(f"Failed to save positions: {e}")

    def add_position_from_execution(self, execution: ArbitrageExecution) -> Position:
        """
        Create a position from an arbitrage execution.

        Args:
            execution: Completed arbitrage execution

        Returns:
            Created position
        """
        if execution.status != ExecutionStatus.FILLED:
            raise ValueError(f"Cannot create position from non-filled execution: {execution.status}")

        opp = execution.opportunity

        position = Position(
            position_id=f"pos_{execution.execution_id}",
            crypto=opp.crypto,
            market_slug=opp.slug,
            condition_id=opp.condition_id,
            up_token_id=opp.token_ids[0],
            down_token_id=opp.token_ids[1],
            up_shares=execution.up_order.filled_size,
            down_shares=execution.down_order.filled_size,
            up_cost=execution.up_order.price * execution.up_order.filled_size,
            down_cost=execution.down_order.price * execution.down_order.filled_size,
            total_cost=execution.total_cost,
            up_avg_price=execution.up_order.price,
            down_avg_price=execution.down_order.price,
            expected_payout=min(execution.up_order.filled_size, execution.down_order.filled_size),
            expected_profit=execution.expected_profit,
            market_end_time=opp.end_time,
            execution_id=execution.execution_id
        )

        self.positions[position.position_id] = position
        self._update_stats()
        self._save_positions()

        logger.info(f"Position created: {position}")
        return position

    def resolve_position(
        self,
        position_id: str,
        winning_outcome: str
    ) -> Position:
        """
        Resolve a position after market settlement.

        Args:
            position_id: Position to resolve
            winning_outcome: "UP" or "DOWN"

        Returns:
            Updated position
        """
        if position_id not in self.positions:
            raise ValueError(f"Position not found: {position_id}")

        position = self.positions[position_id]
        position.resolution_outcome = winning_outcome

        # Calculate actual payout
        if winning_outcome.upper() == "UP":
            position.actual_payout = position.up_shares * 1.0
        else:
            position.actual_payout = position.down_shares * 1.0

        position.actual_profit = position.actual_payout - position.total_cost
        position.status = PositionStatus.RESOLVED
        position.closed_at = datetime.now(timezone.utc)

        # Move to closed
        del self.positions[position_id]
        self.closed_positions.append(position)

        self._update_stats()
        self._save_positions()

        logger.info(f"Position resolved: {position.crypto} -> {winning_outcome} | P&L: ${position.actual_profit:.2f}")
        return position

    def close_position_manually(
        self,
        position_id: str,
        sell_price_up: float = 0.0,
        sell_price_down: float = 0.0
    ) -> Position:
        """
        Close a position by selling tokens (before resolution).

        Args:
            position_id: Position to close
            sell_price_up: Price received for UP tokens
            sell_price_down: Price received for DOWN tokens

        Returns:
            Closed position
        """
        if position_id not in self.positions:
            raise ValueError(f"Position not found: {position_id}")

        position = self.positions[position_id]

        # Calculate actual payout from selling
        position.actual_payout = (
            position.up_shares * sell_price_up +
            position.down_shares * sell_price_down
        )
        position.actual_profit = position.actual_payout - position.total_cost
        position.status = PositionStatus.CLOSED
        position.closed_at = datetime.now(timezone.utc)

        del self.positions[position_id]
        self.closed_positions.append(position)

        self._update_stats()
        self._save_positions()

        return position

    def get_position(self, position_id: str) -> Optional[Position]:
        """Get a position by ID."""
        return self.positions.get(position_id)

    def get_positions_by_crypto(self, crypto: str) -> List[Position]:
        """Get all positions for a cryptocurrency."""
        return [p for p in self.positions.values() if p.crypto == crypto]

    def get_expiring_positions(self, within_seconds: int = 300) -> List[Position]:
        """Get positions expiring within specified seconds."""
        now = datetime.now(timezone.utc)
        expiring = []

        for pos in self.positions.values():
            if pos.market_end_time:
                remaining = (pos.market_end_time - now).total_seconds()
                if 0 < remaining < within_seconds:
                    expiring.append(pos)

        return expiring

    def get_current_exposure(self) -> float:
        """Calculate current total exposure (sum of all position costs)."""
        return sum(p.total_cost for p in self.positions.values())

    def can_add_position(self, cost: float) -> bool:
        """Check if we can add a new position without exceeding exposure limits."""
        current = self.get_current_exposure()
        return (current + cost) <= self.config.max_total_exposure

    def _update_stats(self):
        """Update portfolio statistics."""
        all_positions = list(self.positions.values()) + self.closed_positions

        self.stats.total_positions = len(all_positions)
        self.stats.open_positions = len(self.positions)
        self.stats.resolved_positions = len([p for p in self.closed_positions
                                             if p.status == PositionStatus.RESOLVED])

        # Exposure
        self.stats.current_exposure = self.get_current_exposure()
        self.stats.total_invested = sum(p.total_cost for p in all_positions)

        # Expected profits (from open positions)
        self.stats.total_unrealized_profit = sum(p.expected_profit for p in self.positions.values())

        # Realized profits (from closed positions)
        self.stats.total_realized_profit = sum(p.actual_profit for p in self.closed_positions)
        self.stats.total_expected_profit = (
            self.stats.total_unrealized_profit + self.stats.total_realized_profit
        )

        # Win/loss tracking
        if self.closed_positions:
            profits = [p.actual_profit for p in self.closed_positions
                      if p.status == PositionStatus.RESOLVED]

            if profits:
                self.stats.win_count = sum(1 for p in profits if p > 0)
                self.stats.loss_count = sum(1 for p in profits if p <= 0)
                self.stats.win_rate = self.stats.win_count / len(profits) if profits else 0

                self.stats.largest_win = max(profits) if profits else 0
                self.stats.largest_loss = min(profits) if profits else 0
                self.stats.average_profit = sum(profits) / len(profits) if profits else 0

    def get_stats(self) -> PortfolioStats:
        """Get current portfolio statistics."""
        self._update_stats()
        return self.stats

    def display_positions(self):
        """Display current positions."""
        print("\n" + "=" * 80)
        print("  CURRENT POSITIONS")
        print("=" * 80)

        if not self.positions:
            print("\n  No open positions.")
            print("=" * 80)
            return

        now = datetime.now(timezone.utc)

        for pos in self.positions.values():
            time_left = ""
            if pos.market_end_time:
                remaining = int((pos.market_end_time - now).total_seconds())
                if remaining > 0:
                    mins = remaining // 60
                    secs = remaining % 60
                    time_left = f"{mins}:{secs:02d}"
                else:
                    time_left = "EXPIRED"

            print(f"\n  {pos.crypto.upper()} | {pos.market_slug[:40]}")
            print(f"  {'-' * 70}")
            print(f"  UP:   {pos.up_shares:.2f} shares @ ${pos.up_avg_price:.4f} = ${pos.up_cost:.4f}")
            print(f"  DOWN: {pos.down_shares:.2f} shares @ ${pos.down_avg_price:.4f} = ${pos.down_cost:.4f}")
            print(f"  Total Cost: ${pos.total_cost:.4f}")
            print(f"  Expected Payout: ${pos.expected_payout:.4f}")
            print(f"  Expected Profit: ${pos.expected_profit:.4f}")
            print(f"  Time Remaining: {time_left}")

        print("\n" + "=" * 80)

    def display_stats(self):
        """Display portfolio statistics."""
        stats = self.get_stats()

        print("\n" + "=" * 80)
        print("  PORTFOLIO STATISTICS")
        print("=" * 80)

        print(f"\n  Positions")
        print(f"  {'-' * 40}")
        print(f"  Total:      {stats.total_positions}")
        print(f"  Open:       {stats.open_positions}")
        print(f"  Resolved:   {stats.resolved_positions}")

        print(f"\n  P&L")
        print(f"  {'-' * 40}")
        print(f"  Total Invested:      ${stats.total_invested:.2f}")
        print(f"  Unrealized P&L:      ${stats.total_unrealized_profit:.2f}")
        print(f"  Realized P&L:        ${stats.total_realized_profit:.2f}")
        print(f"  Current Exposure:    ${stats.current_exposure:.2f}")

        print(f"\n  Performance")
        print(f"  {'-' * 40}")
        print(f"  Win Rate:      {stats.win_rate*100:.1f}%")
        print(f"  Wins/Losses:   {stats.win_count}/{stats.loss_count}")
        print(f"  Largest Win:   ${stats.largest_win:.2f}")
        print(f"  Largest Loss:  ${stats.largest_loss:.2f}")
        print(f"  Avg Profit:    ${stats.average_profit:.2f}")

        print("\n" + "=" * 80)

    def display_closed_positions(self, limit: int = 10):
        """Display recently closed positions."""
        print("\n" + "=" * 80)
        print("  CLOSED POSITIONS (Recent)")
        print("=" * 80)

        if not self.closed_positions:
            print("\n  No closed positions yet.")
            return

        for pos in self.closed_positions[-limit:]:
            result_icon = "" if pos.actual_profit > 0 else ""
            print(f"\n  {result_icon} {pos.crypto.upper()}")
            print(f"     Outcome: {pos.resolution_outcome}")
            print(f"     Cost: ${pos.total_cost:.4f}")
            print(f"     Payout: ${pos.actual_payout:.4f}")
            print(f"     Profit: ${pos.actual_profit:.4f}")
            if pos.closed_at:
                print(f"     Closed: {pos.closed_at.strftime('%Y-%m-%d %H:%M:%S')}")

        print("\n" + "=" * 80)
