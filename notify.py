"""Send a message to Discord via the webhook in .env (DISCORD_WEBHOOK_URL). Silently does nothing if unset.

Usage:  uv run notify.py "message"
        uv run notify.py --file data\\reviews\\2026-10-23.md
"""
import json
import os
import sys
import urllib.request

from dotenv import load_dotenv

HERE = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(HERE, ".env"))
LIMIT = 1900  # Discord allows 2000 characters per message


def send(text):
    """Post text to Discord; returns False (never raises) if it fails or no webhook is configured."""
    url = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
    if not url or not text:
        return False
    chunks, rest = [], text
    while rest:
        cut = rest.rfind("\n", 0, LIMIT) if len(rest) > LIMIT else len(rest)
        cut = cut if cut > 0 else LIMIT
        chunks.append(rest[:cut])
        rest = rest[cut:].lstrip("\n")
    try:
        for chunk in chunks:
            req = urllib.request.Request(url, data=json.dumps({"content": chunk}).encode(), method="POST",
                                         headers={"Content-Type": "application/json", "User-Agent": "TradingBot/1.0"})
            urllib.request.urlopen(req, timeout=10).close()
        return True
    except Exception as e:
        print(f"Discord notification failed: {e}", file=sys.stderr)
        return False


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--file":
        with open(sys.argv[2], encoding="utf-8") as f:
            message = f.read()
    else:
        message = " ".join(sys.argv[1:])
    sys.exit(0 if send(message) else 1)
