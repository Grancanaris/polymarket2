"""
Polymarket Arbitrage Bot - Main Entry Point.
Automated detection and execution of arbitrage opportunities.
"""

import argparse
import logging
import signal
import sys
import time
from datetime import datetime, timezone
from typing import Optional

from config import BotConfig, load_config
from polymarket_client import PolymarketClient
from arbitrage_detector import ArbitrageDetector, ArbitrageOpportunity
from order_executor import OrderExecutor, ExecutionStatus
from position_tracker import PositionTracker
from notifications import NotificationManager


# Configure logging
def setup_logging(config: BotConfig):
    """Configure logging based on config."""
    log_level = getattr(logging, config.logging.level.upper(), logging.INFO)

    # Create formatter
    formatter = logging.Formatter(config.logging.format)

    # Console handler
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    console_handler.setLevel(log_level)

    # File handler with rotation
    from logging.handlers import RotatingFileHandler
    file_handler = RotatingFileHandler(
        config.logging.log_file,
        maxBytes=config.logging.max_file_size_mb * 1024 * 1024,
        backupCount=config.logging.backup_count
    )
    file_handler.setFormatter(formatter)
    file_handler.setLevel(log_level)

    # Root logger
    root_logger = logging.getLogger()
    root_logger.setLevel(log_level)
    root_logger.addHandler(console_handler)
    root_logger.addHandler(file_handler)

    return logging.getLogger(__name__)


