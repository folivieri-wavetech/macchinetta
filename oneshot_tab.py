import datetime
import html
import json
import os
import time

import pandas as pd
import streamlit as st

from macchinetta_oneshot import (
    apply_strategy_mode_to_config,
    azzera_oneshot_state,
    carica_candele_backtest_oneshot,
    carica_candele_daily_per_oneshot,
    carica_oneshot_state,
    compute_proportional_min_size,
    equity_eur,
    eur_per_price_unit,
    get_default_oneshot_config,
    is_hourly_range_hour,
    market_timeframe_hours,
    normalize_strategy_mode,
    resolve_oneshot_execution_mode,
    rome_parts,
    run_backtest_oneshot,
    run_backtest_oneshot_daily,
    salva_oneshot_state,
    sync_markets_min_size_for_capital,
    total_open_margin,
)

try:
    from zoneinfo import ZoneInfo

    _TZ_ROME = ZoneInfo("Europe/Rome")
except Exception:
    _TZ_ROME = datetime.timezone(datetime.timedelta(hours=1))


def _fmt_eur(valore) -> str:
    try:
        val_f = float(valore or 0.0)
        return f"{val_f:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except Exception:
        return "0,00"


def _fmt_ts_rome(ts_ms) -> str:
    try:
        dt = datetime.datetime.fromtimestamp(float(ts_ms) / 1000.0, tz=datetime.timezone.utc).astimezone(_TZ_ROME)
        return dt.strftime("%d/%m %H:%M")
    except Exception:
        return "-"


