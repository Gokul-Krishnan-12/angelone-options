import time
import pyotp
from typing import Tuple, Dict, Any, Optional, List
from SmartApi import SmartConnect
from smartapi_trader.utils.logger import logger
from smartapi_trader.utils.smartapi_throttle import (
    SMARTAPI_RATE_LIMITER,
    is_smartapi_rate_limit_error,
)

class AngelAuthManager:
    """
    Manages session lifecycle, TOTP generation, JWT tokens, and feed tokens
    for Angel One SmartAPI protocol.
    """
    def __init__(self, api_key: str, client_code: str, pin: str, totp_secret: str):
        self.api_key = api_key
        self.client_code = client_code
        self.pin = pin
        self.totp_secret = totp_secret
        
        self.smart_api: Optional[SmartConnect] = None
        self.jwt_token: str = ""
        self.refresh_token: str = ""
        self.feed_token: str = ""
        self.session_expiry: float = 0
        self.is_simulated: bool = False

    def is_configured(self) -> bool:
        """Checks if real API credentials are configured."""
        placeholder_keys = ["YOUR_SMARTAPI_API_KEY", "YOUR_CLIENT_CODE", "YOUR_PIN", "YOUR_BASE32_TOTP_SECRET", ""]
        return not (self.api_key in placeholder_keys or self.client_code in placeholder_keys or self.totp_secret in placeholder_keys)

    def initialize_session(self) -> Tuple[Optional[SmartConnect], str, str]:
        """
        Authenticates against Angel One SmartAPI using TOTP.
        Returns: (smart_api_instance, jwt_token, feed_token)
        """
        if not self.is_configured():
            logger.warning("[AUTH] Placeholder credentials detected. Initializing synthetic mock session for PAPER trading.")
            self.is_simulated = True
            self.jwt_token = f"simulated_jwt_{int(time.time())}"
            self.refresh_token = f"simulated_refresh_{int(time.time())}"
            self.feed_token = f"simulated_feed_{int(time.time())}"
            self.smart_api = SmartConnect(api_key="SIMULATED_KEY")
            return self.smart_api, self.jwt_token, self.feed_token

        try:
            logger.info(f"[AUTH] Initializing SmartConnect session for client: {self.client_code}...")
            self.smart_api = SmartConnect(api_key=self.api_key)
            totp = pyotp.TOTP(self.totp_secret).now()
            
            session_data = self.smart_api.generateSession(self.client_code, self.pin, totp)
            
            if not session_data or not session_data.get("status"):
                msg = session_data.get("message") if session_data else "Unknown error"
                logger.error(f"[AUTH] Angel One Authentication failed: {msg}")
                raise ConnectionRefusedError(f"Session Authentication Failed: {msg}")

            data = session_data.get("data", {})
            self.jwt_token = data.get("jwtToken", "")
            self.refresh_token = data.get("refreshToken", "")
            self.feed_token = self.smart_api.getfeedToken()
            # Sessions generally expire after 24h
            self.session_expiry = time.time() + (23 * 3600)
            self.is_simulated = False

            logger.info(f"[AUTH] Successfully authenticated for client {self.client_code[:4]}***")
            return self.smart_api, self.jwt_token, self.feed_token

        except Exception as e:
            logger.error(f"[AUTH] Exception during session initialization: {e}")
            logger.warning("[AUTH] Falling back to simulated credentials for paper execution.")
            self.is_simulated = True
            self.jwt_token = f"simulated_jwt_{int(time.time())}"
            self.refresh_token = f"simulated_refresh_{int(time.time())}"
            self.feed_token = f"simulated_feed_{int(time.time())}"
            self.smart_api = SmartConnect(api_key=self.api_key or "SIMULATED_KEY")
            return self.smart_api, self.jwt_token, self.feed_token

    def renew_token_if_needed(self) -> str:
        """Refreshes the JWT token before expiration."""
        jwt, _ = self.refresh_or_reauth(force=False)
        return jwt

    def refresh_or_reauth(self, force: bool = False) -> Tuple[str, str]:
        """
        Ensures active valid session, re-authenticating if expired, close to expiry, or forced.
        Returns: (jwt_token, feed_token)
        """
        if self.is_simulated or not self.is_configured():
            return self.jwt_token, self.feed_token

        if force or time.time() > (self.session_expiry - 1800):
            try:
                # Try refresh token first if not forced and refresh token exists
                if not force and self.refresh_token and self.smart_api:
                    logger.info("[AUTH] Refreshing session JWT tokens via refresh token...")
                    token_data = self.smart_api.generateToken(self.refresh_token)
                    if token_data and token_data.get("status"):
                        self.jwt_token = token_data["data"]["jwtToken"]
                        self.feed_token = token_data["data"]["feedToken"]
                        self.session_expiry = time.time() + (23 * 3600)
                        logger.info("[AUTH] Tokens refreshed successfully via refresh token.")
                        return self.jwt_token, self.feed_token

                # Re-authenticate full SmartConnect session with TOTP
                logger.info("[AUTH] Re-authenticating full SmartConnect session with TOTP...")
                self.initialize_session()
            except Exception as e:
                logger.error(f"[AUTH] Re-authentication attempt failed: {e}. Retrying full init...")
                try:
                    self.initialize_session()
                except Exception as e2:
                    logger.error(f"[AUTH] Full session re-init failed: {e2}")

        return self.jwt_token, self.feed_token

    def fetch_rms_balance(self) -> Dict[str, Any]:
        """Queries Angel One RMS Limit endpoint for real margin data."""
        if not self.smart_api or self.is_simulated:
            return {
                "status": False,
                "message": "Live Angel One session not authenticated",
                "data": {
                    "net": 0.0,
                    "availablecash": 0.0,
                    "collateral": 0.0,
                    "utiliseddebits": 0.0,
                    "is_simulated": True
                }
            }

        try:
            logger.info("[AUTH] Fetching live RMS balance from Angel One...")
            SMARTAPI_RATE_LIMITER.wait_rest()
            res = self.smart_api.rmsLimit()
            # If session expired, auto re-authenticate and retry once
            if res and not res.get("status") and "token" in str(res.get("message", "")).lower():
                logger.warning("[AUTH] Session expired during RMS fetch. Auto-reauthenticating with Angel One...")
                self.initialize_session()
                SMARTAPI_RATE_LIMITER.wait_rest()
                res = self.smart_api.rmsLimit()

            if res and res.get("status"):
                data = res.get("data", {})
                logger.info(f"[AUTH] Live RMS fetched: Net={data.get('net')} Cash={data.get('availablecash')}")
                return {"status": True, "data": data}
            else:
                msg = res.get("message") if res else "Unknown RMS failure"
                logger.warning(f"[AUTH] RMS fetch returned error: {msg}")
                return {"status": False, "message": msg}
        except Exception as e:
            logger.error(f"[AUTH] Exception fetching RMS balance: {e}")
            return {"status": False, "message": str(e)}

    def fetch_spot_ltp(self) -> Dict[str, Dict[str, float]]:
        """Queries Angel One live/closing LTP for NIFTY 50, BANK NIFTY, and SENSEX."""
        if not self.smart_api or self.is_simulated:
            return {}

        results = {}
        index_queries = [
            ("NIFTY", "NSE", "Nifty 50", "99926000"),
            ("BANKNIFTY", "NSE", "Nifty Bank", "99926009"),
            ("SENSEX", "BSE", "SENSEX", "99919000")
        ]

        for key, exch, symbol, token in index_queries:
            try:
                SMARTAPI_RATE_LIMITER.wait_rest()
                res = self.smart_api.ltpData(exchange=exch, tradingsymbol=symbol, symboltoken=token)
                if res and not res.get("status") and "token" in str(res.get("message", "")).lower():
                    logger.warning(f"[AUTH] Token expired while fetching {key} LTP. Auto-renewing session...")
                    self.initialize_session()
                    SMARTAPI_RATE_LIMITER.wait_rest()
                    res = self.smart_api.ltpData(exchange=exch, tradingsymbol=symbol, symboltoken=token)

                if res and res.get("status") and "data" in res:
                    d = res["data"]
                    results[key] = {
                        "spot": float(d.get("ltp", 0.0)),
                        "close": float(d.get("close", 0.0)),
                        "high": float(d.get("high", 0.0)),
                        "low": float(d.get("low", 0.0)),
                        "open": float(d.get("open", 0.0)),
                        "vwap": float(d.get("close", 0.0)),
                    }
                    logger.info(f"[AUTH] Live LTP from Angel One: {key} = ₹{d.get('ltp')}")
                elif res and not res.get("status") and is_smartapi_rate_limit_error(res.get("message")):
                    SMARTAPI_RATE_LIMITER.trigger_rest_backoff(2.0)
            except Exception as e:
                if is_smartapi_rate_limit_error(e):
                    SMARTAPI_RATE_LIMITER.trigger_rest_backoff(2.0)
                logger.error(f"[AUTH] Error fetching LTP for {key}: {e}")
        return results

    def get_token_ltp(self, exchange: str, symbol: str, token: str) -> Optional[float]:
        """Queries Angel One SmartAPI for real-time Last Traded Price (LTP) of any instrument."""
        if not self.smart_api:
            return None
        try:
            SMARTAPI_RATE_LIMITER.wait_rest()
            res = self.smart_api.ltpData(exchange=exchange, tradingsymbol=symbol, symboltoken=str(token))
            if res and not res.get("status") and "token" in str(res.get("message", "")).lower():
                self.initialize_session()
                SMARTAPI_RATE_LIMITER.wait_rest()
                res = self.smart_api.ltpData(exchange=exchange, tradingsymbol=symbol, symboltoken=str(token))
            if res and res.get("status") and "data" in res:
                return float(res["data"].get("ltp", 0.0))
            if res and not res.get("status") and is_smartapi_rate_limit_error(res.get("message")):
                SMARTAPI_RATE_LIMITER.trigger_rest_backoff(2.0)
        except Exception as e:
            if is_smartapi_rate_limit_error(e):
                SMARTAPI_RATE_LIMITER.trigger_rest_backoff(2.0)
            logger.error(f"[AUTH] Error fetching live LTP for {symbol} ({token}): {e}")
        return None

    def get_option_liquidity_metrics(self, exchange: str, token: str, tradingsymbol: str = "") -> Dict[str, Any]:
        """Queries Angel One getMarketData FULL mode for Open Interest, Volume, and Bid-Ask Spread. Fails CLOSED on missing data."""
        if not self.smart_api or self.is_simulated:
            return {"valid": False, "oi": 0, "volume": 0, "best_bid": 0.0, "best_ask": 0.0, "spread_pct": 999.0, "ltp": 0.0, "reason": "Live SmartAPI session unavailable"}
        try:
            SMARTAPI_RATE_LIMITER.wait_rest()
            res = self.smart_api.getMarketData(mode="FULL", exchangeTokens={exchange: [str(token)]})
            if res and not res.get("status") and "token" in str(res.get("message", "")).lower():
                logger.warning("[AUTH] Token expired while fetching market data. Auto-renewing session...")
                self.initialize_session()
                SMARTAPI_RATE_LIMITER.wait_rest()
                res = self.smart_api.getMarketData(mode="FULL", exchangeTokens={exchange: [str(token)]})

            if res and res.get("status") and res.get("data", {}).get("fetched"):
                d = res["data"]["fetched"][0]
                oi = int(d.get("opnInterest", 0))
                volume = int(d.get("tradeVolume", 0))
                ltp = float(d.get("ltp", 0.0))
                
                # Check top-of-book depth
                depth = d.get("depth", {})
                buys = depth.get("buy", [])
                sells = depth.get("sell", [])
                best_bid = float(buys[0].get("price", 0.0)) if buys and buys[0].get("price") else ltp
                best_ask = float(sells[0].get("price", 0.0)) if sells and sells[0].get("price") else ltp
                
                spread_pct = round(((best_ask - best_bid) / best_ask * 100.0), 2) if best_ask > 0 else 0.0
                return {
                    "valid": True,
                    "oi": oi,
                    "volume": volume,
                    "best_bid": best_bid,
                    "best_ask": best_ask,
                    "spread_pct": spread_pct,
                    "ltp": ltp
                }

            if res and not res.get("status") and is_smartapi_rate_limit_error(res.get("message")):
                SMARTAPI_RATE_LIMITER.trigger_rest_backoff(2.0)

            # Never fabricate OI/volume/spread on fallback; fail closed if depth unavailable
            if tradingsymbol:
                ltp_val = self.get_token_ltp(exchange, tradingsymbol, str(token))
                if ltp_val and ltp_val > 0:
                    return {
                        "valid": False,
                        "oi": 0,
                        "volume": 0,
                        "best_bid": 0.0,
                        "best_ask": 0.0,
                        "spread_pct": 999.0,
                        "ltp": ltp_val,
                        "reason": "Depth/OI unavailable from FULL market data"
                    }
        except Exception as e:
            if is_smartapi_rate_limit_error(e):
                SMARTAPI_RATE_LIMITER.trigger_rest_backoff(2.0)
            logger.error(f"[AUTH] Error querying liquidity metrics for {token}: {e}")
        return {"valid": False, "oi": 0, "volume": 0, "best_bid": 0.0, "best_ask": 0.0, "spread_pct": 999.0, "ltp": 0.0, "reason": "Liquidity fetch failed"}

    def get_vix_metrics(self) -> Dict[str, Any]:
        """Queries Angel One for live India VIX (token: 99926017 on NSE). Fails CLOSED if unavailable."""
        if not self.smart_api or self.is_simulated:
            return {"valid": False, "vix": 0.0, "change_pct": 0.0, "is_expanding": False}
        try:
            SMARTAPI_RATE_LIMITER.wait_rest()
            res = self.smart_api.getMarketData(mode="FULL", exchangeTokens={"NSE": ["99926017"]})
            if res and not res.get("status") and "token" in str(res.get("message", "")).lower():
                self.initialize_session()
                SMARTAPI_RATE_LIMITER.wait_rest()
                res = self.smart_api.getMarketData(mode="FULL", exchangeTokens={"NSE": ["99926017"]})

            if res and res.get("status") and res.get("data", {}).get("fetched"):
                d = res["data"]["fetched"][0]
                ltp = float(d.get("ltp", 0.0) or 0.0)
                close = float(d.get("close", 0.0) or 0.0)
                chg_pct = float(d.get("percentChange", 0.0) or 0.0)
                if chg_pct == 0.0 and close > 0:
                    chg_pct = ((ltp - close) / close) * 100.0

                # Expanding volatility: VIX is positive on the day, or >= 12.0 and not in severe freefall
                is_expanding = (chg_pct >= -2.0 and ltp >= 12.0)
                return {
                    "valid": True,
                    "vix": ltp,
                    "change_pct": round(chg_pct, 2),
                    "open": float(d.get("open", 0.0) or 0.0),
                    "high": float(d.get("high", 0.0) or 0.0),
                    "low": float(d.get("low", 0.0) or 0.0),
                    "close": close,
                    "is_expanding": is_expanding
                }
            if res and not res.get("status") and is_smartapi_rate_limit_error(res.get("message")):
                SMARTAPI_RATE_LIMITER.trigger_rest_backoff(2.0)
        except Exception as e:
            if is_smartapi_rate_limit_error(e):
                SMARTAPI_RATE_LIMITER.trigger_rest_backoff(2.0)
            logger.debug(f"[AUTH] Error fetching India VIX: {e}")
        return {"valid": False, "vix": 0.0, "change_pct": 0.0, "is_expanding": False}

    def get_option_chain_oi_metrics(self, exchange: str, tokens: List[str]) -> Dict[str, Any]:
        """Queries Angel One FULL market data for a basket of option strikes to compute OI and PCR."""
        if not self.smart_api or not tokens or self.is_simulated:
            return {"valid": False, "total_ce_oi": 0, "total_pe_oi": 0, "pcr_oi": 1.0, "pcr_vol": 1.0}
        try:
            SMARTAPI_RATE_LIMITER.wait_rest()
            res = self.smart_api.getMarketData(mode="FULL", exchangeTokens={exchange: [str(t) for t in tokens]})
            if res and not res.get("status") and "token" in str(res.get("message", "")).lower():
                self.initialize_session()
                SMARTAPI_RATE_LIMITER.wait_rest()
                res = self.smart_api.getMarketData(mode="FULL", exchangeTokens={exchange: [str(t) for t in tokens]})

            if res and res.get("status") and res.get("data", {}).get("fetched"):
                fetched = res["data"]["fetched"]
                total_ce_oi = 0
                total_pe_oi = 0
                total_ce_vol = 0
                total_pe_vol = 0
                total_ce_buy_qty = 0
                total_ce_sell_qty = 0
                total_pe_buy_qty = 0
                total_pe_sell_qty = 0

                for item in fetched:
                    sym = str(item.get("tradingSymbol", ""))
                    oi = int(item.get("opnInterest", 0) or 0)
                    vol = int(item.get("tradeVolume", 0) or 0)
                    depth = item.get("depth", {})
                    buys = sum(b.get("quantity", 0) for b in depth.get("buy", []))
                    sells = sum(s.get("quantity", 0) for s in depth.get("sell", []))

                    if sym.endswith("CE"):
                        total_ce_oi += oi
                        total_ce_vol += vol
                        total_ce_buy_qty += buys
                        total_ce_sell_qty += sells
                    elif sym.endswith("PE"):
                        total_pe_oi += oi
                        total_pe_vol += vol
                        total_pe_buy_qty += buys
                        total_pe_sell_qty += sells

                pcr_oi = round(total_pe_oi / max(1, total_ce_oi), 2)
                pcr_vol = round(total_pe_vol / max(1, total_ce_vol), 2)
                return {
                    "valid": True,
                    "total_ce_oi": total_ce_oi,
                    "total_pe_oi": total_pe_oi,
                    "total_ce_vol": total_ce_vol,
                    "total_pe_vol": total_pe_vol,
                    "pcr_oi": pcr_oi,
                    "pcr_vol": pcr_vol,
                    "ce_buy_depth": total_ce_buy_qty,
                    "ce_sell_depth": total_ce_sell_qty,
                    "pe_buy_depth": total_pe_buy_qty,
                    "pe_sell_depth": total_pe_sell_qty,
                    "count": len(fetched)
                }
            if res and not res.get("status") and is_smartapi_rate_limit_error(res.get("message")):
                SMARTAPI_RATE_LIMITER.trigger_rest_backoff(2.0)
        except Exception as e:
            if is_smartapi_rate_limit_error(e):
                SMARTAPI_RATE_LIMITER.trigger_rest_backoff(2.0)
            logger.debug(f"[AUTH] Error querying option chain OI metrics: {e}")
        return {"valid": False, "total_ce_oi": 0, "total_pe_oi": 0, "pcr_oi": 1.0, "pcr_vol": 1.0}

def initialize_broker_session(api_key: str, client_code: str, pin: str, totp_secret: str):
    """Convenience helper conforming to architectural blueprint."""
    manager = AngelAuthManager(api_key, client_code, pin, totp_secret)
    smart_api, auth_token, feed_token = manager.initialize_session()
    return smart_api, auth_token, feed_token
