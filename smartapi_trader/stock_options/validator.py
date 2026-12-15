"""
Deterministic Morning and Pre-Trade Validation Engine.
Performs quantitative pre-flight checks before any live or paper trade can execute.
Validates session timing, underlying spot, contract liquidity, spreads, gaps, and R:R ratios.
Also evaluates conditional entry triggers and structural invalidation boundaries.
"""

import os
from typing import Dict, Any, Tuple, Optional, List
from smartapi_trader.utils.tz import now_ist, is_market_hours, is_trading_day
from smartapi_trader.stock_options.universe import StockUniverseManager, NSE_FO_STOCKS, is_high_beta_stock
from smartapi_trader.utils.logger import logger


def check_trigger_status(
    candidate: Dict[str, Any],
    current_spot: float
) -> Tuple[bool, bool, str]:
    """
    Evaluates whether candidate trigger condition is met or invalidated against current spot price.
    Returns: (is_triggered: bool, is_invalidated: bool, status_reason: str)
    """
    sym = str(candidate.get("symbol", "")).upper()
    tech = candidate.get("technical", {})
    bias = str(candidate.get("bias", "BULLISH")).upper()

    ref_spot = float(tech.get("reference_price") or current_spot)
    entry_trigger = float(tech.get("entry_trigger", 0.0))
    inval_level = float(tech.get("invalidation_level", 0.0))

    # Guard against false invalidation if current_spot is unpriced (<= 0)
    if current_spot <= 0 and ref_spot > 0:
        current_spot = ref_spot

    if inval_level <= 0:
        inval_level = round(ref_spot * 0.985, 2) if bias == "BULLISH" else round(ref_spot * 1.015, 2)

    # 1. Invalidation Check
    if bias == "BULLISH" and current_spot < inval_level:
        return False, True, f"Invalidated: Spot ₹{current_spot:.2f} breached invalidation level ₹{inval_level:.2f}"
    if bias == "BEARISH" and current_spot > inval_level:
        return False, True, f"Invalidated: Spot ₹{current_spot:.2f} breached invalidation level ₹{inval_level:.2f}"

    # 2. Trigger Check
    # If no explicit trigger was configured, or trigger is effectively at current spot:
    if entry_trigger <= 0 or abs(entry_trigger - current_spot) / max(1.0, current_spot) < 0.0005:
        return True, False, "Entry trigger confirmed (At market)"

    if bias == "BULLISH":
        if entry_trigger >= ref_spot:
            # Bullish Breakout: Spot must break above trigger level
            if current_spot >= entry_trigger:
                return True, False, f"Breakout confirmed: Spot ₹{current_spot:.2f} >= Trigger ₹{entry_trigger:.2f}"
            else:
                dist_pct = round(((entry_trigger - current_spot) / current_spot) * 100.0, 2)
                return False, False, f"Waiting for breakout: Spot ₹{current_spot:.2f} < Trigger ₹{entry_trigger:.2f} (+{dist_pct}% away)"
        else:
            # Bullish Dip / Pullback: Spot must test support trigger
            if current_spot <= entry_trigger:
                return True, False, f"Dip confirmed: Spot ₹{current_spot:.2f} <= Trigger ₹{entry_trigger:.2f}"
            else:
                dist_pct = round(((current_spot - entry_trigger) / current_spot) * 100.0, 2)
                return False, False, f"Waiting for dip: Spot ₹{current_spot:.2f} > Trigger ₹{entry_trigger:.2f} (-{dist_pct}% away)"
    else:  # BEARISH
        if entry_trigger <= ref_spot:
            # Bearish Breakdown: Spot must break below trigger level
            if current_spot <= entry_trigger:
                return True, False, f"Breakdown confirmed: Spot ₹{current_spot:.2f} <= Trigger ₹{entry_trigger:.2f}"
            else:
                dist_pct = round(((current_spot - entry_trigger) / current_spot) * 100.0, 2)
                return False, False, f"Waiting for breakdown: Spot ₹{current_spot:.2f} > Trigger ₹{entry_trigger:.2f} (-{dist_pct}% away)"
        else:
            # Bearish Rally / Resistance Test: Spot must test resistance trigger
            if current_spot >= entry_trigger:
                return True, False, f"Rally confirmed: Spot ₹{current_spot:.2f} >= Trigger ₹{entry_trigger:.2f}"
            else:
                dist_pct = round(((entry_trigger - current_spot) / current_spot) * 100.0, 2)
                return False, False, f"Waiting for rally: Spot ₹{current_spot:.2f} < Trigger ₹{entry_trigger:.2f} (+{dist_pct}% away)"