class ArbitrageBot:
    """
    Main arbitrage bot that coordinates detection, execution, and tracking.

    The bot continuously:
    1. Scans for arbitrage opportunities
    2. Validates and filters opportunities
    3. Executes trades (paper or live)
    4. Tracks positions and P&L
    5. Sends notifications on important events
    """

    def __init__(self, config: BotConfig = None):
        """
        Initialize the arbitrage bot.

        Args:
            config: Bot configuration (uses default if not provided)
        """
        self.config = config or load_config()
        self.logger = setup_logging(self.config)

        # Initialize components
        self.client = PolymarketClient(self.config.polymarket)
        self.detector = ArbitrageDetector(self.client, self.config.trading)
        self.executor = OrderExecutor(self.client, self.config.trading)
        self.tracker = PositionTracker(self.config.trading)
        self.notifier = NotificationManager(self.config.notifications)

        # State
        self.running = False
        self.paused = False
        self.iteration_count = 0
        self.start_time: Optional[datetime] = None

        # Statistics
        self.opportunities_found = 0
        self.trades_executed = 0
        self.total_profit = 0.0

        # Register signal handlers
        signal.signal(signal.SIGINT, self._handle_shutdown)
        signal.signal(signal.SIGTERM, self._handle_shutdown)

    def _handle_shutdown(self, signum, frame):
        """Handle shutdown signals gracefully."""
        self.logger.info("Shutdown signal received...")
        self.running = False

    def start(self):
        """Start the arbitrage bot."""
        self.running = True
        self.start_time = datetime.now(timezone.utc)

        self._print_banner()
        self._check_prerequisites()

        self.logger.info("Starting arbitrage bot...")
        self.notifier.send_notification(
            "Arbitrage Bot Started",
            f"Mode: {'LIVE TRADING' if self.config.trading.live_trading else 'PAPER TRADING'}"
        )

        try:
            self._main_loop()
        except Exception as e:
            self.logger.error(f"Fatal error: {e}")
            self.notifier.send_notification("Bot Error", str(e), level="error")
        finally:
            self._shutdown()

    def _print_banner(self):
        """Print startup banner."""
        mode = "LIVE TRADING" if self.config.trading.live_trading else "PAPER TRADING"
        auth = "" if self.client.is_authenticated() else ""

        print("\n" + "=" * 70)
        print("  POLYMARKET ARBITRAGE BOT")
        print("=" * 70)
        print(f"  Mode:           {mode}")
        print(f"  Authentication: {auth}")
        print(f"  Cryptos:        {', '.join(self.config.trading.cryptos).upper()}")
        print(f"  Min Profit:     {self.config.trading.min_profit_cents} cents")
        print(f"  Max Position:   ${self.config.trading.max_position_size}")
        print(f"  Max Exposure:   ${self.config.trading.max_total_exposure}")
        print(f"  Refresh:        {self.config.trading.refresh_interval}s")
        print("=" * 70)
        print("  Press Ctrl+C to stop\n")

    def _check_prerequisites(self):
        """Check that all prerequisites are met."""
        # Check API connectivity
        if not self.client.health_check():
            self.logger.warning("API health check failed - connectivity may be limited")

        # Check authentication for live trading
        if self.config.trading.live_trading:
            if not self.client.is_authenticated():
                self.logger.error("Live trading enabled but not authenticated!")
                self.logger.error("Set POLYMARKET_API_KEY and POLYMARKET_PRIVATE_KEY")
                sys.exit(1)

            # Check balance
            balance = self.client.get_balance()
            if balance:
                self.logger.info(f"Account balance: {balance}")
            else:
                self.logger.warning("Could not fetch account balance")

    def _main_loop(self):
        """Main bot loop."""
        while self.running:
            try:
                self.iteration_count += 1
                iteration_start = time.time()

                if self.paused:
                    self.logger.info("Bot is paused...")
                    time.sleep(self.config.trading.refresh_interval)
                    continue

                # Scan for opportunities
                opportunities = self.detector.scan_15min_crypto_markets()

                if opportunities:
                    self.opportunities_found += len(opportunities)
                    self._handle_opportunities(opportunities)

                # Check for expiring positions
                self._check_expiring_positions()

                # Display status
                self._display_status(opportunities)

                # Sleep until next iteration
                elapsed = time.time() - iteration_start
                sleep_time = max(0, self.config.trading.refresh_interval - elapsed)
                time.sleep(sleep_time)

            except Exception as e:
                self.logger.error(f"Error in main loop: {e}")
                time.sleep(5)  # Wait before retrying

    def _handle_opportunities(self, opportunities: list):
        """
        Handle detected arbitrage opportunities.

        Args:
            opportunities: List of ArbitrageOpportunity objects
        """
        for opp in opportunities:
            # Check exposure limits
            estimated_cost = opp.up_ask + opp.down_ask
            order_size = self.executor.calculate_optimal_size(opp)
            total_cost = estimated_cost * order_size

            if not self.tracker.can_add_position(total_cost):
                self.logger.info(f"Skipping {opp.crypto}: would exceed exposure limit")
                continue

            # Check if we already have a position in this market
            existing = self.tracker.get_positions_by_crypto(opp.crypto)
            if existing:
                self.logger.debug(f"Already have position in {opp.crypto}")
                continue

            # Execute arbitrage
            self.logger.info(f"Executing arbitrage: {opp}")

            execution = self.executor.execute_arbitrage(opp)

            if execution.status == ExecutionStatus.FILLED:
                self.trades_executed += 1
                position = self.tracker.add_position_from_execution(execution)
                self.total_profit += execution.expected_profit

                # Send notification
                self.notifier.send_trade_notification(
                    f"{opp.crypto.upper()} Arbitrage Executed",
                    f"Size: {execution.executed_size:.2f} shares\n"
                    f"Cost: ${execution.total_cost:.4f}\n"
                    f"Expected Profit: ${execution.expected_profit:.4f}"
                )

            elif execution.status == ExecutionStatus.PARTIAL:
                self.logger.warning(f"Partial fill for {opp.crypto}")
                self.notifier.send_notification(
                    "Partial Fill Warning",
                    f"{opp.crypto} execution was only partially filled",
                    level="warning"
                )
            else:
                self.logger.warning(f"Execution failed for {opp.crypto}: {execution.status}")

    def _check_expiring_positions(self):
        """Check for positions that are about to expire."""
        expiring = self.tracker.get_expiring_positions(within_seconds=60)

        for position in expiring:
            self.logger.info(f"Position expiring soon: {position.crypto}")
            # In a production system, we might want to:
            # 1. Check current prices to see if we should close early
            # 2. Fetch market resolution if available
            # 3. Update position status

    def _display_status(self, opportunities: list):
        """Display current status."""
        now = datetime.now()
        runtime = (now - self.start_time.replace(tzinfo=None)).total_seconds() if self.start_time else 0
        hours = int(runtime // 3600)
        mins = int((runtime % 3600) // 60)

        mode = "[LIVE]" if self.config.trading.live_trading else "[PAPER]"

        print(f"\n{'=' * 70}")
        print(f"  {mode} Iteration #{self.iteration_count} | Runtime: {hours}h {mins}m")
        print(f"{'=' * 70}")

        # Display opportunities
        if opportunities:
            print(f"\n  OPPORTUNITIES DETECTED: {len(opportunities)}")
            print(f"  {'-' * 60}")
            for opp in opportunities[:5]:  # Show top 5
                print(f"  {opp.crypto.upper()}: UP={opp.up_ask:.4f} + DOWN={opp.down_ask:.4f} = "
                      f"{opp.total_cost:.4f} | Profit: {opp.profit_cents:.2f}c")
        else:
            print(f"\n  No arbitrage opportunities at this time")

        # Display portfolio summary
        stats = self.tracker.get_stats()
        print(f"\n  PORTFOLIO")
        print(f"  {'-' * 60}")
        print(f"  Open Positions:   {stats.open_positions}")
        print(f"  Current Exposure: ${stats.current_exposure:.2f}")
        print(f"  Unrealized P&L:   ${stats.total_unrealized_profit:.2f}")
        print(f"  Realized P&L:     ${stats.total_realized_profit:.2f}")

        # Display session stats
        print(f"\n  SESSION STATS")
        print(f"  {'-' * 60}")
        print(f"  Opportunities Found: {self.opportunities_found}")
        print(f"  Trades Executed:     {self.trades_executed}")
        print(f"  Est. Profit:         ${self.total_profit:.2f}")

        print(f"\n{'=' * 70}")
        print(f"  Next scan in {self.config.trading.refresh_interval} seconds... (Ctrl+C to stop)")
        print(f"{'=' * 70}")

    def _shutdown(self):
        """Graceful shutdown procedure."""
        self.logger.info("Shutting down...")

        # Cancel any pending orders
        try:
            self.executor.cancel_all()
        except Exception as e:
            self.logger.error(f"Error cancelling orders: {e}")

        # Display final statistics
        self._display_final_stats()

        # Send shutdown notification
        self.notifier.send_notification(
            "Arbitrage Bot Stopped",
            f"Total Trades: {self.trades_executed}\n"
            f"Est. Profit: ${self.total_profit:.2f}"
        )

        self.logger.info("Shutdown complete")

    def _display_final_stats(self):
        """Display final session statistics."""
        print("\n" + "=" * 70)
        print("  FINAL SESSION STATISTICS")
        print("=" * 70)

        runtime = (datetime.now(timezone.utc) - self.start_time).total_seconds() if self.start_time else 0
        hours = int(runtime // 3600)
        mins = int((runtime % 3600) // 60)

        print(f"\n  Runtime: {hours}h {mins}m")
        print(f"  Iterations: {self.iteration_count}")
        print(f"\n  Trading Activity")
        print(f"  {'-' * 50}")
        print(f"  Opportunities Found: {self.opportunities_found}")
        print(f"  Trades Executed:     {self.trades_executed}")

        # Executor stats
        exec_summary = self.executor.get_execution_summary()
        print(f"  Successful Trades:   {exec_summary['successful']}")
        print(f"  Failed Trades:       {exec_summary['failed']}")

        # Portfolio stats
        stats = self.tracker.get_stats()
        print(f"\n  P&L Summary")
        print(f"  {'-' * 50}")
        print(f"  Total Invested:   ${stats.total_invested:.2f}")
        print(f"  Realized P&L:     ${stats.total_realized_profit:.2f}")
        print(f"  Unrealized P&L:   ${stats.total_unrealized_profit:.2f}")
        print(f"  Win Rate:         {stats.win_rate*100:.1f}%")

        print("\n" + "=" * 70)

    def pause(self):
        """Pause the bot."""
        self.paused = True
        self.logger.info("Bot paused")

    def resume(self):
        """Resume the bot."""
        self.paused = False
        self.logger.info("Bot resumed")

    def stop(self):
        """Stop the bot."""
        self.running = False


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(description="Polymarket Arbitrage Bot")
    parser.add_argument(
        "--live",
        action="store_true",
        help="Enable live trading (default: paper trading)"
    )
    parser.add_argument(
        "--min-profit",
        type=float,
        default=0.5,
        help="Minimum profit in cents to execute trade"
    )
    parser.add_argument(
        "--max-position",
        type=float,
        default=100.0,
        help="Maximum position size in USDC"
    )
    parser.add_argument(
        "--refresh",
        type=int,
        default=5,
        help="Refresh interval in seconds"
    )
    parser.add_argument(
        "--cryptos",
        type=str,
        default="btc,eth,sol,xrp",
        help="Comma-separated list of cryptos to monitor"
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable debug logging"
    )

    args = parser.parse_args()

    # Load and update config
    config = load_config()
    config.trading.live_trading = args.live
    config.trading.min_profit_cents = args.min_profit
    config.trading.max_position_size = args.max_position
    config.trading.refresh_interval = args.refresh
    config.trading.cryptos = [c.strip().lower() for c in args.cryptos.split(",")]

    if args.debug:
        config.logging.level = "DEBUG"

    # Create and run bot
    bot = ArbitrageBot(config)
    bot.start()


if __name__ == "__main__":
    main()
