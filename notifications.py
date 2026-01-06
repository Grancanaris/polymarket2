"""
Notification Manager for Polymarket Arbitrage Bot.
Sends alerts via Discord, Telegram, or other channels.
"""

import logging
import requests
from datetime import datetime
from typing import Optional

from config import NotificationConfig, DEFAULT_CONFIG


logger = logging.getLogger(__name__)


class NotificationManager:
    """
    Manages notifications for the arbitrage bot.
    Supports Discord webhooks and Telegram bots.
    """

    def __init__(self, config: NotificationConfig = None):
        """
        Initialize notification manager.

        Args:
            config: Notification configuration
        """
        self.config = config or DEFAULT_CONFIG.notifications
        self.session = requests.Session()

    def send_notification(
        self,
        title: str,
        message: str,
        level: str = "info"
    ) -> bool:
        """
        Send a notification to all configured channels.

        Args:
            title: Notification title
            message: Notification message
            level: info, warning, error

        Returns:
            True if at least one notification was sent
        """
        if not self.config.enabled:
            logger.debug(f"Notifications disabled: {title}")
            return False

        sent = False

        # Discord
        if self.config.discord_webhook:
            sent = self._send_discord(title, message, level) or sent

        # Telegram
        if self.config.telegram_token and self.config.telegram_chat_id:
            sent = self._send_telegram(title, message) or sent

        return sent

    def send_trade_notification(self, title: str, details: str) -> bool:
        """Send a trade execution notification."""
        if not self.config.notify_on_trade:
            return False
        return self.send_notification(title, details, level="info")

    def send_error_notification(self, title: str, error: str) -> bool:
        """Send an error notification."""
        if not self.config.notify_on_error:
            return False
        return self.send_notification(title, error, level="error")

    def send_profit_notification(self, profit: float, details: str) -> bool:
        """Send notification when profit threshold is exceeded."""
        if profit < self.config.notify_profit_threshold:
            return False
        return self.send_notification(
            f"Profit Alert: ${profit:.2f}",
            details,
            level="info"
        )

    def _send_discord(self, title: str, message: str, level: str) -> bool:
        """Send notification via Discord webhook."""
        try:
            # Color based on level
            colors = {
                "info": 0x00FF00,    # Green
                "warning": 0xFFFF00,  # Yellow
                "error": 0xFF0000     # Red
            }

            payload = {
                "embeds": [{
                    "title": title,
                    "description": message,
                    "color": colors.get(level, 0x808080),
                    "timestamp": datetime.utcnow().isoformat(),
                    "footer": {
                        "text": "Polymarket Arbitrage Bot"
                    }
                }]
            }

            response = self.session.post(
                self.config.discord_webhook,
                json=payload,
                timeout=10
            )
            response.raise_for_status()
            logger.debug(f"Discord notification sent: {title}")
            return True

        except Exception as e:
            logger.error(f"Failed to send Discord notification: {e}")
            return False

    def _send_telegram(self, title: str, message: str) -> bool:
        """Send notification via Telegram bot."""
        try:
            text = f"*{title}*\n\n{message}"

            url = f"https://api.telegram.org/bot{self.config.telegram_token}/sendMessage"
            payload = {
                "chat_id": self.config.telegram_chat_id,
                "text": text,
                "parse_mode": "Markdown"
            }

            response = self.session.post(url, json=payload, timeout=10)
            response.raise_for_status()
            logger.debug(f"Telegram notification sent: {title}")
            return True

        except Exception as e:
            logger.error(f"Failed to send Telegram notification: {e}")
            return False

    def test_notifications(self) -> dict:
        """Test all configured notification channels."""
        results = {
            "discord": False,
            "telegram": False
        }

        if self.config.discord_webhook:
            results["discord"] = self._send_discord(
                "Test Notification",
                "This is a test from the Polymarket Arbitrage Bot",
                "info"
            )

        if self.config.telegram_token and self.config.telegram_chat_id:
            results["telegram"] = self._send_telegram(
                "Test Notification",
                "This is a test from the Polymarket Arbitrage Bot"
            )

        return results
