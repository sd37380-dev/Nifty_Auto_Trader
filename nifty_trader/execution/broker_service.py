"""
Broker Execution Service & Chart Trade Manager for NIFTY Autonomous Trader.

Handles:
1. Broker Connectivity (Dhan HQ REST API, Zerodha / Generic Broker Architecture).
2. Routing orders to Broker (when connected) or Option Paper Trading Simulator.
3. Chart Trade executions from Visual Long/Short Chart Tool.
4. Chart Screenshot persistence and audit logging.
5. Real-time Telegram alert dispatch with attached chart screenshot photo.
"""

import base64
from datetime import datetime, timezone, timedelta
import json
import logging
import os
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional
import httpx

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))


class BrokerService:
    """Manages Broker authentication and order execution."""

    _instance: Optional["BrokerService"] = None
    _lock = threading.Lock()

    @classmethod
    def get_instance(cls, root_dir: Optional[Path] = None) -> "BrokerService":
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = cls(root_dir=root_dir)
        return cls._instance

    def __init__(self, root_dir: Optional[Path] = None):
        self.root_dir = root_dir or Path(__file__).resolve().parent.parent.parent
        self._custom_client_id: Optional[str] = None
        self._custom_access_token: Optional[str] = None
        self.trading_mode = os.environ.get("TRADING_MODE", "PAPER").strip().upper()
        if self.trading_mode not in ("PAPER", "LIVE"):
            self.trading_mode = "PAPER"
        self.base_url = "https://api.dhan.co"
        self._auth_verified: Optional[bool] = None
        self._auth_message: str = ""
        self._last_auth_check: float = 0.0
        self._init_db()

    def _env_candidates(self) -> List[Path]:
        repo_root = Path(__file__).resolve().parent.parent.parent.resolve()
        candidates = [self.root_dir / ".env"]
        if self.root_dir.resolve() == repo_root:
            parent_env = repo_root.parent / ".env"
            if parent_env.exists() and parent_env not in candidates:
                candidates.append(parent_env)
        return candidates

    def _reload_env(self):
        for candidate in self._env_candidates():
            if candidate.exists():
                try:
                    from dotenv import load_dotenv
                    load_dotenv(candidate, override=True)
                    break
                except Exception:
                    pass

    @property
    def dhan_client_id(self) -> str:
        if self._custom_client_id:
            return self._custom_client_id
        cid = os.environ.get("DHAN_CLIENT_ID", "").strip()
        if not cid:
            self._reload_env()
            cid = os.environ.get("DHAN_CLIENT_ID", "").strip()
        return cid

    @dhan_client_id.setter
    def dhan_client_id(self, val: str):
        self._custom_client_id = val.strip() if val else ""
        os.environ["DHAN_CLIENT_ID"] = self._custom_client_id

    @property
    def dhan_access_token(self) -> str:
        if self._custom_access_token:
            return self._custom_access_token
        tok = os.environ.get("DHAN_ACCESS_TOKEN", "").strip()
        if not tok or len(tok) <= 15:
            self._reload_env()
            tok = os.environ.get("DHAN_ACCESS_TOKEN", "").strip()
        return tok

    @dhan_access_token.setter
    def dhan_access_token(self, val: str):
        self._custom_access_token = val.strip() if val else ""
        os.environ["DHAN_ACCESS_TOKEN"] = self._custom_access_token

    def _init_db(self):
        """Initializes SQLite table for chart trade audit logs."""
        db_path = self.root_dir / "data" / "paper_trading" / "paper_trades.db"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            conn = sqlite3.connect(str(db_path), timeout=10.0)
            with conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS chart_trades (
                        trade_id TEXT PRIMARY KEY,
                        symbol TEXT NOT NULL,
                        setup_type TEXT NOT NULL,
                        option_type TEXT NOT NULL,
                        strike INTEGER NOT NULL,
                        entry_spot REAL NOT NULL,
                        target_spot REAL NOT NULL,
                        sl_spot REAL NOT NULL,
                        premium REAL NOT NULL,
                        lots INTEGER NOT NULL,
                        qty INTEGER NOT NULL,
                        risk_reward TEXT NOT NULL,
                        mode TEXT NOT NULL,
                        broker TEXT NOT NULL,
                        broker_order_id TEXT,
                        screenshot_path TEXT,
                        status TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        closed_at TEXT,
                        exit_price REAL,
                        net_pnl REAL,
                        expiry TEXT
                    )
                """)
                # Backwards-compatible migration for existing DBs
                cols = {row[1] for row in conn.execute("PRAGMA table_info(chart_trades)").fetchall()}
                if "expiry" not in cols:
                    conn.execute("ALTER TABLE chart_trades ADD COLUMN expiry TEXT")
            conn.close()
        except Exception as e:
            logger.warning("Error initializing chart_trades table: %s", e)

    @property
    def is_configured(self) -> bool:
        """Checks if Dhan credentials are present."""
        return bool(self.dhan_client_id and self.dhan_access_token and len(self.dhan_access_token) > 15)

    def verify_credentials(self, force: bool = False) -> Dict[str, Any]:
        """Validates credentials against live Dhan HQ API (/v2/profile)."""
        now = time.time()
        if not force and self._auth_verified is not None and (now - self._last_auth_check < 60.0):
            return {"authenticated": bool(self._auth_verified), "message": self._auth_message}

        if not self.is_configured:
            self.hydrate_from_cloud(force=False)

        if not self.is_configured:
            self._auth_verified = False
            self._auth_message = "Dhan credentials not configured"
            self._last_auth_check = now
            return {"authenticated": False, "message": self._auth_message}

        headers = {
            "access-token": self.dhan_access_token,
            "client-id": self.dhan_client_id,
            "Content-Type": "application/json",
        }
        try:
            with httpx.Client(timeout=8.0, follow_redirects=True) as client:
                resp = client.get(f"{self.base_url}/v2/profile", headers=headers)
                if resp.status_code == 401 and self.hydrate_from_cloud(force=True, only_if_changed=True):
                    headers["access-token"] = self.dhan_access_token
                    headers["client-id"] = self.dhan_client_id
                    resp = client.get(f"{self.base_url}/v2/profile", headers=headers)

                if resp.status_code == 200:
                    self._auth_verified = True
                    self._auth_message = "Successfully authenticated with Dhan HQ API"
                elif resp.status_code == 401:
                    self._auth_verified = False
                    self._auth_message = "Authentication Failed (HTTP 401): Client ID or 24h daily Access Token is invalid or expired."
                else:
                    self._auth_verified = False
                    self._auth_message = f"Dhan API HTTP {resp.status_code}: {resp.text[:120]}"
        except Exception as ex:
            self._auth_verified = False
            self._auth_message = f"Network connection error: {ex}"

        self._last_auth_check = now
        return {"authenticated": bool(self._auth_verified), "message": self._auth_message}

    @property
    def is_broker_connected(self) -> bool:
        """Checks if live broker credentials are valid and active."""
        if not self.is_configured:
            return False
        if self._auth_verified is not None:
            return bool(self._auth_verified)
        return self.verify_credentials().get("authenticated", False)

    def get_status(self) -> Dict[str, Any]:
        """Returns live broker connectivity status and trading mode."""
        masked_id = (
            f"{self.dhan_client_id[:3]}***{self.dhan_client_id[-2:]}"
            if len(self.dhan_client_id) > 4
            else ("SET" if self.dhan_client_id else "NOT_SET")
        )
        auth_info = self.verify_credentials()
        is_auth = auth_info.get("authenticated", False)
        is_live_active = is_auth and self.trading_mode == "LIVE"

        if is_live_active:
            status_msg = "Connected to Dhan HQ API (LIVE REAL-MONEY TRADING ACTIVE)"
        elif is_auth:
            status_msg = "Connected to Dhan HQ API (PAPER SIMULATOR ACTIVE • 100% Risk-Free)"
        elif self.is_configured:
            status_msg = "Dhan credentials present but authentication failed (HTTP 401). Verify Client ID & active 24h token."
        else:
            status_msg = "Running in Paper Simulator mode (No live broker credentials)"

        return {
            "broker_name": "Dhan HQ" if is_auth else ("Dhan HQ (Auth Failed)" if self.is_configured else "None (Paper Mode)"),
            "connected": is_auth,
            "is_configured": self.is_configured,
            "auth_status": "AUTHENTICATED" if is_auth else ("AUTH_FAILED" if self.is_configured else "NOT_CONFIGURED"),
            "client_id_masked": masked_id,
            "has_token": bool(self.dhan_access_token),
            "trading_mode": self.trading_mode,
            "execution_mode": "BROKER_LIVE" if is_live_active else "PAPER_SIMULATOR",
            "message": status_msg,
        }

    def set_trading_mode(self, mode: str) -> Dict[str, Any]:
        """Sets global trading mode to 'PAPER' or 'LIVE'."""
        mode_clean = mode.strip().upper()
        if mode_clean not in ("PAPER", "LIVE"):
            mode_clean = "PAPER"
        self.trading_mode = mode_clean
        os.environ["TRADING_MODE"] = mode_clean

        env_file = self.root_dir / ".env"
        try:
            if env_file.exists():
                lines = env_file.read_text(encoding="utf-8").splitlines()
                mode_set = False
                new_lines = []
                for line in lines:
                    if line.startswith("TRADING_MODE="):
                        new_lines.append(f"TRADING_MODE={mode_clean}")
                        mode_set = True
                    else:
                        new_lines.append(line)
                if not mode_set:
                    new_lines.append(f"TRADING_MODE={mode_clean}")
                env_file.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
            else:
                env_file.write_text(f"TRADING_MODE={mode_clean}\n", encoding="utf-8")
        except Exception as e:
            logger.warning("Could not persist TRADING_MODE to .env: %s", e)

        return self.get_status()

    def set_credentials(self, client_id: str, access_token: str) -> Dict[str, Any]:
        """Updates broker credentials and saves to local .env (preserves existing fixed field if blank)."""
        cid_clean = (client_id or "").strip()
        tok_clean = (access_token or "").strip()
        if cid_clean:
            self.dhan_client_id = cid_clean
        if tok_clean:
            self.dhan_access_token = tok_clean
        os.environ["DHAN_CLIENT_ID"] = self.dhan_client_id
        os.environ["DHAN_ACCESS_TOKEN"] = self.dhan_access_token

        # Persist to candidate .env locations
        for env_file in self._env_candidates():
            try:
                if env_file.exists():
                    lines = env_file.read_text(encoding="utf-8").splitlines()
                    updated_id = False
                    updated_token = False
                    new_lines = []
                    for line in lines:
                        if line.startswith("DHAN_CLIENT_ID="):
                            new_lines.append(f"DHAN_CLIENT_ID={self.dhan_client_id}")
                            updated_id = True
                        elif line.startswith("DHAN_ACCESS_TOKEN="):
                            new_lines.append(f"DHAN_ACCESS_TOKEN={self.dhan_access_token}")
                            updated_token = True
                        else:
                            new_lines.append(line)
                    if not updated_id:
                        new_lines.append(f"DHAN_CLIENT_ID={self.dhan_client_id}")
                    if not updated_token:
                        new_lines.append(f"DHAN_ACCESS_TOKEN={self.dhan_access_token}")
                    env_file.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
                else:
                    env_file.write_text(f"DHAN_CLIENT_ID={self.dhan_client_id}\nDHAN_ACCESS_TOKEN={self.dhan_access_token}\n", encoding="utf-8")
            except Exception as e:
                logger.warning("Could not persist Dhan credentials to %s: %s", env_file, e)

        # Invalidate authentication cache and verify
        self._auth_verified = None
        self._last_auth_check = 0.0

        # Clear option chain cache so fresh keys are used immediately
        self._clear_option_chain_cache()

        # Persist credentials to Supabase cloud so Render deploys stay connected
        try:
            from nifty_trader.core.supabase_adapter import get_supabase_adapter
            supa = get_supabase_adapter(self.root_dir)
            if supa.is_configured:
                supa.sync_broker_credentials(self.dhan_client_id, self.dhan_access_token, self.trading_mode)
        except Exception as e:
            logger.debug("Cloud broker credential sync skipped: %s", e)

        return self.get_status()

    def _clear_option_chain_cache(self) -> None:
        try:
            from nifty_trader.market_data.option_chain_service import get_option_chain_service
            ocs = get_option_chain_service(self.root_dir)
            ocs._cache.clear()
            ocs._cache_time.clear()
            ocs._dhan_expiries_cache.clear()
            ocs._dhan_expiries_cache_time.clear()
        except Exception:
            pass

    def hydrate_from_cloud(self, force: bool = False, only_if_changed: bool = False) -> bool:
        """Pulls saved Dhan credentials from Supabase into memory and os.environ."""
        if not force and self.is_configured:
            return False
        try:
            from nifty_trader.core.supabase_adapter import get_supabase_adapter
            supa = get_supabase_adapter(self.root_dir)
            if not supa.is_configured:
                return False
            creds = supa.fetch_broker_credentials()
            if not creds:
                return False
            cid = str(creds.get("client_id") or "").strip()
            tok = str(creds.get("access_token") or "").strip()
            if not cid or len(tok) <= 15:
                return False
            if only_if_changed and cid == self.dhan_client_id and tok == self.dhan_access_token:
                return False
            self.dhan_client_id = cid
            self.dhan_access_token = tok
            mode = str(creds.get("trading_mode") or "").strip().upper()
            if mode in ("PAPER", "LIVE"):
                self.trading_mode = mode
                os.environ["TRADING_MODE"] = mode
            self._auth_verified = None
            self._last_auth_check = 0.0
            self._clear_option_chain_cache()
            logger.info("Hydrated Dhan credentials from Supabase cloud (client_id=%s***)", cid[:3])
            return True
        except Exception as e:
            logger.debug("Broker cloud hydration skipped: %s", e)
            return False

    def test_broker_connection(self) -> Dict[str, Any]:
        """Tests Dhan HQ API connectivity using /v2/profile endpoint."""
        if not self.is_configured:
            return {"status": "error", "message": "Dhan Client ID or Access Token is missing."}

        headers = {
            "access-token": self.dhan_access_token,
            "client-id": self.dhan_client_id,
            "Content-Type": "application/json",
        }
        try:
            with httpx.Client(timeout=10.0, follow_redirects=True) as client:
                resp = client.get(f"{self.base_url}/v2/profile", headers=headers)
                if resp.status_code == 200:
                    data = resp.json()
                    self._auth_verified = True
                    self._auth_message = "Successfully authenticated with Dhan HQ"
                    return {"status": "ok", "message": "Successfully authenticated with Dhan HQ!", "profile": data}
                elif resp.status_code == 401:
                    self._auth_verified = False
                    self._auth_message = "Dhan API rejected credentials (HTTP 401). Please check Client ID and 24-hour Access Token."
                    return {
                        "status": "error",
                        "message": "Dhan API returned HTTP 401: Client ID or 24h daily Access Token is invalid or expired. Please generate a fresh token at web.dhan.co.",
                    }
                else:
                    self._auth_verified = False
                    return {"status": "error", "message": f"Dhan API returned HTTP {resp.status_code}: {resp.text}"}
        except Exception as ex:
            return {"status": "error", "message": f"Connection error: {ex}"}

    def get_broker_positions(self) -> Dict[str, Any]:
        """Fetches live real-time positions from Dhan HQ API."""
        if not self.is_broker_connected:
            return {
                "status": "paper",
                "message": "Broker not connected (Running in Paper Mode)",
                "positions": [],
                "count": 0,
            }

        headers = {
            "access-token": self.dhan_access_token,
            "client-id": self.dhan_client_id,
            "Content-Type": "application/json",
        }
        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.get(f"{self.base_url}/positions", headers=headers)
                if resp.status_code == 200:
                    data = resp.json()
                    positions_list = data if isinstance(data, list) else data.get("data", [])
                    return {
                        "status": "ok",
                        "broker": "Dhan HQ",
                        "positions": positions_list,
                        "count": len(positions_list),
                    }
                else:
                    logger.warning("Dhan positions query failed HTTP %d: %s", resp.status_code, resp.text)
                    return {
                        "status": "error",
                        "message": f"Dhan error ({resp.status_code}): {resp.text}",
                        "positions": [],
                        "count": 0,
                    }
        except Exception as ex:
            logger.warning("Dhan positions network error: %s", ex)
            return {"status": "error", "message": f"Connection error: {ex}", "positions": [], "count": 0}

    def get_broker_orders(self) -> Dict[str, Any]:
        """Fetches live real-time order book from Dhan HQ API."""
        if not self.is_broker_connected:
            return {
                "status": "paper",
                "message": "Broker not connected (Running in Paper Mode)",
                "orders": [],
                "count": 0,
            }

        headers = {
            "access-token": self.dhan_access_token,
            "client-id": self.dhan_client_id,
            "Content-Type": "application/json",
        }
        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.get(f"{self.base_url}/orders", headers=headers)
                if resp.status_code == 200:
                    data = resp.json()
                    orders_list = data if isinstance(data, list) else data.get("data", [])
                    return {
                        "status": "ok",
                        "broker": "Dhan HQ",
                        "orders": orders_list,
                        "count": len(orders_list),
                    }
                else:
                    logger.warning("Dhan orders query failed HTTP %d: %s", resp.status_code, resp.text)
                    return {
                        "status": "error",
                        "message": f"Dhan error ({resp.status_code}): {resp.text}",
                        "orders": [],
                        "count": 0,
                    }
        except Exception as ex:
            logger.warning("Dhan orders network error: %s", ex)
            return {"status": "error", "message": f"Connection error: {ex}", "orders": [], "count": 0}

    def get_broker_funds(self) -> Dict[str, Any]:
        """Fetches live account funds & margin limits from Dhan HQ API."""
        if not self.is_broker_connected:
            return {"status": "paper", "availMargin": 0.0, "message": "Paper Mode"}

        headers = {
            "access-token": self.dhan_access_token,
            "client-id": self.dhan_client_id,
            "Content-Type": "application/json",
        }
        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.get(f"{self.base_url}/fundlimit", headers=headers)
                if resp.status_code == 200:
                    data = resp.json()
                    avail = data.get("availMargin", data.get("availableBalance", 0.0))
                    return {"status": "ok", "availMargin": float(avail), "details": data}
                else:
                    return {"status": "error", "message": f"Dhan error ({resp.status_code})"}
        except Exception as ex:
            return {"status": "error", "message": f"Connection error: {ex}"}

    def place_broker_order(
        self,
        symbol: str,
        strike: int,
        option_type: str,
        action: str = "BUY",
        quantity: int = 65,
        price: float = 0.0,
        sl_price: float = 0.0,
        target_price: float = 0.0,
    ) -> Dict[str, Any]:
        """Places a live order via Dhan HQ API."""
        if not self.is_broker_connected:
            return {"status": "error", "message": "Broker not connected. Falling back to paper trading."}

        headers = {
            "access-token": self.dhan_access_token,
            "client-id": self.dhan_client_id,
            "Content-Type": "application/json",
        }
        corr_id = f"CT-{int(time.time())}-{strike}{option_type}"
        payload = {
            "dhanClientId": self.dhan_client_id,
            "correlationId": corr_id,
            "transactionType": action.upper(),
            "exchangeSegment": "NSE_FNO",
            "productType": "INTRADAY",
            "orderType": "MARKET" if price <= 0 else "LIMIT",
            "validity": "DAY",
            "securityId": str(strike),
            "quantity": quantity,
            "price": price if price > 0 else 0.0,
            "triggerPrice": sl_price if sl_price > 0 else 0.0,
            "disclosedQuantity": 0,
            "afterMarketOrder": False,
        }
        try:
            with httpx.Client(timeout=12.0) as client:
                resp = client.post(f"{self.base_url}/orders", json=payload, headers=headers)
                if resp.status_code in (200, 201):
                    res_data = resp.json()
                    order_id = res_data.get("orderId", corr_id)
                    return {
                        "status": "ok",
                        "broker": "Dhan HQ",
                        "order_id": order_id,
                        "data": res_data,
                    }
                else:
                    logger.warning("Dhan order placement failed HTTP %d: %s", resp.status_code, resp.text)
                    return {"status": "error", "message": f"Dhan error ({resp.status_code}): {resp.text}"}
        except Exception as ex:
            logger.warning("Dhan order network error: %s", ex)
            return {"status": "error", "message": f"Broker connection error: {ex}"}

    def execute_chart_trade(
        self,
        symbol: str,
        setup_type: str,
        entry_spot: float,
        target_spot: float,
        sl_spot: float,
        lots: int = 1,
        mode: str = "AUTO",
        screenshot_base64: Optional[str] = None,
        expiry: Optional[str] = None,
        strike_override: Optional[int] = None,
        option_type_override: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Executes a trade placed visually on the chart:
        1. Derives underlying, strike (override/parsed/ATM), option type (CE/PE), and expiry.
        2. Fetches live option premium for the exact chosen expiry & strike.
        3. Saves chart screenshot PNG to disk.
        4. Routes to Broker (if connected and requested) or Paper Trading Simulator.
        5. Logs to SQLite and log file.
        6. Sends instant Telegram notification with attached screenshot.
        """
        raw_symbol = str(symbol or "NIFTY").strip()
        parsed_expiry = None
        parsed_strike = None
        parsed_opt_type = None
        if "|" in raw_symbol:
            raw_symbol, parsed_expiry = raw_symbol.split("|", 1)
            parsed_expiry = parsed_expiry.strip() or None
        upper_raw = raw_symbol.upper()
        base_symbol = "BANKNIFTY" if "BANK" in upper_raw else "NIFTY"
        # Parse strike chart format e.g. NIFTY_25800_CE
        parts = upper_raw.split("_")
        if len(parts) >= 3 and parts[-1] in ("CE", "PE") and parts[-2].isdigit():
            parsed_strike = int(parts[-2])
            parsed_opt_type = parts[-1]

        is_bank = "BANK" in base_symbol
        step = 100 if is_bank else 50
        lot_size = 30 if is_bank else 65
        lots = max(1, int(lots or 1))
        qty = lots * lot_size

        selected_expiry = (str(expiry).strip() if expiry else "") or parsed_expiry or None
        if selected_expiry in ("undefined", "null", "None", ""):
            selected_expiry = None

        is_long = setup_type.upper() == "LONG"
        opt_override = str(option_type_override).strip().upper() if option_type_override else ""
        if opt_override in ("CE", "PE"):
            option_type = opt_override
            is_long = option_type == "CE"
        elif parsed_opt_type in ("CE", "PE") and setup_type.upper() not in ("LONG", "SHORT"):
            option_type = parsed_opt_type
            is_long = option_type == "CE"
        else:
            option_type = "CE" if is_long else "PE"

        if strike_override is not None and int(strike_override) > 0:
            strike = int(strike_override)
        elif parsed_strike is not None and parsed_strike > 0 and base_symbol != upper_raw:
            strike = parsed_strike
        else:
            strike = int(round(entry_spot / step) * step)

        # Estimate option premium from live option chain for selected expiry & strike
        est_premium = 120.0
        resolved_expiry = selected_expiry
        try:
            from nifty_trader.market_data.option_chain_service import get_option_chain_service
            ocs = get_option_chain_service(self.root_dir)
            chain = ocs.get_option_chain(base_symbol, expiry=selected_expiry)
            if chain:
                if not resolved_expiry and chain.get("expiry"):
                    resolved_expiry = str(chain.get("expiry"))
                if "strikes" in chain:
                    for row in chain["strikes"]:
                        if int(row.get("strike", 0)) == strike:
                            est_premium = float(row.get(option_type.lower(), {}).get("ltp", 120.0))
                            break
        except Exception:
            pass

        symbol = base_symbol

        # Risk parameters
        target_pts = abs(target_spot - entry_spot)
        sl_pts = abs(entry_spot - sl_spot)
        rr_ratio = round(target_pts / max(1.0, sl_pts), 2)
        rr_str = f"1 : {rr_ratio}"

        # Option points approx (Delta 0.50)
        opt_sl_pts = max(5.0, round(sl_pts * 0.50, 1))
        opt_target_pts = max(10.0, round(target_pts * 0.50, 1))

        trade_id = f"CT-{int(time.time())}-{strike}{option_type}"
        now_dt = datetime.now(IST)
        created_at_str = now_dt.strftime("%Y-%m-%d %H:%M:%S IST")

        # Save Screenshot PNG from Base64
        screenshot_path = None
        if screenshot_base64:
            try:
                shots_dir = self.root_dir / "data" / "browser" / "screenshots"
                shots_dir.mkdir(parents=True, exist_ok=True)
                raw_b64 = screenshot_base64
                if "," in raw_b64:
                    raw_b64 = raw_b64.split(",", 1)[1]
                img_data = base64.b64decode(raw_b64)
                file_name = f"chart_trade_{symbol}_{strike}{option_type}_{int(time.time())}.png"
                target_file = shots_dir / file_name
                target_file.write_bytes(img_data)
                screenshot_path = str(target_file)
                logger.info("Saved chart trade screenshot to %s", screenshot_path)
            except Exception as ss_err:
                logger.warning("Could not save screenshot base64: %s", ss_err)

        # Fallback to latest screenshot if none saved from canvas
        if not screenshot_path:
            shots_dir = self.root_dir / "data" / "browser" / "screenshots"
            if shots_dir.exists():
                existing = sorted(shots_dir.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
                if existing:
                    screenshot_path = str(existing[0])

        # Determine Destination Route
        exec_mode = mode.upper()
        route_to_broker = False
        is_replay_practice = "REPLAY" in exec_mode or "PRACTICE" in exec_mode

        if is_replay_practice:
            broker_name = "Replay Practice Simulator"
            route_to_broker = False
            exec_status = "ACTIVE_PRACTICE"
            trade_id = f"RP-{int(time.time())}-{strike}{option_type}"
        elif exec_mode == "BROKER":
            route_to_broker = True
            broker_name = "Paper Trading Simulator"
            exec_status = "FILLED"
        elif exec_mode == "AUTO":
            route_to_broker = self.is_broker_connected and self.trading_mode == "LIVE"
            broker_name = "Paper Trading Simulator"
            exec_status = "FILLED"
        else:
            broker_name = "Paper Trading Simulator"
            exec_status = "FILLED"

        broker_order_id = ""

        if route_to_broker and self.is_broker_connected and not is_replay_practice:
            broker_res = self.place_broker_order(
                symbol=symbol,
                strike=strike,
                option_type=option_type,
                action="BUY",
                quantity=qty,
                price=0.0,
                sl_price=max(0.05, round(est_premium - opt_sl_pts, 2)),
                target_price=round(est_premium + opt_target_pts, 2),
            )
            if broker_res.get("status") == "ok":
                broker_name = "Dhan HQ"
                broker_order_id = str(broker_res.get("order_id", ""))
                logger.info("Executed chart trade LIVE on Dhan HQ: %s", broker_order_id)
            else:
                logger.warning("Broker execution failed; falling back to Paper Simulator: %s", broker_res.get("message"))
                route_to_broker = False

        if not route_to_broker and not is_replay_practice:
            # Execute into Option Paper Simulator
            try:
                from nifty_trader.market_data.option_chain_service import get_option_chain_service
                ocs = get_option_chain_service(self.root_dir)
                sim_res = ocs.execute_option_chain_paper_trade(
                    symbol=symbol,
                    strike=strike,
                    option_type=option_type,
                    expiry=resolved_expiry,
                    lots=lots,
                    premium=est_premium,
                    sl_points=opt_sl_pts,
                    target_points=opt_target_pts,
                    trailing_sl=False,
                    trail_step=0.0,
                    action="BUY",
                    trade_source="MANUAL",
                    rule_name="MANUAL_CHART",
                )
                if sim_res.get("status") == "ok":
                    trade_id = sim_res.get("trade_id", trade_id)
                broker_name = "Paper Trading Simulator"
            except Exception as sim_err:
                logger.warning("Error executing into paper simulator: %s", sim_err)

        # Audit Logging to text file
        log_dir = self.root_dir / "data" / "paper_trading"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / "chart_trades.log"
        log_entry = (
            f"[{created_at_str}] 🚀 CHART TRADE: {setup_type.upper()} | {symbol} {strike} {option_type} "
            f"(Exp: {resolved_expiry or 'NEAREST'}) | "
            f"Lots: {lots} ({qty} qty) | Entry Spot: ₹{entry_spot:,.2f} | Target Spot: ₹{target_spot:,.2f} (+{target_pts:,.2f} pts) | "
            f"SL Spot: ₹{sl_spot:,.2f} (-{sl_pts:,.2f} pts) | R:R: {rr_str} | Est Prem: ₹{est_premium:.2f} | "
            f"Route: {broker_name} | ID: {trade_id} | Screenshot: {Path(screenshot_path).name if screenshot_path else 'None'}\n"
        )
        try:
            with open(log_file, "a", encoding="utf-8") as f:
                f.write(log_entry)
        except Exception as log_err:
            logger.warning("Could not write to chart_trades.log: %s", log_err)

        # Persistence to SQLite
        db_path = log_dir / "paper_trades.db"
        try:
            conn = sqlite3.connect(str(db_path), timeout=5.0)
            with conn:
                conn.execute("""
                    INSERT OR REPLACE INTO chart_trades (
                        trade_id, symbol, setup_type, option_type, strike,
                        entry_spot, target_spot, sl_spot, premium,
                        lots, qty, risk_reward, mode, broker, broker_order_id,
                        screenshot_path, status, created_at, closed_at,
                        exit_price, net_pnl, expiry
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """, (
                    trade_id, symbol, setup_type.upper(), option_type, strike,
                    entry_spot, target_spot, sl_spot, est_premium,
                    lots, qty, rr_str, "BROKER_LIVE" if route_to_broker else "PAPER",
                    broker_name, broker_order_id, screenshot_path or "",
                    exec_status, created_at_str, None, None, None, resolved_expiry or ""
                ))
            conn.close()
        except Exception as db_err:
            logger.warning("Could not insert to chart_trades table: %s", db_err)

        trade_info = {
            "trade_id": trade_id,
            "symbol": symbol,
            "setup_type": setup_type.upper(),
            "option_type": option_type,
            "strike": strike,
            "expiry": resolved_expiry or "",
            "entry_spot": entry_spot,
            "target_spot": target_spot,
            "sl_spot": sl_spot,
            "target_points": target_pts,
            "sl_points": sl_pts,
            "risk_reward": rr_str,
            "premium": est_premium,
            "lots": lots,
            "qty": qty,
            "mode": "BROKER LIVE" if route_to_broker else "PAPER SIMULATOR",
            "broker": broker_name,
            "broker_order_id": broker_order_id,
            "screenshot_path": screenshot_path,
            "created_at_ist": created_at_str,
        }

        # Dispatch Telegram Notification with attached chart screenshot
        try:
            from nifty_trader.notifications.telegram_service import get_telegram_service
            tele = get_telegram_service(self.root_dir)
            tele.send_chart_trade_executed_alert(trade_info, photo_path=screenshot_path)
        except Exception as tele_err:
            logger.warning("Could not dispatch Telegram chart trade alert: %s", tele_err)

        exp_label = f" ({resolved_expiry})" if resolved_expiry else ""
        return {
            "status": "ok",
            "trade": trade_info,
            "message": f"Successfully executed {setup_type.upper()} ({symbol} {strike} {option_type}{exp_label}) on {broker_name}!",
        }

    def list_chart_trades(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Returns recent chart trades from SQLite."""
        db_path = self.root_dir / "data" / "paper_trading" / "paper_trades.db"
        if not db_path.exists():
            return []
        try:
            conn = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True, timeout=5.0)
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()
            cur.execute("SELECT * FROM chart_trades ORDER BY created_at DESC LIMIT ?", (limit,))
            rows = [dict(r) for r in cur.fetchall()]
            conn.close()
            return rows
        except Exception:
            return []

    def close_chart_trade(
        self,
        trade_id: str,
        exit_reason: str,
        exit_spot: float,
        net_pnl: float,
        screenshot_base64: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Closes an active chart trade (live or replay practice), logs outcome, and dispatches Telegram notification."""
        now_dt = datetime.now(IST)
        closed_at_str = now_dt.strftime("%Y-%m-%d %H:%M:%S IST")

        # Save Exit Screenshot if present
        screenshot_path = None
        if screenshot_base64:
            try:
                shots_dir = self.root_dir / "data" / "browser" / "screenshots"
                shots_dir.mkdir(parents=True, exist_ok=True)
                raw_b64 = screenshot_base64
                if "," in raw_b64:
                    raw_b64 = raw_b64.split(",", 1)[1]
                img_data = base64.b64decode(raw_b64)
                file_name = f"chart_trade_exit_{trade_id}_{int(time.time())}.png"
                target_file = shots_dir / file_name
                target_file.write_bytes(img_data)
                screenshot_path = str(target_file)
            except Exception:
                pass

        # Update SQLite
        db_path = self.root_dir / "data" / "paper_trading" / "paper_trades.db"
        trade_row = None
        try:
            conn = sqlite3.connect(str(db_path), timeout=5.0)
            conn.row_factory = sqlite3.Row
            with conn:
                cur = conn.cursor()
                cur.execute("SELECT * FROM chart_trades WHERE trade_id = ?", (trade_id,))
                trade_row = cur.fetchone()
                cur.execute("""
                    UPDATE chart_trades
                    SET status = ?, closed_at = ?, exit_price = ?, net_pnl = ?
                    WHERE trade_id = ?
                """, (f"CLOSED_{exit_reason.upper()}", closed_at_str, exit_spot, net_pnl, trade_id))
            conn.close()
        except Exception as e:
            logger.warning("Error updating closed trade in DB: %s", e)

        # Append to log
        log_file = self.root_dir / "data" / "paper_trading" / "chart_trades.log"
        sign = "+" if net_pnl >= 0 else "-"
        sym = trade_row["symbol"] if trade_row else "NIFTY"
        stk = trade_row["strike"] if trade_row else 0
        opt = trade_row["option_type"] if trade_row else "CE"
        mode_val = trade_row["mode"] if trade_row else "PRACTICE"
        log_entry = (
            f"[{closed_at_str}] 🏁 TRADE CLOSED ({exit_reason.upper()}): {sym} {stk} {opt} | "
            f"Exit Spot: ₹{exit_spot:,.2f} | Net P&L: {sign}₹{abs(net_pnl):,.2f} | Mode: {mode_val} | ID: {trade_id}\n"
        )
        try:
            with open(log_file, "a", encoding="utf-8") as f:
                f.write(log_entry)
        except Exception:
            pass

        # Dispatch Telegram exit notification
        try:
            from nifty_trader.notifications.telegram_service import get_telegram_service
            tele = get_telegram_service(self.root_dir)
            pnl_pct = round((net_pnl / 7500.0) * 100, 1)
            tele.send_trade_closed_alert(
                symbol=sym,
                strike=stk,
                option_type=opt,
                entry_premium=trade_row["premium"] if trade_row else 120.0,
                exit_premium=(trade_row["premium"] + (net_pnl / (trade_row["qty"] if trade_row else 65))) if trade_row else 120.0,
                exit_reason=f"{exit_reason} (Replay Practice)" if "REPLAY" in str(mode_val).upper() else exit_reason,
                net_pnl=net_pnl,
                pnl_pct=pnl_pct,
                lots=trade_row["lots"] if trade_row else 1,
                qty=trade_row["qty"] if trade_row else 65,
                trade_id=trade_id,
                rule_name="Replay Practice Trading" if "REPLAY" in str(mode_val).upper() else "Chart Level Strategy",
                photo_path=screenshot_path,
            )
        except Exception as tele_err:
            logger.warning("Could not dispatch Telegram trade close alert: %s", tele_err)

        return {
            "status": "ok",
            "trade_id": trade_id,
            "exit_reason": exit_reason,
            "exit_spot": exit_spot,
            "net_pnl": net_pnl,
            "closed_at": closed_at_str,
        }


def get_broker_service(root_dir: Optional[Path] = None) -> BrokerService:
    """Convenience accessor for BrokerService singleton."""
    return BrokerService.get_instance(root_dir=root_dir)