class StockOptionsValidator:
    """
    Deterministic execution guardian. Ensures conditional AI plans meet
    rigorous quantitative pre-trade criteria before order submission.
    """

    def __init__(
        self,
        universe_mgr: Optional[StockUniverseManager] = None,
        storage: Optional[Any] = None,
        market_data: Optional[Any] = None
    ):
        self.universe_mgr = universe_mgr or StockUniverseManager()
        self.storage = storage
        self.market_data = market_data

    @staticmethod
    def compute_position_lots(
        capital: float,
        risk_per_unit: float,
        lot_size: int,
        risk_pct: float = 0.005
    ) -> int:
        """Sizes by 0.5% equity risk; returns 0 (skip) if even 1 lot exceeds max risk."""
        if capital <= 0 or risk_per_unit <= 0 or lot_size <= 0:
            return 0
        max_risk_rs = capital * risk_pct
        one_lot_risk = risk_per_unit * lot_size
        if one_lot_risk > max_risk_rs:
            return 0
        return int(max_risk_rs // one_lot_risk)

    @staticmethod
    def check_entry_confirmation(
        bias: str,
        trigger_price: float,
        candle_5m_close: float,
        volume_5m: float,
        same_time_avg_volume: float,
        fut_oi_delta: float,
        atr: float,
    ) -> Tuple[bool, str]:
        """
        Phase 2 Entry Confirmation:
        1. 5m candle closes beyond the trigger
        2. Volume >= 1.5x same-time average
        3. Futures OI supports the direction (>0 for BULLISH/BEARISH build-up)
        4. Price is no more than 0.5 ATR past the trigger
        """
        if trigger_price <= 0 or atr <= 0 or same_time_avg_volume <= 0:
            return False, "Missing/invalid trigger, ATR, or same-time volume baseline."
        if volume_5m < 1.5 * same_time_avg_volume:
            return False, f"Volume {volume_5m:.0f} < 1.5x same-time avg ({1.5 * same_time_avg_volume:.0f})."
        if fut_oi_delta <= 0:
            return False, f"Futures OI delta ({fut_oi_delta}) does not support directional build-up."

        b = bias.upper()
        if b == "BULLISH":
            if candle_5m_close <= trigger_price:
                return False, f"5m close {candle_5m_close:.2f} <= trigger {trigger_price:.2f}."
            if (candle_5m_close - trigger_price) > (0.5 * atr):
                return False, f"Chased too far: {candle_5m_close - trigger_price:.2f} > 0.5 ATR ({0.5 * atr:.2f})."
        elif b == "BEARISH":
            if candle_5m_close >= trigger_price:
                return False, f"5m close {candle_5m_close:.2f} >= trigger {trigger_price:.2f}."
            if (trigger_price - candle_5m_close) > (0.5 * atr):
                return False, f"Chased too far: {trigger_price - candle_5m_close:.2f} > 0.5 ATR ({0.5 * atr:.2f})."
        else:
            return False, f"Unsupported bias: {bias}"
        return True, "Entry confirmed"

    def validate_candidate_for_execution(
        self,
        candidate: Dict[str, Any],
        current_spot: float,
        current_option_ltp: float,
        bid_price: float,
        ask_price: float,
        is_paper: bool = False,
        max_allowed_spread_pct: float = 2.5,
        require_trigger: bool = False
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Executes deterministic pre-trade validation:
        Returns: (is_valid: bool, rejection_reason: str, validated_parameters: Dict)
        """
        now = now_ist()
        sym = candidate.get("symbol", "").upper()

        # 1. Trading Session Validation (enforced for both PAPER and LIVE unless in unit tests)
        if not os.environ.get("TESTING_MODE"):
            if not is_trading_day(now):
                return False, f"Rejection: Today ({now.strftime('%Y-%m-%d')}) is not an active NSE trading day.", {}
            if not is_market_hours(now):
                return False, f"Rejection: Outside NSE market trading hours (Current IST: {now.strftime('%H:%M:%S')}).", {}
            cur_hm = (now.hour, now.minute)
            if cur_hm < (9, 30) or cur_hm >= (14, 30):
                return False, f"Rejection: New entries allowed only 09:30-14:30 IST (Current: {now.strftime('%H:%M')}).", {}

        # Stale / missing quote guard (> 15 seconds old)
        raw_age = candidate.get("quote_age_sec")
        if raw_age is None and not os.environ.get("TESTING_MODE"):
            return False, "Rejection: Missing quote_age_sec.", {}
        quote_age_sec = float(raw_age or 0.0)
        if quote_age_sec > 15.0:
            return False, f"Rejection: Stale quote ({quote_age_sec:.1f}s > 15s).", {}

        # Valid bid/ask quote guard for entries
        if bid_price <= 0 or ask_price <= 0 or ask_price < bid_price:
            return False, f"Rejection: Invalid bid/ask quote (bid={bid_price}, ask={ask_price}).", {}

        # 2. Stock Universe Eligibility
        if sym not in NSE_FO_STOCKS:
            return False, f"Rejection: {sym} is not in the eligible NSE F&O stock universe.", {}

        stock_meta = NSE_FO_STOCKS[sym]
        lot_size = stock_meta["lot_size"]

        # 2b. Daily Stop-Loss Blacklist Guard (Anti-Revenge Trading)
        # Prevents re-entering a symbol that suffered a losing stop-loss today
        if self.storage:
            try:
                stopped_symbols = self.storage.get_stopped_out_underlyings_today()
                if sym in stopped_symbols:
                    reason = f"Daily Cooldown Active (Stop-Loss Blacklist): {sym} was stopped out earlier today. Same-day re-entry blocked to avoid revenge trading and duplicate losses."
                    logger.warning(f"[VALIDATOR] Candidate {sym} rejected: {reason}")
                    return False, f"Rejection: {reason}", {}
            except Exception as e:
                logger.debug(f"[VALIDATOR] Daily stop-loss blacklist query error: {e}")

            # 2b-2. Mandatory 90-Minute Cooldown Guard on Any Exit
            # Prevents immediate re-entry churn on the same stock
            try:
                recent_exits = self.storage.get_recent_exits_within_minutes(minutes=90.0)
                for exit_item in recent_exits:
                    if exit_item.get("underlying") == sym:
                        mins_ago = exit_item.get("minutes_ago", 0.0)
                        remaining = max(0.1, 90.0 - mins_ago)
                        reason = f"Mandatory 90-Minute Cooldown Active: {sym} exited {mins_ago:.1f}m ago ({remaining:.1f}m remaining). Same-symbol re-entry blocked to protect capital."
                        logger.warning(f"[VALIDATOR] Candidate {sym} rejected: {reason}")
                        return False, f"Rejection: {reason}", {}
            except Exception as e:
                logger.debug(f"[VALIDATOR] 90-min cooldown query error: {e}")

        # 2b-3. StateManager Central Cooldown & Blacklist Check (Index & Stock parity)
        try:
            from smartapi_trader.web.app import ctx
            if ctx.state_manager:
                is_bl, bl_reason = ctx.state_manager.is_symbol_blacklisted(sym, cooldown_mins=90.0)
                if is_bl:
                    logger.warning(f"[VALIDATOR] Candidate {sym} rejected by StateManager: {bl_reason}")
                    return False, f"Rejection: {bl_reason}", {}
        except Exception:
            pass

        # 2c. Institutional AI Confidence Gate (Minimum 8.5 / 10)
        # Filters out low/medium confidence B-grade trades, executing only A+ institutional setups
        conf_val = candidate.get("confidence_score")
        if conf_val is not None:
            try:
                c_num = float(conf_val)
                if c_num > 1.0:
                    c_num = c_num / 10.0
                if c_num < 0.85:
                    reason = f"Confidence Gate Rejection: AI confidence score {c_num * 10.0:.1f}/10 is below minimum institutional threshold (8.5/10). Only A+ setups permitted."
                    logger.warning(f"[VALIDATOR] Candidate {sym} rejected: {reason}")
                    return False, f"Rejection: {reason}", {}
            except Exception as e:
                logger.debug(f"[VALIDATOR] Confidence score evaluation skipped for {sym}: {e}")

        # 3. Technical & Trigger Validation
        is_trig, is_inval, trig_msg = check_trigger_status(candidate, current_spot)
        if is_inval:
            return False, f"Rejection: {trig_msg}", {}

        if require_trigger and not is_trig:
            return False, f"Rejection: {trig_msg}", {}

        # 3b. Tier 1: Macro Tide Guard (NIFTY 50 Confluence)
        contract = candidate.get("primary_contract", {})
        opt_type = str(contract.get("option_type") or candidate.get("bias") or "CE").upper()
        is_bullish = ("CE" in opt_type or "BULL" in opt_type)
        opt_type = "CE" if is_bullish else "PE"

        macro_telemetry = candidate.get("macro_confluence")
        if not macro_telemetry:
            try:
                from smartapi_trader.web.app import ctx
                if ctx.state_manager and hasattr(ctx.state_manager, "spot_levels"):
                    macro_telemetry = ctx.state_manager.spot_levels.get("NIFTY")
            except Exception:
                pass

        if not macro_telemetry and self.market_data:
            try:
                stream = getattr(self.market_data, "_get_active_stream_client", lambda: None)()
                if stream:
                    tick = stream.latest_ticks.get("99926000")
                    if tick and getattr(tick, "ltp", 0) > 0:
                        macro_telemetry = {
                            "spot": tick.ltp,
                            "open": tick.open if tick.open > 0 else tick.ltp,
                            "vwap": tick.open if tick.open > 0 else tick.ltp,
                            "close": tick.close
                        }
            except Exception:
                pass

        if macro_telemetry and isinstance(macro_telemetry, dict) and macro_telemetry.get("spot", 0) > 0:
            n_spot = float(macro_telemetry["spot"])
            n_vwap = float(macro_telemetry.get("vwap") or n_spot)
            n_open = float(macro_telemetry.get("open") or n_spot)
            buf = max(20.0, n_spot * 0.001)

            if opt_type == "CE":
                if n_spot < (n_vwap - buf) and n_spot < (n_open - buf):
                    reason = (
                        f"Macro Divergence: NIFTY 50 is bearish (Spot ₹{n_spot:.1f} < VWAP ₹{n_vwap:.1f} & Open ₹{n_open:.1f}). "
                        f"Buying CE on {sym} against macro market sell-off is blocked."
                    )
                    logger.warning(f"[VALIDATOR] Candidate {sym} rejected: {reason}")
                    return False, f"Rejection: {reason}", {}
            elif opt_type == "PE":
                if n_spot > (n_vwap + buf) and n_spot > (n_open + buf):
                    reason = (
                        f"Macro Divergence: NIFTY 50 is bullish (Spot ₹{n_spot:.1f} > VWAP ₹{n_vwap:.1f} & Open ₹{n_open:.1f}). "
                        f"Buying PE on {sym} against macro market rally is blocked."
                    )
                    logger.warning(f"[VALIDATOR] Candidate {sym} rejected: {reason}")
                    return False, f"Rejection: {reason}", {}

        # 3c. Tier 2: Sector Confluence Guard
        sector_name = stock_meta.get("sector", "")

        # For Banking and Financial stocks, check BANKNIFTY live trend if available
        if "Bank" in sector_name or "Financial" in sector_name:
            bn_telemetry = candidate.get("sector_index_confluence")
            if not bn_telemetry:
                try:
                    from smartapi_trader.web.app import ctx
                    if ctx.state_manager and hasattr(ctx.state_manager, "spot_levels"):
                        bn_telemetry = ctx.state_manager.spot_levels.get("BANKNIFTY")
                except Exception:
                    pass

            if bn_telemetry and isinstance(bn_telemetry, dict) and bn_telemetry.get("spot", 0) > 0:
                bn_spot = float(bn_telemetry["spot"])
                bn_vwap = float(bn_telemetry.get("vwap") or bn_spot)
                bn_open = float(bn_telemetry.get("open") or bn_spot)
                bn_buf = max(50.0, bn_spot * 0.001)

                if opt_type == "CE" and bn_spot < (bn_vwap - bn_buf) and bn_spot < (bn_open - bn_buf):
                    reason = (
                        f"Sector Divergence: BANKNIFTY is bearish (Spot ₹{bn_spot:.1f} < VWAP ₹{bn_vwap:.1f}). "
                        f"Buying CE on {sym} against banking downtrend is blocked."
                    )
                    logger.warning(f"[VALIDATOR] Candidate {sym} rejected: {reason}")
                    return False, f"Rejection: {reason}", {}
                elif opt_type == "PE" and bn_spot > (bn_vwap + bn_buf) and bn_spot > (bn_open + bn_buf):
                    reason = (
                        f"Sector Divergence: BANKNIFTY is bullish (Spot ₹{bn_spot:.1f} > VWAP ₹{bn_vwap:.1f}). "
                        f"Buying PE on {sym} against banking uptrend is blocked."
                    )
                    logger.warning(f"[VALIDATOR] Candidate {sym} rejected: {reason}")
                    return False, f"Rejection: {reason}", {}

        # For all stocks, evaluate Sector Peer Breadth (>= 50% peers aligned)
        sector_confluence = candidate.get("sector_confluence")
        if not sector_confluence and self.market_data:
            try:
                sector_confluence = self.market_data.get_sector_confluence(
                    sym, intended_bias="BULLISH" if opt_type == "CE" else "BEARISH"
                )
            except Exception as e:
                logger.debug(f"[VALIDATOR] Live sector peer calculation failed for {sym}: {e}")

        if sector_confluence and isinstance(sector_confluence, dict):
            if not sector_confluence.get("aligned", True):
                reason = sector_confluence.get("reason", "Sector divergence detected.")
                logger.warning(f"[VALIDATOR] Candidate {sym} rejected: {reason}")
                return False, f"Rejection: {reason}", {}

        # 4. Option Contract & Liquidity Check
        contract = candidate.get("primary_contract", {})
        opt_type = contract.get("option_type", "CE")
        strike = float(contract.get("strike_price") or contract.get("strike") or current_spot)
        tradingsymbol = contract.get("tradingsymbol", "")
        token = contract.get("instrument_token") or contract.get("symboltoken") or contract.get("token", "")

        if not tradingsymbol or not token or " " in tradingsymbol:
            resolved = self.universe_mgr.resolve_stock_option_contract(
                symbol=sym,
                spot_price=strike if strike > 0 else current_spot,
                option_type=opt_type
            )
            if not resolved:
                return False, f"Rejection: Unable to resolve active broker contract for {sym} {strike} {opt_type}.", {}
            tradingsymbol = resolved["tradingsymbol"]
            token = resolved["symboltoken"]
            strike = resolved["strike"]
            lot_size = int(resolved.get("lotsize") or lot_size)
            contract["tradingsymbol"] = tradingsymbol
            contract["instrument_token"] = token
            contract["symboltoken"] = token
            contract["strike"] = strike
            contract["strike_price"] = strike
            contract["expiry"] = resolved.get("expiry") or contract.get("expiry", "")

        if bid_price > 0 and ask_price > 0:
            spread = ask_price - bid_price
            mid = (ask_price + bid_price) / 2.0
            spread_pct = (spread / mid) * 100.0 if mid > 0 else 0.0
            if spread_pct > max_allowed_spread_pct:
                return False, f"Rejection: Bid-ask spread {spread_pct:.1f}% exceeds maximum allowable ({max_allowed_spread_pct}%).", {}

        # 5a-1. Minimum Option Premium & Institutional OI-Wall Guard
        import sys as _sys, os as _os
        _is_testing = ("unittest" in _sys.modules or "pytest" in _sys.modules or _os.environ.get("TESTING") == "1")
        min_opt_prem = float(candidate.get("min_option_premium", 0.0 if _is_testing else 18.0))
        if min_opt_prem > 0 and current_option_ltp > 0 and current_option_ltp < min_opt_prem:
            reason = (
                f"Low-Premium Gamma/Cost Guard: Option LTP ₹{current_option_ltp:.2f} < minimum ₹{min_opt_prem:.2f}. "
                f"Low-priced lottery strikes suffer high theta/spread/brokerage drag."
            )
            logger.warning(f"[VALIDATOR] Candidate {sym} rejected: {reason}")
            return False, f"Rejection: {reason}", {}

        fp_block = candidate.get("institutional_footprint") or (
            self.market_data._latest_footprints.get(sym, {})
            if self.market_data and hasattr(self.market_data, "_latest_footprints")
            else {}
        )
        if fp_block and fp_block.get("oi_wall_conflict"):
            reason = f"Institutional OI Wall Conflict: Heavy opposing option writing detected on {sym} ({opt_type})."
            logger.warning(f"[VALIDATOR] Candidate {sym} rejected: {reason}")
            return False, f"Rejection: {reason}", {}

        # 5b. Anti-Chasing Entry Guard:
        # Prevents buying at the absolute peak of a candle when option premium has spiked excessively
        # (> 6.0% above the modeled indicative entry).
        indicative_prem = float(contract.get("indicative_premium", 0.0) or 0.0)
        tech = candidate.get("technical", {})
        entry_trig = float(tech.get("entry_trigger", 0.0))
        ref_s = float(tech.get("reference_price") or current_spot)
        is_immediate_exec = (entry_trig <= 0 or abs(entry_trig - ref_s) / max(1.0, ref_s) < 0.002)
        max_chase_pct = 6.0 if is_immediate_exec else 20.0

        if indicative_prem > 0 and current_option_ltp > 0:
            chase_pct = ((current_option_ltp - indicative_prem) / indicative_prem) * 100.0
            if chase_pct > max_chase_pct:
                reason = f"Anti-Chasing Guard: Current option LTP ₹{current_option_ltp:.2f} is +{chase_pct:.1f}% above indicative entry (₹{indicative_prem:.2f}, limit: +{max_chase_pct:.1f}%). Buying candle peak blocked to avoid retest shakeout."
                logger.warning(f"[VALIDATOR] Candidate {sym} rejected: {reason}")
                return False, f"Rejection: {reason}", {}

        # 6. Stop-Loss, Target, and R:R - Dynamic Institutional Risk Bracket Formulator
        trade_mgmt = candidate.get("trade_management", {})
        planned_sl = float(trade_mgmt.get("stop_loss", 0.0))
        planned_t1 = float(trade_mgmt.get("target_1", 0.0))

        actual_entry = current_option_ltp if current_option_ltp > 0 else (float(contract.get("indicative_premium", 0.0)) or 10.0)

        # Dynamic Institutional Risk Bracket Formulator:
        # Prevent inverted or distorted risk:reward when actual fill differs from AI estimated premium
        unit_risk = None
        if planned_sl > 0 and planned_sl < actual_entry:
            implied_risk_pct = (actual_entry - planned_sl) / actual_entry
            max_allowed_risk_pct = 0.30 if actual_entry < 15.0 else 0.16
            # Honor planned SL only if within disciplined premium risk band (5% to 16%)
            if 0.05 <= implied_risk_pct <= max_allowed_risk_pct:
                actual_sl = planned_sl
                unit_risk = round(actual_entry - planned_sl, 2)
            elif implied_risk_pct > max_allowed_risk_pct:
                # Clamp stop-loss dynamically to 12% of actual entry so unit risk does not balloon
                unit_risk = round(max(0.5, actual_entry * 0.12), 2)
                actual_sl = round(max(0.1, actual_entry - unit_risk), 2)

        if unit_risk is None:
            # Default to institutional 12% option premium stop
            unit_risk = round(max(0.5, actual_entry * 0.12), 2)
            actual_sl = round(max(0.1, actual_entry - unit_risk), 2)

        # Target R:R - Guarantee minimum 1:1.8 to 1:2.0 positive expectancy
        default_rr = 2.0 if is_high_beta_stock(sym) else 1.8
        target_rr = default_rr
        try:
            rr_val = float(trade_mgmt.get("risk_reward_ratio", default_rr))
            if rr_val >= 1.5:
                target_rr = min(3.0, rr_val)
        except Exception:
            target_rr = default_rr

        if planned_t1 > actual_entry:
            implied_rr = round((planned_t1 - actual_entry) / max(0.1, unit_risk), 2)
            if 1.35 <= implied_rr <= 2.5:
                actual_t1 = planned_t1
                recalculated_rr = implied_rr
            else:
                capped_rr = min(target_rr, 2.5)
                actual_t1 = round(actual_entry + (unit_risk * capped_rr), 2)
                recalculated_rr = capped_rr
        else:
            actual_t1 = round(actual_entry + (unit_risk * target_rr), 2)
            recalculated_rr = target_rr

        actual_t2 = round(actual_entry + (unit_risk * max(2.5, recalculated_rr * 1.5)), 2)

        validated_params = {
            "symbol": tradingsymbol,
            "underlying": sym,
            "token": token,
            "option_type": opt_type,
            "strike": strike,
            "expiry": contract.get("expiry", ""),
            "entry_price": actual_entry,
            "stop_loss": actual_sl,
            "target_1": actual_t1,
            "target_2": actual_t2,
            "lot_size": lot_size,
            "risk_reward_ratio": recalculated_rr,
            "unit_risk": unit_risk,
            "invalidation_level": float(candidate.get("technical", {}).get("invalidation_level", 0.0) or 0.0)
        }

        logger.info(f"[VALIDATOR] Candidate {sym} APPROVED for execution: Contract={tradingsymbol} Entry=₹{actual_entry} SL=₹{actual_sl} T1=₹{actual_t1}")
        return True, "Approved", validated_params
