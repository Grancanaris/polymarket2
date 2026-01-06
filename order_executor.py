"""
Order Execution Module for Polymarket Arbitrage Bot.
Handles order placement, execution, and management for arbitrage trades.
"""

import logging
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple, Any
from dataclasses import dataclass, field
from enum import Enum
from concurrent.futures import ThreadPoolExecutor, as_completed

from polymarket_client import PolymarketClient, OrderSide, OrderType
from arbitrage_detector import ArbitrageOpportunity
from config import TradingConfig, DEFAULT_CONFIG


logger = logging.getLogger(__name__)


class ExecutionStatus(Enum):
    """Order execution status."""
    PENDING = "pending"
    SUBMITTED = "submitted"
    PARTIAL = "partial"
    FILLED = "filled"
    CANCELLED = "cancelled"
    FAILED = "failed"
    EXPIRED = "expired"


@dataclass
class ExecutionOrder:
    """Represents a single order in an arbitrage execution."""
    order_id: Optional[str]
    token_id: str
    side: OrderSide
    price: float
    size: float
    filled_size: float = 0.0
    status: ExecutionStatus = ExecutionStatus.PENDING
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    error_message: str = ""


@dataclass
class ArbitrageExecution:
    """Represents a complete arbitrage trade execution."""
    execution_id: str
    opportunity: ArbitrageOpportunity

    # Orders for both sides
    up_order: Optional[ExecutionOrder] = None
    down_order: Optional[ExecutionOrder] = None

    # Execution metrics
    target_size: float = 0.0
    executed_size: float = 0.0
    total_cost: float = 0.0
    expected_profit: float = 0.0
    actual_profit: float = 0.0

    # Status tracking
    status: ExecutionStatus = ExecutionStatus.PENDING
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    completed_at: Optional[datetime] = None

    # Flags
    is_paper_trade: bool = True

    def __str__(self) -> str:
        return (
            f"Execution {self.execution_id[:8]}... | "
            f"{self.opportunity.crypto.upper()} | "
            f"Size: {self.executed_size:.2f}/{self.target_size:.2f} | "
            f"Status: {self.status.value}"
        )


