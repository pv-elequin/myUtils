"""
Fetch all trades for a given trade date (matched on the trade_date field) from the Hidden Road / Ripple Prime
Account Activity API (see account-activity.json and
"1. Introduction to Ripple Prime API v1.0.pdf").

Usage:
    python get_trades.py              # today
    python get_trades.py 2026-11-20
    python get_trades.py 2026-11-20 --account ACC123 --venue swapbvi --out trades.csv
    python get_trades.py 2026-11-20 --window-days 3 --all-versions

Settings are read from .env next to this script ("Key:value" or "Key=value"):
    Key       - client_id
    Secret    - client_secret
    BASE_URL  - https://api.hiddenroad.com (prod) or https://apidev.hiddenroad.com (UAT)
    AUDIENCE  - optional, defaults to <BASE_URL>/v0/
    TOKEN_URL - optional, defaults to https://auth.hiddenroad.com/oauth/token
"""
import argparse
import csv
import json
import os
import sys
import time as _time
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import parse_qsl, urlparse

import requests
from zoneinfo import ZoneInfo

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
TRADES_PATH = "/v0/accountactivity/trades"
DEFAULT_TOKEN_URL = "https://auth.hiddenroad.com/oauth/token"
TIMEOUT = 60
MAX_RETRIES = 5


def load_env(path):
    """Parse a simple .env file supporting 'k=v' and 'k:v' lines."""
    env = {}
    if not os.path.exists(path):
        return env
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            seps = [i for i in (line.find("="), line.find(":")) if i > 0]
            if not seps:
                continue
            i = min(seps)
            env[line[:i].strip()] = line[i + 1:].strip().strip('"').strip("'")
    return env


def env_get(env, *names):
    for n in names:
        for k, v in env.items():
            if k.lower() == n.lower() and v:
                return v
        if os.environ.get(n):
            return os.environ[n]
    return None


class AccountActivityClient:
    def __init__(self, base_url, client_id, client_secret, token_url, audience):
        self.base_url = base_url.rstrip("/")
        self.client_id = client_id
        self.client_secret = client_secret
        self.token_url = token_url
        self.audience = audience
        self.token_expiry = 0.0
        self.session = requests.Session()
        self.session.headers["Accept"] = "application/json"

    def authenticate(self):
        """OAuth2 client-credentials flow; token is valid for 2 hours."""
        resp = requests.post(
            self.token_url,
            json={
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "audience": self.audience,
                "grant_type": "client_credentials",
            },
            timeout=TIMEOUT,
        )
        if not resp.ok:
            raise RuntimeError(f"Token request failed: HTTP {resp.status_code} {resp.text[:500]}")
        body = resp.json()
        self.session.headers["Authorization"] = f"Bearer {body['access_token']}"
        # refresh a minute early
        self.token_expiry = _time.time() + int(body.get("expires_in", 7200)) - 60

    def _get(self, path, params):
        for attempt in range(MAX_RETRIES):
            if _time.time() >= self.token_expiry:
                self.authenticate()
            resp = self.session.get(self.base_url + path, params=params, timeout=TIMEOUT)
            if resp.status_code == 401 and attempt == 0:
                self.token_expiry = 0  # force re-auth once
                continue
            if resp.status_code in (429, 500, 502, 503, 504):
                wait = int(resp.headers.get("Retry-After", 2 ** attempt))
                print(f"  HTTP {resp.status_code}, retrying in {wait}s", file=sys.stderr)
                _time.sleep(wait)
                continue
            if not resp.ok:
                raise RuntimeError(f"GET {resp.url} failed: HTTP {resp.status_code} {resp.text[:500]}")
            return resp.json()
        raise RuntimeError(f"GET {path} failed after {MAX_RETRIES} attempts")

    def get_trades(self, start, end, account=None, venue=None, page_size=1000):
        """Yield every trade whose event_timestamp is in [start, end), following pagination."""
        params = {
            "start_event_timestamp_inclusive": start.isoformat(),
            "end_event_timestamp_exclusive": end.isoformat(),
            "page_size": page_size,
        }
        if account:
            params["account"] = account
        if venue:
            params["venue"] = venue

        page = 0
        while True:
            page += 1
            body = self._get(TRADES_PATH, params)
            results = body.get("results", [])
            print(f"  page {page}: {len(results)} trades", file=sys.stderr)
            yield from results

            next_page = body.get("next_page")
            if not next_page or not results:
                break
            # next_page carries start_record_event_id / start_record_correction_version;
            # merge them into the original filters so the date window is kept.
            params = {**params, **dict(parse_qsl(urlparse(next_page).query))}


