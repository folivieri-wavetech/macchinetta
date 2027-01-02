import copy
import datetime
import math
import uuid

try:
    from zoneinfo import ZoneInfo

    _TZ_ROME = ZoneInfo("Europe/Rome")
except Exception:
    try:
        from Sistema.fuso_orario import TZ_ITALIA as _TZ_ROME
    except Exception:
        _TZ_ROME = datetime.timezone(datetime.timedelta(hours=1))

from .config import (
    eur_per_price_unit,
    market_timeframe_hours,
    merge_oneshot_config,
    normalize_strategy_mode,
    resolve_oneshot_execution_mode,
)

HOUR_MS = 3_600_000


def rome_parts(ts_ms: float) -> tuple[str, int]:
    """Converte un timestamp Unix in ms in (YYYY-MM-DD, ora 0..23) nel fuso Europe/Rome."""
    dt = datetime.datetime.fromtimestamp(float(ts_ms) / 1000.0, tz=datetime.timezone.utc).astimezone(_TZ_ROME)
    return dt.strftime("%Y-%m-%d"), dt.hour


def aggregate_candles_to_timeframe(bars_h1: list[dict], market: dict) -> list[dict]:
    """
    Aggrega candele H1 nel timeframe configurato sullo strumento (1=H1, 2=H2)
    allineando i blocchi all'orario di inizio sessione (range_start_hour_rome).
    """
    tf_h = market_timeframe_hours(market)
    dedup: dict[int, dict] = {}
    for b in (bars_h1 or []):
        if not isinstance(b, dict) or b.get("ts") is None:
            continue
        ts_v = int(b["ts"])
        if int(b.get("tf_hours") or 1) == tf_h and tf_h > 1:
            end_v = int(b.get("end_ts") or (ts_v + tf_h * HOUR_MS))
            dedup[ts_v] = {
                "ts": ts_v,
                "end_ts": end_v,
                "open": float(b["open"]),
                "high": float(b["high"]),
                "low": float(b["low"]),
                "close": float(b["close"]),
                "tf_hours": tf_h,
            }
        else:
            dedup[ts_v] = {
                "ts": ts_v,
                "end_ts": int(b.get("end_ts") or (ts_v + HOUR_MS)),
                "open": float(b["open"]),
                "high": float(b["high"]),
                "low": float(b["low"]),
                "close": float(b["close"]),
                "tf_hours": 1,
            }

    ordered = [dedup[k] for k in sorted(dedup.keys())]
    if tf_h <= 1:
        return ordered
    if ordered and all(x.get("tf_hours") == tf_h for x in ordered):
        return ordered

    start_h = int((market or {}).get("range_start_hour_rome", 9))
    buckets: dict[tuple[str, int], dict[int, dict]] = {}
    for b in ordered:
        day_k, hr = rome_parts(b["ts"])
        if hr < start_h:
            continue
        b_hr = start_h + ((hr - start_h) // tf_h) * tf_h
        buckets.setdefault((day_k, b_hr), {})[hr] = b

    out: list[dict] = []
    for (day_k, b_hr) in sorted(buckets.keys()):
        b_map = buckets[(day_k, b_hr)]
        req_hrs = range(b_hr, b_hr + tf_h)
        if not all(h in b_map for h in req_hrs):
            continue
        grp = [b_map[h] for h in req_hrs]
        out.append({
            "ts": int(grp[0]["ts"]),
            "end_ts": int(grp[-1]["ts"]) + HOUR_MS,
            "open": float(grp[0]["open"]),
            "high": max(float(x["high"]) for x in grp),
            "low": min(float(x["low"]) for x in grp),
            "close": float(grp[-1]["close"]),
            "tf_hours": tf_h,
        })
    return out


def equity_eur(state: dict) -> float:
    """Restituisce l'equity virtuale OneShot (capitale iniziale + P/L realizzato)."""
    return float(state.get("capital_eur", 15000.0) or 15000.0) + float(state.get("realised_pnl_eur", 0.0) or 0.0)


def update_peak(state: dict) -> None:
    """Aggiorna il picco storico di equity per il calcolo del drawdown."""
    eq = equity_eur(state)
    if eq > float(state.get("peak_equity_eur", eq) or eq):
        state["peak_equity_eur"] = eq


def total_open_notional(state: dict) -> float:
    """Somma del nozionale EUR di tutte le posizioni OneShot attualmente aperte."""
    return sum(float(p.get("notional_eur", 0.0) or 0.0) for p in (state.get("positions") or {}).values())


def total_open_margin(state: dict, markets_by_epic: dict = None) -> float:
    """Somma del margine IG stimato in EUR di tutte le posizioni OneShot attualmente aperte."""
    tot = 0.0
    for ep, p in (state.get("positions") or {}).items():
        if p.get("margin_eur") is not None:
            tot += float(p.get("margin_eur") or 0.0)
        else:
            m_pct = float((markets_by_epic or {}).get(ep, {}).get("margin_pct", 5.0) or 5.0)
            tot += float(p.get("notional_eur", 0.0) or 0.0) * (m_pct / 100.0)
    return round(tot, 2)


def is_hourly_range_hour(market: dict, hour_rome: int) -> bool:
    """True se la candela (H1 o H2) può formare un range B1 per la candela successiva prima dell'EOD."""
    start_h = int(market.get("range_start_hour_rome", 9))
    eod_h = int(market.get("eod_hour_rome", 17))
    tf_h = market_timeframe_hours(market)
    return (
        start_h <= hour_rome
        and (hour_rome + 2 * tf_h) <= eod_h
        and ((hour_rome - start_h) % tf_h == 0)
    )


def compute_orb_size(
    equity: float,
    entry: float,
    stop_distance: float,
    market: dict,
    config: dict,
    fx_to_eur_override: float = None,
    used_margin_eur: float = 0.0,
) -> dict:
    """
    Calcola la size dei contratti secondo rischio % e margine IG reale disponibile (entro max_total_margin_pct
    e max_margin_per_pos_pct), rispettando size_step, min_size e max_size dello strumento.
    Se la size risultante è inferiore al minimo del mercato, restituisce ok=False.
    """
    if not (entry > 0) or not (stop_distance > 0) or not (equity > 0):
        return {"ok": False, "size": 0.0, "notional_eur": 0.0, "margin_eur": 0.0, "risk_eur": 0.0, "reason": "input non valido"}

    eur_unit = eur_per_price_unit(market, fx_to_eur_override=fx_to_eur_override)
    notional_per_contract = float(entry) * eur_unit
    risk_per_contract = float(stop_distance) * eur_unit
    margin_pct = float(market.get("margin_pct", 5.0) or 5.0)
    margin_per_contract = notional_per_contract * (margin_pct / 100.0)

    risk_pct = float(config.get("risk_per_trade_pct", 0.75) or 0.75)
    max_tot_margin_pct = float(config.get("max_total_margin_pct", 70.0) or 70.0)
    max_pos_margin_pct = float(config.get("max_margin_per_pos_pct", 35.0) or 35.0)

    risk_budget = (float(equity) * risk_pct) / 100.0
    max_tot_margin = (float(equity) * max_tot_margin_pct) / 100.0
    avail_margin = max(0.0, max_tot_margin - float(used_margin_eur or 0.0))
    pos_margin_cap = min(avail_margin, (float(equity) * max_pos_margin_pct) / 100.0) if max_pos_margin_pct > 0 else avail_margin

    raw_risk = risk_budget / risk_per_contract
    raw_margin = (pos_margin_cap / margin_per_contract) if margin_per_contract > 0 else raw_risk
    raw = min(raw_risk, raw_margin)

    max_size = float(market.get("max_size", 0.0) or 0.0)
    if max_size > 0:
        raw = min(raw, max_size)

    step = float(config.get("size_step", market.get("size_step", 0.1)) or 0.1)
    if step <= 0:
        step = 0.1
    size = math.floor((raw + 1e-9) / step) * step
    size = round(size, 4)

    min_size = float(market.get("min_size", 1.0) or 1.0)
    if size + 1e-9 < min_size or size <= 0:
        if avail_margin < margin_per_contract * min_size:
            reason_fail = f"margine residuo {avail_margin:.0f}€ insufficiente per {min_size} mini ({margin_per_contract * min_size:.0f}€)"
        else:
            reason_fail = f"size {size:.2f} sotto minimo IG {min_size}"
        return {
            "ok": False,
            "size": 0.0,
            "notional_eur": 0.0,
            "margin_eur": 0.0,
            "risk_eur": 0.0,
            "reason": reason_fail,
        }

    return {
        "ok": True,
        "size": size,
        "notional_eur": round(size * notional_per_contract, 2),
        "margin_eur": round(size * margin_per_contract, 2),
        "risk_eur": round(size * risk_per_contract, 2),
    }


def validate_working_order_constraints(
    direction: str,
    boundary: float,
    stop_price: float,
    target_price: float | None,
    market: dict,
    bid_live: float | None = None,
    offer_live: float | None = None,
    require_min_working_dist: bool = True,
) -> tuple[bool, str]:
    """
    Regola ferrea IG: verifica prima del piazzamento che stop, target e livello working order STOP
    rispettino i minimi IG (min_stop_dist). Se non gestibile, l'operazione NON parte.
    """
    min_stop = float(market.get("min_stop_dist", 0.0) or 0.0)
    stop_dist = abs(float(boundary) - float(stop_price))
    if min_stop > 0 and stop_dist + 1e-9 < min_stop:
        return False, f"stop_dist {stop_dist:.5g} sotto minimo IG {min_stop:.5g}"

    if target_price is not None:
        tgt_dist = abs(float(target_price) - float(boundary))
        if min_stop > 0 and tgt_dist + 1e-9 < min_stop:
            return False, f"target_dist {tgt_dist:.5g} sotto minimo IG {min_stop:.5g}"

    if require_min_working_dist and min_stop > 0:
        if direction == "LONG" and offer_live is not None and offer_live > 0:
            dist_mkt = float(boundary) - float(offer_live)
            if dist_mkt + 1e-9 < min_stop:
                return False, f"BUY STOP {boundary} troppo vicino/sotto offer {offer_live} (dist {dist_mkt:.5g} < min {min_stop:.5g})"
        elif direction == "SHORT" and bid_live is not None and bid_live > 0:
            dist_mkt = float(bid_live) - float(boundary)
            if dist_mkt + 1e-9 < min_stop:
                return False, f"SELL STOP {boundary} troppo vicino/sopra bid {bid_live} (dist {dist_mkt:.5g} < min {min_stop:.5g})"

    return True, ""


def apply_trailing_bar(
    pos: dict,
    bar: dict,
    config: dict,
    bid_live: float | None = None,
    offer_live: float | None = None,
    journal_events: list = None,
) -> bool:
    """
    TRAIL_0.5 a chiusura candela (H1 ogni ora oppure H2):
    - se l'intera barra e' successiva all'ingresso (bar_ts > entry_ts), usa estremo H/L (e live_mfe se tracciato);
    - se e' la candela stessa in cui e' avvenuto l'ingresso (bar_ts <= entry_ts < bar_end_ts),
      usa rigorosamente il solo MFE post-ingresso (live_mfe da tick reali, altrimenti close) evitando massimi pre-entry.
    """
    strat = config.get("strategy", {})
    if not strat.get("trailing_enabled", True):
        return False

    dir_sgn = 1 if pos.get("direction") == "LONG" else -1
    entry_fill = float(pos["entry_fill"])
    initial_stop = float(pos.get("initial_stop", pos["stop"]))
    risk = abs(entry_fill - initial_stop)
    if risk <= 0:
        return False

    bar_ts = int(bar["ts"])
    bar_span_ms = int(bar.get("tf_hours", 1) or 1) * HOUR_MS
    bar_end_ts = int(bar.get("end_ts") or (bar_ts + bar_span_ms))
    entry_ts = int(pos["entry_ts"])
    last_trail_ts = pos.get("last_trail_bar_ts")
    if bar_end_ts <= entry_ts:
        return False
    if last_trail_ts is not None and bar_ts <= int(last_trail_ts):
        return False

    act_r = float(strat.get("trail_activation_r", 0.5) or 0.5)
    trail_r = float(strat.get("trail_r", 0.5) or 0.5)

    stop = float(pos["stop"])
    active = bool(pos.get("trail_active", False))
    mfe = float(pos.get("trail_mfe", 0.0) or 0.0)
    updated = False

    close_fdist = (float(bar["close"]) - entry_fill) * dir_sgn
    if bar_ts > entry_ts:
        fav = float(bar["high"]) if dir_sgn == 1 else float(bar["low"])
        fdist = (fav - entry_fill) * dir_sgn
        if pos.get("live_mfe_tracked"):
            fdist = max(fdist, float(pos.get("live_mfe", 0.0) or 0.0))
    else:
        # Prima candela in corso al momento dell'ingresso: solo MFE post-entry da tick reali (o chiusura)
        if pos.get("live_mfe_tracked"):
            fdist = max(close_fdist, float(pos.get("live_mfe", 0.0) or 0.0))
        else:
            fdist = close_fdist

    if fdist > mfe:
        mfe = fdist

    if active or mfe >= act_r * risk:
        active = True
        candidate = entry_fill + dir_sgn * (mfe - trail_r * risk)
        new_stop = max(stop, candidate) if dir_sgn == 1 else min(stop, candidate)
        if abs(new_stop - stop) > 1e-9:
            invalid = (
                (bid_live is not None and new_stop >= float(bid_live))
                if dir_sgn == 1
                else (offer_live is not None and new_stop <= float(offer_live))
            )
            if not invalid:
                old_stop = stop
                stop = new_stop
                updated = True
                if journal_events is not None:
                    journal_events.append({
                        "kind": "trail_update",
                        "epic": pos["epic"],
                        "name": pos["name"],
                        "position_id": pos.get("position_id"),
                        "old_stop": old_stop,
                        "new_stop": stop,
                        "mfe": round(mfe, 5),
                        "bar_ts": bar_ts,
                    })
            elif journal_events is not None:
                journal_events.append({
                    "kind": "trail_skip",
                    "epic": pos["epic"],
                    "name": pos["name"],
                    "new_stop": new_stop,
                    "bid": bid_live,
                    "offer": offer_live,
                    "bar_ts": bar_ts,
                })

    pos["stop"] = stop
    pos["initial_stop"] = initial_stop
    pos["trail_active"] = active
    pos["trail_mfe"] = mfe
    pos["last_trail_bar_ts"] = bar_ts
    return updated


class OneShotEngine:
    """
    Motore OneShot (ORB B1 finestre orarie) per modalità LIVE IG (DEMO_IG / REALE_IG) o OMBRA_SIM.
    Gestisce range B1, working orders STOP OCO, posizioni, trailing TRAIL_0.5, chiusura EOD e P/L.
    """

    def __init__(self, state: dict, config: dict = None, ig_executor=None):
        self.state = state
        self.config = merge_oneshot_config(config if config is not None else state.get("config"))
        self.state["config"] = self.config
        self.ig_executor = ig_executor

    def is_live_ig(self) -> bool:
        if self.ig_executor is None:
            return False
        conto_dir = getattr(self.ig_executor, "conto_dir", None)
        return resolve_oneshot_execution_mode(self.config, conto=conto_dir) != "OMBRA_SIM"

    def strategy_mode(self) -> str:
        return normalize_strategy_mode((self.config or {}).get("strategy_mode"))

    def _market_map(self, include_disabled: bool = False) -> dict:
        out = {}
        for m in self.config.get("markets", []):
            if include_disabled or m.get("enabled", True):
                out[m["epic"]] = m
        return out

    def _pending_for_epic(self, epic: str) -> list[tuple[str, dict]]:
        return [(k, v) for k, v in (self.state.get("working_orders") or {}).items() if v.get("epic") == epic]

    def _cancel_pending_for_epic(self, epic: str, reason: str, journal_events: list, now_ts: int) -> None:
        wo_map = self.state.get("working_orders") or {}
        live_ig = self.is_live_ig()
        for key, order in self._pending_for_epic(epic):
            wo_map.pop(key, None)
            if live_ig and order.get("ig_live"):
                self.ig_executor.cancel_working_order(order.get("deal_id"), epic=epic, reason=reason)
            journal_events.append({
                "kind": "order_cancelled",
                "ts": now_ts,
                "epic": epic,
                "name": order.get("name"),
                "direction": order.get("direction"),
                "boundary": order.get("boundary"),
                "deal_id": order.get("deal_id"),
                "reason": reason,
            })

    def _close_or_ig_close(
        self,
        market: dict,
        pos: dict,
        now_ts: int,
        fallback_px: float,
        reason: str,
        journal_events: list,
        fx_to_eur_override: float = None,
    ) -> dict | None:
        if self.is_live_ig() and pos.get("ig_live"):
            res = self.ig_executor.close_position(market, pos, reason=reason, fx_to_eur_override=fx_to_eur_override)
            if not res.get("closed_ok"):
                return None
            exit_px = float(res["exit_fill"]) if res.get("exit_fill") is not None else float(fallback_px)
            r_eff = str(res.get("reason") or reason)
            pnl_ovr = res.get("pnl_eur")
            return self._close_position(
                market, pos, now_ts, exit_px, r_eff, journal_events,
                fx_to_eur_override=fx_to_eur_override, pnl_eur_override=pnl_ovr,
            )
        return self._close_position(market, pos, now_ts, fallback_px, reason, journal_events, fx_to_eur_override=fx_to_eur_override)

    def _apply_trailing_with_ig(
        self,
        market: dict,
        pos: dict,
        bar: dict,
        bid_live: float | None,
        offer_live: float | None,
        journal_events: list,
    ) -> bool:
        old_stop = float(pos["stop"])
        updated = apply_trailing_bar(pos, bar, self.config, bid_live=bid_live, offer_live=offer_live, journal_events=journal_events)
        if updated and self.is_live_ig() and pos.get("ig_live"):
            sync_res = self.ig_executor.update_position_stop(market, pos, float(pos["stop"]))
            if sync_res != "ok":
                pos["stop"] = old_stop
                if journal_events and journal_events[-1].get("kind") == "trail_update":
                    journal_events[-1]["kind"] = "trail_skip"
                    journal_events[-1]["reason"] = f"ig_sync_{sync_res}"
                return False
        return updated

    def _close_position(
        self,
        market: dict,
        pos: dict,
        exit_ts: int,
        exit_fill: float,
        reason: str,
        journal_events: list,
        apply_cost_pct: bool = False,
        fx_to_eur_override: float = None,
        pnl_eur_override: float = None,
        overnight_nights: int = 0,
    ) -> dict:
        dir_sgn = 1 if pos["direction"] == "LONG" else -1
        entry_fill = float(pos["entry_fill"])
        gross_pct = dir_sgn * (float(exit_fill) / entry_fill - 1.0) * 100.0
        if pnl_eur_override is not None:
            cost_pct = 0.0
            pnl_eur = round(float(pnl_eur_override), 2)
            net_pct = round((pnl_eur / float(pos["notional_eur"])) * 100.0, 4) if float(pos.get("notional_eur", 0) or 0) > 0 else gross_pct
        elif apply_cost_pct:
            cost_pct = float(market.get("cost_pct", 0.0) or 0.0)
            ov_cost = max(0, int(overnight_nights or 0)) * (7.0 / 5.0) * 0.015
            net_pct = gross_pct - cost_pct - ov_cost
            pnl_eur = round((float(pos["notional_eur"]) * net_pct) / 100.0, 2)
        else:
            cost_pct = 0.0
            eur_unit = eur_per_price_unit(market, fx_to_eur_override=fx_to_eur_override)
            pnl_eur = round(dir_sgn * (float(exit_fill) - entry_fill) * float(pos["size"]) * eur_unit, 2)
            net_pct = round((pnl_eur / float(pos["notional_eur"])) * 100.0, 4) if float(pos.get("notional_eur", 0) or 0) > 0 else gross_pct

        self.state["realised_pnl_eur"] = round(float(self.state.get("realised_pnl_eur", 0.0) or 0.0) + pnl_eur, 2)
        day_key, _ = rome_parts(exit_ts)
        if self.state.get("day", {}).get("key") != day_key:
            self.state["day"] = {"key": day_key, "pnl_eur": 0.0, "losses_by_epic": {}}
        self.state["day"]["pnl_eur"] = round(float(self.state["day"].get("pnl_eur", 0.0) or 0.0) + pnl_eur, 2)
        if pnl_eur <= 0:
            lmap = self.state["day"].setdefault("losses_by_epic", {})
            lmap[pos["epic"]] = int(lmap.get(pos["epic"], 0) or 0) + 1

        pos_mode = normalize_strategy_mode(pos.get("strategy_mode") or self.strategy_mode())
        tf_ms = market_timeframe_hours(market) * HOUR_MS
        trade = {
            "epic": pos["epic"],
            "name": pos["name"],
            "direction": pos["direction"],
            "size": float(pos["size"]),
            "mode": pos.get("mode", self.state.get("mode", "OMBRA_SIM")),
            "strategy_mode": pos_mode,
            "entry_ts": int(pos["entry_ts"]),
            "exit_ts": int(exit_ts),
            "entry_fill": entry_fill,
            "exit_fill": float(exit_fill),
            "stop": float(pos["stop"]),
            **({"target": float(pos["target"])} if pos.get("target") is not None else {}),
            "range_pct": float(pos.get("range_pct", 0.0) or 0.0),
            "exit_reason": reason,
            "bars_held": int(pos.get("days_held") or max(1, round((int(exit_ts) - int(pos["entry_ts"])) / (24 * HOUR_MS)))) if pos_mode == "D1" else max(1, round((int(exit_ts) - int(pos["entry_ts"])) / tf_ms)),
            "gross_pct": round(gross_pct, 4),
            "cost_pct": cost_pct,
            "net_pct": round(net_pct, 4),
            "pnl_eur": pnl_eur,
            "escluso_pfoglio": False,
        }
        self.state.setdefault("closed", []).append(trade)
        self.state.get("positions", {}).pop(market["epic"], None)
        self.state.setdefault("counters", {})["trades"] = int(self.state["counters"].get("trades", 0) or 0) + 1
        update_peak(self.state)
        journal_events.append({"kind": "close", "ts": exit_ts, **trade})
        return trade

    def _open_position(
        self,
        market: dict,
        direction: str,
        size: float,
        entry_ts: int,
        entry_fill: float,
        stop_price: float,
        target_price: float | None,
        range_pct: float,
        notional_eur: float,
        risk_eur: float,
        journal_events: list,
        extra: dict = None,
        margin_eur: float | None = None,
    ) -> dict:
        pos_id = f"OS_{uuid.uuid4().hex[:8].upper()}"
        if margin_eur is None:
            m_pct = float(market.get("margin_pct", 5.0) or 5.0)
            margin_eur = round(float(notional_eur) * (m_pct / 100.0), 2)
        pos = {
            "epic": market["epic"],
            "name": market["name"],
            "direction": direction,
            "size": float(size),
            "mode": self.state.get("mode", "OMBRA_SIM"),
            "strategy_mode": self.strategy_mode(),
            "entry_ts": int(entry_ts),
            "entry_day_key": rome_parts(int(entry_ts))[0],
            "entry_fill": float(entry_fill),
            "stop": float(stop_price),
            "initial_stop": float(stop_price),
            "risk_pts": abs(float(entry_fill) - float(stop_price)),
            **({"target": float(target_price)} if target_price is not None else {}),
            "range_pct": float(range_pct),
            "notional_eur": float(notional_eur),
            "margin_eur": float(margin_eur),
            "risk_eur": float(risk_eur),
            "position_id": pos_id,
            "trail_active": False,
            "overnight_be_active": False,
            "days_held": 1,
            "trail_mfe": 0.0,
            "live_mfe": 0.0,
            "live_mfe_tracked": False,
            "source": "working_order_sim",
        }
        self.state.setdefault("positions", {})[market["epic"]] = pos
        self.state.setdefault("counters", {})["triggers"] = int(self.state["counters"].get("triggers", 0) or 0) + 1
        ev = {
            "kind": "open",
            "ts": int(entry_ts),
            "epic": market["epic"],
            "name": market["name"],
            "direction": direction,
            "entry_fill": float(entry_fill),
            "stop": float(stop_price),
            **({"target": float(target_price)} if target_price is not None else {}),
            "size": float(size),
            "notional_eur": float(notional_eur),
            "margin_eur": float(margin_eur),
            "risk_eur": float(risk_eur),
            "position_id": pos_id,
            "mode": pos["mode"],
        }
        if extra:
            ev.update(extra)
        journal_events.append(ev)
        return pos

    def _can_add_direction(self, direction: str, margin_to_add: float, equity: float) -> tuple[bool, str]:
        positions = self.state.get("positions") or {}
        max_pos = int(self.config.get("max_positions", 5) or 5)
        max_same_dir = int(self.config.get("max_same_direction", 3) or 3)
        max_tot_margin_pct = float(self.config.get("max_total_margin_pct", 70.0) or 70.0)

        if len(positions) >= max_pos:
            return False, "max_positions"
        same_dir_cnt = sum(1 for p in positions.values() if p.get("direction") == direction)
        if same_dir_cnt >= max_same_dir:
            return False, "max_same_direction"
        mkts = self._market_map(include_disabled=True)
        if total_open_margin(self.state, mkts) + float(margin_to_add) > (float(equity) * max_tot_margin_pct) / 100.0 + 1e-6:
            return False, "max_total_margin"
        return True, ""

    def _arm_working_orders_for_range(
        self,
        market: dict,
        rng: dict,
        now_ts: int,
        journal_events: list,
        bid_live: float | None = None,
        offer_live: float | None = None,
        fx_to_eur_override: float = None,
    ) -> int:
        epic = market["epic"]
        if self._is_daily_loss_locked(epic, rng["day_key"]):
            rng["status"] = "daily_limit"
            self.state.setdefault("counters", {})["skipped"] = int(self.state["counters"].get("skipped", 0) or 0) + 1
            journal_events.append({
                "kind": "skip",
                "ts": now_ts,
                "epic": epic,
                "name": market["name"],
                "reason": "max_losses_day",
            })
            return 0
        strat = self.config.get("strategy", {})
        stop_mult = float(strat.get("stop_range_mult", 0.5) or 0.5)
        target_mode = strat.get("target_mode", "r")
        target_r = float(strat.get("target_r", 3.0) or 3.0)
        req_min_dist = bool(strat.get("require_min_working_dist", False))
        live_ig = self.is_live_ig()

        width = float(rng["high"]) - float(rng["low"])
        stop_distance = float(rng.get("stop_distance") or (stop_mult * width))

        equity = equity_eur(self.state) if self.config.get("compound", True) else float(self.state.get("capital_eur", 15000.0))
        used_margin = total_open_margin(self.state, self._market_map(include_disabled=True))

        long_boundary = float(rng.get("trig_long", rng["high"]))
        short_boundary = float(rng.get("trig_short", rng["low"]))
        rng_mode = normalize_strategy_mode(rng.get("strategy_mode") or self.strategy_mode())

        placed = 0
        for direction, side, boundary in (
            ("LONG", 1, long_boundary),
            ("SHORT", -1, short_boundary),
        ):
            if rng_mode == "D1":
                if direction == "LONG" and offer_live is not None and float(offer_live) >= boundary:
                    journal_events.append({
                        "kind": "skip",
                        "ts": now_ts,
                        "epic": epic,
                        "name": market["name"],
                        "direction": direction,
                        "boundary": boundary,
                        "reason": "d1_trigger_already_crossed",
                    })
                    continue
                if direction == "SHORT" and bid_live is not None and float(bid_live) <= boundary:
                    journal_events.append({
                        "kind": "skip",
                        "ts": now_ts,
                        "epic": epic,
                        "name": market["name"],
                        "direction": direction,
                        "boundary": boundary,
                        "reason": "d1_trigger_already_crossed",
                    })
                    continue
            stop_price = boundary - side * stop_distance
            target_price = (boundary + side * target_r * stop_distance) if target_mode == "r" else None

            sizing = compute_orb_size(
                equity,
                boundary,
                stop_distance,
                market,
                self.config,
                fx_to_eur_override=fx_to_eur_override,
                used_margin_eur=used_margin,
            )
            if not sizing["ok"]:
                journal_events.append({
                    "kind": "skip",
                    "ts": now_ts,
                    "epic": epic,
                    "name": market["name"],
                    "direction": direction,
                    "boundary": boundary,
                    "reason": sizing["reason"],
                })
                continue

            ok_risk, risk_reason = self._can_add_direction(direction, sizing["margin_eur"], equity)
            if not ok_risk:
                journal_events.append({
                    "kind": "skip",
                    "ts": now_ts,
                    "epic": epic,
                    "name": market["name"],
                    "direction": direction,
                    "boundary": boundary,
                    "reason": risk_reason,
                })
                continue

            if live_ig:
                ok_avail, avail_reason = self.ig_executor.has_available_margin(sizing["margin_eur"])
                if not ok_avail:
                    journal_events.append({
                        "kind": "skip",
                        "ts": now_ts,
                        "epic": epic,
                        "name": market["name"],
                        "direction": direction,
                        "boundary": boundary,
                        "reason": avail_reason,
                    })
                    continue

            ok_ig, ig_reason = validate_working_order_constraints(
                direction=direction,
                boundary=boundary,
                stop_price=stop_price,
                target_price=target_price,
                market=market,
                bid_live=bid_live,
                offer_live=offer_live,
                require_min_working_dist=req_min_dist,
            )
            if not ok_ig:
                journal_events.append({
                    "kind": "skip",
                    "ts": now_ts,
                    "epic": epic,
                    "name": market["name"],
                    "direction": direction,
                    "boundary": boundary,
                    "reason": ig_reason,
                })
                continue

            tf_h = market_timeframe_hours(market)
            wo_key = f"{epic}:{direction}"
            deal_ref = ""
            if live_ig:
                wo_res = self.ig_executor.place_working_order(
                    market=market,
                    direction=direction,
                    boundary=boundary,
                    size=sizing["size"],
                    stop_price=stop_price,
                    target_price=target_price,
                )
                if not wo_res.get("ok"):
                    journal_events.append({
                        "kind": "skip",
                        "ts": now_ts,
                        "epic": epic,
                        "name": market["name"],
                        "direction": direction,
                        "boundary": boundary,
                        "reason": wo_res.get("reason") or "ig_wo_rejected",
                    })
                    continue
                if wo_res.get("immediate_position"):
                    imm = wo_res["immediate_position"]["position"]
                    imm_id = str(imm.get("dealId") or "").strip()
                    if self._pending_for_epic(epic):
                        self._cancel_pending_for_epic(epic, "oco_opposite_filled", journal_events, now_ts)
                    self._open_position(
                        market=market,
                        direction=direction,
                        size=float(imm.get("size") or sizing["size"]),
                        entry_ts=now_ts,
                        entry_fill=float(imm.get("level") or boundary),
                        stop_price=float(imm["stopLevel"]) if imm.get("stopLevel") is not None else stop_price,
                        target_price=float(imm["limitLevel"]) if imm.get("limitLevel") is not None else target_price,
                        range_pct=rng["range_pct"],
                        notional_eur=sizing["notional_eur"],
                        risk_eur=sizing["risk_eur"],
                        journal_events=journal_events,
                        extra={"deal_id": imm_id, "deal_reference": wo_res.get("deal_reference", ""), "ig_live": True},
                        margin_eur=sizing["margin_eur"],
                    )
                    pos_created = (self.state.get("positions") or {}).get(epic)
                    if pos_created:
                        pos_created["deal_id"] = imm_id
                        pos_created["ig_live"] = True
                    rng["status"] = "done"
                    return 1
                wo_id = str(wo_res["deal_id"])
                deal_ref = str(wo_res.get("deal_reference") or "")
            else:
                wo_id = f"OSWO_{uuid.uuid4().hex[:8].upper()}"

            order_obj = {
                "deal_id": wo_id,
                **({"deal_reference": deal_ref} if deal_ref else {}),
                "ig_live": bool(live_ig),
                "strategy_mode": rng_mode,
                "epic": epic,
                "name": market["name"],
                "day_key": rng["day_key"],
                "range_bar_ts": int(rng["bar_ts"]),
                "active_from": int(rng.get("active_from", rng.get("bar_end_ts", int(rng["bar_ts"]) + tf_h * HOUR_MS))),
                "expires_at": int(rng["expires_at"]),
                "tf_hours": int(rng.get("tf_hours", tf_h) or tf_h),
                "side": side,
                "direction": direction,
                "boundary": boundary,
                "size": sizing["size"],
                "stop": stop_price,
                **({"target": target_price} if target_price is not None else {}),
                "range_pct": rng["range_pct"],
                "notional_eur": sizing["notional_eur"],
                "margin_eur": sizing["margin_eur"],
                "risk_eur": sizing["risk_eur"],
                "placed_at": now_ts,
            }
            self.state.setdefault("working_orders", {})[wo_key] = order_obj
            self.state.setdefault("counters", {})["orders_placed"] = int(self.state["counters"].get("orders_placed", 0) or 0) + 1
            placed += 1
            journal_events.append({
                "kind": "order_placed",
                "ts": now_ts,
                "epic": epic,
                "name": market["name"],
                "direction": direction,
                "boundary": boundary,
                "stop": stop_price,
                **({"target": target_price} if target_price is not None else {}),
                "size": sizing["size"],
                "deal_id": wo_id,
                "ig_live": bool(live_ig),
            })

        if placed == 0:
            rng["status"] = "done"
            self.state.setdefault("counters", {})["skipped"] = int(self.state["counters"].get("skipped", 0) or 0) + 1
        return placed

    def _is_daily_loss_locked(self, epic: str, day_key: str) -> bool:
        """True se lo strumento ha già raggiunto il limite giornaliero di operazioni in perdita."""
        max_losses = int((self.config.get("strategy") or {}).get("max_losses_per_day_per_market", 0) or 0)
        if max_losses <= 0:
            return False
        day_obj = self.state.get("day") or {}
        if day_obj.get("key") != day_key:
            return False
        losses = int((day_obj.get("losses_by_epic") or {}).get(epic, 0) or 0)
        return losses >= max_losses

    def roll_day_if_needed(self, day_key: str) -> bool:
        """
        Aggiorna il giorno corrente ed elimina da state['ranges'] i range di giorni precedenti.
        Restituisce True se lo stato è stato modificato.
        """
        changed = False
        if (self.state.get("day") or {}).get("key") != day_key:
            self.state["day"] = {"key": day_key, "pnl_eur": 0.0, "losses_by_epic": {}}
            changed = True
        ranges_map = self.state.get("ranges")
        if isinstance(ranges_map, dict) and ranges_map:
            stale_epics = [ep for ep, r in ranges_map.items() if (r or {}).get("day_key") != day_key]
            for ep in stale_epics:
                ranges_map.pop(ep, None)
                changed = True
        return changed

    def on_h1_trailing_close(
        self,
        epic: str,
        bar_h1: dict,
        now_ts: int,
        bid_live: float | None = None,
        offer_live: float | None = None,
        fx_to_eur_override: float = None,
    ) -> list[dict]:
        """
        Aggiorna TRAIL_0.5 (o chiusura EOD) alla chiusura di OGNI candela H1 (1h) quando c'e' una
        posizione aperta e trail_timeframe_hours == 1, anche su strumenti B1 in H2.
        """
        journal_events: list[dict] = []
        if self.strategy_mode() == "D1":
            return journal_events
        market = self._market_map(include_disabled=False).get(epic)
        if not market:
            return journal_events
        trail_tf = int((self.config.get("strategy") or {}).get("trail_timeframe_hours", 1) or 1)
        if trail_tf != 1:
            return journal_events
        pos = (self.state.get("positions") or {}).get(epic)
        if not pos:
            return journal_events

        now_day_key, now_hour = rome_parts(now_ts)
        self.roll_day_if_needed(now_day_key)
        if self._pending_for_epic(epic):
            self._cancel_pending_for_epic(epic, "position_open", journal_events, now_ts)

        pos_day, _ = rome_parts(pos["entry_ts"])
        respect_eod = bool((self.config.get("strategy") or {}).get("respect_eod", True))
        if respect_eod and (now_hour >= int(market.get("eod_hour_rome", 17)) or pos_day != now_day_key):
            exit_px = (
                (bid_live if bid_live else float(bar_h1["close"]))
                if pos["direction"] == "LONG"
                else (offer_live if offer_live else float(bar_h1["close"]))
            )
            self._close_or_ig_close(market, pos, now_ts, exit_px, "time", journal_events, fx_to_eur_override=fx_to_eur_override)
            return journal_events

        h1_bar = {
            "ts": int(bar_h1["ts"]),
            "end_ts": int(bar_h1.get("end_ts") or (int(bar_h1["ts"]) + HOUR_MS)),
            "tf_hours": 1,
            "open": float(bar_h1["open"]),
            "high": float(bar_h1["high"]),
            "low": float(bar_h1["low"]),
            "close": float(bar_h1["close"]),
        }
        self._apply_trailing_with_ig(market, pos, h1_bar, bid_live=bid_live, offer_live=offer_live, journal_events=journal_events)
        return journal_events

    def on_hour_bar_closed(
        self,
        epic: str,
        bar: dict,
        now_ts: int,
        bid_live: float | None = None,
        offer_live: float | None = None,
        fx_to_eur_override: float = None,
        external_open_epics: set = None,
    ) -> list[dict]:
        """
        Elabora la chiusura di una barra (H1 o H2) per lo strumento (Simulazione Live stile Ombra).
        Aggiorna trailing (se non gia' gestito su H1) sulle posizioni aperte o arma il nuovo range B1.
        """
        journal_events: list[dict] = []
        if self.strategy_mode() == "D1":
            return journal_events
        market = self._market_map(include_disabled=False).get(epic)
        if not market:
            return journal_events

        bar_ts = int(bar["ts"])
        last_proc = self.state.get("last_processed_ts", {}).get(epic)
        if last_proc is not None and bar_ts <= int(last_proc):
            return journal_events
        self.state.setdefault("last_processed_ts", {})[epic] = bar_ts

        day_key, hour_rome = rome_parts(bar_ts)
        now_day_key, now_hour = rome_parts(now_ts)
        self.roll_day_if_needed(now_day_key)

        # Se c'e' una posizione aperta su questo epic, gestisci solo trailing / EOD (max 1 per strumento)
        pos = (self.state.get("positions") or {}).get(epic)
        if pos:
            if self._pending_for_epic(epic):
                self._cancel_pending_for_epic(epic, "position_open", journal_events, now_ts)
            if self.config.get("strategy", {}).get("respect_eod", True) and now_hour >= int(market.get("eod_hour_rome", 17)):
                exit_px = (
                    (bid_live if bid_live else float(bar["close"]))
                    if pos["direction"] == "LONG"
                    else (offer_live if offer_live else float(bar["close"]))
                )
                self._close_or_ig_close(market, pos, now_ts, exit_px, "time", journal_events, fx_to_eur_override=fx_to_eur_override)
            else:
                trail_tf = int((self.config.get("strategy") or {}).get("trail_timeframe_hours", 1) or 1)
                if trail_tf != 1 or int(bar.get("tf_hours") or 1) <= 1:
                    self._apply_trailing_with_ig(
                        market, pos, bar, bid_live=bid_live, offer_live=offer_live, journal_events=journal_events
                    )
            return journal_events

        # Pulisci eventuali working orders di finestre precedenti scadute
        if self._pending_for_epic(epic):
            self._cancel_pending_for_epic(epic, "new_bar_window", journal_events, now_ts)

        if external_open_epics and epic in external_open_epics:
            self.state.setdefault("counters", {})["skipped"] = int(self.state["counters"].get("skipped", 0) or 0) + 1
            journal_events.append({"kind": "skip", "ts": now_ts, "epic": epic, "name": market["name"], "reason": "external_position_present"})
            return journal_events

        if not is_hourly_range_hour(market, hour_rome):
            return journal_events

        if self._is_daily_loss_locked(epic, day_key):
            tf_h_l = int(bar.get("tf_hours") or market_timeframe_hours(market))
            bar_span_l = tf_h_l * HOUR_MS
            bar_end_l = int(bar.get("end_ts") or (bar_ts + bar_span_l))
            self.state.setdefault("ranges", {})[epic] = {
                "day_key": day_key,
                "bar_ts": bar_ts,
                "bar_end_ts": bar_end_l,
                "tf_hours": tf_h_l,
                "high": float(bar["high"]),
                "low": float(bar["low"]),
                "range_pct": 0.0,
                "status": "daily_limit",
                "expires_at": bar_end_l + bar_span_l,
            }
            self.state.setdefault("counters", {})["skipped"] = int(self.state["counters"].get("skipped", 0) or 0) + 1
            journal_events.append({"kind": "skip", "ts": now_ts, "epic": epic, "name": market["name"], "reason": "max_losses_day"})
            return journal_events

        # Forma range B1 sulla barra chiusa (H1 o H2)
        high_v = float(bar["high"])
        low_v = float(bar["low"])
        close_v = float(bar["close"])
        width = high_v - low_v
        range_pct = (width / close_v) * 100.0 if close_v > 0 else 0.0

        tf_h = int(bar.get("tf_hours") or market_timeframe_hours(market))
        bar_span_ms = tf_h * HOUR_MS
        bar_end = int(bar.get("end_ts") or (bar_ts + bar_span_ms))
        max_delay_ms = int(self.config.get("strategy", {}).get("fresh_window_max_delay_min", 10) or 10) * 60_000
        fresh = (now_ts >= bar_end - bar_span_ms) and ((now_ts - bar_end) <= max_delay_ms)

        if width <= 0:
            status = "ambiguous"
        elif not fresh:
            status = "missed"
        else:
            status = "waiting"

        rng = {
            "day_key": day_key,
            "bar_ts": bar_ts,
            "bar_end_ts": bar_end,
            "tf_hours": tf_h,
            "high": high_v,
            "low": low_v,
            "range_pct": round(range_pct, 4),
            "status": status,
            "expires_at": bar_end + bar_span_ms,
        }
        self.state.setdefault("ranges", {})[epic] = rng
        self.state.setdefault("counters", {})["ranges"] = int(self.state["counters"].get("ranges", 0) or 0) + 1
        journal_events.append({"kind": "range", "ts": now_ts, "epic": epic, "name": market["name"], **rng})

        if status == "waiting":
            self._arm_working_orders_for_range(
                market, rng, now_ts, journal_events,
                bid_live=bid_live, offer_live=offer_live, fx_to_eur_override=fx_to_eur_override,
            )
        elif status == "missed":
            journal_events.append({"kind": "skip", "ts": now_ts, "epic": epic, "name": market["name"], "reason": "range_too_old_on_start"})

        return journal_events

    def on_daily_session_ready(
        self,
        epic: str,
        daily_bars: list[dict],
        open_today: float,
        now_ts: int,
        bid_live: float | None = None,
        offer_live: float | None = None,
        fx_to_eur_override: float = None,
        external_open_epics: set = None,
        intraday_crossed: bool = False,
    ) -> list[dict]:
        """
        Modalità Daily (D1 Zero-H1): alla prima quotazione valida di sessione (Open 00:00-00:02 Rome)
        calcola i trigger simmetrici su B1 completata (skip Inside Day):
          BUY STOP  = Open(Oggi) + 0.45 * W(B1)
          SELL STOP = Open(Oggi) - 0.45 * W(B1)
          SL = 1.00 * W(B1), TP = 2.00R.
        """
        journal_events: list[dict] = []
        if self.strategy_mode() != "D1" or not self.config.get("enabled", False):
            return journal_events
        market = self._market_map(include_disabled=False).get(epic)
        if not market or not (open_today and float(open_today) > 0):
            return journal_events

        day_key, hour_rome = rome_parts(now_ts)
        self.roll_day_if_needed(day_key)
        wk = datetime.date.fromisoformat(day_key).weekday()
        if wk >= 5:
            return journal_events

        strat = self.config.get("strategy", {})
        eod_h = int(strat.get("eod_hour_rome", market.get("eod_hour_rome", 22)) or 22)
        respect_eod = bool(strat.get("respect_eod", True))
        if respect_eod and hour_rome >= eod_h:
            return journal_events

        existing_rng = (self.state.get("ranges") or {}).get(epic)
        if existing_rng and existing_rng.get("day_key") == day_key:
            return journal_events

        completed = [
            b for b in (daily_bars or [])
            if isinstance(b, dict) and str(b.get("day_key") or "") < day_key and b.get("high") is not None and b.get("low") is not None
        ]
        completed.sort(key=lambda b: str(b.get("day_key") or ""))
        if len(completed) < 2:
            return journal_events

        b2 = completed[-2]
        b1 = completed[-1]
        b1_hi = float(b1["high"])
        b1_lo = float(b1["low"])
        b2_hi = float(b2["high"])
        b2_lo = float(b2["low"])
        w = max(0.0, b1_hi - b1_lo)
        skip_inside = bool(strat.get("skip_inside", True))
        is_inside = bool(skip_inside and (b1_hi <= b2_hi and b1_lo >= b2_lo))

        dec = int(market.get("decimali", 2) or 2)
        k_open = float(strat.get("k_open_mult", 0.45) or 0.45)
        stop_mult = float(strat.get("stop_range_mult", 1.0) or 1.0)
        trig_long = round(float(open_today) + k_open * w, dec)
        trig_short = round(float(open_today) - k_open * w, dec)
        stop_dist = round(stop_mult * w, dec)
        y_i, m_i, d_i = map(int, day_key.split("-"))
        eod_ts = int(datetime.datetime(y_i, m_i, d_i, eod_h, 0, tzinfo=_TZ_ROME).timestamp() * 1000)

        rng = {
            "day_key": day_key,
            "bar_ts": int(b1.get("ts") or now_ts),
            "bar_end_ts": int(now_ts),
            "active_from": int(now_ts),
            "expires_at": eod_ts,
            "tf_hours": 24,
            "strategy_mode": "D1",
            "b1_day": b1.get("day_key"),
            "b2_day": b2.get("day_key"),
            "high": b1_hi,
            "low": b1_lo,
            "open_today": round(float(open_today), dec),
            "trig_long": trig_long,
            "trig_short": trig_short,
            "stop_distance": stop_dist,
            "is_inside": is_inside,
            "range_pct": round((w / float(b1["close"])) * 100.0, 4) if float(b1.get("close", 0) or 0) > 0 else 0.0,
            "status": "waiting" if (w > 0 and not is_inside) else ("skipped_inside" if is_inside else "ambiguous"),
        }
        self.state.setdefault("ranges", {})[epic] = rng
        self.state.setdefault("counters", {})["ranges"] = int(self.state["counters"].get("ranges", 0) or 0) + 1

        if is_inside:
            self.state.setdefault("counters", {})["skipped"] = int(self.state["counters"].get("skipped", 0) or 0) + 1
            journal_events.append({
                "kind": "skip",
                "ts": now_ts,
                "epic": epic,
                "name": market["name"],
                "day_key": day_key,
                "reason": "inside_day",
            })
            return journal_events

        if w <= 0:
            self.state.setdefault("counters", {})["skipped"] = int(self.state["counters"].get("skipped", 0) or 0) + 1
            journal_events.append({
                "kind": "skip",
                "ts": now_ts,
                "epic": epic,
                "name": market["name"],
                "day_key": day_key,
                "reason": "zero_width",
            })
            return journal_events

        if intraday_crossed:
            rng["status"] = "missed_intraday"
            self.state.setdefault("counters", {})["skipped"] = int(self.state["counters"].get("skipped", 0) or 0) + 1
            journal_events.append({
                "kind": "skip",
                "ts": now_ts,
                "epic": epic,
                "name": market["name"],
                "day_key": day_key,
                "reason": "d1_intraday_already_broken",
            })
            return journal_events

        if epic in (self.state.get("positions") or {}):
            rng["status"] = "skipped_in_position"
            journal_events.append({
                "kind": "skip",
                "ts": now_ts,
                "epic": epic,
                "name": market["name"],
                "day_key": day_key,
                "reason": "position_already_open",
            })
            return journal_events

        if external_open_epics and epic in external_open_epics:
            rng["status"] = "external_position"
            self.state.setdefault("counters", {})["skipped"] = int(self.state["counters"].get("skipped", 0) or 0) + 1
            journal_events.append({
                "kind": "skip",
                "ts": now_ts,
                "epic": epic,
                "name": market["name"],
                "day_key": day_key,
                "reason": "external_position_present",
            })
            return journal_events

        if self._pending_for_epic(epic):
            self._cancel_pending_for_epic(epic, "new_daily_session", journal_events, now_ts)

        journal_events.append({
            "kind": "range",
            "ts": now_ts,
            "epic": epic,
            "name": market["name"],
            "day_key": day_key,
            "strategy_mode": "D1",
            "high": trig_long,
            "low": trig_short,
            "open_today": rng["open_today"],
            "w": round(w, dec),
            "range_pct": rng["range_pct"],
        })
        self._arm_working_orders_for_range(
            market=market,
            rng=rng,
            now_ts=now_ts,
            journal_events=journal_events,
            bid_live=bid_live,
            offer_live=offer_live,
            fx_to_eur_override=fx_to_eur_override,
        )
        return journal_events

    def _handle_d1_position_eod_or_overnight(
        self,
        market: dict,
        pos: dict,
        bid: float,
        offer: float,
        now_ts: int,
        day_key: str,
        hour_rome: int,
        journal_events: list,
        fx_to_eur_override: float = None,
    ) -> list[dict]:
        """
        Gestione posizione OneShot Daily (D1):
        - Controlla sempre SL/TP tick-by-tick (o demandato a reconcile IG se LIVE_IG).
        - A EOD (>= 22:00 Rome):
          * Venerdi': chiude sempre (no weekend).
          * Lun-Gio giorno ingresso (Day 1): se Open R >= 0.50R sposta SL a BE (+0.05R) su IG/Sim
            e mantiene overnight; se < 0.50R chiude EOD.
          * Lun-Gio giorni successivi (Day 2+ con overnight BE attivo): lascia correre fino a TP 2.0R,
            BE Stop o Venerdi' 22:00.
        """
        if pos.get("_last_day_key") != day_key:
            if pos.get("_last_day_key"):
                pos["days_held"] = int(pos.get("days_held", 1) or 1) + 1
            pos["_last_day_key"] = day_key

        dir_sgn = 1 if pos["direction"] == "LONG" else -1
        if self.is_live_ig() and pos.get("ig_live"):
            if pos["direction"] == "LONG":
                if float(bid) <= float(pos["stop"]) or (pos.get("target") is not None and float(bid) >= float(pos["target"])):
                    self.ig_executor.request_immediate_reconcile()
                    return journal_events
            else:
                if float(offer) >= float(pos["stop"]) or (pos.get("target") is not None and float(offer) <= float(pos["target"])):
                    self.ig_executor.request_immediate_reconcile()
                    return journal_events
        else:
            if pos["direction"] == "LONG":
                if float(bid) <= float(pos["stop"]):
                    self._close_position(market, pos, now_ts, float(pos["stop"]), "stop", journal_events, fx_to_eur_override=fx_to_eur_override)
                    return journal_events
                if pos.get("target") is not None and float(bid) >= float(pos["target"]):
                    self._close_position(market, pos, now_ts, float(pos["target"]), "target", journal_events, fx_to_eur_override=fx_to_eur_override)
                    return journal_events
            else:
                if float(offer) >= float(pos["stop"]):
                    self._close_position(market, pos, now_ts, float(pos["stop"]), "stop", journal_events, fx_to_eur_override=fx_to_eur_override)
                    return journal_events
                if pos.get("target") is not None and float(offer) <= float(pos["target"]):
                    self._close_position(market, pos, now_ts, float(pos["target"]), "target", journal_events, fx_to_eur_override=fx_to_eur_override)
                    return journal_events

        strat = self.config.get("strategy", {})
        respect_eod = bool(strat.get("respect_eod", True))
        eod_h = int(strat.get("eod_hour_rome", market.get("eod_hour_rome", 22)) or 22)
        close_friday = bool(strat.get("close_friday_eod", True))
        pos_day = pos.get("entry_day_key") or rome_parts(pos["entry_ts"])[0]
        wk = datetime.date.fromisoformat(day_key).weekday()
        exit_px = float(bid) if dir_sgn == 1 else float(offer)

        if pos_day != day_key:
            if not pos.get("overnight_be_active"):
                self._close_or_ig_close(market, pos, now_ts, exit_px, "time", journal_events, fx_to_eur_override=fx_to_eur_override)
                return journal_events
            if respect_eod and close_friday and wk == 4 and hour_rome >= eod_h:
                self._close_or_ig_close(market, pos, now_ts, exit_px, "time_friday", journal_events, fx_to_eur_override=fx_to_eur_override)
            return journal_events

        if not (respect_eod and hour_rome >= eod_h):
            return journal_events

        if close_friday and wk == 4:
            self._close_or_ig_close(market, pos, now_ts, exit_px, "time_friday", journal_events, fx_to_eur_override=fx_to_eur_override)
            return journal_events

        if pos.get("overnight_be_active"):
            return journal_events

        risk_pts = float(pos.get("risk_pts") or abs(float(pos["entry_fill"]) - float(pos.get("initial_stop", pos["stop"]))) or 0.0)
        open_r = (dir_sgn * (exit_px - float(pos["entry_fill"])) / risk_pts) if risk_pts > 0 else -1.0
        ov_min_r = float(strat.get("overnight_min_r", 0.50) or 0.50)
        if open_r < ov_min_r:
            self._close_or_ig_close(market, pos, now_ts, exit_px, "time", journal_events, fx_to_eur_override=fx_to_eur_override)
            return journal_events

        lock_r = float(strat.get("overnight_be_lock_r", 0.05) or 0.05)
        dec = int(market.get("decimali", 2) or 2)
        cand_stop = round(float(pos["entry_fill"]) + dir_sgn * lock_r * risk_pts, dec)
        cur_stop = float(pos["stop"])
        new_stop = max(cur_stop, cand_stop) if dir_sgn == 1 else min(cur_stop, cand_stop)

        if self.is_live_ig() and pos.get("ig_live"):
            if (int(now_ts) - int(pos.get("_last_be_try_ts", 0) or 0)) < 3000:
                return journal_events
            pos["_last_be_try_ts"] = int(now_ts)
            res_up = self.ig_executor.update_position_stop(market, pos, new_stop)
            if res_up == "not_found":
                return journal_events
            if res_up != "ok":
                dt_now = datetime.datetime.fromtimestamp(float(now_ts) / 1000.0, tz=datetime.timezone.utc).astimezone(_TZ_ROME)
                if dt_now.minute >= 40:
                    self._close_or_ig_close(market, pos, now_ts, exit_px, "time_be_fallback", journal_events, fx_to_eur_override=fx_to_eur_override)
                return journal_events

        old_stop = cur_stop
        pos["stop"] = new_stop
        pos["trail_active"] = True
        pos["overnight_be_active"] = True
        pos["overnight_eval_day"] = day_key
        journal_events.append({
            "kind": "trail_update",
            "ts": int(now_ts),
            "epic": market["epic"],
            "name": market["name"],
            "old_stop": old_stop,
            "new_stop": new_stop,
            "reason": "d1_overnight_be",
        })
        return journal_events

    def on_live_tick(
        self,
        epic: str,
        bid: float,
        offer: float,
        now_ts: int,
        fx_to_eur_override: float = None,
    ) -> list[dict]:
        """
        Valuta i tick live BID/OFFER in Simulazione Live stile Ombra:
        - chiusura forzata a EOD;
        - SL / TP live sulle posizioni simulate aperte;
        - fill simulato sui working order STOP OCO e cancellazione immediata del lato opposto.
        """
        journal_events: list[dict] = []
        market = self._market_map(include_disabled=False).get(epic)
        if not market or not (bid > 0 and offer > 0):
            return journal_events

        self.state.setdefault("quotes", {})[epic] = {"bid": float(bid), "ask": float(offer), "at": int(now_ts)}
        day_key, hour_rome = rome_parts(now_ts)
        self.roll_day_if_needed(day_key)

        respect_eod = bool(self.config.get("strategy", {}).get("respect_eod", True))
        eod_h = int(market.get("eod_hour_rome", 17))
        pos = (self.state.get("positions") or {}).get(epic)

        # 1. Gestione posizione simulata aperta (MFE tick-by-tick, EOD, Stop, Target)
        if pos:
            if self._pending_for_epic(epic):
                self._cancel_pending_for_epic(epic, "position_open", journal_events, now_ts)

            dir_sgn_t = 1 if pos["direction"] == "LONG" else -1
            fav_t = float(bid) if dir_sgn_t == 1 else float(offer)
            fdist_t = (fav_t - float(pos["entry_fill"])) * dir_sgn_t
            if fdist_t > float(pos.get("live_mfe", 0.0) or 0.0):
                pos["live_mfe"] = fdist_t
            pos["live_mfe_tracked"] = True

            pos_day, _ = rome_parts(pos["entry_ts"])
            pos_mode = normalize_strategy_mode(pos.get("strategy_mode") or self.strategy_mode())
            if pos_mode == "D1":
                return self._handle_d1_position_eod_or_overnight(
                    market=market,
                    pos=pos,
                    bid=bid,
                    offer=offer,
                    now_ts=now_ts,
                    day_key=day_key,
                    hour_rome=hour_rome,
                    journal_events=journal_events,
                    fx_to_eur_override=fx_to_eur_override,
                )

            if respect_eod and (hour_rome >= eod_h or pos_day != day_key):
                exit_px = float(bid) if pos["direction"] == "LONG" else float(offer)
                self._close_or_ig_close(market, pos, now_ts, exit_px, "time", journal_events, fx_to_eur_override=fx_to_eur_override)
                return journal_events

            if self.is_live_ig() and pos.get("ig_live"):
                if pos["direction"] == "LONG":
                    if float(bid) <= float(pos["stop"]) or (pos.get("target") is not None and float(bid) >= float(pos["target"])):
                        self.ig_executor.request_immediate_reconcile()
                else:
                    if float(offer) >= float(pos["stop"]) or (pos.get("target") is not None and float(offer) <= float(pos["target"])):
                        self.ig_executor.request_immediate_reconcile()
                return journal_events

            if pos["direction"] == "LONG":
                if float(bid) <= float(pos["stop"]):
                    self._close_position(market, pos, now_ts, float(pos["stop"]), "stop", journal_events, fx_to_eur_override=fx_to_eur_override)
                elif pos.get("target") is not None and float(bid) >= float(pos["target"]):
                    self._close_position(market, pos, now_ts, float(pos["target"]), "target", journal_events, fx_to_eur_override=fx_to_eur_override)
            else:
                if float(offer) >= float(pos["stop"]):
                    self._close_position(market, pos, now_ts, float(pos["stop"]), "stop", journal_events, fx_to_eur_override=fx_to_eur_override)
                elif pos.get("target") is not None and float(offer) <= float(pos["target"]):
                    self._close_position(market, pos, now_ts, float(pos["target"]), "target", journal_events, fx_to_eur_override=fx_to_eur_override)
            return journal_events

        # 2. Nessuna posizione aperta: verifica EOD, scadenza finestra, o fill Working Order OCO
        pending = self._pending_for_epic(epic)
        rng = (self.state.get("ranges") or {}).get(epic)
        if respect_eod and hour_rome >= eod_h:
            if pending:
                self._cancel_pending_for_epic(epic, "eod_session_end", journal_events, now_ts)
            if rng and rng.get("status") == "waiting":
                rng["status"] = "done"
            return journal_events

        if not pending:
            return journal_events

        tf_h = market_timeframe_hours(market)
        if rng and rng.get("status") == "waiting":
            rng_span_ms = int(rng.get("tf_hours") or tf_h) * HOUR_MS
            default_end = int(rng.get("bar_end_ts") or (int(rng["bar_ts"]) + rng_span_ms))
            expires_at = int(rng.get("expires_at", default_end + rng_span_ms))
            if now_ts >= expires_at:
                self._cancel_pending_for_epic(epic, "window_expired", journal_events, now_ts)
                rng["status"] = "done"
                journal_events.append({"kind": "range_expired", "ts": now_ts, "epic": epic, "name": market["name"], "day_key": day_key})
                return journal_events

        # In modalità LIVE_IG gli ordini STOP sono già su IG: non simulare fill locali ma forza riconciliazione immediata al touch
        if self.is_live_ig() and any(o.get("ig_live") for _, o in pending):
            for _, order in pending:
                ord_span_ms = int(order.get("tf_hours") or tf_h) * HOUR_MS
                active_from = int(order.get("active_from") or (int(order["range_bar_ts"]) + ord_span_ms))
                if now_ts < active_from:
                    continue
                if (order["direction"] == "LONG" and float(offer) >= float(order["boundary"])) or (
                    order["direction"] == "SHORT" and float(bid) <= float(order["boundary"])
                ):
                    self.ig_executor.request_immediate_reconcile()
                    break
            return journal_events

        # Ricontrolla trigger su BUY STOP (offer >= H) o SELL STOP (bid <= L) in OMBRA_SIM
        triggered: list[tuple[str, dict, float]] = []
        for wo_key, order in pending:
            ord_span_ms = int(order.get("tf_hours") or tf_h) * HOUR_MS
            active_from = int(order.get("active_from") or (int(order["range_bar_ts"]) + ord_span_ms))
            if now_ts < active_from:
                continue
            if order["direction"] == "LONG" and float(offer) >= float(order["boundary"]):
                triggered.append((wo_key, order, float(order["boundary"])))
            elif order["direction"] == "SHORT" and float(bid) <= float(order["boundary"]):
                triggered.append((wo_key, order, float(order["boundary"])))

        if not triggered:
            return journal_events

        # Se entrambi i lati scattano nello stesso tick anomalo -> ambiguo, annulla tutto senza entrare
        if len(triggered) > 1:
            self._cancel_pending_for_epic(epic, "ambiguous_both_sides_hit", journal_events, now_ts)
            if rng:
                rng["status"] = "ambiguous"
            journal_events.append({"kind": "ambiguous", "ts": now_ts, "epic": epic, "name": market["name"], "day_key": day_key})
            return journal_events

        match_key, order, fill_px = triggered[0]
        # OCO: cancella prima il lato opposto e rimuovi l'ordine eseguito
        for key, other in list(pending):
            self.state.get("working_orders", {}).pop(key, None)
            if key != match_key:
                journal_events.append({
                    "kind": "order_cancelled",
                    "ts": now_ts,
                    "epic": epic,
                    "name": other.get("name"),
                    "direction": other.get("direction"),
                    "boundary": other.get("boundary"),
                    "deal_id": other.get("deal_id"),
                    "reason": "oco_opposite_filled",
                })

        if self._is_daily_loss_locked(epic, day_key):
            if rng:
                rng["status"] = "daily_limit"
            self.state.setdefault("counters", {})["skipped"] = int(self.state["counters"].get("skipped", 0) or 0) + 1
            journal_events.append({
                "kind": "skip",
                "ts": now_ts,
                "epic": epic,
                "name": market["name"],
                "direction": order["direction"],
                "boundary": order["boundary"],
                "reason": "max_losses_day",
            })
            return journal_events

        equity = equity_eur(self.state) if self.config.get("compound", True) else float(self.state.get("capital_eur", 15000.0))
        order_margin = order.get("margin_eur")
        if order_margin is None:
            m_pct = float(market.get("margin_pct", 5.0) or 5.0)
            order_margin = float(order.get("notional_eur", 0.0) or 0.0) * (m_pct / 100.0)
        ok_risk, risk_reason = self._can_add_direction(order["direction"], float(order_margin), equity)
        if not ok_risk:
            if rng:
                rng["status"] = "done"
            self.state.setdefault("counters", {})["skipped"] = int(self.state["counters"].get("skipped", 0) or 0) + 1
            journal_events.append({
                "kind": "skip",
                "ts": now_ts,
                "epic": epic,
                "name": market["name"],
                "direction": order["direction"],
                "boundary": order["boundary"],
                "reason": risk_reason,
            })
            return journal_events

        self._open_position(
            market=market,
            direction=order["direction"],
            size=order["size"],
            entry_ts=now_ts,
            entry_fill=fill_px,
            stop_price=order["stop"],
            target_price=order.get("target"),
            range_pct=order["range_pct"],
            notional_eur=order["notional_eur"],
            risk_eur=order["risk_eur"],
            journal_events=journal_events,
            extra={"quote_bid": float(bid), "quote_offer": float(offer)},
            margin_eur=float(order_margin),
        )
        if rng:
            rng["status"] = "done"
        return journal_events


def run_backtest_oneshot_daily(
    candles_by_epic: dict[str, list[dict]],
    config: dict = None,
    fx_rates: dict[str, float] = None,
    daily_history_by_epic: dict[str, list[dict]] = None,
) -> dict:
    """
    Backtest cronologico per OneShot Daily (D1 Zero-H1) su candele H1 reali (o fallback DAY):
    - Skip Inside Day su B1 vs B2;
    - Trigger Open(Oggi) +/- 0.45 * W(B1), 1 ingresso/giorno/strumento (ambigui sullo stesso tick/barra H1 saltati);
    - SL = 1.00 * W(B1), TP = 2.00R;
    - A EOD 22:00 Day 1: Venerdi' o Open < +0.50R chiude EOD; Lun-Gio >= +0.50R mette SL a BE (+0.05R) e tiene overnight.
    """
    cfg = merge_oneshot_config(config)
    cfg["strategy_mode"] = "D1"
    cap = float(cfg.get("capital_eur", 15000.0) or 15000.0)
    state = {
        "mode": "BACKTEST",
        "config": cfg,
        "capital_eur": cap,
        "realised_pnl_eur": 0.0,
        "peak_equity_eur": cap,
        "day": {"key": "", "pnl_eur": 0.0, "losses_by_epic": {}},
        "ranges": {},
        "working_orders": {},
        "positions": {},
        "closed": [],
        "last_processed_ts": {},
        "quotes": {},
        "counters": {"cycles": 0, "ranges": 0, "orders_placed": 0, "triggers": 0, "trades": 0, "skipped": 0, "errors": 0},
    }
    eng = OneShotEngine(state, cfg)
    market_map = {m["epic"]: m for m in cfg.get("markets", []) if m.get("enabled", True)}

    strat = cfg.get("strategy", {})
    k_open = float(strat.get("k_open_mult", 0.45) or 0.45)
    stop_mult = float(strat.get("stop_range_mult", 1.0) or 1.0)
    target_r = float(strat.get("target_r", 2.0) or 2.0)
    skip_inside = bool(strat.get("skip_inside", True))
    ov_min_r = float(strat.get("overnight_min_r", 0.50) or 0.50)
    be_lock_r = float(strat.get("overnight_be_lock_r", 0.05) or 0.05)
    close_fri = bool(strat.get("close_friday_eod", True))
    eod_h = int(strat.get("eod_hour_rome", 22) or 22)

    all_daily: dict[str, dict[str, dict]] = {ep: {} for ep in market_map}
    timeline: list[tuple[int, str, int, str, dict, bool]] = []

    for ep, d_list in (daily_history_by_epic or {}).items():
        if ep not in market_map or not d_list:
            continue
        for b in d_list:
            if not isinstance(b, dict) or b.get("high") is None or b.get("low") is None:
                continue
            dk_b = str(b.get("day_key") or b.get("ts_iso", "")[:10] or "")
            if len(dk_b) != 10:
                dk_b, _ = rome_parts(float(b["ts"]))
            try:
                if datetime.date.fromisoformat(dk_b).weekday() >= 5:
                    continue
            except Exception:
                continue
            hi, lo = float(b["high"]), float(b["low"])
            all_daily[ep][dk_b] = {
                "day_key": dk_b,
                "open": float(b["open"]),
                "high": hi,
                "low": lo,
                "close": float(b["close"]),
                "w": max(0.0, hi - lo),
            }

    by_day_h1: dict[str, dict[str, list[dict]]] = {ep: {} for ep in market_map}
    for ep, c_list in (candles_by_epic or {}).items():
        if ep not in market_map or not c_list:
            continue
        dedup: dict[int, dict] = {}
        day_only_bars: list[dict] = []
        has_h1 = any(int(b.get("tf_hours") or 1) == 1 and str(b.get("timeframe", "")).upper() != "DAY" for b in c_list if isinstance(b, dict))
        for b in c_list:
            if not isinstance(b, dict) or b.get("ts") is None:
                continue
            if int(b.get("tf_hours") or 1) >= 24:
                day_only_bars.append(b)
                continue
            dedup[int(b["ts"])] = {
                "ts": int(b["ts"]),
                "open": float(b["open"]),
                "high": float(b["high"]),
                "low": float(b["low"]),
                "close": float(b["close"]),
            }
        if has_h1 and dedup:
            for ts_k in sorted(dedup.keys()):
                b = dedup[ts_k]
                dk, hr = rome_parts(ts_k)
                if datetime.date.fromisoformat(dk).weekday() >= 5:
                    continue
                by_day_h1[ep].setdefault(dk, []).append(b)
                timeline.append((ts_k, dk, hr, ep, b, False))
            for dk, hbs in by_day_h1[ep].items():
                if len(hbs) >= 4:
                    hi = max(x["high"] for x in hbs)
                    lo = min(x["low"] for x in hbs)
                    all_daily[ep][dk] = {
                        "day_key": dk,
                        "open": float(hbs[0]["open"]),
                        "high": hi,
                        "low": lo,
                        "close": float(hbs[-1]["close"]),
                        "w": max(0.0, hi - lo),
                    }
        else:
            src_d = day_only_bars or list(dedup.values())
            for b in src_d:
                ts_k = int(b["ts"])
                dk, _ = rome_parts(ts_k)
                if datetime.date.fromisoformat(dk).weekday() >= 5:
                    continue
                hi, lo = float(b["high"]), float(b["low"])
                all_daily[ep][dk] = {
                    "day_key": dk,
                    "open": float(b["open"]),
                    "high": hi,
                    "low": lo,
                    "close": float(b["close"]),
                    "w": max(0.0, hi - lo),
                }
                timeline.append((ts_k, dk, 22, ep, b, True))

    timeline.sort(key=lambda item: (item[0], item[3]))
    last_bar_by_day: dict[tuple[str, str], int] = {}
    for ts_k, dk, _, ep, _, _ in timeline:
        last_bar_by_day[(ep, dk)] = ts_k

    daily_seq: dict[str, list[dict]] = {}
    day_idx: dict[str, dict[str, int]] = {}
    for ep, dmap in all_daily.items():
        seq = [dmap[k] for k in sorted(dmap.keys())]
        for i, d in enumerate(seq):
            d["is_inside"] = bool(i >= 1 and skip_inside and d["high"] <= seq[i - 1]["high"] and d["low"] >= seq[i - 1]["low"])
        daily_seq[ep] = seq
        day_idx[ep] = {d["day_key"]: i for i, d in enumerate(seq)}

    journal: list[dict] = []
    done_today: set[tuple[str, str]] = set()
    seen_pos_day: dict[str, str] = {}
    last_px: dict[str, float] = {}
    max_dd_eur = 0.0
    max_dd_pct = 0.0

    def _rec_dd():
        nonlocal max_dd_eur, max_dd_pct
        eq_now = equity_eur(state)
        dd_eur = eq_now - float(state["peak_equity_eur"])
        dd_pct = (dd_eur / float(state["peak_equity_eur"]) * 100.0) if state["peak_equity_eur"] > 0 else 0.0
        if dd_eur < max_dd_eur:
            max_dd_eur = dd_eur
        if dd_pct < max_dd_pct:
            max_dd_pct = dd_pct

    def _close_bt(mkt, pos_o, ts_ex, px_ex, rsn, fx_o):
        nights = max(0, int(pos_o.get("days_held", 1) or 1) - 1)
        eng._close_position(
            mkt, pos_o, ts_ex, px_ex, rsn, journal,
            apply_cost_pct=True, fx_to_eur_override=fx_o, overnight_nights=nights,
        )
        _rec_dd()

    for ts_k, dk, hr, ep, b, is_day_fb in timeline:
        market = market_map[ep]
        last_px[ep] = float(b["close"])
        fx_ovr = (fx_rates or {}).get(market.get("currency"))
        eng.roll_day_if_needed(dk)
        is_last = (last_bar_by_day.get((ep, dk)) == ts_k)
        is_eod = bool(is_day_fb or hr >= eod_h or is_last)
        wk = datetime.date.fromisoformat(dk).weekday()

        pos = state["positions"].get(ep)
        closed_this_bar = False
        if pos:
            if seen_pos_day.get(ep) != dk:
                seen_pos_day[ep] = dk
                pos["days_held"] = int(pos.get("days_held", 1) or 1) + 1
            d_sgn = 1 if pos["direction"] == "LONG" else -1
            b_hi, b_lo, b_op, b_cl = float(b["high"]), float(b["low"]), float(b["open"]), float(b["close"])
            hit_sl = (b_lo <= float(pos["stop"])) if d_sgn == 1 else (b_hi >= float(pos["stop"]))
            hit_tp = (b_hi >= float(pos["target"])) if d_sgn == 1 else (b_lo <= float(pos["target"]))
            if hit_sl:
                ex_px = min(b_op, float(pos["stop"])) if d_sgn == 1 else max(b_op, float(pos["stop"]))
                _close_bt(market, pos, ts_k, ex_px, "stop", fx_ovr)
                closed_this_bar = True
            elif hit_tp:
                ex_px = max(b_op, float(pos["target"])) if d_sgn == 1 else min(b_op, float(pos["target"]))
                _close_bt(market, pos, ts_k, ex_px, "target", fx_ovr)
                closed_this_bar = True
            elif is_eod:
                if int(pos.get("days_held", 1) or 1) == 1:
                    r_pts = float(pos.get("risk_pts") or 1.0)
                    open_r = d_sgn * (b_cl - float(pos["entry_fill"])) / r_pts
                    if (close_fri and wk == 4) or (open_r < ov_min_r):
                        rsn = "time_friday" if (close_fri and wk == 4) else "time"
                        _close_bt(market, pos, ts_k, b_cl, rsn, fx_ovr)
                        closed_this_bar = True
                    else:
                        cand = float(pos["entry_fill"]) + d_sgn * be_lock_r * r_pts
                        pos["stop"] = max(float(pos["stop"]), cand) if d_sgn == 1 else min(float(pos["stop"]), cand)
                        pos["overnight_be_active"] = True
                        pos["trail_active"] = True
                elif close_fri and wk == 4:
                    _close_bt(market, pos, ts_k, b_cl, "time_friday", fx_ovr)
                    closed_this_bar = True

        if (ep not in state["positions"]) and (not closed_this_bar) and ((ep, dk) not in done_today):
            if (not is_day_fb) and hr >= eod_h:
                continue
            seq = daily_seq.get(ep) or []
            idx = (day_idx.get(ep) or {}).get(dk)
            if idx is None or idx < 2:
                continue
            b1 = seq[idx - 1]
            cur_d = seq[idx]
            if b1.get("is_inside"):
                continue
            w = float(b1.get("w") or 0.0)
            if w <= 0:
                continue

            ch_h = float(cur_d["open"]) + k_open * w
            ch_l = float(cur_d["open"]) - k_open * w
            up = float(b["high"]) >= ch_h
            dn = float(b["low"]) <= ch_l
            if up and dn:
                done_today.add((ep, dk))
                state["counters"]["ranges"] += 1
                journal.append({"kind": "ambiguous", "ts": ts_k, "epic": ep, "name": market["name"], "day_key": dk})
                continue
            if not up and not dn:
                continue

            done_today.add((ep, dk))
            state["counters"]["ranges"] += 1
            direction = "LONG" if up else "SHORT"
            d_sgn = 1 if up else -1
            b_op = float(b["open"])
            epx = max(b_op, ch_h) if up else min(b_op, ch_l)
            sd = stop_mult * w
            slp = epx - d_sgn * sd
            tpp = epx + d_sgn * target_r * sd
            used_m = total_open_margin(state, market_map)
            eq_now = equity_eur(state) if cfg.get("compound", False) else cap
            sizing = compute_orb_size(eq_now, epx, sd, market, cfg, fx_to_eur_override=fx_ovr, used_margin_eur=used_m)
            ok_ig = sd >= float(market.get("min_stop_dist", 0.0) or 0.0)
            ok_dir, _ = eng._can_add_direction(direction, float(sizing.get("margin_eur", 0.0) or 0.0), eq_now)
            if sizing["ok"] and ok_ig and ok_dir:
                p_obj = eng._open_position(
                    market=market,
                    direction=direction,
                    size=sizing["size"],
                    entry_ts=ts_k,
                    entry_fill=epx,
                    stop_price=slp,
                    target_price=tpp,
                    range_pct=round((w / float(b1["close"])) * 100.0, 4) if float(b1["close"]) > 0 else 0.0,
                    notional_eur=sizing["notional_eur"],
                    risk_eur=sizing["risk_eur"],
                    journal_events=journal,
                    margin_eur=sizing["margin_eur"],
                )
                seen_pos_day[ep] = dk
                b_hi, b_lo, b_cl = float(b["high"]), float(b["low"]), float(b["close"])
                if (d_sgn == 1 and b_lo <= slp) or (d_sgn == -1 and b_hi >= slp):
                    _close_bt(market, p_obj, ts_k, slp, "stop", fx_ovr)
                elif (d_sgn == 1 and b_hi >= tpp) or (d_sgn == -1 and b_lo <= tpp):
                    _close_bt(market, p_obj, ts_k, tpp, "target", fx_ovr)
                elif is_eod:
                    open_r0 = d_sgn * (b_cl - epx) / float(p_obj.get("risk_pts") or sd or 1.0)
                    if (close_fri and wk == 4) or (open_r0 < ov_min_r):
                        rsn = "time_friday" if (close_fri and wk == 4) else "time"
                        _close_bt(market, p_obj, ts_k, b_cl, rsn, fx_ovr)
                    else:
                        cand = epx + d_sgn * be_lock_r * float(p_obj.get("risk_pts") or sd)
                        p_obj["stop"] = max(slp, cand) if d_sgn == 1 else min(slp, cand)
                        p_obj["overnight_be_active"] = True
                        p_obj["trail_active"] = True
            else:
                state["counters"]["skipped"] += 1

    for ep in list(state["positions"].keys()):
        pos_o = state["positions"][ep]
        market = market_map[ep]
        fx_ovr = (fx_rates or {}).get(market.get("currency"))
        _close_bt(market, pos_o, int(timeline[-1][0]) if timeline else 0, last_px.get(ep, pos_o["entry_fill"]), "end_of_data", fx_ovr)

    closed = state["closed"]
    wins = sum(1 for t in closed if float(t.get("pnl_eur", 0)) > 0)
    win_rate = round((wins / len(closed)) * 100.0, 1) if closed else 0.0
    return {
        "capital_iniziale": cap,
        "equity_finale": round(equity_eur(state), 2),
        "pnl_totale_eur": round(state["realised_pnl_eur"], 2),
        "trades": len(closed),
        "wins": wins,
        "losses": len(closed) - wins,
        "win_rate_pct": win_rate,
        "max_dd_eur": round(max_dd_eur, 2),
        "max_dd_pct": round(max_dd_pct, 2),
        "closed": closed,
        "journal": journal,
        "counters": state["counters"],
    }


def run_backtest_oneshot(
    candles_by_epic: dict[str, list[dict]],
    config: dict = None,
    fx_rates: dict[str, float] = None,
) -> dict:
    """
    Backtest cronologico multi-strumento fedele alla realtà Live su IG:
    - costruisce i range B1 nel timeframe configurato (H1 o H2) oppure Daily Zero-H1 in modalità D1;
    - simula ingresso, stop/target ed EOD su granularità H1 (evitando illusioni intra-barra H2);
    - aggiorna TRAIL_0.5 (H2) oppure EOD selettivo overnight BE (D1).
    """
    cfg = merge_oneshot_config(config)
    if normalize_strategy_mode(cfg.get("strategy_mode")) == "D1":
        return run_backtest_oneshot_daily(candles_by_epic, cfg, fx_rates=fx_rates)
    cap = float(cfg.get("capital_eur", 15000.0) or 15000.0)
    state = {
        "mode": "BACKTEST",
        "config": cfg,
        "capital_eur": cap,
        "realised_pnl_eur": 0.0,
        "peak_equity_eur": cap,
        "day": {"key": "", "pnl_eur": 0.0, "losses_by_epic": {}},
        "ranges": {},
        "working_orders": {},
        "positions": {},
        "closed": [],
        "last_processed_ts": {},
        "quotes": {},
        "counters": {"cycles": 0, "ranges": 0, "orders_placed": 0, "triggers": 0, "trades": 0, "skipped": 0, "errors": 0},
    }
    eng = OneShotEngine(state, cfg)
    market_map = {m["epic"]: m for m in cfg.get("markets", []) if m.get("enabled", True)}

    timeline = []
    h2_ranges_by_end: dict[str, dict[int, dict]] = {}
    for ep, c_list in (candles_by_epic or {}).items():
        if ep not in market_map or not c_list:
            continue
        mkt = market_map[ep]
        tf_h = market_timeframe_hours(mkt)
        has_h1_raw = any(int(b.get("tf_hours") or 1) == 1 for b in c_list)
        if tf_h > 1 and has_h1_raw:
            dedup_h1 = {}
            for b in c_list:
                if isinstance(b, dict) and b.get("ts") is not None:
                    dedup_h1[int(b["ts"])] = {
                        "ts": int(b["ts"]),
                        "open": float(b["open"]),
                        "high": float(b["high"]),
                        "low": float(b["low"]),
                        "close": float(b["close"]),
                    }
            h2_map = {}
            for b2 in aggregate_candles_to_timeframe(list(dedup_h1.values()), mkt):
                # L'ultima barra H1 del blocco H2 termina a end_ts = last_h1_ts + HOUR_MS
                last_h1_ts = int(b2["end_ts"]) - HOUR_MS
                h2_map[last_h1_ts] = b2
            h2_ranges_by_end[ep] = h2_map
            for ts_k in sorted(dedup_h1.keys()):
                timeline.append((ts_k, ep, dedup_h1[ts_k], "H1"))
        else:
            agg_bars = aggregate_candles_to_timeframe(c_list, mkt)
            for bar in agg_bars:
                timeline.append((int(bar["ts"]), ep, bar, "AGG"))
    timeline.sort(key=lambda item: (item[0], item[1]))

    strat = cfg.get("strategy", {})
    stop_mult = float(strat.get("stop_range_mult", 0.5) or 0.5)
    target_mode = strat.get("target_mode", "r")
    target_r = float(strat.get("target_r", 3.0) or 3.0)
    respect_eod = bool(strat.get("respect_eod", True))
    trail_tf = int(strat.get("trail_timeframe_hours", 1) or 1)

    journal: list[dict] = []
    max_dd_eur = 0.0
    max_dd_pct = 0.0

    for bar_ts, epic, bar, bar_mode in timeline:
        market = market_map[epic]
        tf_h = market_timeframe_hours(market)
        eod_h = int(market.get("eod_hour_rome", 17))
        fx_ovr = (fx_rates or {}).get(market.get("currency"))
        day_key, hour_rome = rome_parts(bar_ts)
        eng.roll_day_if_needed(day_key)

        if bar_mode == "H1":
            is_eod_bar = (hour_rome + 1 >= eod_h)
            is_trail_bar = (trail_tf == 1) or (epic in h2_ranges_by_end and ((hour_rome - int(market.get("range_start_hour_rome", 9))) % tf_h == tf_h - 1))
        else:
            bar_span_ms = tf_h * HOUR_MS
            is_eod_bar = (hour_rome + tf_h >= eod_h) if tf_h > 1 else (hour_rome >= eod_h)
            is_trail_bar = True

        pos = state["positions"].get(epic)
        closed_this_bar = False
        if pos:
            pos_day, _ = rome_parts(pos["entry_ts"])
            closed_trade = None
            if respect_eod and pos_day != day_key:
                closed_trade = eng._close_position(market, pos, bar_ts, float(bar["open"]), "time", journal, apply_cost_pct=True, fx_to_eur_override=fx_ovr)
            elif bar_mode == "H1" or bar_ts > pos["entry_ts"]:
                dir_u = pos["direction"]
                b_high, b_low = float(bar["high"]), float(bar["low"])
                if dir_u == "LONG":
                    if b_low <= float(pos["stop"]):
                        closed_trade = eng._close_position(market, pos, bar_ts, float(pos["stop"]), "stop", journal, apply_cost_pct=True, fx_to_eur_override=fx_ovr)
                    elif pos.get("target") is not None and b_high >= float(pos["target"]):
                        closed_trade = eng._close_position(market, pos, bar_ts, float(pos["target"]), "target", journal, apply_cost_pct=True, fx_to_eur_override=fx_ovr)
                    elif respect_eod and is_eod_bar:
                        closed_trade = eng._close_position(market, pos, bar_ts, float(bar["close"]), "time", journal, apply_cost_pct=True, fx_to_eur_override=fx_ovr)
                    elif is_trail_bar:
                        t_bar = {**bar, "end_ts": bar_ts + (HOUR_MS if bar_mode == "H1" else tf_h * HOUR_MS), "tf_hours": 1 if bar_mode == "H1" else tf_h}
                        apply_trailing_bar(pos, t_bar, cfg, bid_live=float(bar["close"]), offer_live=float(bar["close"]), journal_events=journal)
                else:
                    if b_high >= float(pos["stop"]):
                        closed_trade = eng._close_position(market, pos, bar_ts, float(pos["stop"]), "stop", journal, apply_cost_pct=True, fx_to_eur_override=fx_ovr)
                    elif pos.get("target") is not None and b_low <= float(pos["target"]):
                        closed_trade = eng._close_position(market, pos, bar_ts, float(pos["target"]), "target", journal, apply_cost_pct=True, fx_to_eur_override=fx_ovr)
                    elif respect_eod and is_eod_bar:
                        closed_trade = eng._close_position(market, pos, bar_ts, float(bar["close"]), "time", journal, apply_cost_pct=True, fx_to_eur_override=fx_ovr)
                    elif is_trail_bar:
                        t_bar = {**bar, "end_ts": bar_ts + (HOUR_MS if bar_mode == "H1" else tf_h * HOUR_MS), "tf_hours": 1 if bar_mode == "H1" else tf_h}
                        apply_trailing_bar(pos, t_bar, cfg, bid_live=float(bar["close"]), offer_live=float(bar["close"]), journal_events=journal)

            if closed_trade is not None:
                closed_this_bar = True
            eq_now = equity_eur(state)
            dd_eur = eq_now - float(state["peak_equity_eur"])
            dd_pct = (dd_eur / float(state["peak_equity_eur"]) * 100.0) if state["peak_equity_eur"] > 0 else 0.0
            if dd_eur < max_dd_eur:
                max_dd_eur = dd_eur
            if dd_pct < max_dd_pct:
                max_dd_pct = dd_pct

            if bar_mode == "AGG":
                if epic not in state["positions"] and is_hourly_range_hour(market, hour_rome):
                    bar_span_ms = tf_h * HOUR_MS
                    bar_end_ts = int(bar.get("end_ts") or (bar_ts + bar_span_ms))
                    width = float(bar["high"]) - float(bar["low"])
                    state["ranges"][epic] = {
                        "day_key": day_key,
                        "bar_ts": bar_ts,
                        "bar_end_ts": bar_end_ts,
                        "tf_hours": tf_h,
                        "high": float(bar["high"]),
                        "low": float(bar["low"]),
                        "range_pct": round((width / float(bar["close"])) * 100.0, 4) if float(bar["close"]) > 0 else 0.0,
                        "status": "waiting" if width > 0 else "ambiguous",
                        "expires_at": bar_end_ts + bar_span_ms,
                    }
                continue

        rng = state["ranges"].get(epic)
        if epic not in state["positions"] and (bar_mode == "AGG" or not closed_this_bar) and rng and rng.get("day_key") == day_key and rng.get("status") == "waiting":
            if bar_mode == "H1":
                in_trig_window = int(rng.get("bar_end_ts", 0)) <= bar_ts < int(rng.get("expires_at", 0))
                past_trig_window = bar_ts >= int(rng.get("expires_at", 0))
            else:
                rng_end_ts = int(rng.get("bar_end_ts", int(rng["bar_ts"]) + tf_h * HOUR_MS))
                in_trig_window = (bar_ts == rng_end_ts)
                past_trig_window = (bar_ts > rng_end_ts)

            if in_trig_window:
                upper = float(bar["high"]) >= float(rng["high"])
                lower = float(bar["low"]) <= float(rng["low"])
                if upper and lower:
                    rng["status"] = "ambiguous"
                    journal.append({"kind": "ambiguous", "ts": bar_ts, "epic": epic, "name": market["name"], "day_key": day_key})
                elif upper or lower:
                    rng["status"] = "done"
                    if eng._is_daily_loss_locked(epic, day_key):
                        state["counters"]["skipped"] += 1
                        journal.append({"kind": "skip", "ts": bar_ts, "epic": epic, "name": market["name"], "reason": "max_losses_day"})
                    elif (not respect_eod) or (hour_rome < eod_h):
                        direction = "LONG" if upper else "SHORT"
                        side = 1 if upper else -1
                        boundary = float(rng["high"]) if upper else float(rng["low"])
                        stop_distance = stop_mult * (float(rng["high"]) - float(rng["low"]))
                        stop_price = boundary - side * stop_distance
                        target_price = (boundary + side * target_r * stop_distance) if target_mode == "r" else None
                        eq_now = equity_eur(state) if cfg.get("compound", True) else cap
                        used_m = total_open_margin(state, market_map)
                        sizing = compute_orb_size(
                            eq_now, boundary, stop_distance, market, cfg,
                            fx_to_eur_override=fx_ovr, used_margin_eur=used_m,
                        )
                        ok_ig, ig_reason = validate_working_order_constraints(
                            direction=direction,
                            boundary=boundary,
                            stop_price=stop_price,
                            target_price=target_price,
                            market=market,
                            require_min_working_dist=False,
                        )
                        ok_risk, risk_reason = eng._can_add_direction(direction, sizing.get("margin_eur", 0.0), eq_now)
                        if sizing["ok"] and ok_ig and ok_risk:
                            entry_marker_ts = (int(rng["bar_end_ts"]) - 1) if bar_mode == "H1" else bar_ts
                            p_obj = eng._open_position(
                                market=market,
                                direction=direction,
                                size=sizing["size"],
                                entry_ts=entry_marker_ts,
                                entry_fill=boundary,
                                stop_price=stop_price,
                                target_price=target_price,
                                range_pct=rng["range_pct"],
                                notional_eur=sizing["notional_eur"],
                                risk_eur=sizing["risk_eur"],
                                journal_events=journal,
                                margin_eur=sizing["margin_eur"],
                            )
                            if bar_mode == "H1":
                                c_px = float(bar["close"])
                                if respect_eod and is_eod_bar and ((hour_rome - int(market.get("range_start_hour_rome", 9))) % tf_h == tf_h - 1):
                                    eng._close_position(market, p_obj, bar_ts, c_px, "time", journal, apply_cost_pct=True, fx_to_eur_override=fx_ovr)
                                elif trail_tf == 1:
                                    t_c0 = {"ts": bar_ts, "end_ts": bar_ts + HOUR_MS, "tf_hours": 1, "open": c_px, "high": c_px, "low": c_px, "close": c_px}
                                    apply_trailing_bar(p_obj, t_c0, cfg, bid_live=c_px, offer_live=c_px, journal_events=journal)
                            else:
                                continue
                        else:
                            state["counters"]["skipped"] += 1
                            reason_skip = (not sizing["ok"] and sizing["reason"]) or (not ok_ig and ig_reason) or risk_reason
                            journal.append({"kind": "skip", "ts": bar_ts, "epic": epic, "name": market["name"], "reason": reason_skip})
                elif bar_mode == "AGG":
                    rng["status"] = "done"
            elif past_trig_window:
                rng["status"] = "done"

        if epic not in state["positions"]:
            if bar_mode == "H1":
                b2 = (h2_ranges_by_end.get(epic) or {}).get(bar_ts)
                if b2 is not None:
                    b2_day, b2_hr = rome_parts(int(b2["ts"]))
                    if is_hourly_range_hour(market, b2_hr):
                        width = float(b2["high"]) - float(b2["low"])
                        b2_span = tf_h * HOUR_MS
                        b2_end = int(b2.get("end_ts") or (int(b2["ts"]) + b2_span))
                        state["ranges"][epic] = {
                            "day_key": b2_day,
                            "bar_ts": int(b2["ts"]),
                            "bar_end_ts": b2_end,
                            "tf_hours": tf_h,
                            "high": float(b2["high"]),
                            "low": float(b2["low"]),
                            "range_pct": round((width / float(b2["close"])) * 100.0, 4) if float(b2["close"]) > 0 else 0.0,
                            "status": "waiting" if width > 0 else "ambiguous",
                            "expires_at": b2_end + b2_span,
                        }
                        state["counters"]["ranges"] += 1
            elif is_hourly_range_hour(market, hour_rome):
                cur_r = state["ranges"].get(epic)
                if not (cur_r and cur_r.get("day_key") == day_key and int(cur_r.get("bar_ts", 0)) == bar_ts):
                    bar_span_ms = tf_h * HOUR_MS
                    bar_end_ts = int(bar.get("end_ts") or (bar_ts + bar_span_ms))
                    width = float(bar["high"]) - float(bar["low"])
                    state["ranges"][epic] = {
                        "day_key": day_key,
                        "bar_ts": bar_ts,
                        "bar_end_ts": bar_end_ts,
                        "tf_hours": tf_h,
                        "high": float(bar["high"]),
                        "low": float(bar["low"]),
                        "range_pct": round((width / float(bar["close"])) * 100.0, 4) if float(bar["close"]) > 0 else 0.0,
                        "status": "waiting" if width > 0 else "ambiguous",
                        "expires_at": bar_end_ts + bar_span_ms,
                    }
                    state["counters"]["ranges"] += 1

    closed = state["closed"]
    wins = sum(1 for t in closed if float(t.get("pnl_eur", 0)) > 0)
    win_rate = round((wins / len(closed)) * 100.0, 1) if closed else 0.0
    return {
        "capital_iniziale": cap,
        "equity_finale": round(equity_eur(state), 2),
        "pnl_totale_eur": round(state["realised_pnl_eur"], 2),
        "trades": len(closed),
        "wins": wins,
        "losses": len(closed) - wins,
        "win_rate_pct": win_rate,
        "max_dd_eur": round(max_dd_eur, 2),
        "max_dd_pct": round(max_dd_pct, 2),
        "closed": closed,
        "journal": journal,
        "counters": state["counters"],
    }