class OrderExecutor:
    """
    Executes arbitrage trades on Polymarket.

    For binary arbitrage, this involves:
    1. Buying the UP token at ask price
    2. Buying the DOWN token at ask price
    3. One of them will pay out $1.00, the other $0.00
    4. Net profit = $1.00 - (UP ask + DOWN ask)
    """

    def __init__(
        self,
        client: PolymarketClient = None,
        config: TradingConfig = None
    ):
        """
        Initialize the order executor.

        Args:
            client: Polymarket API client
            config: Trading configuration
        """
        self.client = client or PolymarketClient()
        self.config = config or DEFAULT_CONFIG.trading

        # Track executions
        self.active_executions: Dict[str, ArbitrageExecution] = {}
        self.completed_executions: List[ArbitrageExecution] = []

        # Execution counter
        self._execution_counter = 0

    def _generate_execution_id(self) -> str:
        """Generate a unique execution ID."""
        self._execution_counter += 1
        timestamp = int(time.time() * 1000)
        return f"arb_{timestamp}_{self._execution_counter}"

    def calculate_optimal_size(self, opportunity: ArbitrageOpportunity) -> float:
        """
        Calculate the optimal trade size for an arbitrage opportunity.

        Args:
            opportunity: The arbitrage opportunity

        Returns:
            Optimal size in shares (will buy this many of EACH token)
        """
        # Start with default size
        size = self.config.default_order_size

        # Limit by max position size
        size = min(size, self.config.max_position_size)

        # Limit by available liquidity
        size = min(size, opportunity.max_executable_size)

        # Account for slippage - reduce size if profit margin is thin
        if opportunity.profit_percentage < 1.0:
            size *= 0.5  # Be more conservative with thin margins

        # Ensure minimum viable size
        if size < 1.0:
            logger.warning(f"Size too small for {opportunity.crypto}: {size}")
            return 0.0

        return size

    def validate_opportunity(self, opportunity: ArbitrageOpportunity) -> Tuple[bool, str]:
        """
        Validate that an opportunity is still viable for execution.

        Args:
            opportunity: The opportunity to validate

        Returns:
            (is_valid, reason_if_invalid)
        """
        # Check time remaining
        if opportunity.time_remaining_seconds < 30:
            return False, "Insufficient time remaining"

        # Re-verify prices
        up_ask = self.client.get_price(opportunity.token_ids[0], 'buy')
        down_ask = self.client.get_price(opportunity.token_ids[1], 'buy')
        total = up_ask + down_ask

        if total >= 1.0:
            return False, f"No longer profitable (total={total:.4f})"

        new_profit = (1.0 - total) * 100
        if new_profit < self.config.min_profit_cents:
            return False, f"Profit below threshold ({new_profit:.2f}c)"

        # Check if we're authenticated for live trading
        if self.config.live_trading and not self.client.is_authenticated():
            return False, "Live trading enabled but not authenticated"

        return True, "Valid"

    def execute_arbitrage(
        self,
        opportunity: ArbitrageOpportunity,
        size: float = None
    ) -> ArbitrageExecution:
        """
        Execute an arbitrage trade by buying both sides of a binary market.

        Args:
            opportunity: The arbitrage opportunity to execute
            size: Override size (uses optimal if not specified)

        Returns:
            ArbitrageExecution result
        """
        execution_id = self._generate_execution_id()
        execution = ArbitrageExecution(
            execution_id=execution_id,
            opportunity=opportunity,
            is_paper_trade=not self.config.live_trading
        )

        logger.info(f"Starting arbitrage execution: {execution_id}")
        logger.info(f"Opportunity: {opportunity}")

        try:
            # Validate opportunity
            is_valid, reason = self.validate_opportunity(opportunity)
            if not is_valid:
                logger.warning(f"Opportunity invalid: {reason}")
                execution.status = ExecutionStatus.CANCELLED
                return execution

            # Calculate size
            trade_size = size or self.calculate_optimal_size(opportunity)
            if trade_size <= 0:
                logger.warning("Calculated trade size is zero")
                execution.status = ExecutionStatus.CANCELLED
                return execution

            execution.target_size = trade_size

            # Get current prices for orders
            up_ask = self.client.get_price(opportunity.token_ids[0], 'buy')
            down_ask = self.client.get_price(opportunity.token_ids[1], 'buy')

            # Add small buffer for slippage
            slippage_buffer = self.config.slippage_tolerance / 100
            up_price = min(up_ask * (1 + slippage_buffer), 0.99)
            down_price = min(down_ask * (1 + slippage_buffer), 0.99)

            # Create order objects
            execution.up_order = ExecutionOrder(
                order_id=None,
                token_id=opportunity.token_ids[0],
                side=OrderSide.BUY,
                price=up_price,
                size=trade_size
            )

            execution.down_order = ExecutionOrder(
                order_id=None,
                token_id=opportunity.token_ids[1],
                side=OrderSide.BUY,
                price=down_price,
                size=trade_size
            )

            # Execute based on mode
            if self.config.live_trading:
                execution = self._execute_live(execution)
            else:
                execution = self._execute_paper(execution)

            # Calculate final metrics
            self._calculate_execution_metrics(execution)

            # Track execution
            if execution.status == ExecutionStatus.FILLED:
                self.completed_executions.append(execution)
            else:
                self.active_executions[execution_id] = execution

            return execution

        except Exception as e:
            logger.error(f"Execution failed: {e}")
            execution.status = ExecutionStatus.FAILED
            execution.up_order.error_message = str(e) if execution.up_order else ""
            return execution

    def _execute_paper(self, execution: ArbitrageExecution) -> ArbitrageExecution:
        """
        Execute a paper trade (simulation).

        Args:
            execution: The execution to simulate

        Returns:
            Updated execution with simulated results
        """
        logger.info(f"[PAPER TRADE] Executing arbitrage for {execution.opportunity.crypto}")

        # Simulate order fills
        execution.up_order.status = ExecutionStatus.FILLED
        execution.up_order.filled_size = execution.target_size
        execution.up_order.order_id = f"paper_up_{int(time.time())}"

        execution.down_order.status = ExecutionStatus.FILLED
        execution.down_order.filled_size = execution.target_size
        execution.down_order.order_id = f"paper_down_{int(time.time())}"

        execution.executed_size = execution.target_size
        execution.status = ExecutionStatus.FILLED
        execution.completed_at = datetime.now(timezone.utc)

        logger.info(f"[PAPER TRADE] Filled {execution.target_size} shares of each side")
        logger.info(f"[PAPER TRADE] UP @ ${execution.up_order.price:.4f}, DOWN @ ${execution.down_order.price:.4f}")

        return execution

    def _execute_live(self, execution: ArbitrageExecution) -> ArbitrageExecution:
        """
        Execute a live trade on Polymarket.

        Args:
            execution: The execution to perform

        Returns:
            Updated execution with actual results
        """
        logger.info(f"[LIVE TRADE] Executing arbitrage for {execution.opportunity.crypto}")

        # Submit both orders concurrently
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = {}

            # Submit UP order
            futures['up'] = executor.submit(
                self.client.create_order,
                execution.up_order.token_id,
                execution.up_order.side,
                execution.up_order.price,
                execution.up_order.size,
                OrderType.FOK  # Fill or Kill for immediate execution
            )

            # Submit DOWN order
            futures['down'] = executor.submit(
                self.client.create_order,
                execution.down_order.token_id,
                execution.down_order.side,
                execution.down_order.price,
                execution.down_order.size,
                OrderType.FOK
            )

            # Wait for results
            for key, future in futures.items():
                try:
                    result = future.result(timeout=self.config.order_timeout)
                    order = execution.up_order if key == 'up' else execution.down_order

                    if result:
                        order.order_id = result.get('orderID')
                        order.filled_size = float(result.get('filledSize', 0))

                        if order.filled_size >= order.size * 0.99:  # Allow 1% slippage
                            order.status = ExecutionStatus.FILLED
                        elif order.filled_size > 0:
                            order.status = ExecutionStatus.PARTIAL
                        else:
                            order.status = ExecutionStatus.FAILED
                            order.error_message = "No fill"
                    else:
                        order.status = ExecutionStatus.FAILED
                        order.error_message = "Order creation returned None"

                except Exception as e:
                    order = execution.up_order if key == 'up' else execution.down_order
                    order.status = ExecutionStatus.FAILED
                    order.error_message = str(e)
                    logger.error(f"{key.upper()} order failed: {e}")

        # Determine overall execution status
        if (execution.up_order.status == ExecutionStatus.FILLED and
            execution.down_order.status == ExecutionStatus.FILLED):
            execution.status = ExecutionStatus.FILLED
            execution.executed_size = min(
                execution.up_order.filled_size,
                execution.down_order.filled_size
            )
        elif (execution.up_order.status in [ExecutionStatus.FILLED, ExecutionStatus.PARTIAL] or
              execution.down_order.status in [ExecutionStatus.FILLED, ExecutionStatus.PARTIAL]):
            execution.status = ExecutionStatus.PARTIAL
            execution.executed_size = min(
                execution.up_order.filled_size,
                execution.down_order.filled_size
            )
            # Attempt to close partial position
            self._handle_partial_fill(execution)
        else:
            execution.status = ExecutionStatus.FAILED

        execution.completed_at = datetime.now(timezone.utc)
        return execution

    def _handle_partial_fill(self, execution: ArbitrageExecution):
        """
        Handle partial fills by attempting to close the imbalanced position.

        Args:
            execution: The execution with partial fills
        """
        logger.warning(f"Handling partial fill for {execution.execution_id}")

        up_filled = execution.up_order.filled_size
        down_filled = execution.down_order.filled_size

        if up_filled > down_filled:
            # We have more UP tokens, try to sell excess
            excess = up_filled - down_filled
            logger.info(f"Attempting to sell {excess} excess UP tokens")
            # This would need sell order logic
        elif down_filled > up_filled:
            # We have more DOWN tokens, try to sell excess
            excess = down_filled - up_filled
            logger.info(f"Attempting to sell {excess} excess DOWN tokens")

    def _calculate_execution_metrics(self, execution: ArbitrageExecution):
        """
        Calculate final metrics for an execution.

        Args:
            execution: The execution to calculate metrics for
        """
        if execution.up_order and execution.down_order:
            # Total cost = sum of (price * filled_size) for both sides
            up_cost = execution.up_order.price * execution.up_order.filled_size
            down_cost = execution.down_order.price * execution.down_order.filled_size
            execution.total_cost = up_cost + down_cost

            # Expected payout = executed_size (since one side pays $1.00)
            expected_payout = execution.executed_size

            # Expected profit
            execution.expected_profit = expected_payout - execution.total_cost

            logger.info(
                f"Execution metrics: Cost=${execution.total_cost:.4f}, "
                f"Expected Profit=${execution.expected_profit:.4f}"
            )

    def cancel_execution(self, execution_id: str) -> bool:
        """
        Cancel an active execution.

        Args:
            execution_id: The execution to cancel

        Returns:
            True if cancelled successfully
        """
        if execution_id not in self.active_executions:
            logger.warning(f"Execution {execution_id} not found")
            return False

        execution = self.active_executions[execution_id]

        # Cancel individual orders
        cancelled = True
        if execution.up_order and execution.up_order.order_id:
            cancelled = cancelled and self.client.cancel_order(execution.up_order.order_id)

        if execution.down_order and execution.down_order.order_id:
            cancelled = cancelled and self.client.cancel_order(execution.down_order.order_id)

        if cancelled:
            execution.status = ExecutionStatus.CANCELLED
            del self.active_executions[execution_id]
            self.completed_executions.append(execution)

        return cancelled

    def cancel_all(self) -> int:
        """
        Cancel all active executions.

        Returns:
            Number of executions cancelled
        """
        cancelled = 0
        for execution_id in list(self.active_executions.keys()):
            if self.cancel_execution(execution_id):
                cancelled += 1

        # Also cancel any open orders not tracked
        self.client.cancel_all_orders()

        return cancelled

    def get_execution_summary(self) -> Dict[str, Any]:
        """
        Get summary of all executions.

        Returns:
            Dictionary with execution statistics
        """
        total_executions = len(self.completed_executions) + len(self.active_executions)
        successful = sum(1 for e in self.completed_executions if e.status == ExecutionStatus.FILLED)
        failed = sum(1 for e in self.completed_executions if e.status == ExecutionStatus.FAILED)
        total_profit = sum(e.expected_profit for e in self.completed_executions)
        total_volume = sum(e.total_cost for e in self.completed_executions)

        return {
            "total_executions": total_executions,
            "successful": successful,
            "failed": failed,
            "active": len(self.active_executions),
            "success_rate": successful / total_executions if total_executions > 0 else 0,
            "total_profit": total_profit,
            "total_volume": total_volume,
            "paper_trades": sum(1 for e in self.completed_executions if e.is_paper_trade),
            "live_trades": sum(1 for e in self.completed_executions if not e.is_paper_trade)
        }

    def display_executions(self):
        """Display execution history."""
        print("\n" + "=" * 80)
        print("  EXECUTION HISTORY")
        print("=" * 80)

        if not self.completed_executions:
            print("\n  No executions yet.")
            return

        for execution in self.completed_executions[-10:]:  # Last 10
            mode = "[PAPER]" if execution.is_paper_trade else "[LIVE]"
            status_icon = "" if execution.status == ExecutionStatus.FILLED else ""

            print(f"\n  {status_icon} {mode} {execution.opportunity.crypto.upper()}")
            print(f"     Size: {execution.executed_size:.2f} shares")
            print(f"     Cost: ${execution.total_cost:.4f}")
            print(f"     Expected Profit: ${execution.expected_profit:.4f}")
            print(f"     Status: {execution.status.value}")

        print("\n" + "-" * 80)
        summary = self.get_execution_summary()
        print(f"  Total: {summary['total_executions']} | "
              f"Success: {summary['successful']} | "
              f"Failed: {summary['failed']} | "
              f"Profit: ${summary['total_profit']:.2f}")
        print("=" * 80)
