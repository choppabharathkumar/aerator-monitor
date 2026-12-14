"""
Secrets template for Aerator Monitor.

INSTRUCTIONS:
1. Copy this file to `secrets.py` in the same root folder.
2. Put your real phone numbers inside `secrets.py`.
3. NEVER commit `secrets.py` to Git (it is listed in .gitignore).
"""

# Two phone numbers to receive SMS alerts (use international format for India: +91...)
ALERT_NUMBERS = [
    "+919800000001",
    "+919800000002",
]

# Optional (Phase 3 only): if using an old phone Wi-Fi hotspot + Telegram instead of SIM SMS
WIFI_SSID = "your-hotspot-name"
WIFI_PASSWORD = "your-hotspot-password"
TELEGRAM_BOT_TOKEN = "123456:ABC-your-bot-token"
TELEGRAM_CHAT_ID = "123456789"