def _leggi_stato_live_quotes(conto: str) -> tuple[dict, dict]:
    """Legge prezzi live e quote locali già salvate dal motore senza chiamare IG."""
    path = os.path.join(conto, "stato_sistema.json") if conto else "stato_sistema.json"
    if not os.path.exists(path):
        return {}, {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d.get("prezzi_live", {}) or {}, d.get("prezzi_bid_ask", {}) or {}
    except Exception:
        return {}, {}


def _carica_candele_per_backtest(conto: str, market: dict) -> tuple[list[dict], str]:
    """Carica e fonde archivio IG locale, storico condiviso e streaming OneShot a 0 chiamate IG."""
    return carica_candele_backtest_oneshot(conto, market["name"], "HOUR")


def _fx_rates_from_local(quotes_state: dict, prezzi_live: dict) -> dict[str, float]:
    """Calcola tassi live verso EUR dalle quote salvate o da stato_sistema.json."""
    rates: dict[str, float] = {"EUR": 1.0}

    def _mid(ep: str, fallback_name: str = None) -> float | None:
        q = (quotes_state or {}).get(ep)
        if isinstance(q, dict) and q.get("bid") and (q.get("ask") or q.get("offer")):
            ask_v = q.get("ask") if q.get("ask") is not None else q.get("offer")
            return (float(q["bid"]) + float(ask_v)) / 2.0
        if fallback_name and isinstance((prezzi_live or {}).get(fallback_name), (int, float)):
            v = float(prezzi_live[fallback_name])
            if v > 0:
                return v
        return None

    eur_usd = _mid("CS.D.EURUSD.CEBM.IP", "EUR/USD")
    eur_jpy = _mid("CS.D.EURJPY.MINI.IP", "EUR/JPY")
    eur_chf = _mid("CS.D.EURCHF.MINI.IP")
    eur_gbp = _mid("CS.D.EURGBP.MINI.IP", "EUR/GBP")
    usd_chf = (prezzi_live or {}).get("USD/CHF")

    if eur_usd and eur_usd > 0:
        rates["USD"] = 1.0 / eur_usd
    if eur_chf and eur_chf > 0:
        rates["CHF"] = 1.0 / eur_chf
    elif eur_usd and isinstance(usd_chf, (int, float)) and float(usd_chf) > 0:
        rates["CHF"] = 1.0 / (eur_usd * float(usd_chf))
    if eur_jpy and eur_jpy > 0:
        rates["JPY"] = 1.0 / eur_jpy
    if eur_gbp and eur_gbp > 0:
        rates["GBP"] = 1.0 / eur_gbp
    return rates


def _calcola_pnl_aperto_oneshot(positions: dict, markets_by_epic: dict, quotes_state: dict, prezzi_live: dict) -> float:
    tot = 0.0
    fx_rates = _fx_rates_from_local(quotes_state, prezzi_live)
    for ep, pos in (positions or {}).items():
        mkt = markets_by_epic.get(ep)
        if not mkt:
            continue
        q = quotes_state.get(ep, {})
        ref_px = None
        if pos.get("direction") == "LONG":
            ref_px = q.get("bid") or prezzi_live.get(mkt["name"])
        else:
            ref_px = q.get("ask") or prezzi_live.get(mkt["name"])
        if ref_px is None:
            continue
        dir_sgn = 1 if pos.get("direction") == "LONG" else -1
        diff = (float(ref_px) - float(pos["entry_fill"])) * dir_sgn
        ccy = str(mkt.get("currency") or "EUR").upper()
        tot += diff * float(pos["size"]) * eur_per_price_unit(mkt, fx_to_eur_override=fx_rates.get(ccy))
    return round(tot, 2)


def _is_finestra_strumento_aperta(market: dict, now_ms: float | None = None, strategy_mode: str = "H2") -> bool:
    """True se lo strumento è attualmente dentro la finestra temporale operativa (Lun-Ven, fuori rollover)."""
    if not market or not market.get("enabled", True):
        return False
    ts_s = (float(now_ms) / 1000.0) if now_ms is not None else time.time()
    dt = datetime.datetime.fromtimestamp(ts_s, tz=datetime.timezone.utc).astimezone(_TZ_ROME)
    wd = dt.weekday()
    # Weekend o pausa rollover OneShot: tutto chiuso
    if wd == 5 or (wd == 4 and dt.hour >= 23) or (wd == 6 and dt.hour < 22):
        return False
    if wd == 6 and (dt.hour > 21 or (dt.hour == 21 and dt.minute >= 58)):
        return False
    if wd < 5 and ((dt.hour == 22 and dt.minute >= 45) or dt.hour == 23 or (dt.hour == 0 and dt.minute < 2)):
        return False

    if normalize_strategy_mode(strategy_mode) == "D1":
        return 0 <= dt.hour < int(market.get("eod_hour_rome", 22) or 22)

    start_h = int(market.get("range_start_hour_rome", 9) or 0)
    eod_h = int(market.get("eod_hour_rome", 17) or 0)
    if start_h <= eod_h:
        return start_h <= dt.hour < eod_h
    return dt.hour >= start_h or dt.hour < eod_h


def _next_b1_completion_hour_rome(market: dict, now_ms: float) -> int | None:
    """Restituisce l'ora di chiusura della prossima candela range B1 attesa oggi, o None se terminate."""
    dt = datetime.datetime.fromtimestamp(float(now_ms) / 1000.0, tz=datetime.timezone.utc).astimezone(_TZ_ROME)
    tf_h = market_timeframe_hours(market)
    comp_hours = sorted({h + tf_h for h in range(24) if is_hourly_range_hour(market, h)})
    for ch in comp_hours:
        if ch > dt.hour:
            return ch
    return None


def _build_sintesi_strumenti_html(
    enabled_markets: list[dict],
    ranges: dict,
    quotes_st: dict,
    prezzi_live: dict,
    positions: dict,
    closed_pf: list[dict],
    markets_by_epic: dict,
    eq_live: float,
    now_ms: float | None = None,
    working_orders: dict | None = None,
    strategy_mode: str = "H2",
) -> str:
    """Costruisce la tabella HTML compatta (100% width, zero scroll orizzontale) per Sintesi strumenti LIVE."""
    s_mode = normalize_strategy_mode(strategy_mode)
    now_ref_ms = float(now_ms) if now_ms is not None else (time.time() * 1000.0)
    today_key, _ = rome_parts(now_ref_ms)
    pnl_oggi_by_ep = {}
    trades_oggi_by_ep = {}
    for c_tr in closed_pf:
        ep_c = c_tr.get("epic")
        ex_ts = c_tr.get("exit_ts")
        if ep_c and ex_ts and rome_parts(ex_ts)[0] == today_key:
            pnl_oggi_by_ep[ep_c] = pnl_oggi_by_ep.get(ep_c, 0.0) + float(c_tr.get("pnl_eur", 0.0) or 0.0)
            trades_oggi_by_ep[ep_c] = trades_oggi_by_ep.get(ep_c, 0) + 1

    rows_html = []
    for idx_r, m in enumerate(enabled_markets):
        ep = m["epic"]
        raw_rng = ranges.get(ep) or {}
        rng = raw_rng if raw_rng.get("day_key") == today_key else {}
        q_m = quotes_st.get(ep, {})
        dec_m = int(m.get("decimali", 2) or 2)
        tf_m = int(m.get("timeframe_hours", 1) or 1)
        min_sz_m = float(m.get("min_size", 1.0) or 1.0)

        bid_v = q_m.get("bid")
        ask_v = q_m.get("ask") if q_m.get("ask") is not None else q_m.get("offer")
        if bid_v and ask_v:
            live_html = (
                f"<div style='color:#FA8072; font-size:0.75rem; font-weight:600;'>{float(bid_v):.{dec_m}f}</div>"
                f"<div style='color:#22c55e; font-size:0.75rem; font-weight:600;'>{float(ask_v):.{dec_m}f}</div>"
            )
        elif isinstance(prezzi_live.get(m["name"]), (int, float)):
            live_html = f"<div style='color:#e2e8f0; font-weight:600;'>{float(prezzi_live[m['name']]):.{dec_m}f}</div>"
        else:
            live_html = "<span style='color:#64748b;'>-</span>"

        pos_m = positions.get(ep)
        has_wo = any(
            isinstance(wo, dict) and wo.get("epic") == ep
            for wo in (working_orders or {}).values()
        )
        is_open_win = _is_finestra_strumento_aperta(m, now_ms=now_ref_ms, strategy_mode=s_mode)

        raw_st = str(rng.get("status", "idle"))
        if s_mode == "D1":
            if rng.get("trig_long") is not None and rng.get("trig_short") is not None:
                t_lo = float(rng["trig_short"])
                t_hi = float(rng["trig_long"])
                w_pt = max(0.0, float(rng.get("high", 0.0) or 0.0) - float(rng.get("low", 0.0) or 0.0))
                range_html = (
                    f"<div style='color:#e2e8f0;'>{t_lo:.{dec_m}f}–{t_hi:.{dec_m}f}</div>"
                    f"<div style='color:#94a3b8; font-size:0.68rem;'>B1 {w_pt:.{min(dec_m, 2)}f} pt</div>"
                )
            elif is_open_win and not pos_m and raw_st not in ("skipped_inside", "missed_intraday", "daily_limit"):
                range_html = (
                    "<div style='color:#FFD700; font-weight:700;'>ATTESA</div>"
                    "<div style='color:#cbd5e1; font-size:0.68rem;'>Open D1</div>"
                )
            else:
                range_html = "<span style='color:#64748b;'>-</span>"
        elif (pos_m or has_wo) and rng.get("low") is not None and rng.get("high") is not None:
            r_lo = float(rng["low"])
            r_hi = float(rng["high"])
            w_pt = r_hi - r_lo
            range_html = (
                f"<div style='color:#e2e8f0;'>{r_lo:.{dec_m}f}–{r_hi:.{dec_m}f}</div>"
                f"<div style='color:#94a3b8; font-size:0.68rem;'>{w_pt:.{min(dec_m, 2)}f} pt</div>"
            )
        elif is_open_win and not pos_m and not has_wo and raw_st != "daily_limit":
            next_h = _next_b1_completion_hour_rome(m, now_ref_ms)
            if next_h is not None:
                range_html = (
                    "<div style='color:#FFD700; font-weight:700;'>RICALCOLO</div>"
                    f"<div style='color:#cbd5e1; font-size:0.68rem;'>ore {next_h:02d}.00</div>"
                )
            else:
                range_html = "<span style='color:#64748b;'>-</span>"
        else:
            range_html = "<span style='color:#64748b;'>-</span>"

        row_bg = "rgba(255,255,255,0.02)" if idx_r % 2 == 0 else "transparent"

        if pos_m:
            is_long = pos_m.get("direction") == "LONG"
            row_bg = "rgba(34, 197, 94, 0.08)" if is_long else "rgba(239, 68, 68, 0.08)"
            dir_emoji = "🟢" if is_long else "🔴"
            dir_col = "#4ade80" if is_long else "#f87171"
            sl_v = float(pos_m.get("stop", 0.0) or 0.0)
            tp_raw = pos_m.get("target")
            tp_txt = f"{float(tp_raw):.{dec_m}f}" if tp_raw is not None else "EOD"
            if pos_m.get("overnight_be_active"):
                trail_txt = " · OVERNIGHT BE"
            elif pos_m.get("trail_active"):
                trail_txt = " · TRAIL"
            else:
                trail_txt = ""
            stato_html = (
                f"<div style='color:{dir_col}; font-weight:700;'>{dir_emoji} {html.escape(str(pos_m.get('direction', '')))} @ {float(pos_m.get('entry_fill', 0)):.{dec_m}f}</div>"
                f"<div style='color:#94a3b8; font-size:0.68rem;'>SL {sl_v:.{dec_m}f} · TP {tp_txt}{trail_txt}</div>"
            )

            m_eur = pos_m.get("margin_eur")
            if m_eur is None:
                m_eur = float(pos_m.get("notional_eur", 0.0) or 0.0) * (float(m.get("margin_pct", 5.0) or 5.0) / 100.0)
            m_pct_eq = (float(m_eur) / eq_live * 100.0) if eq_live > 0 else 0.0
            ctr_marg_html = (
                f"<div style='color:#f8fafc; font-weight:700;'>{float(pos_m.get('size', 0.0)):.1f}</div>"
                f"<div style='color:#38bdf8; font-size:0.68rem;'>{_fmt_eur(m_eur)} € ({m_pct_eq:.0f}%)</div>"
            )

            pnl_ep = _calcola_pnl_aperto_oneshot({ep: pos_m}, markets_by_epic, quotes_st, prezzi_live)
            r_eur = float(pos_m.get("risk_eur", 0.0) or 0.0)
            pnl_col = "#4ade80" if pnl_ep > 0 else ("#f87171" if pnl_ep < 0 else "#cbd5e1")
            r_sub = f"<div style='color:{pnl_col}; font-size:0.68rem;'>{pnl_ep / r_eur:+.2f}R</div>" if r_eur > 0 else ""
            pnl_live_html = f"<div style='color:{pnl_col}; font-weight:700;'>{'+' if pnl_ep > 0 else ''}{_fmt_eur(pnl_ep)} €</div>{r_sub}"
        else:
            if raw_st == "skipped_inside":
                stato_html = "<span style='color:#94a3b8;'>⏭️ Inside Day (skip)</span>"
            elif raw_st == "missed_intraday":
                stato_html = "<span style='color:#94a3b8;'>⏭️ Trigger già superato</span>"
            elif raw_st == "daily_limit":
                stato_html = "<span style='color:#f59e0b; font-weight:600;'>🛑 Stop giornaliero</span>"
            elif raw_st in ("ambiguous", "missed"):
                stato_html = "<span style='color:#94a3b8;'>⚪ Finestra saltata</span>"
            else:
                stato_html = "<span style='color:#64748b;'>⚪ Flat</span>"
            ctr_marg_html = "<span style='color:#64748b;'>-</span>"
            pnl_live_html = "<span style='color:#64748b;'>-</span>"

        n_tr_ep = trades_oggi_by_ep.get(ep, 0)
        if n_tr_ep > 0:
            p_og = pnl_oggi_by_ep.get(ep, 0.0)
            og_col = "#4ade80" if p_og > 0 else ("#f87171" if p_og < 0 else "#cbd5e1")
            pnl_og_html = (
                f"<div style='color:{og_col}; font-weight:700;'>{'+' if p_og > 0 else ''}{_fmt_eur(p_og)} €</div>"
                f"<div style='color:#94a3b8; font-size:0.68rem;'>{n_tr_ep} trade</div>"
            )
        else:
            pnl_og_html = "<span style='color:#64748b;'>-</span>"

        sh_m = 0 if s_mode == "D1" else int(m.get("range_start_hour_rome", 9) or 0)
        eh_m = int(m.get("eod_hour_rome", 22 if s_mode == "D1" else 17) or (22 if s_mode == "D1" else 17))
        if is_open_win:
            finestra_html = (
                "<span style='display:inline-block; padding:2px 6px; border-radius:4px; "
                "background:rgba(34,197,94,0.14); border:1px solid rgba(34,197,94,0.35); "
                "color:#22c55e; font-weight:700; font-size:0.70rem; letter-spacing:0.04em;'>OPEN</span>"
            )
        else:
            finestra_html = (
                "<span style='display:inline-block; padding:2px 6px; border-radius:4px; "
                "background:rgba(255,75,75,0.14); border:1px solid rgba(255,75,75,0.35); "
                "color:#ff4b4b; font-weight:700; font-size:0.70rem; letter-spacing:0.04em;'>CLOSE</span>"
            )

        tf_badge_m = "D1" if s_mode == "D1" else f"H{tf_m}"
        mkt_html = (
            f"<div style='color:#f8fafc; font-weight:700;'>{html.escape(m['name'])}</div>"
            f"<div style='color:#94a3b8; font-size:0.68rem;'>{tf_badge_m} · {sh_m:02d}-{eh_m:02d} · min {min_sz_m:g}</div>"
        )

        rows_html.append(
            f"<tr style='background:{row_bg}; border-bottom:1px solid rgba(255,255,255,0.06);'>"
            f"<td style='padding:7px 8px; text-align:left; vertical-align:middle;'>{mkt_html}</td>"
            f"<td style='padding:7px 8px; text-align:left; vertical-align:middle;'>{stato_html}</td>"
            f"<td style='padding:7px 6px; text-align:center; vertical-align:middle;'>{finestra_html}</td>"
            f"<td style='padding:7px 8px; text-align:center; vertical-align:middle;'>{ctr_marg_html}</td>"
            f"<td style='padding:7px 6px; text-align:center; vertical-align:middle;'>{live_html}</td>"
            f"<td style='padding:7px 6px; text-align:center; vertical-align:middle;'>{range_html}</td>"
            f"<td style='padding:7px 8px; text-align:right; vertical-align:middle;'>{pnl_live_html}</td>"
            f"<td style='padding:7px 8px; text-align:right; vertical-align:middle;'>{pnl_og_html}</td>"
            "</tr>"
        )

    return (
        "<table style='width:100%; border-collapse:collapse; table-layout:fixed; "
        "background:#0f172a; border:1px solid rgba(255,255,255,0.08); border-radius:6px; "
        "overflow:hidden; font-family:-apple-system,BlinkMacSystemFont,sans-serif; font-size:0.75rem;'>"
        "<colgroup>"
        "<col style='width:14%;'>"
        "<col style='width:21%;'>"
        "<col style='width:8%;'>"
        "<col style='width:14%;'>"
        "<col style='width:11%;'>"
        "<col style='width:14%;'>"
        "<col style='width:9%;'>"
        "<col style='width:9%;'>"
        "</colgroup>"
        "<thead>"
        "<tr style='background:#1e293b; color:#cbd5e1; border-bottom:1px solid #334155; "
        "font-size:0.70rem; text-transform:uppercase; letter-spacing:0.03em;'>"
        "<th style='padding:6px 8px; text-align:left;'>Strumento</th>"
        "<th style='padding:6px 8px; text-align:left;'>Stato Live</th>"
        "<th style='padding:6px 6px; text-align:center;'>Finestra</th>"
        "<th style='padding:6px 8px; text-align:center;'>Contratti / Margine</th>"
        "<th style='padding:6px 6px; text-align:center;'>Bid / Ask</th>"
        "<th style='padding:6px 6px; text-align:center;'>Range B1</th>"
        "<th style='padding:6px 8px; text-align:right;'>P/L Live</th>"
        "<th style='padding:6px 8px; text-align:right;'>P/L Oggi</th>"
        "</tr>"
        "</thead>"
        f"<tbody>{''.join(rows_html)}</tbody>"
        "</table>"
    )


def _fmt_price_oneshot(val, dec: int = 2) -> str:
    """Formatta i prezzi OneShot rimuovendo artefatti float ma preservando eventuali tick/midpoint."""
    try:
        v = float(val or 0.0)
        dec_i = max(int(dec or 2), 0)
        max_dec = max(dec_i + 2, 3)
        s = f"{v:.{max_dec}f}"
        if "." in s:
            whole, frac = s.split(".", 1)
            frac = frac.rstrip("0")
            if len(frac) < dec_i:
                frac = frac.ljust(dec_i, "0")
            return f"{whole}.{frac}" if frac else whole
        return s
    except Exception:
        return "0"


def _trade_day_key_rome(trade: dict) -> str:
    """Restituisce la chiave YYYY-MM-DD (Europe/Rome) di chiusura (o apertura fallback) di un trade."""
    ts_ref = trade.get("exit_ts") or trade.get("entry_ts")
    if not ts_ref:
        return ""
    try:
        return rome_parts(float(ts_ref))[0]
    except Exception:
        return ""


def _filtra_chiuse_ultimi_n_giorni(closed_list: list[dict], max_days: int = 5) -> tuple[list[dict], list[str]]:
    """Mantiene le sole operazioni degli ultimi max_days giorni operativi distinti (FIFO: al 6° esce il 1°)."""
    if max_days <= 0 or not closed_list:
        return [], []
    days_present = sorted({dk for c in closed_list for dk in (_trade_day_key_rome(c),) if dk})
    if not days_present:
        return [], []
    keep_days = days_present[-max_days:]
    keep_set = set(keep_days)
    filtered = [c for c in closed_list if _trade_day_key_rome(c) in keep_set]
    return filtered, keep_days


def _build_storico_chiuse_html(
    closed_list: list[dict],
    markets_by_epic: dict,
    show_strumento: bool = True,
    max_rows: int | None = 150,
    show_total_footer: bool = False,
) -> str:
    """Costruisce la tabella HTML stilizzata per 📜 Storico Operazioni OneShot Chiuse (principale o per strumento)."""
    subset = closed_list[-max_rows:] if (max_rows is not None and max_rows > 0) else closed_list
    rows_html = []
    tot_pnl = 0.0
    wins = 0
    for idx_r, c in enumerate(reversed(subset)):
        ep = c.get("epic", "")
        dec_m = int(markets_by_epic.get(ep, {}).get("decimali", 2) or 2)
        name_txt = html.escape(str(c.get("name", "") or ""))
        dir_raw = str(c.get("direction", "") or "").strip().upper()
        is_long = dir_raw == "LONG"
        is_short = dir_raw == "SHORT"
        dir_col = "#22c55e" if is_long else ("#FA8072" if is_short else "#e2e8f0")

        size_val = float(c.get("size", 0.0) or 0.0)
        ts_in = _fmt_ts_rome(c.get("entry_ts"))
        ts_out = _fmt_ts_rome(c.get("exit_ts"))
        px_in = _fmt_price_oneshot(c.get("entry_fill", 0.0), dec_m)
        px_out = _fmt_price_oneshot(c.get("exit_fill", 0.0), dec_m)
        motivo_txt = html.escape(str(c.get("exit_reason", "") or "-").strip().upper())

        pnl_val = float(c.get("pnl_eur", 0.0) or 0.0)
        tot_pnl += pnl_val
        if pnl_val > 0:
            wins += 1
        pnl_col = "#22c55e" if pnl_val > 0 else ("#ff4b4b" if pnl_val < 0 else "#cbd5e1")
        pnl_sign = "+" if pnl_val > 0 else ""
        pnl_txt = f"{pnl_sign}{_fmt_eur(pnl_val)} €"

        row_bg = "rgba(255,255,255,0.025)" if idx_r % 2 == 0 else "transparent"
        entrata_html = (
            f"<div style='color:{dir_col}; font-size:0.75rem; font-weight:600; line-height:1.25;'>{html.escape(ts_in)}</div>"
            f"<div style='color:{dir_col}; font-size:0.86rem; font-weight:700; line-height:1.25;'>{html.escape(px_in)}</div>"
        )
        uscita_html = (
            f"<div style='color:{dir_col}; font-size:0.75rem; font-weight:600; line-height:1.25;'>{html.escape(ts_out)}</div>"
            f"<div style='color:{dir_col}; font-size:0.86rem; font-weight:700; line-height:1.25;'>{html.escape(px_out)}</div>"
        )

        str_td = (
            f"<td style='padding:8px 10px; text-align:left; vertical-align:middle; color:#FFD700; font-weight:700;'>{name_txt}</td>"
            if show_strumento
            else ""
        )
        rows_html.append(
            f"<tr style='background:{row_bg}; border-bottom:1px solid rgba(255,255,255,0.07);'>"
            f"{str_td}"
            f"<td style='padding:8px 8px; text-align:center; vertical-align:middle; color:{dir_col}; font-weight:700;'>{html.escape(dir_raw)}</td>"
            f"<td style='padding:8px 8px; text-align:center; vertical-align:middle; color:#FFD700; font-weight:700;'>{size_val:.1f}</td>"
            f"<td style='padding:8px 8px; text-align:center; vertical-align:middle;'>{entrata_html}</td>"
            f"<td style='padding:8px 8px; text-align:center; vertical-align:middle;'>{uscita_html}</td>"
            f"<td style='padding:8px 8px; text-align:center; vertical-align:middle; color:#FFD700; font-weight:700; letter-spacing:0.04em;'>{motivo_txt}</td>"
            f"<td style='padding:8px 10px; text-align:center; vertical-align:middle; color:{pnl_col}; font-weight:700; white-space:nowrap;'>{html.escape(pnl_txt)}</td>"
            "</tr>"
        )

    if show_strumento:
        colgroup_html = (
            "<col style='width:18%;'><col style='width:10%;'><col style='width:9%;'>"
            "<col style='width:19%;'><col style='width:19%;'><col style='width:12%;'><col style='width:13%;'>"
        )
        th_str = "<th style='padding:8px 10px; text-align:left;'>Strumento</th>"
        n_cols = 7
    else:
        colgroup_html = (
            "<col style='width:12%;'><col style='width:10%;'>"
            "<col style='width:23%;'><col style='width:23%;'><col style='width:15%;'><col style='width:17%;'>"
        )
        th_str = ""
        n_cols = 6

    if not rows_html:
        rows_html.append(
            f"<tr><td colspan='{n_cols}' style='padding:12px 10px; text-align:center; color:#94a3b8;'>"
            "Nessuna operazione chiusa in questa finestra.</td></tr>"
        )

    footer_html = ""
    if show_total_footer and subset:
        tot_col = "#22c55e" if tot_pnl > 0 else ("#ff4b4b" if tot_pnl < 0 else "#cbd5e1")
        tot_sign = "+" if tot_pnl > 0 else ""
        losses = len(subset) - wins
        lbl_colspan = n_cols - 1
        footer_html = (
            "<tfoot>"
            "<tr style='background:rgba(255,215,0,0.06); border-top:1px solid rgba(255,215,0,0.28); font-weight:700;'>"
            f"<td colspan='{lbl_colspan}' style='padding:8px 10px; text-align:left; color:#FFD700; font-size:0.78rem;'>"
            f"TOTALE ({len(subset)} trade · {wins}W / {losses}L)</td>"
            f"<td style='padding:8px 10px; text-align:center; color:{tot_col}; font-size:0.86rem; white-space:nowrap;'>"
            f"{html.escape(f'{tot_sign}{_fmt_eur(tot_pnl)} €')}</td>"
            "</tr>"
            "</tfoot>"
        )

    scroll_style = "max-height:540px; overflow-y:auto; " if show_strumento else ""
    return (
        f"<div style='{scroll_style}border:1px solid rgba(255,255,255,0.09); border-radius:8px; background:#0f172a;'>"
        "<table style='width:100%; border-collapse:collapse; table-layout:fixed; "
        "font-family:-apple-system,BlinkMacSystemFont,sans-serif; font-size:0.83rem;'>"
        f"<colgroup>{colgroup_html}</colgroup>"
        "<thead>"
        "<tr style='position:sticky; top:0; z-index:1; background:#1e293b; color:#cbd5e1; "
        "border-bottom:1px solid #334155; font-size:0.74rem; text-transform:uppercase; letter-spacing:0.04em;'>"
        f"{th_str}"
        "<th style='padding:8px 8px; text-align:center;'>Dir</th>"
        "<th style='padding:8px 8px; text-align:center;'>Size</th>"
        "<th style='padding:8px 8px; text-align:center;'>Entrata</th>"
        "<th style='padding:8px 8px; text-align:center;'>Uscita</th>"
        "<th style='padding:8px 8px; text-align:center;'>Motivo</th>"
        "<th style='padding:8px 10px; text-align:center;'>P/L €</th>"
        "</tr>"
        "</thead>"
        f"<tbody>{''.join(rows_html)}</tbody>"
        f"{footer_html}"
        "</table>"
        "</div>"
    )


def _build_storico_per_strumento_5gg_html(
    closed_list: list[dict],
    markets_by_epic: dict,
    enabled_markets: list[dict],
    max_days: int = 5,
) -> tuple[str, list[str]]:
    """Costruisce le 3 tabelle singole per strumento sugli ultimi max_days giorni operativi."""
    trades_5d, keep_days = _filtra_chiuse_ultimi_n_giorni(closed_list, max_days=max_days)
    ordered_epics: list[tuple[str, str]] = []
    seen: set[str] = set()
    for m in enabled_markets:
        ep = m.get("epic", "")
        if ep and ep not in seen:
            ordered_epics.append((ep, m.get("name", ep)))
            seen.add(ep)
    for c in trades_5d:
        ep = c.get("epic", "")
        if ep and ep not in seen:
            ordered_epics.append((ep, c.get("name") or markets_by_epic.get(ep, {}).get("name") or ep))
            seen.add(ep)

    blocks = []
    for ep, m_name in ordered_epics:
        tr_ep = [c for c in trades_5d if c.get("epic") == ep]
        tot_ep = sum(float(c.get("pnl_eur", 0.0) or 0.0) for c in tr_ep)
        tot_col = "#22c55e" if tot_ep > 0 else ("#ff4b4b" if tot_ep < 0 else "#cbd5e1")
        tot_sign = "+" if tot_ep > 0 else ""
        tbl_ep = _build_storico_chiuse_html(
            tr_ep,
            markets_by_epic,
            show_strumento=False,
            max_rows=None,
            show_total_footer=True,
        )
        blocks.append(
            "<div style='margin-top:14px;'>"
            "<div style='display:flex; justify-content:space-between; align-items:center; "
            "margin-bottom:6px; padding:0 2px;'>"
            f"<span style='color:#FFD700; font-weight:700; font-size:0.95rem;'>{html.escape(str(m_name))}</span>"
            f"<span style='color:#94a3b8; font-size:0.78rem;'>{len(tr_ep)} trade · "
            f"<b style='color:{tot_col};'>{html.escape(f'{tot_sign}{_fmt_eur(tot_ep)} €')}</b></span>"
            "</div>"
            f"{tbl_ep}"
            "</div>"
        )
    return "".join(blocks), keep_days


def renderizza_tab_oneshot(conto_selezionato: str, is_operativo: bool = True):
    """Renderizza la tab OneShot (strategia ORB B1 su IG Demo/Reale o Simulazione Ombra + Backtest)."""

    @st.fragment(run_every=15)
    def _render_fragment():
        st.markdown("<h2 style='text-align: center; color: #38bdf8;'>🎯 Gestione OneShot</h2>", unsafe_allow_html=True)

        state = carica_oneshot_state(conto_selezionato)
        cfg = state.get("config") or get_default_oneshot_config()
        strat = cfg.get("strategy", {})
        markets = cfg.get("markets", [])
        markets_by_epic = {m["epic"]: m for m in markets}
        enabled_markets = [m for m in markets if m.get("enabled", False)]

        is_enabled = bool(cfg.get("enabled", False))
        eff_mode = resolve_oneshot_execution_mode(cfg, conto=conto_selezionato)

        if eff_mode == "OMBRA_SIM":
            mode_badge = (
                "<span style='background: rgba(192,132,252,0.18); border: 1px solid #c084fc; color: #e9d5ff; padding: 3px 10px; border-radius: 999px; font-size: 0.78rem; font-weight: 700;'>"
                "🟣 SIMULAZIONE OMBRA ISOLATA · 0 ordini reali su IG</span>"
            )
        elif eff_mode == "REALE_IG":
            mode_badge = (
                "<span style='background: rgba(239,68,68,0.20); border: 1px solid #ef4444; color: #fecaca; padding: 3px 10px; border-radius: 999px; font-size: 0.78rem; font-weight: 700;'>"
                "🔴 MODALITÀ REALE IG · Ordini Reali su Conto Live</span>"
            )
        else:
            mode_badge = (
                "<span style='background: rgba(234,179,8,0.18); border: 1px solid #eab308; color: #fef08a; padding: 3px 10px; border-radius: 999px; font-size: 0.78rem; font-weight: 700;'>"
                "🟡 MODALITÀ DEMO IG · Ordini Reali su Conto Demo</span>"
            )
        run_badge = (
            "<span style='background: rgba(34,197,94,0.18); border: 1px solid #22c55e; color: #86efac; padding: 3px 10px; border-radius: 999px; font-size: 0.78rem; font-weight: 700;'>🟢 ATTIVO</span>"
            if is_enabled
            else "<span style='background: rgba(148,163,184,0.18); border: 1px solid #64748b; color: #cbd5e1; padding: 3px 10px; border-radius: 999px; font-size: 0.78rem; font-weight: 700;'>⏸️ IN PAUSA (Spento)</span>"
        )
        strategy_mode = normalize_strategy_mode(cfg.get("strategy_mode"))
        strat_badge = (
            "<span style='background: rgba(56,189,248,0.18); border: 1px solid #38bdf8; color: #bae6fd; padding: 3px 10px; border-radius: 999px; font-size: 0.78rem; font-weight: 700;'>📅 DAILY D1 · Zero H1</span>"
            if strategy_mode == "D1"
            else "<span style='background: rgba(56,189,248,0.14); border: 1px solid #38bdf8; color: #e0f2fe; padding: 3px 10px; border-radius: 999px; font-size: 0.78rem; font-weight: 700;'>⏱️ B1 H2 Intraday</span>"
        )
        st.markdown(
            f"<div style='text-align:center; margin-bottom: 10px;'>Conto riferimento: <b>{conto_selezionato}</b> &nbsp; {strat_badge} &nbsp; {mode_badge} &nbsp; {run_badge}</div>",
            unsafe_allow_html=True,
        )

        prezzi_live, _ = _leggi_stato_live_quotes(conto_selezionato)
        positions = state.get("positions", {}) or {}
        working_orders = state.get("working_orders", {}) or {}
        closed_all = state.get("closed", []) or []
        closed_pf = [c for c in closed_all if isinstance(c, dict) and not c.get("escluso_pfoglio")]

        cap_init = float(state.get("capital_eur", cfg.get("capital_eur", 15000.0)) or 15000.0)
        pnl_real = round(sum(float(c.get("pnl_eur", 0.0) or 0.0) for c in closed_pf), 2)
        pnl_live = _calcola_pnl_aperto_oneshot(positions, markets_by_epic, state.get("quotes", {}), prezzi_live)
        eq_live = round(cap_init + pnl_real + pnl_live, 2)
        peak_eq = max(float(state.get("peak_equity_eur", cap_init) or cap_init), cap_init + pnl_real)
        dd_cur = round(eq_live - peak_eq, 2)
        dd_pct = round((dd_cur / peak_eq) * 100.0, 2) if peak_eq > 0 else 0.0
        margine_imp = total_open_margin(state, markets_by_epic)
        max_tot_m_pct = float(cfg.get("max_total_margin_pct", 70.0) or 70.0)
        margine_max = round((eq_live * max_tot_m_pct) / 100.0, 2) if eq_live > 0 else 0.0

        wins = sum(1 for c in closed_pf if float(c.get("pnl_eur", 0.0) or 0.0) > 0)
        win_rate = round((wins / len(closed_pf)) * 100.0, 1) if closed_pf else 0.0

        col_live_c = "#00E676" if pnl_live > 0 else ("#FA8072" if pnl_live < 0 else "#9CA3AF")
        col_real_c = "#00E676" if pnl_real > 0 else ("#FA8072" if pnl_real < 0 else "#9CA3AF")
        col_dd_c = "#FA8072" if dd_cur < 0 else "#9CA3AF"

        kpi_specs = [
            (1.00, "💰 Equity OneShot", f"{_fmt_eur(eq_live)} €", "#FFD700"),
            (1.45, f"🏦 Margine (Max {max_tot_m_pct:.0f}%)", f"{_fmt_eur(margine_imp)} / {_fmt_eur(margine_max)} €", "#38bdf8"),
            (0.85, "💹 P/L Live", f"{'+' if pnl_live > 0 else ''}{_fmt_eur(pnl_live)} €", col_live_c),
            (0.90, "📜 P/L Realizzato", f"{'+' if pnl_real > 0 else ''}{_fmt_eur(pnl_real)} €", col_real_c),
            (1.00, f"🎯 Trade (Aperte: {len(positions)})", f"{len(closed_pf)} ({win_rate:.1f}% win)", "#fff"),
            (1.10, "📉 Drawdown", f"{_fmt_eur(dd_cur)} € ({dd_pct:.2f}%)", col_dd_c),
        ]
        kpi_cols = st.columns([w for w, _, _, _ in kpi_specs])
        for col_k, (_, lbl_k, val_k, color_k) in zip(kpi_cols, kpi_specs):
            with col_k:
                st.markdown(
                    f"<div style='text-align:center;'>"
                    f"<div style='font-size:0.72rem; color:#9CA3AF; white-space:nowrap;'>{lbl_k}</div>"
                    f"<div style='font-size:0.90rem; font-weight:700; color:{color_k}; white-space:nowrap;'>{val_k}</div>"
                    f"</div>",
                    unsafe_allow_html=True,
                )

        st.markdown("<hr style='margin-top:8px; margin-bottom:10px; border-top:1px solid rgba(255,255,255,0.12);'>", unsafe_allow_html=True)

        sub_pf, sub_hist, sub_cfg, sub_bt, sub_rst = st.tabs([
            "💼 Pfoglio & Live", "📜 Storico & Journal", "⚙️ Capitale OneShot", "🧪 Backtest Locale", "🧨 Azzera DB"
        ])

        with sub_pf:
            c_tog, c_info = st.columns([1.4, 3.6], vertical_alignment="center")
            with c_tog:
                lbl_btn = "⏸️ Disattiva OneShot" if is_enabled else ("▶️ Attiva Simulazione OneShot" if eff_mode == "OMBRA_SIM" else "▶️ Attiva OneShot Live IG")
                if st.button(lbl_btn, key=f"os_toggle_{conto_selezionato}", type="primary" if not is_enabled else "secondary", width="stretch", disabled=(not is_operativo)):
                    cfg["enabled"] = not is_enabled
                    state["config"] = cfg
                    salva_oneshot_state(conto_selezionato, state, bump_ui_seq=True)
                    st.rerun()
            with c_info:
                upd_ts = state.get("updated_at", 0)
                upd_str = _fmt_ts_rome(upd_ts * 1000.0) if upd_ts else "Mai eseguito"
                r_st = state.get("runner_status") or {}
                feed_lbl = f" · Feed {r_st.get('stream', '-')}" if is_enabled and r_st.get("stream") else ""
                if strategy_mode == "D1":
                    st.caption(
                        f"Regole attive: Daily (D1 Zero-H1) · Skip Inside Day · Open +/- {strat.get('k_open_mult', 0.45)}x W · "
                        f"SL {strat.get('stop_range_mult', 1.0)}x W · TP {strat.get('target_r', 2.0)}R · "
                        f"EOD 22:00 (Lun-Gio >= +0.50R Overnight BE +0.05R / Ven chiude) · Rischio {cfg.get('risk_per_trade_pct', 1.00)}% · "
                        f"Cap {cfg.get('max_positions', 5)} pos / {cfg.get('max_same_direction', 3)} dir · Ultimo agg.: {upd_str}{feed_lbl}"
                    )
                else:
                    tf_labels = sorted({f"H{int(m.get('timeframe_hours', 1) or 1)}" for m in enabled_markets}) or ["H1"]
                    cmp_lbl = "Capitalizzazione utili" if cfg.get("compound", False) else "Capitale Fisso"
                    trail_lbl = "H1" if int(strat.get("trail_timeframe_hours", 1) or 1) == 1 else "H2"
                    max_l_day = int(strat.get("max_losses_per_day_per_market", 1) or 0)
                    loss_lbl = f" · Max {max_l_day} loss/gg" if max_l_day > 0 else ""
                    st.caption(
                        f"Regole attive: B1 {'/'.join(tf_labels)} · {cmp_lbl} · Stop {strat.get('stop_range_mult', 0.5)}x range · "
                        f"Target {strat.get('target_r', 3.0)}R · TRAIL_0.5 ({trail_lbl}) · Rischio {cfg.get('risk_per_trade_pct', 0.80)}%{loss_lbl} · "
                        f"Cap {cfg.get('max_positions', 5)} pos / {cfg.get('max_same_direction', 3)} dir · "
                        f"Ultimo agg.: {upd_str}{feed_lbl}"
                    )

            st.markdown("#### 📊 Sintesi strumenti LIVE")
            ranges = state.get("ranges", {}) or {}
            quotes_st = state.get("quotes", {}) or {}
            if enabled_markets:
                st.html(
                    _build_sintesi_strumenti_html(
                        enabled_markets=enabled_markets,
                        ranges=ranges,
                        quotes_st=quotes_st,
                        prezzi_live=prezzi_live,
                        positions=positions,
                        closed_pf=closed_pf,
                        markets_by_epic=markets_by_epic,
                        eq_live=eq_live,
                        working_orders=working_orders,
                        strategy_mode=strategy_mode,
                    )
                )
            else:
                st.info("Nessuno strumento abilitato in configurazione.")

            st.markdown(f"#### ⏳ Ordini Pendenti ({len(working_orders)})")
            if not working_orders:
                st.info("Nessun ordine pendente.")
            else:
                r_wo = []
                for o in working_orders.values():
                    dec_o = int(markets_by_epic.get(o.get("epic", ""), {}).get("decimali", 2))
                    r_wo.append({
                        "Strumento": o.get("name", ""),
                        "Dir": o.get("direction", ""),
                        "Contratti": o.get("size", 0),
                        "Margine ~€": f"~{_fmt_eur(o.get('margin_eur', 0.0))} €",
                        "Rischio €": f"{_fmt_eur(o.get('risk_eur', 0.0))} €",
                        "Livello": f"{float(o.get('boundary', 0)):.{dec_o}f}",
                        "SL": f"{float(o.get('stop', 0)):.{dec_o}f}",
                        "TP": f"{float(o.get('target', 0)):.{dec_o}f}" if o.get("target") is not None else "-",
                        "Scade": _fmt_ts_rome(o.get("expires_at")),
                    })
                st.dataframe(pd.DataFrame(r_wo), width="stretch", hide_index=True)

        with sub_cfg:
            st.markdown("#### ⚙️ Capitale Dedicato & Modalità Strategia OneShot")
            st.caption(
                "Tutti i parametri operativi sono fissati da codice (come KJ55/TK21 in Trend). "
                "Imposta il capitale dedicato su questo conto e scegli la modalità H2 (Intraday) oppure Daily (D1 Zero-H1)."
            )
            with st.container(border=True):
                c_cap, c_mode, c_prev = st.columns([0.95, 1.05, 1.75], vertical_alignment="center")
                with c_cap:
                    new_cap = st.number_input(
                        "Capitale OneShot (€)",
                        min_value=500.0,
                        value=float(cfg.get("capital_eur", 15000.0)),
                        step=1000.0,
                        key=f"os_cap_{conto_selezionato}",
                        disabled=(not is_operativo),
                    )
                with c_mode:
                    sm_options = ["H2", "D1"]
                    sm_labels = {
                        "H2": "H2 — Intraday 2h",
                        "D1": "Daily (D1) — Zero H1",
                    }
                    new_sm = st.selectbox(
                        "Strategia / Timeframe",
                        options=sm_options,
                        index=sm_options.index(strategy_mode),
                        format_func=lambda k: sm_labels[k],
                        key=f"os_sm_{conto_selezionato}",
                        disabled=(not is_operativo),
                    )
                with c_prev:
                    risk_pct_prev = 1.00 if new_sm == "D1" else 0.80
                    risk_preview = float(new_cap) * (risk_pct_prev / 100.0)
                    mpos_preview = float(new_cap) * (float(cfg.get("max_margin_per_pos_pct", 35.0)) / 100.0)
                    mtot_preview = float(new_cap) * (float(cfg.get("max_total_margin_pct", 70.0)) / 100.0)
                    min_parts = [
                        f"{m['name']}: {compute_proportional_min_size(m, new_cap, cfg.get('size_step', 0.1), strategy_mode=new_sm):.1f}"
                        for m in enabled_markets
                    ]
                    min_txt = " · ".join(min_parts) if min_parts else "-"
                    min_lbl = "Min Size IG reali (D1)" if new_sm == "D1" else "Min Size automatiche (base 15k -> 4 / 4 / 0.8)"
                    st.markdown(
                        f"**Rischio/trade ({risk_pct_prev:.2f}%):** `{_fmt_eur(risk_preview)} €`  \n"
                        f"**Margine IG max (35% / 70%):** `{_fmt_eur(mpos_preview)} €` / `{_fmt_eur(mtot_preview)} €`  \n"
                        f"**{min_lbl}:** `{min_txt}`"
                    )
                if new_sm == "D1":
                    st.caption(
                        "Standard Daily (D1) congelati da codice: No compound · Zero H1 · Skip Inside Day · "
                        "Trigger Open +/- 0.45*W(B1) · SL 1.00*W · TP 2.00R · Rischio 1.00% · "
                        "A EOD 22:00 Lun-Gio >= +0.50R va Overnight BE (+0.05R), < +0.50R chiude EOD · "
                        "Chiusura totale Venerdi' 22:00 · Cap 5 pos / 3 dir · Min Size IG reali (0.5 / 0.1 / 1.0)."
                    )
                else:
                    st.caption(
                        "Standard H2 congelati da codice: No compound · Stop 0.5x range · Target 3.0R · "
                        "TRAIL_0.5 (H1) · Max 1 loss/gg per strumento · Cap 5 pos / 3 dir · Chiusura EOD · LIVE IG · "
                        "DAX 40 (07-19 H2) · Spot Gold (00-22 H2) · US 500 Cash (13-22 H2)."
                    )
                if st.button("💾 Salva Impostazioni OneShot", key=f"os_save_cfg_{conto_selezionato}", type="primary", width="content", disabled=(not is_operativo)):
                    new_cfg = get_default_oneshot_config()
                    new_cfg["enabled"] = bool(cfg.get("enabled", False))
                    new_cfg["execution_mode"] = str(cfg.get("execution_mode", "LIVE_IG") or "LIVE_IG")
                    new_cfg["capital_eur"] = float(new_cap)
                    apply_strategy_mode_to_config(new_cfg, new_sm)
                    state["config"] = new_cfg
                    state["capital_eur"] = float(new_cap)
                    state["peak_equity_eur"] = round(float(new_cap) + max(0.0, pnl_real), 2)
                    salva_oneshot_state(conto_selezionato, state, bump_ui_seq=True)
                    st.success(f"✅ OneShot aggiornato: {_fmt_eur(new_cap)} € · {sm_labels[new_sm]}.")
                    st.rerun()

        with sub_bt:
            st.markdown("#### 🧪 Backtest Offline Multi-Strumento (0 Chiamate IG)")
            st.caption("Usa le candele orarie già presenti in locale su disco (per i cross FX utilizza subito le candele H1 storiche già scaricate in Macchinetta).")
            bt_options = [m["name"] for m in markets]
            default_bt = [m["name"] for m in markets if m.get("asset_class") == "FX" or m.get("enabled")]
            sel_bt_names = st.multiselect("Strumenti da simulare nel Backtest", bt_options, default=default_bt[:7], key=f"os_bt_sel_{conto_selezionato}")
            if st.button("🚀 Esegui Backtest su Storico Locale", key=f"os_bt_run_{conto_selezionato}", type="primary"):
                candles_bt = {}
                daily_hist_bt = {}
                info_src = []
                bt_cfg = json.loads(json.dumps(cfg))
                for m in bt_cfg["markets"]:
                    if m["name"] in sel_bt_names:
                        m["enabled"] = True
                        bars_m, src_lbl = _carica_candele_per_backtest(conto_selezionato, m)
                        if bars_m:
                            candles_bt[m["epic"]] = bars_m
                        if strategy_mode == "D1":
                            d_bars_m, d_src_lbl = carica_candele_daily_per_oneshot(conto_selezionato, m["name"])
                            if d_bars_m:
                                daily_hist_bt[m["epic"]] = d_bars_m
                                if not bars_m:
                                    candles_bt[m["epic"]] = d_bars_m
                                    src_lbl = d_src_lbl
                        info_src.append(f"{m['name']}: {src_lbl}")
                    else:
                        m["enabled"] = False
                if not candles_bt:
                    st.warning("Nessuna candela oraria locale trovata per gli strumenti selezionati (gli indici accumulano candele H1 da Lightstreamer una volta acceso il motore; i cross FX sono già pronti se presenti nella cartella conto).")
                else:
                    if strategy_mode == "D1":
                        res_bt = run_backtest_oneshot_daily(candles_bt, bt_cfg, daily_history_by_epic=daily_hist_bt)
                    else:
                        res_bt = run_backtest_oneshot(candles_bt, bt_cfg)
                    st.info(" · ".join(info_src))
                    b1, b2, b3, b4 = st.columns(4)
                    b1.metric("Equity Finale", f"{_fmt_eur(res_bt['equity_finale'])} €", f"{res_bt['pnl_totale_eur']:+.2f} €")
                    b2.metric("Trade Chiusi", res_bt["trades"], f"{res_bt['wins']}W / {res_bt['losses']}L")
                    b3.metric("Win Rate", f"{res_bt['win_rate_pct']:.1f}%")
                    b4.metric("Max Drawdown", f"{_fmt_eur(res_bt['max_dd_eur'])} €", f"{res_bt['max_dd_pct']:.2f}%")
                    if res_bt["closed"]:
                        df_bt = pd.DataFrame([
                            {
                                "Strumento": t["name"],
                                "Dir": t["direction"],
                                "Size": t["size"],
                                "Ingresso": _fmt_ts_rome(t["entry_ts"]),
                                "Uscita": _fmt_ts_rome(t["exit_ts"]),
                                "Entry": t["entry_fill"],
                                "Exit": t["exit_fill"],
                                "Motivo": t["exit_reason"],
                                "P/L €": f"{t['pnl_eur']:+.2f}",
                            }
                            for t in reversed(res_bt["closed"][-100:])
                        ])
                        st.dataframe(df_bt, width="stretch", hide_index=True)

        with sub_hist:
            st.markdown(f"#### 📜 Storico Operazioni OneShot Chiuse ({len(closed_all)})")
            if not closed_all:
                st.info("Nessuna operazione OneShot chiusa in archivio.")
            else:
                st.html(_build_storico_chiuse_html(closed_all, markets_by_epic))
                html_5gg, keep_days_5gg = _build_storico_per_strumento_5gg_html(
                    closed_all, markets_by_epic, enabled_markets, max_days=5
                )
                if keep_days_5gg:
                    d_from = f"{keep_days_5gg[0][8:10]}/{keep_days_5gg[0][5:7]}"
                    d_to = f"{keep_days_5gg[-1][8:10]}/{keep_days_5gg[-1][5:7]}"
                    span_txt = d_from if d_from == d_to else f"{d_from} → {d_to}"
                    st.markdown(f"#### 📊 Operazioni Chiuse per Strumento — Ultimi 5 Giorni ({len(keep_days_5gg)}/5 gg · {span_txt})")
                    st.html(html_5gg)

        with sub_rst:
            st.caption("Azzera posizioni locali, working orders e P/L Pfoglio di OneShot preservando lo storico delle operazioni chiuse.")
            if eff_mode != "OMBRA_SIM" and (positions or working_orders):
                st.warning("⚠️ Hai posizioni o ordini reali OneShot aperti su IG: azzerare il DB locale NON li chiude sul server IG (chiudili prima dalla tab Pfoglio).")
            c_r1, c_r2 = st.columns(2)
            with c_r1:
                if st.button("🧨 Azzera Pfoglio OneShot (Preserva Storico)", key=f"os_reset_pf_{conto_selezionato}", type="primary", disabled=(not is_operativo)):
                    azzera_oneshot_state(conto_selezionato, preserva_storico=True)
                    st.success("✅ Pfoglio OneShot azzerato (storico chiuse preservato).")
                    st.rerun()
            with c_r2:
                if st.button("🗑️ Svuota Tutto Incluso Storico", key=f"os_reset_all_{conto_selezionato}", disabled=(not is_operativo)):
                    azzera_oneshot_state(conto_selezionato, preserva_storico=False)
                    st.success("🗑️ Stato e storico OneShot completamente svuotati.")
                    st.rerun()

    _render_fragment()
