"""
BNY ETF Data API client.

Auth flow (see ./docs):
  1. POST https://apigatewayb2b.bny.com/token with grant_type=client_cert,
     Basic auth (consumer key:secret) and the signed client certificate (mTLS).
  2. Call https://apigateway.bny.com/etf-data-api/v1/... with "Authorization: Bearer <token>".
Endpoint definitions: ./ETFDataApi-v1.json (spec paths /api/v1/X map to /etf-data-api/v1/X).

Configuration (environment variables, or KEY=VALUE lines in ./.env which is gitignored):
  BNY_CONSUMER_KEY      - application consumer key       (required)
  BNY_CONSUMER_SECRET   - application consumer secret    (required)
  BNY_CERT_FILE         - client certificate (PEM)       (default: ./PKI_elequincapital_187166_11102026.cer)
  BNY_KEY_FILE          - client private key (PEM)       (default: ./elequin-bny.key)
  BNY_TOKEN_URL         - token endpoint                 (default: https://apigatewayb2b.bny.com/token)
  BNY_API_BASE_URL      - API invocation URL             (default: https://apigateway.bny.com)
  BNY_VERIFY_SSL        - "false" to skip server cert verification, or a CA bundle path. Default: true.

Usage:
  python api_operations.py                          # BKMI pricing basket, today's trade date
  python api_operations.py BKMI 2026-11-17          # fund ticker + trade date
  python api_operations.py --path /etf-data-api/v1/etf-reference-data   # raw GET of any path
"""

import base64
import json
import logging
import os
import sys
import time
from datetime import date
from typing import Any, Dict, List, Optional, Union

import requests

log = logging.getLogger("bny_api")

HERE = os.path.dirname(os.path.abspath(__file__))

DEFAULT_TOKEN_URL = "https://apigatewayb2b.bny.com/token"
DEFAULT_API_BASE_URL = "https://apigateway.bny.com"
DEFAULT_CERT_FILE = os.path.join(HERE, "PKI_elequincapital_187166_11102026.cer")
DEFAULT_KEY_FILE = os.path.join(HERE, "elequin-bny.key")

ETF_API_PREFIX = "/etf-data-api/v1"
ETF_REFERENCE_DATA_PATH = f"{ETF_API_PREFIX}/etf-reference-data"
AUTHORIZED_BASKETS_PATH = f"{ETF_API_PREFIX}/authorization/baskets"
BASKETS_DATA_PATH = f"{ETF_API_PREFIX}/data/baskets"

# Refresh the token this many seconds before it expires (docs allow up to 10 min early).
TOKEN_REFRESH_MARGIN = 300


