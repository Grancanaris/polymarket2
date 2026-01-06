"""
Configuration settings for the Polymarket Arbitrage Bot.
Store sensitive credentials in environment variables or a .env file.
"""

import os
from dataclasses import dataclass, field
from typing import List
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()


@dataclass
class PolymarketConfig:
    """Polymarket API configuration."""

    # API Endpoints
    gamma_api_url: str = "https://gamma-api.polymarket.com"
    clob_api_url: str = "https://clob.polymarket.com"

    # Authentication - Get these from your Polymarket account
    # IMPORTANT: Store these in environment variables, not in code!
    api_key: str = field(default_factory=lambda: os.getenv("POLYMARKET_API_KEY", ""))
    api_secret: str = field(default_factory=lambda: os.getenv("POLYMARKET_API_SECRET", ""))
    api_passphrase: str = field(default_factory=lambda: os.getenv("POLYMARKET_PASSPHRASE", ""))

    # Wallet credentials for signing transactions
    private_key: str = field(default_factory=lambda: os.getenv("POLYMARKET_PRIVATE_KEY", ""))
    wallet_address: str = field(default_factory=lambda: os.getenv("POLYMARKET_WALLET_ADDRESS", ""))

    # Chain ID (137 for Polygon mainnet)
    chain_id: int = 137


@dataclass
class TradingConfig:
    """Trading parameters configuration."""

    # Minimum profit threshold (in cents) to execute arbitrage
    min_profit_cents: float = 0.5

    # Maximum position size in USDC per trade
    max_position_size: float = 100.0

    # Default order size in USDC
    default_order_size: float = 10.0

    # Maximum total exposure across all positions
    max_total_exposure: float = 1000.0

    # Slippage tolerance (percentage)
    slippage_tolerance: float = 0.5

    # Order timeout in seconds
    order_timeout: int = 30

    # Cryptocurrencies to monitor
    cryptos: List[str] = field(default_factory=lambda: ['btc', 'eth', 'sol', 'xrp'])

    # Refresh interval in seconds
    refresh_interval: int = 5

    # Enable live trading (False = paper trading/dry run)
    live_trading: bool = False

    # Maximum concurrent orders
    max_concurrent_orders: int = 4


@dataclass
class LoggingConfig:
    """Logging configuration."""

    # Log level: DEBUG, INFO, WARNING, ERROR, CRITICAL
    level: str = "INFO"

    # Log file path
    log_file: str = "arbitrage_bot.log"

    # Maximum log file size in MB
    max_file_size_mb: int = 10

    # Number of backup log files to keep
    backup_count: int = 5

    # Log format
    format: str = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"


@dataclass
class NotificationConfig:
    """Notification settings."""

    # Enable notifications
    enabled: bool = False

    # Discord webhook URL (optional)
    discord_webhook: str = field(default_factory=lambda: os.getenv("DISCORD_WEBHOOK_URL", ""))

    # Telegram bot token and chat ID (optional)
    telegram_token: str = field(default_factory=lambda: os.getenv("TELEGRAM_BOT_TOKEN", ""))
    telegram_chat_id: str = field(default_factory=lambda: os.getenv("TELEGRAM_CHAT_ID", ""))

    # Notification thresholds
    notify_on_trade: bool = True
    notify_on_error: bool = True
    notify_profit_threshold: float = 1.0  # Notify when profit exceeds this (in USDC)


@dataclass
class BotConfig:
    """Main bot configuration combining all settings."""

    polymarket: PolymarketConfig = field(default_factory=PolymarketConfig)
    trading: TradingConfig = field(default_factory=TradingConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    notifications: NotificationConfig = field(default_factory=NotificationConfig)

    def validate(self) -> bool:
        """Validate that required configuration is present."""
        if self.trading.live_trading:
            if not self.polymarket.api_key:
                raise ValueError("POLYMARKET_API_KEY is required for live trading")
            if not self.polymarket.private_key:
                raise ValueError("POLYMARKET_PRIVATE_KEY is required for live trading")
            if not self.polymarket.wallet_address:
                raise ValueError("POLYMARKET_WALLET_ADDRESS is required for live trading")
        return True


def load_config() -> BotConfig:
    """Load and validate bot configuration."""
    config = BotConfig()
    config.validate()
    return config


# Default config instance
DEFAULT_CONFIG = BotConfig()
