"""
Polymarket 15-Minute Crypto Markets Tracker
Fetches the 4 current 15-minute crypto prediction markets: BTC, ETH, SOL, XRP.
Shows the current active window for each with volume and trader sentiment.
ALERTS when YES + NO < $1 (arbitrage opportunity).
"""

import requests
import time
import json
from datetime import datetime, timezone


class Polymarket15MinCrypto:
    """Client for fetching 15-minute crypto up/down markets from Polymarket."""

    GAMMA_API_URL = "https://gamma-api.polymarket.com"
    CLOB_API_URL = "https://clob.polymarket.com"
    CRYPTOS = ['btc', 'eth', 'sol', 'xrp']

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            "Accept": "application/json",
            "User-Agent": "Polymarket15MinTracker/1.0"
        })

    def get_event_by_slug(self, slug: str) -> dict:
        """Fetch event by slug."""
        try:
            response = self.session.get(
                f"{self.GAMMA_API_URL}/events",
                params={"slug": slug}
            )
            response.raise_for_status()
            data = response.json()
            if data and len(data) > 0:
                return data[0]
        except:
            pass
        return None

    def get_token_price(self, token_id: str, side: str = 'buy') -> float:
        """Get price from CLOB for a token. side='buy' for ask, side='sell' for bid."""
        try:
            response = self.session.get(
                f"{self.CLOB_API_URL}/price",
                params={"token_id": token_id, "side": side}
            )
            response.raise_for_status()
            data = response.json()
            return float(data.get('price', 0))
        except:
            return 0 if side == 'sell' else 1

    def get_current_15min_markets(self) -> dict:
        """Get the current 15-minute market for each crypto."""
        now = datetime.now(timezone.utc)
        results = {}

        # Calculate current 15-min timestamp boundaries
        # Markets use Unix timestamps in slugs: {crypto}-updown-15m-{timestamp}
        current_ts = int(time.time())
        base_ts = (current_ts // 900) * 900  # Round to 15-min boundary

        # Check current and upcoming 15-min windows (next 2 hours)
        for offset in range(0, 8):
            ts = base_ts + (offset * 900)

            for crypto in self.CRYPTOS:
                if crypto in results:
                    continue  # Already found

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
                                    # Get token IDs for order book
                                    token_ids = m.get('clobTokenIds', '[]')
                                    if isinstance(token_ids, str):
                                        token_ids = json.loads(token_ids)

                                    results[crypto] = {
                                        'title': event.get('title'),
                                        'end_time': end_time,
                                        'volume': m.get('volume', 0),
                                        'prices': m.get('outcomePrices', '[]'),
                                        'slug': slug,
                                        'token_ids': token_ids,
                                        'best_ask': float(m.get('bestAsk', 1) or 1),
                                        'best_bid': float(m.get('bestBid', 0) or 0),
                                    }
                            except:
                                pass

        return results

    def check_arbitrage(self, results: dict) -> list:
        """
        Check for arbitrage opportunities.
        If UP ask + DOWN ask < $1, there's profit to be made.
        Returns list of alerts.
        """
        alerts = []

        for crypto in self.CRYPTOS:
            if crypto not in results:
                continue

            r = results[crypto]
            token_ids = r.get('token_ids', [])

            if len(token_ids) >= 2:
                # Get buy (ask) prices for both tokens from CLOB
                up_ask = self.get_token_price(token_ids[0], 'buy')    # UP token ask
                down_ask = self.get_token_price(token_ids[1], 'buy')  # DOWN token ask
                total_cost = up_ask + down_ask

                # Store for display
                r['up_ask'] = up_ask
                r['down_ask'] = down_ask
                r['total_cost'] = total_cost

                # Arbitrage exists if total < $1
                if total_cost < 1.0:
                    profit = (1.0 - total_cost) * 100  # Profit in cents
                    alerts.append({
                        'crypto': crypto.upper(),
                        'up_ask': up_ask,
                        'down_ask': down_ask,
                        'total': total_cost,
                        'profit_cents': profit,
                        'title': r['title']
                    })

        return alerts

    def display_markets(self, results: dict):
        """Display all 4 crypto markets and check for arbitrage."""
        now = datetime.now(timezone.utc)

        # Check for arbitrage opportunities
        alerts = self.check_arbitrage(results)

        # Display alerts first if any
        if alerts:
            print("\n" + "!" * 62)
            print("  *** ARBITRAGE OPPORTUNITY DETECTED ***")
            print("!" * 62)
            for alert in alerts:
                print(f"\n  {alert['crypto']}: BUY BOTH SIDES!")
                print(f"  UP Ask:   ${alert['up_ask']:.3f}")
                print(f"  DOWN Ask: ${alert['down_ask']:.3f}")
                print(f"  Total:    ${alert['total']:.3f} (< $1.00)")
                print(f"  PROFIT:   {alert['profit_cents']:.1f} cents per share!")
            print("\n" + "!" * 62)

        print("\n" + "=" * 62)
        print("  POLYMARKET 15-MINUTE CRYPTO MARKETS")
        print(f"  Updated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        print("=" * 62)

        for crypto in self.CRYPTOS:
            print()
            if crypto not in results:
                print(f"  {crypto.upper()}: No active 15-minute market")
                continue

            r = results[crypto]
            title = r['title']
            end_time = r['end_time']
            volume = float(r['volume'] or 0)

            # Time remaining
            secs_left = max(0, int((end_time - now).total_seconds()))
            mins = secs_left // 60
            secs = secs_left % 60

            # Prices from order book
            up_ask = r.get('up_ask', 0)
            down_ask = r.get('down_ask', 0)
            total_cost = r.get('total_cost', 1.0)

            # Prices from market data (mid prices)
            prices = r['prices']
            if isinstance(prices, str):
                try:
                    prices = json.loads(prices)
                except:
                    prices = []

            if prices and len(prices) >= 2:
                up_pct = float(prices[0]) * 100
                down_pct = float(prices[1]) * 100
            else:
                up_pct = 50
                down_pct = 50

            # Extract time window from title
            import re
            time_match = re.search(r'(\d{1,2}:\d{2}[AP]M-\d{1,2}:\d{2}[AP]M)', title, re.IGNORECASE)
            time_window = time_match.group(1) if time_match else "15 min"

            # Visual bars
            bar_len = 20
            up_bar = max(1, int((up_pct / 100) * bar_len))
            down_bar = bar_len - up_bar

            # Check if this market has arbitrage
            is_arb = total_cost < 1.0

            print(f"  {crypto.upper()} | {time_window} ET | {mins}:{secs:02d} left")
            print(f"  Volume: ${volume:,.0f}")
            print(f"  {'-'*52}")
            print(f"  UP   {up_pct:5.1f}% |{'#' * up_bar}{'-' * down_bar}| Ask: ${up_ask:.3f}")
            print(f"  DOWN {down_pct:5.1f}% |{'-' * up_bar}{'#' * down_bar}| Ask: ${down_ask:.3f}")
            print(f"  {'-'*52}")
            if is_arb:
                profit = (1.0 - total_cost) * 100
                print(f"  >>> TOTAL: ${total_cost:.3f} | PROFIT: {profit:.1f}c <<<")
            else:
                print(f"  Total: ${total_cost:.3f}")


def main():
    """Main function to run the tracker."""
    print("=" * 62)
    print("  POLYMARKET 15-MINUTE CRYPTO MARKETS")
    print("  BTC | ETH | SOL | XRP")
    print("=" * 62)

    client = Polymarket15MinCrypto()

    while True:
        try:
            markets = client.get_current_15min_markets()
            client.display_markets(markets)

            print(f"\n{'='*62}")
            print("  Auto-refresh in 10 seconds... (Ctrl+C to exit)")
            print("=" * 62)

            time.sleep(10)

        except KeyboardInterrupt:
            print("\n\n  Exiting. Goodbye!")
            break
        except requests.exceptions.RequestException as e:
            print(f"\n  API Error: {e}")
            print("  Retrying in 5 seconds...")
            time.sleep(5)
        except Exception as e:
            print(f"\n  Error: {e}")
            import traceback
            traceback.print_exc()
            time.sleep(5)


if __name__ == "__main__":
    main()