def load_env_file(path: str = os.path.join(HERE, ".env")) -> None:
    """Load KEY=VALUE lines from a local .env file without overriding real env vars."""
    if not os.path.isfile(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


def _verify_setting() -> Union[bool, str]:
    val = os.getenv("BNY_VERIFY_SSL", "true").strip()
    if val.lower() in ("false", "0", "no"):
        return False
    if val.lower() in ("true", "1", "yes", ""):
        return True
    return val  # path to a CA bundle


class BnyApiError(RuntimeError):
    def __init__(self, message: str, status_code: Optional[int] = None, body: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.body = body


class BnyApiClient:
    def __init__(
        self,
        consumer_key: Optional[str] = None,
        consumer_secret: Optional[str] = None,
        cert_file: Optional[str] = None,
        key_file: Optional[str] = None,
        token_url: Optional[str] = None,
        api_base_url: Optional[str] = None,
        verify: Optional[Union[bool, str]] = None,
        timeout: int = 60,
    ):
        load_env_file()
        self.consumer_key = consumer_key or os.getenv("BNY_CONSUMER_KEY")
        self.consumer_secret = consumer_secret or os.getenv("BNY_CONSUMER_SECRET")
        if not self.consumer_key or not self.consumer_secret:
            raise ValueError("BNY_CONSUMER_KEY and BNY_CONSUMER_SECRET must be set (env vars or .env file).")

        self.cert_file = cert_file or os.getenv("BNY_CERT_FILE", DEFAULT_CERT_FILE)
        self.key_file = key_file or os.getenv("BNY_KEY_FILE", DEFAULT_KEY_FILE)
        for f in (self.cert_file, self.key_file):
            if not os.path.isfile(f):
                raise FileNotFoundError(f"Certificate/key file not found: {f}")

        self.token_url = token_url or os.getenv("BNY_TOKEN_URL", DEFAULT_TOKEN_URL)
        self.api_base_url = (api_base_url or os.getenv("BNY_API_BASE_URL", DEFAULT_API_BASE_URL)).rstrip("/")
        self.verify = _verify_setting() if verify is None else verify
        self.timeout = timeout

        if self.verify is False:
            import urllib3
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
            log.warning("SSL server certificate verification is DISABLED.")

        self.session = requests.Session()
        self.session.cert = (self.cert_file, self.key_file)  # mTLS client cert on every call
        self.session.verify = self.verify

        self._access_token: Optional[str] = None
        self._token_expires_at: float = 0.0

    # ---------- Step 1: OAuth token ----------
    def get_access_token(self, force: bool = False) -> str:
        if not force and self._access_token and time.time() < self._token_expires_at - TOKEN_REFRESH_MARGIN:
            return self._access_token

        basic = base64.b64encode(f"{self.consumer_key}:{self.consumer_secret}".encode()).decode()
        headers = {
            "Authorization": f"Basic {basic}",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        log.info("Requesting access token from %s", self.token_url)
        resp = self.session.post(self.token_url, data={"grant_type": "client_cert"}, headers=headers,
                                 timeout=self.timeout)
        if not resp.ok:
            raise BnyApiError(f"Token request failed [{resp.status_code}]: {resp.text}", resp.status_code, resp.text)

        body = resp.json()
        self._access_token = body["access_token"]
        self._token_expires_at = time.time() + int(body.get("expires_in", 3600))
        log.info("Token acquired (scope=%s, expires_in=%ss)", body.get("scope"), body.get("expires_in"))
        return self._access_token

    # ---------- Step 2: API calls ----------
    def request_raw(
        self,
        method: str,
        resource_path: str,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Any] = None,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> requests.Response:
        url = resource_path if resource_path.startswith("http") else f"{self.api_base_url}/{resource_path.lstrip('/')}"

        def _send() -> requests.Response:
            headers = {"Authorization": f"Bearer {self.get_access_token()}", "Accept": "application/json"}
            if json_body is not None:
                headers["Content-Type"] = "application/json"
            if extra_headers:
                headers.update(extra_headers)
            return self.session.request(method.upper(), url, params=params, json=json_body, headers=headers,
                                        timeout=self.timeout)

        log.info("%s %s params=%s body=%s", method.upper(), url, params, json.dumps(json_body) if json_body else None)
        resp = _send()
        if resp.status_code == 401:  # token expired/revoked -> retry once with a fresh token
            log.info("401 received, refreshing token and retrying")
            self.get_access_token(force=True)
            resp = _send()
        return resp

    @staticmethod
    def _parse(resp: requests.Response) -> Any:
        if "json" in resp.headers.get("Content-Type", ""):
            try:
                return resp.json()
            except ValueError:
                pass
        return resp.text

    def request(self, method: str, resource_path: str, **kw) -> Any:
        resp = self.request_raw(method, resource_path, **kw)
        if not resp.ok:
            raise BnyApiError(f"{method.upper()} {resp.url} failed [{resp.status_code}]: {resp.text}",
                              resp.status_code, self._parse(resp))
        return self._parse(resp)

    def get(self, resource_path: str, params: Optional[Dict[str, Any]] = None, **kw) -> Any:
        return self.request("GET", resource_path, params=params, **kw)

    def post(self, resource_path: str, json_body: Any = None, **kw) -> Any:
        return self.request("POST", resource_path, json_body=json_body, **kw)

    # ---------- ETF Data API ----------
    def get_etf_reference_data(self, etf_status: Optional[str] = "Active", **params) -> Any:
        """GET /etf-reference-data - issuers/funds this user is entitled to."""
        if etf_status:
            params["etfStatus"] = etf_status
        return self.get(ETF_REFERENCE_DATA_PATH, params=params)

    def get_authorized_baskets(self, fund_identifier: str, from_date: str, to_date: Optional[str] = None,
                               **params) -> Any:
        """GET /authorization/baskets - basket headers (S/P/CR/RD...) the user may view for a fund."""
        params.update({"fundIdentifier": fund_identifier, "fromDate": from_date})
        if to_date:
            params["toDate"] = to_date
        return self.get(AUTHORIZED_BASKETS_PATH, params=params)

    def submit_baskets_request(self, **request_fields) -> str:
        """POST /data/baskets - submit a basket data request, returns the executionId.

        request_fields are BasketsIn fields, e.g. fundIdentifier, fundIdentifierType, view,
        dateType, fromDate, toDate, basketPurpose, basketReportingStatus, fields.
        """
        body = {"request": {k: v for k, v in request_fields.items() if v is not None}}
        resp = self.post(BASKETS_DATA_PATH, json_body=body)
        try:
            execution_id = resp["data"][0]["executionId"]
        except (KeyError, IndexError, TypeError):
            raise BnyApiError(f"No executionId in baskets response: {resp}", body=resp)
        log.info("Baskets request accepted, executionId=%s", execution_id)
        return execution_id

    def fetch_baskets_result(self, execution_id: str, max_wait: int = 120, poll_interval: int = 5) -> Any:
        """GET /data/baskets?executionId=... - polls until the result is ready (or max_wait elapses)."""
        deadline = time.time() + max_wait
        while True:
            resp = self.request_raw("GET", BASKETS_DATA_PATH, params={"executionId": execution_id})
            body = self._parse(resp)
            errors = body.get("errors") if isinstance(body, dict) else None
            in_progress = "in progress" in json.dumps(errors or "").lower()
            ready = resp.status_code == 200 and isinstance(body, dict) and not in_progress
            if ready:
                return body
            if resp.status_code not in (200, 202, 204, 404, 425) or time.time() >= deadline:
                raise BnyApiError(f"GET baskets executionId={execution_id} failed/not ready "
                                  f"[{resp.status_code}]: {resp.text[:2000]}", resp.status_code, body)
            log.info("Result not ready yet (HTTP %s), retrying in %ss", resp.status_code, poll_interval)
            time.sleep(poll_interval)

    def get_baskets(self, fund_identifier: str, from_date: str, to_date: Optional[str] = None,
                    view: str = "Combined", fund_identifier_type: str = "etfTradingTicker",
                    date_type: str = "basketTradeDate", **filters) -> List[Dict[str, Any]]:
        """Submit + fetch basket data for a fund. Returns the list of baskets (header + details)."""
        execution_id = self.submit_baskets_request(
            view=view, fundIdentifier=fund_identifier, fundIdentifierType=fund_identifier_type,
            dateType=date_type, fromDate=from_date, toDate=to_date, **filters)
        result = self.fetch_baskets_result(execution_id)
        if result.get("errors"):
            log.warning("Baskets API returned errors: %s", json.dumps(result["errors"]))
        return result.get("data") or []

    def get_pricing_baskets(self, fund_ticker: str, trade_date: str, **kw) -> List[Dict[str, Any]]:
        """Pricing basket(s) for a fund ticker on a trade date (basketPurpose == 'Pricing')."""
        baskets = self.get_baskets(fund_ticker, from_date=trade_date, to_date=trade_date, **kw)
        return [b for b in baskets if is_pricing_basket(b)]


# ---------- helpers ----------
def is_pricing_basket(basket: Dict[str, Any]) -> bool:
    header = basket.get("header", basket)
    purpose = (header.get("etfIdentificationAttributes") or {}).get("basketPurpose", "")
    return purpose.lower() == "pricing"


def print_basket(basket: Dict[str, Any]) -> None:
    h = basket.get("header", {})
    ident = h.get("etfIdentificationAttributes", {})
    diss = h.get("disseminationAttributes", {})
    val = h.get("headerValuationAttributes", {})
    cash = h.get("cashAttributes", {})
    order = h.get("orderAttributes", {})
    summ = h.get("summationAttributes", {})

    print("=" * 100)
    print(f"{ident.get('basketName')}  [{ident.get('basketTicker')} / {ident.get('basketId')} / "
          f"primary {ident.get('primaryBasketId')}]  purpose={ident.get('basketPurpose')}")
    print(f"Fund: {ident.get('etfTradingTicker')} ({ident.get('etfTradingId')})  Issuer: {ident.get('etfIssuerName')}")
    print(f"Trade date: {diss.get('basketTradeDateEst')}  Eval date: {diss.get('basketEvaluationDateEst')}  "
          f"Status: {diss.get('basketReportingStatus')}")
    print(f"Currency: {val.get('basketCurrency')}  Prelim NAV: {val.get('preliminaryNav')}  "
          f"Official NAV: {val.get('officialNav')}  Projected NAV: {val.get('projectedNav')}")
    print(f"Shares/CU: {order.get('etfSharesPerCreationUnit')}  MV/CU: {val.get('marketValuePerCreationUnit')}  "
          f"Est cash/CU: {cash.get('estimatedCashPerCreationUnit')}  Actual total cash: {cash.get('actualTotalCash')}")
    print(f"Total net assets: {summ.get('totalNetAssets')}  Constituents: {summ.get('totalNumberOfIncludedConstituents')}")

    details = basket.get("details") or []
    print("-" * 100)
    print(f"{'Ticker':<10} {'CUSIP':<10} {'ISIN':<13} {'Quantity':>14} {'Price (base)':>14} "
          f"{'MV (base)':>16} {'Weight':>8}  Description")
    for d in details:
        ci = d.get("constituentIdentificationAttributes", {})
        cv = d.get("constituentValuationAttributes", {})
        q = d.get("quantityAttributes", {})
        print(f"{str(ci.get('ticker') or ''):<10} {str(ci.get('cusip') or ''):<10} {str(ci.get('isin') or ''):<13} "
              f"{str(q.get('basketQuantity') or ''):>14} {str(cv.get('marketPriceBase') or ''):>14} "
              f"{str(cv.get('marketValueOrUnrealizedBase') or ''):>16} {str(cv.get('constituentWeightBase') or ''):>8}  "
              f"{ci.get('securityDescription') or ''}")
    print(f"{len(details)} constituents")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = sys.argv[1:]
    client = BnyApiClient()

    if args and args[0] == "--path":
        data = client.get(args[1])
        print(json.dumps(data, indent=2) if not isinstance(data, str) else data)
        return 0

    fund = args[0] if args else "BKMI"
    trade_date = args[1] if len(args) > 1 else date.today().isoformat()

    pricing = client.get_pricing_baskets(fund, trade_date)
    if not pricing:
        print(f"No pricing basket returned for {fund} on trade date {trade_date}.")
        return 1

    out_file = os.path.join(HERE, f"{fund}_pricing_basket_{trade_date}.json")
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(pricing, f, indent=2)

    for b in pricing:
        print_basket(b)
    print(f"\nFull JSON saved to {out_file}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
