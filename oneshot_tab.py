import datetime
import json
import os
import time

import pandas as pd
import streamlit as st

from macchinetta_oneshot import (
    carica_candele_oneshot,
    carica_oneshot_state,
    equity_eur,
    eur_per_price_unit,
    get_default_oneshot_config,
    leggi_oneshot_journal,
    rome_parts,
    run_backtest_oneshot,
    salva_oneshot_state,
    azzera_oneshot_state,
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
    """
    Carica candele orarie H1 locali a ZERO chiamate IG:
    - prima da candele_oneshot_<nome>_HOUR.json (accumulate via Lightstreamer),
    - fallback per FX/esistenti da <conto>/candele_<nome>_HOUR.json.
    """
    nome = market["name"]
    c_os = carica_candele_oneshot(conto, nome, "HOUR")
    if c_os:
        return c_os, "Streaming OneShot locale"

    clean = str(nome).replace("/", "_").replace(" ", "_")
    for p in (
        os.path.join(conto, f"candele_{clean}_HOUR.json") if conto else f"candele_{clean}_HOUR.json",
        f"candele_{clean}_HOUR.json",
    ):
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                out = []
                for rc in (raw or []):
                    snap = str(rc.get("snapshotTime", ""))
                    if not snap:
                        continue
                    dt = datetime.datetime.strptime(snap[:19], "%Y/%m/%d %H:%M:%S").replace(tzinfo=_TZ_ROME)
                    o_p = (float(rc["openPrice"]["bid"]) + float(rc["openPrice"]["ask"])) / 2.0
                    h_p = (float(rc["highPrice"]["bid"]) + float(rc["highPrice"]["ask"])) / 2.0
                    l_p = (float(rc["lowPrice"]["bid"]) + float(rc["lowPrice"]["ask"])) / 2.0
                    c_p = (float(rc["closePrice"]["bid"]) + float(rc["closePrice"]["ask"])) / 2.0
                    if all(0 < v < 1e8 for v in (o_p, h_p, l_p, c_p)):
                        out.append({"ts": int(dt.timestamp() * 1000), "open": o_p, "high": h_p, "low": l_p, "close": c_p})
                if out:
                    out.sort(key=lambda x: x["ts"])
                    return out, f"Storico locale ({len(out)} H1)"
            except Exception:
                pass
    return [], "Nessuna candela locale"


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


def renderizza_tab_oneshot(conto_selezionato: str, is_operativo: bool = True):
    """Renderizza la tab isolata OneShot (strategia ORB B1 in Simulazione Ombra + Backtest)."""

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
        exec_mode = str(cfg.get("execution_mode", "OMBRA_SIM"))

        mode_badge = (
            "<span style='background: rgba(192,132,252,0.18); border: 1px solid #c084fc; color: #e9d5ff; padding: 3px 10px; border-radius: 999px; font-size: 0.78rem; font-weight: 700;'>"
            "🟣 SIMULAZIONE OMBRA ISOLATA · 0 ordini reali su IG</span>"
            if exec_mode == "OMBRA_SIM"
            else "<span style='background: rgba(234,179,8,0.18); border: 1px solid #eab308; color: #fef08a; padding: 3px 10px; border-radius: 999px; font-size: 0.78rem; font-weight: 700;'>"
            "🟡 MODALITÀ DEMO IG</span>"
        )
        run_badge = (
            "<span style='background: rgba(34,197,94,0.18); border: 1px solid #22c55e; color: #86efac; padding: 3px 10px; border-radius: 999px; font-size: 0.78rem; font-weight: 700;'>🟢 ATTIVO</span>"
            if is_enabled
            else "<span style='background: rgba(148,163,184,0.18); border: 1px solid #64748b; color: #cbd5e1; padding: 3px 10px; border-radius: 999px; font-size: 0.78rem; font-weight: 700;'>⏸️ IN PAUSA (Spento)</span>"
        )
        st.markdown(
            f"<div style='text-align:center; margin-bottom: 10px;'>Conto riferimento: <b>{conto_selezionato}</b> &nbsp; {mode_badge} &nbsp; {run_badge}</div>",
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
            (1.00, "💰 Equity Virtuale", f"{_fmt_eur(eq_live)} €", "#FFD700"),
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

        sub_pf, sub_cfg, sub_bt, sub_hist, sub_rst = st.tabs([
            "💼 Pfoglio & Live", "⚙️ Parametri & Strumenti", "🧪 Backtest Locale", "📜 Storico & Journal", "🧨 Azzera DB"
        ])

        with sub_pf:
            c_tog, c_info = st.columns([1.4, 3.6], vertical_alignment="center")
            with c_tog:
                lbl_btn = "⏸️ Disattiva OneShot" if is_enabled else "▶️ Attiva Simulazione OneShot"
                if st.button(lbl_btn, key=f"os_toggle_{conto_selezionato}", type="primary" if not is_enabled else "secondary", use_container_width=True, disabled=(not is_operativo)):
                    cfg["enabled"] = not is_enabled
                    state["config"] = cfg
                    salva_oneshot_state(conto_selezionato, state, bump_ui_seq=True)
                    st.rerun()
            with c_info:
                upd_ts = state.get("updated_at", 0)
                upd_str = _fmt_ts_rome(upd_ts * 1000.0) if upd_ts else "Mai eseguito"
                r_st = state.get("runner_status") or {}
                feed_lbl = f" · Feed {r_st.get('stream', '-')}" if is_enabled and r_st.get("stream") else ""
                st.caption(
                    f"Regole attive: B1 finestre H1 · Stop {strat.get('stop_range_mult', 0.5)}x range · "
                    f"Target {strat.get('target_r', 2.0)}R · TRAIL_0.5 · Rischio {cfg.get('risk_per_trade_pct', 0.1)}% · "
                    f"Cap {cfg.get('max_positions', 5)} pos / {cfg.get('max_same_direction', 3)} dir · "
                    f"Ultimo agg.: {upd_str}{feed_lbl}"
                )

            st.markdown("#### 📊 Sintesi Strumenti")
            ranges = state.get("ranges", {}) or {}
            quotes_st = state.get("quotes", {}) or {}
            rows_mkt = []
            for m in enabled_markets:
                ep = m["epic"]
                rng = ranges.get(ep, {})
                q_m = quotes_st.get(ep, {})
                dec_m = int(m.get("decimali", 2) or 2)
                live_s = f"{q_m['bid']:.{dec_m}f} / {q_m['ask']:.{dec_m}f}" if (q_m.get("bid") and q_m.get("ask")) else (
                    f"{float(prezzi_live[m['name']]):.{dec_m}f}" if isinstance(prezzi_live.get(m["name"]), (int, float)) else "-"
                )
                range_s = f"{float(rng['low']):.{dec_m}f} - {float(rng['high']):.{dec_m}f}" if (rng.get("low") is not None and rng.get("high") is not None) else "-"
                st_lbl = rng.get("status", "idle")
                if ep in positions:
                    st_lbl = f"IN POS ({positions[ep]['direction']})"
                rows_mkt.append({
                    "Strumento": m["name"],
                    "EPIC IG": f"{ep} ({m.get('currency', 'EUR')})",
                    "Sessione (Roma)": f"{m['range_start_hour_rome']:02d}:00 - {m['eod_hour_rome']:02d}:00",
                    "Min / Max Size": "{} / {}".format(
                        m.get("min_size", 1.0),
                        "Libero" if float(m.get("max_size", 0.0) or 0.0) <= 0 else m.get("max_size"),
                    ),
                    "Min Stop IG": f"{m['min_stop_dist']}",
                    "Quote Live": live_s,
                    "Range B1": range_s,
                    "Stato": st_lbl,
                })
            if rows_mkt:
                st.dataframe(pd.DataFrame(rows_mkt), use_container_width=True, hide_index=True)
            else:
                st.info("Nessuno strumento abilitato al momento in Parametri & Strumenti.")

            st.markdown(f"#### ⏳ Working Orders OCO Simulati ({len(working_orders)})")
            if not working_orders:
                st.info("Nessun ordine pendente simulato.")
            else:
                r_wo = []
                for o in working_orders.values():
                    dec_o = int(markets_by_epic.get(o.get("epic", ""), {}).get("decimali", 2))
                    r_wo.append({
                        "Strumento": o.get("name", ""),
                        "Dir": o.get("direction", ""),
                        "Size": o.get("size", 0),
                        "Livello": f"{float(o.get('boundary', 0)):.{dec_o}f}",
                        "SL": f"{float(o.get('stop', 0)):.{dec_o}f}",
                        "TP": f"{float(o.get('target', 0)):.{dec_o}f}" if o.get("target") is not None else "-",
                        "Scade": _fmt_ts_rome(o.get("expires_at")),
                    })
                st.dataframe(pd.DataFrame(r_wo), use_container_width=True, hide_index=True)

            st.markdown(f"#### 📌 Posizioni OneShot Simulate ({len(positions)})")
            if not positions:
                st.info("Nessuna posizione simulata aperta.")
            else:
                r_pos = []
                for ep, p in positions.items():
                    mkt = markets_by_epic.get(ep, {})
                    dec_p = int(mkt.get("decimali", 2))
                    pnl_p = _calcola_pnl_aperto_oneshot({ep: p}, markets_by_epic, quotes_st, prezzi_live)
                    exit_lbl = (
                        f"In corso (EOD {int(mkt.get('eod_hour_rome', 17)):02d}:00)"
                        if strat.get("respect_eod", True)
                        else "In corso"
                    )
                    r_pos.append({
                        "Strumento": p.get("name", ""),
                        "Dir": p.get("direction", ""),
                        "Size": p.get("size", 0),
                        "Ora Entrata": _fmt_ts_rome(p.get("entry_ts")),
                        "Ora Uscita": exit_lbl,
                        "Entry": f"{float(p.get('entry_fill', 0)):.{dec_p}f}",
                        "SL": f"{float(p.get('stop', 0)):.{dec_p}f}" + (" (TRAIL)" if p.get("trail_active") else ""),
                        "TP": f"{float(p.get('target', 0)):.{dec_p}f}" if p.get("target") is not None else "EOD",
                        "P/L €": f"{pnl_p:+.2f}",
                    })
                st.dataframe(pd.DataFrame(r_pos), use_container_width=True, hide_index=True)

        with sub_cfg:
            st.markdown("#### ⚙️ Parametri Strategia OneShot (ORB B1 — Liberamente Ottimizzabile)")
            p1, p2, p3, p4 = st.columns(4)
            with p1:
                new_cap = st.number_input("Capitale Virtuale (€)", min_value=500.0, value=float(cfg.get("capital_eur", 15000.0)), step=1000.0, key=f"os_cap_{conto_selezionato}", disabled=(not is_operativo))
                new_risk = st.number_input("Rischio per Trade (%)", min_value=0.01, max_value=5.0, value=float(cfg.get("risk_per_trade_pct", 0.75)), step=0.05, format="%.2f", key=f"os_risk_{conto_selezionato}", disabled=(not is_operativo))
                new_max_mtot = st.number_input("Max Margine Totale (%)", min_value=10.0, max_value=100.0, value=float(cfg.get("max_total_margin_pct", 70.0)), step=5.0, format="%.0f", key=f"os_mmtot_{conto_selezionato}", disabled=(not is_operativo))
            with p2:
                new_max_pos = st.number_input("Max Posizioni Totali", min_value=1, max_value=20, value=int(cfg.get("max_positions", 5)), step=1, key=f"os_maxp_{conto_selezionato}", disabled=(not is_operativo))
                new_max_dir = st.number_input("Max Stessa Direzione", min_value=1, max_value=10, value=int(cfg.get("max_same_direction", 3)), step=1, key=f"os_maxd_{conto_selezionato}", disabled=(not is_operativo))
                new_max_mpos = st.number_input("Max Margine/Pos (%)", min_value=5.0, max_value=100.0, value=float(cfg.get("max_margin_per_pos_pct", 35.0)), step=5.0, format="%.0f", key=f"os_mmpos_{conto_selezionato}", disabled=(not is_operativo))
            with p3:
                new_stop_m = st.number_input("Stop (x Range)", min_value=0.1, max_value=3.0, value=float(strat.get("stop_range_mult", 0.5)), step=0.1, format="%.2f", key=f"os_stopm_{conto_selezionato}", disabled=(not is_operativo))
                new_tgt_r = st.number_input("Target (multiplo R)", min_value=0.5, max_value=10.0, value=float(strat.get("target_r", 2.0)), step=0.25, format="%.2f", key=f"os_tgtr_{conto_selezionato}", disabled=(not is_operativo))
            with p4:
                new_trail_en = st.checkbox("Trailing TRAIL_0.5", value=bool(strat.get("trailing_enabled", True)), key=f"os_tren_{conto_selezionato}", disabled=(not is_operativo))
                new_min_wo = st.checkbox("Blocca se minimi IG non gestibili", value=bool(strat.get("require_min_working_dist", True)), key=f"os_minwo_{conto_selezionato}", disabled=(not is_operativo))
                new_eod = st.checkbox("Chiusura EOD (no overnight)", value=bool(strat.get("respect_eod", True)), key=f"os_eod_{conto_selezionato}", disabled=(not is_operativo))

            st.markdown("#### 🌍 Strumenti Abilitati (Indici, Gold & FX)")
            updated_markets = []
            for idx_m, m in enumerate(markets):
                mc1, mc2, mc3, mc4, mc5, mc6, mc7 = st.columns([1.5, 1.1, 0.75, 0.75, 0.85, 0.85, 0.95], vertical_alignment="center")
                with mc1:
                    en_m = st.checkbox(f"{m['name']} ({m.get('asset_class', 'INDEX')})", value=bool(m.get("enabled", False)), key=f"os_m_en_{conto_selezionato}_{idx_m}", disabled=(not is_operativo))
                with mc2:
                    st.caption(f"`{m['epic']}` · {m.get('currency', 'EUR')} · {m.get('margin_pct', 5.0)}%")
                with mc3:
                    sh_m = st.number_input("Start h", min_value=0, max_value=22, value=int(m.get("range_start_hour_rome", 9)), step=1, key=f"os_m_sh_{conto_selezionato}_{idx_m}", disabled=(not is_operativo))
                with mc4:
                    eh_m = st.number_input("EOD h", min_value=1, max_value=23, value=int(m.get("eod_hour_rome", 17)), step=1, key=f"os_m_eh_{conto_selezionato}_{idx_m}", disabled=(not is_operativo))
                with mc5:
                    minz_m = st.number_input("Min Size", min_value=0.1, max_value=50.0, value=float(m.get("min_size", 1.0)), step=0.1, format="%.1f", key=f"os_m_mz_{conto_selezionato}_{idx_m}", disabled=(not is_operativo))
                with mc6:
                    maxz_m = st.number_input("Max Size (0=∞)", min_value=0.0, max_value=200.0, value=max(0.0, float(m.get("max_size", 0.0) or 0.0)), step=0.5, format="%.1f", key=f"os_m_xz_{conto_selezionato}_{idx_m}", disabled=(not is_operativo))
                with mc7:
                    ms_m = st.number_input("Min Stop IG", min_value=0.0, value=float(m.get("min_stop_dist", 0.0)), step=0.5 if float(m.get("pip_value", 1.0)) >= 0.01 else 0.0001, format="%.4f" if float(m.get("pip_value", 1.0)) < 0.01 else "%.1f", key=f"os_m_ms_{conto_selezionato}_{idx_m}", disabled=(not is_operativo))
                m_new = dict(m)
                m_new["enabled"] = bool(en_m)
                m_new["range_start_hour_rome"] = int(sh_m)
                m_new["eod_hour_rome"] = max(int(sh_m) + 2, int(eh_m))
                m_new["min_size"] = float(minz_m)
                m_new["max_size"] = 0.0 if float(maxz_m) <= 0 else max(float(minz_m), float(maxz_m))
                m_new["min_stop_dist"] = float(ms_m)
                updated_markets.append(m_new)

            if st.button("💾 Salva Parametri e Strumenti OneShot", key=f"os_save_cfg_{conto_selezionato}", type="primary", disabled=(not is_operativo)):
                cfg["schema_version"] = 8
                cfg["capital_eur"] = float(new_cap)
                cfg["risk_per_trade_pct"] = float(new_risk)
                cfg["max_total_margin_pct"] = float(new_max_mtot)
                cfg["max_margin_per_pos_pct"] = float(new_max_mpos)
                cfg["max_positions"] = int(new_max_pos)
                cfg["max_same_direction"] = int(new_max_dir)
                cfg["strategy"]["stop_range_mult"] = float(new_stop_m)
                cfg["strategy"]["target_r"] = float(new_tgt_r)
                cfg["strategy"]["trailing_enabled"] = bool(new_trail_en)
                cfg["strategy"]["require_min_working_dist"] = bool(new_min_wo)
                cfg["strategy"]["respect_eod"] = bool(new_eod)
                cfg["markets"] = updated_markets
                state["config"] = cfg
                state["capital_eur"] = float(new_cap)
                state["peak_equity_eur"] = round(float(new_cap) + max(0.0, pnl_real), 2)
                salva_oneshot_state(conto_selezionato, state, bump_ui_seq=True)
                st.success("✅ Configurazione OneShot salvata.")
                st.rerun()

        with sub_bt:
            st.markdown("#### 🧪 Backtest Offline Multi-Strumento (0 Chiamate IG)")
            st.caption("Usa le candele orarie già presenti in locale su disco (per i cross FX utilizza subito le candele H1 storiche già scaricate in Macchinetta).")
            bt_options = [m["name"] for m in markets]
            default_bt = [m["name"] for m in markets if m.get("asset_class") == "FX" or m.get("enabled")]
            sel_bt_names = st.multiselect("Strumenti da simulare nel Backtest", bt_options, default=default_bt[:7], key=f"os_bt_sel_{conto_selezionato}")
            if st.button("🚀 Esegui Backtest su Storico Locale", key=f"os_bt_run_{conto_selezionato}", type="primary"):
                candles_bt = {}
                info_src = []
                bt_cfg = json.loads(json.dumps(cfg))
                for m in bt_cfg["markets"]:
                    if m["name"] in sel_bt_names:
                        m["enabled"] = True
                        bars_m, src_lbl = _carica_candele_per_backtest(conto_selezionato, m)
                        if bars_m:
                            candles_bt[m["epic"]] = bars_m
                        info_src.append(f"{m['name']}: {src_lbl}")
                    else:
                        m["enabled"] = False
                if not candles_bt:
                    st.warning("Nessuna candela oraria locale trovata per gli strumenti selezionati (gli indici accumulano candele H1 da Lightstreamer una volta acceso il motore; i cross FX sono già pronti se presenti nella cartella conto).")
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
                        st.dataframe(df_bt, use_container_width=True, hide_index=True)

        with sub_hist:
            st.markdown(f"#### 📜 Storico Operazioni OneShot Chiuse ({len(closed_all)})")
            if not closed_all:
                st.info("Nessuna operazione OneShot chiusa in archivio.")
            else:
                df_hist = pd.DataFrame([
                    {
                        "Strumento": c.get("name", ""),
                        "Dir": c.get("direction", ""),
                        "Size": c.get("size", 0),
                        "Ingresso": _fmt_ts_rome(c.get("entry_ts")),
                        "Uscita": _fmt_ts_rome(c.get("exit_ts")),
                        "Entry": c.get("entry_fill", 0),
                        "Exit": c.get("exit_fill", 0),
                        "Motivo": c.get("exit_reason", ""),
                        "P/L €": f"{float(c.get('pnl_eur', 0.0)):+.2f}",
                    }
                    for c in reversed(closed_all[-150:])
                ])
                st.dataframe(df_hist, use_container_width=True, hide_index=True)

            st.markdown("#### 🧾 Ultime Voci Journal / Skip IG")
            j_rows = leggi_oneshot_journal(conto_selezionato, limit=80)
            if not j_rows:
                st.info("Journal vuoto.")
            else:
                st.dataframe(
                    pd.DataFrame([
                        {
                            "Ora": _fmt_ts_rome(j.get("ts")),
                            "Evento": j.get("kind", ""),
                            "Strumento": j.get("name") or j.get("epic", ""),
                            "Dir": j.get("direction", "-"),
                            "Dettaglio": j.get("reason") or j.get("message") or j.get("boundary") or "-",
                        }
                        for j in j_rows
                    ]),
                    use_container_width=True,
                    hide_index=True,
                )

        with sub_rst:
            st.caption("Azzera posizioni simulate, working orders e P/L Pfoglio di OneShot preservando lo storico delle operazioni chiuse.")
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