def latest_versions(trades):
    """Keep the highest correction_version per event_id and drop deleted events."""
    latest = {}
    for t in trades:
        eid = t["event_id"]
        if eid not in latest or t.get("correction_version", 0) > latest[eid].get("correction_version", 0):
            latest[eid] = t
    return [t for t in latest.values() if not t.get("is_deleted")]


def write_csv(trades, path):
    fields = []
    for t in trades:
        for k in t:
            if k not in fields:
                fields.append(k)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for t in trades:
            w.writerow({k: json.dumps(v) if isinstance(v, (list, dict)) else v for k, v in t.items()})


def day_bounds(trade_date, tz_name):
    tz = timezone.utc if tz_name.upper() == "UTC" else ZoneInfo(tz_name)
    start = datetime.combine(trade_date, time.min, tzinfo=tz)
    end = datetime.combine(trade_date + timedelta(days=1), time.min, tzinfo=tz)
    return start, end


def main():
    p = argparse.ArgumentParser(description="Download all trades for a trade date.")
    p.add_argument("trade_date", nargs="?", default=date.today().isoformat(),
                   help="Trade date (or range start), YYYY-MM-DD (default: today)")
    p.add_argument("--end-date", help="Inclusive end trade date, YYYY-MM-DD, to fetch a range")
    p.add_argument("--account", help="Filter by account")
    p.add_argument("--venue", help="Filter by venue (e.g. swapbvi, hrpcvbvi_otc)")
    p.add_argument("--window-days", type=int, default=1,
                   help="Days of event-time padding either side of the trade date to search (default 1)")
    p.add_argument("--base-url", help="API base URL (overrides BASE_URL in .env)")
    p.add_argument("--page-size", type=int, default=1000)
    p.add_argument("--all-versions", action="store_true",
                   help="Keep every correction version incl. deleted (default: latest, non-deleted only)")
    p.add_argument("--out", help="Output CSV path (default trades_<date>.csv)")
    p.add_argument("--json", action="store_true", help="Also write raw JSON")
    args = p.parse_args()

    trade_date = date.fromisoformat(args.trade_date)
    end_date = date.fromisoformat(args.end_date) if args.end_date else trade_date
    if end_date < trade_date:
        sys.exit("--end-date must be on or after the trade date")
    env = load_env(os.path.join(SCRIPT_DIR, ".env"))
    client_id = env_get(env, "Key", "CLIENT_ID")
    client_secret = env_get(env, "Secret", "CLIENT_SECRET")
    base_url = (args.base_url or env_get(env, "BASE_URL") or "https://api.hiddenroad.com").rstrip("/")
    token_url = env_get(env, "TOKEN_URL") or DEFAULT_TOKEN_URL
    audience = env_get(env, "AUDIENCE") or base_url + "/v0/"

    if not client_id or not client_secret:
        sys.exit("Missing Key / Secret in .env")

    # The API has no trade_date filter, so fetch a padded event-time window and
    # filter client-side on the trade_date field returned with each trade.
    start = day_bounds(trade_date, "UTC")[0] - timedelta(days=args.window_days)
    end = day_bounds(end_date, "UTC")[1] + timedelta(days=args.window_days)
    print(f"Fetching trades {start.isoformat()} -> {end.isoformat()} from {base_url}", file=sys.stderr)

    client = AccountActivityClient(base_url, client_id, client_secret, token_url, audience)
    trades = list(client.get_trades(start, end, args.account, args.venue, args.page_size))
    raw_count = len(trades)
    if not args.all_versions:
        trades = latest_versions(trades)
    missing = sum(1 for t in trades if not t.get("trade_date"))
    if missing:
        print(f"  warning: {missing} records have no trade_date and were excluded", file=sys.stderr)
    lo, hi = trade_date.isoformat(), end_date.isoformat()
    trades = [t for t in trades if lo <= (t.get("trade_date") or "")[:10] <= hi]
    trades.sort(key=lambda t: (t.get("trade_date", ""), t.get("event_timestamp", ""), t.get("trade_id", "")))

    suffix = lo if lo == hi else f"{lo}_to_{hi}"
    out = args.out or os.path.join(SCRIPT_DIR, f"trades_{suffix}.csv")
    write_csv(trades, out)
    if args.json:
        with open(os.path.splitext(out)[0] + ".json", "w", encoding="utf-8") as f:
            json.dump(trades, f, indent=2)

    print(f"Fetched {raw_count} records, wrote {len(trades)} trades to {out}", file=sys.stderr)


if __name__ == "__main__":
    main()
