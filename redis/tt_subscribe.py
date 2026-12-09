"""
Subscribe to the TT market data feed on Redis and print every message.

Usage:
    python tt_subscribe.py                      # all symbols   -> mktdata:*
    python tt_subscribe.py "ES Mar27"          # one symbol    -> mktdata:M10 Mar27
    python tt_subscribe.py "M10 Mar27" "M10 Jun27"

Connection settings can be overridden with env vars:
    TT_REDIS_HOST, TT_REDIS_PORT, TT_REDIS_USER, TT_REDIS_PASSWORD
"""
import json
import os
import sys
from datetime import datetime

import redis

HOST = os.getenv("TT_REDIS_HOST", "10.16.6.187")
PORT = int(os.getenv("TT_REDIS_PORT", "6380"))
USERNAME = os.getenv("TT_REDIS_USER", "tt_ro")
PASSWORD = os.getenv("TT_REDIS_PASSWORD", "ttropassword")

PREFIX = "mktdata:"


def format_data(data: str) -> str:
    """Pretty-print JSON payloads on one line; otherwise return as-is."""
    try:
        return json.dumps(json.loads(data))
    except (ValueError, TypeError):
        return data


def main():
    symbols = sys.argv[1:]

    r = redis.Redis(
        host=HOST,
        port=PORT,
        username=USERNAME,
        password=PASSWORD,
        decode_responses=True,
        socket_keepalive=True,
        health_check_interval=30,
    )
    r.ping()
    print(f"Connected to {HOST}:{PORT} as {USERNAME}")

    pubsub = r.pubsub(ignore_subscribe_messages=True)
    if symbols:
        channels = [PREFIX + s for s in symbols]
        pubsub.subscribe(*channels)
    else:
        channels = [PREFIX + "*"]
        pubsub.psubscribe(*channels)
    print(f"Subscribed to: {channels}  (Ctrl+C to stop)\n")

    try:
        for msg in pubsub.listen():
            ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
            print(f"{ts}  {msg['channel']}  {format_data(msg['data'])}", flush=True)
    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        pubsub.close()
        r.close()


if __name__ == "__main__":
    main()
