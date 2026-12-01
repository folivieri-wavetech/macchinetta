import os
import time
import streamlit as st

from goldfinger_tab import (
    ROOT_DIR,
    now_it,
    leggi_json_sicuro,
    scrivi_json_sicuro,
    calcola_livello_chirurgico_gold,
    calcola_scaglioni_interi,
    recupera_prezzo_live_gold,
)


def get_goldrush_paths(conto):
    base = os.path.join(ROOT_DIR, conto)
    if not os.path.exists(base):
        base = os.path.join("/data", conto)
    return {
        "config": os.path.join(base, "config_goldrush.json"),
        "stato": os.path.join(base, "stato_goldrush.json"),
        "log": os.path.join(base, "goldrush.log"),
        "stato_sistema": os.path.join(base, "stato_sistema.json"),
        "posizioni": os.path.join(base, "posizioni_aperte.json"),
    }


@st.fragment(run_every=10)
def renderizza_tab_goldrush(conto):
    paths = get_goldrush_paths(conto)
    cfg = leggi_json_sicuro(paths["config"])
    stato = leggi_json_sicuro(paths["stato"])
    st_sys = leggi_json_sicuro(paths["stato_sistema"])
    pos_live = leggi_json_sicuro(paths["posizioni"])
    if not isinstance(pos_live, list):
        pos_live = []

    tot_long = 0
    tot_short = 0
    for p in pos_live:
        inst = str(p.get("instrument", "")).upper()
        epic = str(p.get("epic", "")).upper()
        if "GOLD" in inst or "GOLD" in epic or "CFEGOLD" in epic:
            sz = int(float(p.get("size", 0)))
            d = p.get("direction", "").upper()
            if d in ("BUY", "LONG"):
                tot_long += sz
            elif d in ("SELL", "SHORT"):
                tot_short += sz

    delta_calcolato = max(0, tot_long - tot_short)
    bid_live, ask_live, ora_agg = recupera_prezzo_live_gold(conto, st_sys, stato, pos_live)

    is_attivo = cfg.get("attivo", False)
    stato_operativo = stato.get("stato_operativo", "IDLE")
    long_attivo = stato.get("long_attivo")
    cfg_gf = leggi_json_sicuro(os.path.join(os.path.dirname(paths["config"]), "config_goldfinger.json"))
    is_goldfinger_attivo = bool(cfg_gf.get("attivo", False))

    ruolo = st.session_state.get("ruolo", "VIEWER")
    is_operativo = (ruolo in ["MANAGER", "REGISTA", "OWNER", "GUEST"])
    help_gr_viewer = "Disabilitato: profilo Viewer non operativo" if not is_operativo else None

    st.markdown("""
        <div style='display: flex; align-items: center; justify-content: space-between; margin-top: -10px; margin-bottom: 12px;'>
            <div>
                <h1 style='color: #38bdf8; margin: 0; font-size: 1.8rem; font-weight: 800;'>⚡ Goldrush - Inversione Dinamica H1 Spot Gold</h1>
                <p style='color: #94a3b8; margin: 2px 0 0 0; font-size: 0.88rem;'>Partenza a scaglioni Short con monetizzazione H1, flip Long (SL tick-by-tick, TP a fine H1) e riarmo dinamico • <i>Auto-refresh ogni 10s</i></p>
            </div>
        </div>
    """, unsafe_allow_html=True)

    c1, c2, c3, c4 = st.columns(4)
    with c1:
        bid_str = f"{float(bid_live):.2f}" if bid_live else "--"
        ask_str = f"{float(ask_live):.2f}" if ask_live else "--"
        info_sub = f"IG Live • {ora_agg}" if ora_agg else "Prezzo Bid / Ask IG"
        st.markdown(
            f"<div style='background: #0f172a; border: 1px solid #1e293b; border-radius: 6px; padding: 8px 12px; min-height: 64px; text-align: center;'>"
            f"<div style='color: #94a3b8; font-size: 0.72rem; font-weight: 600; text-transform: uppercase;'>🟡 Spot Gold Live</div>"
            f"<div style='font-size: 1.05rem; font-weight: 700; margin-top: 3px;'><span style='color: #fa8072;'>{bid_str}</span> <span style='color: #64748b; font-size: 0.90rem;'>/</span> <span style='color: #22c55e;'>{ask_str}</span></div>"
            f"<div style='color: #64748b; font-size: 0.68rem; margin-top: 2px;'>{info_sub}</div>"
            f"</div>",
            unsafe_allow_html=True
        )
    with c2:
        if not is_attivo:
            st_text, st_desc, st_col = "🔴 INATTIVO", "Robot fermo", "#ef4444"
        elif stato_operativo == "ARMED_ROLLOVER":
            st_text, st_desc, st_col = "🟡 ARMATO (Rollover)", "Pausa serale 22:55-00:15", "#eab308"
        elif long_attivo or stato_operativo == "FASE_LONG":
            st_text, st_desc, st_col = "🔵 FASE LONG", "Inversione H1 attiva", "#38bdf8"
        else:
            st_text, st_desc, st_col = "🟢 ATTIVO H24", "Guardia Short a mercato", "#22c55e"
        st.markdown(
            f"<div style='background: #0f172a; border: 1px solid #1e293b; border-radius: 6px; padding: 8px 12px; min-height: 64px; text-align: center;'>"
            f"<div style='color: #94a3b8; font-size: 0.72rem; font-weight: 600; text-transform: uppercase;'>⚡ Stato Goldrush</div>"
            f"<div style='color: {st_col}; font-size: 1.05rem; font-weight: 700; margin-top: 3px;'>{st_text}</div>"
            f"<div style='color: #64748b; font-size: 0.68rem; margin-top: 2px;'>{st_desc}</div>"
            f"</div>",
            unsafe_allow_html=True
        )
    with c3:
        st.markdown(
            f"<div style='background: rgba(14, 165, 233, 0.06); border: 1px solid rgba(56, 189, 248, 0.35); border-radius: 6px; padding: 8px 12px; min-height: 64px; text-align: center;'>"
            f"<div style='color: #7dd3fc; font-size: 0.74rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.3px;'>⚖️ Delta Scoperto IG</div>"
            f"<div style='color: #38bdf8; font-size: 1.25rem; font-weight: 800; margin-top: 2px;'>{delta_calcolato} mini</div>"
            f"<div style='color: #94a3b8; font-size: 0.72rem; margin-top: 2px;'><span style='color: #4ade80; font-weight: 600;'>+{tot_long} L</span> <span style='color: #64748b;'>/</span> <span style='color: #f87171; font-weight: 600;'>-{tot_short} S</span></div>"
            f"</div>",
            unsafe_allow_html=True
        )
    with c4:
        pnl_inc = stato.get("totale_incassato", 0.0)
        pnl_col = "#94a3b8" if pnl_inc == 0 else ("#22c55e" if pnl_inc > 0 else "#ef4444")
        st.markdown(
            f"<div style='background: #0f172a; border: 1px solid #1e293b; border-radius: 6px; padding: 8px 12px; min-height: 64px; text-align: center;'>"
            f"<div style='color: #94a3b8; font-size: 0.72rem; font-weight: 600; text-transform: uppercase;'>💰 Cash Incassato</div>"
            f"<div style='color: {pnl_col}; font-size: 1.05rem; font-weight: 700; margin-top: 3px;'>{pnl_inc:+.2f} €</div>"
            f"<div style='color: #64748b; font-size: 0.68rem; margin-top: 2px;'>Sessione Goldrush</div>"
            f"</div>",
            unsafe_allow_html=True
        )

    st.markdown("<hr style='margin: 10px 0; border-color: #334155;'>", unsafe_allow_html=True)

    col_ctrl, col_ladder = st.columns([5.5, 6.5])

    with col_ctrl:
        st.markdown("<h4 style='color: #38bdf8; margin-bottom: 8px;'>⚙️ Parametri Goldrush</h4>", unsafe_allow_html=True)

        saved_pz1 = float(cfg.get("livello_1_prezzo") or 0.0)
        saved_passo = float(cfg.get("passo_pip") or 6.0)
        saved_size = int(cfg.get("size_scaglione") or 5)
        saved_soglia_inv = float(cfg.get("soglia_inversione_short") or 20.0)
        saved_tp_long = float(cfg.get("tp_long_h1") or 15.0)
        saved_sl_long = float(cfg.get("sl_long_pips") or 5.0)

        sugg_lvl, rif_val, min_stru_val, rif_tipo, l55_val, l21_val, l9_val = calcola_livello_chirurgico_gold(conto, px_live=bid_live)
        if sugg_lvl is not None:
            min55_str = f"{l55_val:.2f}" if l55_val is not None else "--"
            min21_str = f"{l21_val:.2f}" if l21_val is not None else "--"
            min9_str = f"{l9_val:.2f}" if l9_val is not None else "--"
            confronto_armato_html = ""
            if is_attivo and saved_pz1 > 0:
                diff_pts = saved_pz1 - sugg_lvl
                diff_sign = f"+{diff_pts:.2f}" if diff_pts >= 0 else f"{diff_pts:.2f}"
                confronto_armato_html = f"<span style='color: #94a3b8; font-size: 0.74rem; font-weight: 500;'>(In esecuzione @ <b style='color: #facc15;'>{saved_pz1:.2f}</b> • Delta: {diff_sign} pip)</span>"

            st.markdown(
                f"<div style='background: rgba(14, 165, 233, 0.08); border: 1px solid rgba(56, 189, 248, 0.3); border-radius: 8px; padding: 10px 14px; margin-bottom: 12px;'>"
                f"<div style='display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px;'>"
                f"<span style='color: #38bdf8; font-weight: 700; font-size: 0.84rem;'>🎯 LIVELLO CHIRURGICO:</span>"
                f"<div style='display: flex; align-items: baseline; gap: 8px;'>"
                f"<span style='color: #FFD700; font-weight: 800; font-size: 1.15rem;'>{sugg_lvl:.2f}</span>"
                f"{confronto_armato_html}"
                f"</div>"
                f"</div>"
                f"<div style='margin-top: 6px; padding-top: 6px; border-top: 1px solid rgba(56, 189, 248, 0.15); font-size: 0.74rem; color: #94a3b8; line-height: 1.5;'>"
                f"<div>Riferimento: <b>{rif_tipo} ({rif_val:.2f}) - 5 pip</b></div>"
                f"<div>Minimi: <b>Min21: {min21_str}</b> &nbsp;|&nbsp; <b>Min55: {min55_str}</b> &nbsp;|&nbsp; <b>Min9: {min9_str}</b></div>"
                f"</div>"
                f"</div>",
                unsafe_allow_html=True
            )

        ss_key = f"gr_pz1_{conto}"
        val_default = st.session_state.get(ss_key)
        if val_default is None:
            if saved_pz1 > 0 and (not bid_live or float(saved_pz1) < float(bid_live)):
                val_default = float(saved_pz1)
            elif sugg_lvl is not None and (not bid_live or float(sugg_lvl) < float(bid_live)):
                val_default = float(sugg_lvl)
            elif bid_live:
                val_default = float(round(float(bid_live) - 5.0, 2))
            else:
                val_default = 0.0

        scaglioni_att = stato.get("scaglioni", [])
        aperti_att = [s for s in scaglioni_att if s.get("stato") in ("APERTO", "PROTETTO_BE", "RECUPERATO")]
        has_aperti = is_attivo and (len(aperti_att) > 0 or bool(long_attivo))

        pz_l1 = st.number_input(
            "🎯 Prezzo Livello 1 (Partenza Short)",
            min_value=0.0,
            max_value=10000.0,
            value=float(val_default),
            step=1.0,
            format="%.2f",
            key=f"input_{ss_key}",
            disabled=(has_aperti or not is_operativo),
        )

        cp, cs = st.columns(2)
        with cp:
            passo = st.number_input("Passo Difesa (pip)", min_value=1.0, max_value=50.0, value=saved_passo, step=1.0, key=f"gr_passo_{conto}", disabled=(has_aperti or not is_operativo))
        with cs:
            size_u = st.number_input("Size Tranche (Interi)", min_value=1, max_value=20, value=saved_size, step=1, key=f"gr_size_{conto}", disabled=(has_aperti or not is_operativo))

        delta_input = st.number_input("Delta Contratti da Coprire", min_value=1, max_value=100, value=int(delta_calcolato if delta_calcolato > 0 else 15), step=1, key=f"gr_delta_{conto}", disabled=(has_aperti or not is_operativo))

        # --- PARAMETRI ESCLUSIVI GOLDRUSH (MODIFICABILI IN BASE ALLA VOLATILITÀ) ---
        st.markdown("<hr style='margin: 10px 0 8px 0; border-color: #334155;'>", unsafe_allow_html=True)
        st.markdown("<div style='color: #38bdf8; font-weight: 700; font-size: 0.86rem; margin-bottom: 6px;'>⚡ Regole Inversione H1 Goldrush</div>", unsafe_allow_html=True)
        g1, g2, g3 = st.columns(3)
        with g1:
            soglia_inv_inp = st.number_input(
                "Soglia Inv. H1 (pip)",
                min_value=1.0,
                max_value=100.0,
                value=saved_soglia_inv,
                step=1.0,
                format="%.1f",
                key=f"gr_inv_{conto}",
                disabled=(not is_operativo),
                help="Discesa minima a fine H1 sotto il prezzo Short per monetizzare e girarsi Long (default 20)"
            )
        with g2:
            tp_long_inp = st.number_input(
                "TP Long H1 (pip)",
                min_value=1.0,
                max_value=100.0,
                value=saved_tp_long,
                step=1.0,
                format="%.1f",
                key=f"gr_tpl_{conto}",
                disabled=(not is_operativo),
                help="Guadagno minimo a chiusura candela H1 per incassare il Long e restare armati su SL (default 15)"
            )
        with g3:
            sl_long_inp = st.number_input(
                "SL Long Live (pip)",
                min_value=1.0,
                max_value=50.0,
                value=saved_sl_long,
                step=1.0,
                format="%.1f",
                key=f"gr_sll_{conto}",
                disabled=(not is_operativo),
                help="Stop Loss tick-by-tick sul Long appena aperto; al tocco chiude Long e attiva Short (default 5)"
            )

        diff_regole_gr = (
            abs(float(soglia_inv_inp) - saved_soglia_inv) > 0.01 or
            abs(float(tp_long_inp) - saved_tp_long) > 0.01 or
            abs(float(sl_long_inp) - saved_sl_long) > 0.01
        )
        if is_attivo and diff_regole_gr:
            if st.button("💾 Aggiorna Regole Inversione Goldrush", key=f"btn_gr_upd_rules_{conto}", type="primary", use_container_width=True, disabled=(not is_operativo)):
                new_cfg = cfg.copy()
                new_cfg["soglia_inversione_short"] = float(soglia_inv_inp)
                new_cfg["tp_long_h1"] = float(tp_long_inp)
                new_cfg["sl_long_pips"] = float(sl_long_inp)
                new_cfg["aggiornato_il"] = now_it().strftime("%Y-%m-%d %H:%M:%S")
                scrivi_json_sicuro(paths["config"], new_cfg)
                st.success(f"✅ Regole Goldrush aggiornate: Inv -{soglia_inv_inp:.1f}p | TP Long +{tp_long_inp:.1f}p | SL Long -{sl_long_inp:.1f}p")
                time.sleep(0.4)
                st.rerun()

        # --- TS / TP MANUALI ---
        st.markdown("<hr style='margin: 10px 0 8px 0; border-color: #334155;'>", unsafe_allow_html=True)
        col_ts, col_tp = st.columns(2)
        with col_ts:
            st.markdown("<div style='min-height: 24px; display: flex; align-items: center; margin-bottom: 4px;'><span style='color: #f59e0b; font-weight: 700; font-size: 0.84rem;'>🛡️ Trailing Stop (TS)</span></div>", unsafe_allow_html=True)
            saved_ts_raw = cfg.get("ts_manuale")
            saved_ts = float(saved_ts_raw) if (saved_ts_raw is not None and str(saved_ts_raw).strip() != "" and float(saved_ts_raw) > 0) else None
            ts_inp_key = f"gr_input_ts_man_{conto}"
            last_ts_sync_key = f"gr_last_synced_ts_{conto}"
            if st.session_state.get(last_ts_sync_key) != saved_ts:
                st.session_state[ts_inp_key] = saved_ts
                st.session_state[last_ts_sync_key] = saved_ts
            with st.form(key=f"gr_form_ts_{conto}", clear_on_submit=False):
                ts_manuale_inp = st.number_input("🎯 Prezzo TS", min_value=0.0, max_value=10000.0, value=saved_ts, step=0.5, format="%.2f", key=ts_inp_key, disabled=(not is_operativo))
                btn_salva_ts = st.form_submit_button("✅ TS salvato" if saved_ts else "💾 Salva TS", type="primary", use_container_width=True, disabled=(not is_operativo))
            if btn_salva_ts and is_operativo:
                new_val = round(float(ts_manuale_inp), 2) if (ts_manuale_inp is not None and float(ts_manuale_inp) > 0) else None
                new_cfg = cfg.copy()
                new_cfg["ts_manuale"] = new_val
                new_cfg["aggiornato_il"] = now_it().strftime("%Y-%m-%d %H:%M:%S")
                scrivi_json_sicuro(paths["config"], new_cfg)
                st.session_state[last_ts_sync_key] = new_val
                st.rerun()

        with col_tp:
            st.markdown("<div style='min-height: 24px; display: flex; align-items: center; margin-bottom: 4px;'><span style='color: #22c55e; font-weight: 700; font-size: 0.84rem;'>🏆 Take Profit (TP)</span></div>", unsafe_allow_html=True)
            saved_tp_raw = cfg.get("tp_manuale")
            saved_tp = float(saved_tp_raw) if (saved_tp_raw is not None and str(saved_tp_raw).strip() != "" and float(saved_tp_raw) > 0) else None
            tp_inp_key = f"gr_input_tp_man_{conto}"
            last_tp_sync_key = f"gr_last_synced_tp_{conto}"
            if st.session_state.get(last_tp_sync_key) != saved_tp:
                st.session_state[tp_inp_key] = saved_tp
                st.session_state[last_tp_sync_key] = saved_tp
            with st.form(key=f"gr_form_tp_{conto}", clear_on_submit=False):
                tp_manuale_inp = st.number_input("🎯 Prezzo TP", min_value=0.0, max_value=10000.0, value=saved_tp, step=0.5, format="%.2f", key=tp_inp_key, disabled=(not is_operativo))
                btn_salva_tp = st.form_submit_button("✅ TP salvato" if saved_tp else "💾 Salva TP", type="primary", use_container_width=True, disabled=(not is_operativo))
            if btn_salva_tp and is_operativo:
                new_tp_val = round(float(tp_manuale_inp), 2) if (tp_manuale_inp is not None and float(tp_manuale_inp) > 0) else None
                if new_tp_val and bid_live and new_tp_val >= float(bid_live):
                    st.error(f"🛑 Il TP ({new_tp_val:.2f}) deve essere INFERIORE al prezzo live ({float(bid_live):.2f})!")
                else:
                    new_cfg = cfg.copy()
                    new_cfg["tp_manuale"] = new_tp_val
                    new_cfg["aggiornato_il"] = now_it().strftime("%Y-%m-%d %H:%M:%S")
                    scrivi_json_sicuro(paths["config"], new_cfg)
                    st.session_state[last_tp_sync_key] = new_tp_val
                    st.rerun()

        has_modifiche = not has_aperti and (
            abs(float(pz_l1) - float(saved_pz1)) > 0.01 or
            abs(float(passo) - float(saved_passo)) > 0.01 or
            int(size_u) != int(saved_size)
        )
        if has_modifiche and is_attivo:
            if st.button(f"💾 Salva Modifiche a Caldo (L1 @ {pz_l1:.2f} • Passo {passo:.1f}p • Size {size_u})", key=f"btn_gr_agg_caldo_{conto}", type="primary", use_container_width=True, disabled=(not is_operativo)):
                if bid_live and float(pz_l1) >= float(bid_live):
                    st.error(f"🛑 Il nuovo Livello 1 ({pz_l1:.2f}) deve essere inferiore al prezzo live ({float(bid_live):.2f})!")
                else:
                    new_cfg = cfg.copy()
                    new_cfg["livello_1_prezzo"] = float(pz_l1)
                    new_cfg["passo_pip"] = float(passo)
                    new_cfg["size_scaglione"] = int(size_u)
                    new_cfg["delta_totale"] = int(delta_input)
                    new_cfg["soglia_inversione_short"] = float(soglia_inv_inp)
                    new_cfg["tp_long_h1"] = float(tp_long_inp)
                    new_cfg["sl_long_pips"] = float(sl_long_inp)
                    new_cfg["aggiornato_il"] = now_it().strftime("%Y-%m-%d %H:%M:%S")
                    scrivi_json_sicuro(paths["config"], new_cfg)

                    new_stato = stato.copy()
                    new_stato["livello_1_prezzo"] = float(pz_l1)
                    new_stato["passo_pip"] = float(passo)
                    new_stato["size_scaglione"] = int(size_u)
                    new_stato["delta_totale"] = int(delta_input)
                    new_stato["scaglioni"] = calcola_scaglioni_interi(float(pz_l1), float(passo), int(size_u), int(delta_input))
                    scrivi_json_sicuro(paths["stato"], new_stato)
                    st.session_state[ss_key] = float(pz_l1)
                    st.success("✅ Goldrush aggiornato a caldo!")
                    time.sleep(0.4)
                    st.rerun()

        st.markdown("<div style='margin-top: 15px;'></div>", unsafe_allow_html=True)

        if not is_attivo:
            if is_goldfinger_attivo:
                st.warning("⚠️ **Goldfinger è attualmente ATTIVO**: fermare Goldfinger prima di poter avviare Goldrush.")
            if st.button("⚡ AVVIA GOLDRUSH", key=f"btn_avvia_gr_{conto}", type="primary", use_container_width=True, disabled=(not is_operativo or is_goldfinger_attivo), help="Disabilitato: Goldfinger è attualmente attivo" if is_goldfinger_attivo else help_gr_viewer):
                if is_goldfinger_attivo:
                    st.error("🛑 Impossibile avviare Goldrush mentre Goldfinger è attivo!")
                    st.rerun()
                if pz_l1 <= 0:
                    st.error("🛑 Inserisci un prezzo valido per il Livello 1 prima di avviare!")
                elif bid_live and pz_l1 >= float(bid_live):
                    st.error(f"🛑 Il Livello 1 ({pz_l1:.2f}) deve essere inferiore al prezzo live ({float(bid_live):.2f})!")
                else:
                    new_cfg = {
                        "attivo": True,
                        "livello_1_prezzo": float(pz_l1),
                        "passo_pip": float(passo),
                        "size_scaglione": int(size_u),
                        "delta_totale": int(delta_input),
                        "soglia_inversione_short": float(soglia_inv_inp),
                        "tp_long_h1": float(tp_long_inp),
                        "sl_long_pips": float(sl_long_inp),
                        "ts_manuale": round(float(ts_manuale_inp), 2) if (ts_manuale_inp is not None and float(ts_manuale_inp) > 0) else None,
                        "tp_manuale": round(float(tp_manuale_inp), 2) if (tp_manuale_inp is not None and float(tp_manuale_inp) > 0) else None,
                        "avviato_il": now_it().strftime("%Y-%m-%d %H:%M:%S"),
                    }
                    scrivi_json_sicuro(paths["config"], new_cfg)
                    st.success(f"⚡ GOLDRUSH AVVIATO dal livello {pz_l1:.2f}!")
                    time.sleep(0.5)
                    st.rerun()

    with col_ladder:
        st.markdown("""
            <style>
            div[class*="st-key-gr_header_row"] div[data-testid="stHorizontalBlock"] {
                align-items: center !important;
                gap: 12px !important;
                justify-content: flex-start !important;
                flex-wrap: nowrap !important;
            }
            div[class*="st-key-gr_header_row"] div[data-testid="stColumn"]:first-child {
                flex: 0 0 auto !important;
                width: auto !important;
                min-width: auto !important;
            }
            div[class*="st-key-gr_header_row"] div[data-testid="stColumn"]:last-child {
                flex: 0 0 auto !important;
                width: auto !important;
                min-width: auto !important;
            }
            div[class*="st-key-btn_stop_gr_"] {
                display: inline-flex !important;
                width: auto !important;
                margin: 0 !important;
            }
            div[class*="st-key-btn_stop_gr_"] button {
                height: 24px !important;
                min-height: 24px !important;
                max-height: 24px !important;
                padding: 0px 8px !important;
                border: 1px solid #ef4444 !important;
                background: rgba(239, 68, 68, 0.12) !important;
                border-radius: 4px !important;
                width: auto !important;
                display: inline-flex !important;
                align-items: center !important;
                justify-content: center !important;
            }
            div[class*="st-key-btn_stop_gr_"] button:hover:not(:disabled) {
                background: rgba(239, 68, 68, 0.28) !important;
                border-color: #f87171 !important;
            }
            div[class*="st-key-btn_stop_gr_"] button p {
                font-size: 0.65rem !important;
                font-weight: 700 !important;
                color: #f87171 !important;
                margin: 0 !important;
                padding: 0 !important;
                line-height: 1 !important;
                white-space: nowrap !important;
            }
            div[class*="st-key-btn_stop_gr_"] button:hover:not(:disabled) p {
                color: #ffffff !important;
            }
            </style>
        """, unsafe_allow_html=True)
        with st.container(key="gr_header_row"):
            c_title, c_stop = st.columns([1, 1], vertical_alignment="center")
            with c_title:
                st.markdown("<h4 style='color: #38bdf8; margin: 0; white-space: nowrap;'>📋 Scaletta & Stato Goldrush</h4>", unsafe_allow_html=True)
            with c_stop:
                if st.button("🛑 STOP GOLDRUSH", key=f"btn_stop_gr_{conto}", type="secondary", use_container_width=False, disabled=(not is_attivo or not is_operativo), help=help_gr_viewer or ("Goldrush non attivo" if not is_attivo else "Arresta Goldrush")):
                    new_cfg = cfg.copy()
                    new_cfg["attivo"] = False
                    new_cfg["ts_manuale"] = None
                    new_cfg["tp_manuale"] = None
                    new_cfg["fermato_il"] = now_it().strftime("%Y-%m-%d %H:%M:%S")
                    scrivi_json_sicuro(paths["config"], new_cfg)
                    st.info("🛑 GOLDRUSH ARRESTATO.")
                    time.sleep(0.4)
                    st.rerun()
        st.markdown("<div style='margin-bottom: 8px;'></div>", unsafe_allow_html=True)

        # Card dedicata se siamo in FASE LONG attiva
        if long_attivo:
            la_entry = float(long_attivo.get("open_price", 0.0))
            la_sl = float(long_attivo.get("sl_price", 0.0))
            la_tp = float(long_attivo.get("tp_h1_target", la_entry + saved_tp_long))
            la_sz = int(long_attivo.get("size", 0))
            diff_la = (float(bid_live) - la_entry) if bid_live else 0.0
            col_d = "#22c55e" if diff_la >= 0 else "#ef4444"
            st.markdown(
                f"<div style='background: rgba(56, 189, 248, 0.10); border: 1px solid #38bdf8; border-radius: 8px; padding: 12px 14px; margin-bottom: 12px;'>"
                f"<div style='color: #38bdf8; font-weight: 800; font-size: 0.95rem; margin-bottom: 6px;'>🔵 FASE LONG INVERSIONE H1 ATTIVA (+{la_sz} mini)</div>"
                f"<div style='display: flex; justify-content: space-between; font-size: 0.84rem; flex-wrap: wrap; gap: 8px;'>"
                f"<span><b>Entry Long:</b> {la_entry:.2f}</span>"
                f"<span><b>Live Delta:</b> <span style='color: {col_d}; font-weight: bold;'>{diff_la:+.2f} pip</span></span>"
                f"<span><b>SL Live (tick):</b> <span style='color: #ef4444; font-weight: bold;'>{la_sl:.2f}</span></span>"
                f"<span><b>TP Fine H1:</b> <span style='color: #22c55e; font-weight: bold;'>{la_tp:.2f}</span></span>"
                f"</div>"
                f"<div style='color: #94a3b8; font-size: 0.74rem; margin-top: 6px;'>Se tocca {la_sl:.2f} chiude Long e attiva Short Goldrush a {la_sl:.2f}. Se chiude H1 &ge; {la_tp:.2f} incassa Long e resta armato a {la_sl:.2f}.</div>"
                f"</div>",
                unsafe_allow_html=True
            )

        scaglioni = stato.get("scaglioni", [])
        if (not is_attivo or not scaglioni) and pz_l1 > 0 and not long_attivo:
            scaglioni = calcola_scaglioni_interi(pz_l1, passo, size_u, delta_input)

        if scaglioni and not long_attivo:
            tab_rows = ""
            for s in scaglioni:
                st_code = s.get("stato", "IN_ATTESA")
                if st_code in ("RECUPERATO", "RECUPERATO_CHIUSO"):
                    st_badge = "🟡"
                elif st_code in ("APERTO", "PROTETTO_BE", "CHIUSO"):
                    st_badge = "🟢"
                elif st_code in ("NON_ESEGUITO", "FALLITO", "RIFIUTATO"):
                    st_badge = "🔴"
                else:
                    st_badge = "<span style='color: #94a3b8;'>In attesa</span>"

                op_pz = s.get("open_price")
                if op_pz and float(op_pz) > 0 and st_code in ("APERTO", "PROTETTO_BE", "RECUPERATO", "CHIUSO", "RECUPERATO_CHIUSO"):
                    pz_display = f"<span style='color: #4ade80; font-weight: bold;'>{float(op_pz):.2f}</span>"
                    inv_target = f"<span style='color: #38bdf8; font-weight: bold;'>&le; {float(op_pz) - float(soglia_inv_inp):.2f}</span>"
                else:
                    pz_display = f"{s.get('prezzo_target', 0):.2f}"
                    inv_target = f"<span style='color: #64748b;'>{float(s.get('prezzo_target', 0)) - float(soglia_inv_inp):.2f}</span>"

                sl_pz = s.get("sl_price")
                ts_display = f"<span style='color: #f59e0b; font-weight: bold;'>{float(sl_pz):.2f}</span>" if (sl_pz and st_code in ("APERTO", "PROTETTO_BE", "RECUPERATO")) else "<span style='color: #64748b;'>--</span>"

                tab_rows += (
                    f"<tr style='border-bottom: 1px solid #334155; text-align: center;'>"
                    f"<td style='padding: 6px; font-weight: bold;'>Difesa {s.get('numero')}</td>"
                    f"<td style='padding: 6px;'>{pz_display}</td>"
                    f"<td style='padding: 6px; color: #38bdf8; font-weight: bold;'>-{s.get('size')} mini</td>"
                    f"<td style='padding: 6px;'>{st_badge}</td>"
                    f"<td style='padding: 6px;'>{ts_display}</td>"
                    f"<td style='padding: 6px;'>{inv_target}</td>"
                    f"</tr>"
                )

            st.markdown(
                "<table style='width: 100%; border-collapse: collapse; font-size: 0.84rem; text-align: center;'>"
                "<thead><tr style='border-bottom: 2px solid #64748b; color: #94a3b8;'>"
                "<th style='padding: 6px;'>Difesa</th>"
                "<th style='padding: 6px;'>Trigger</th>"
                "<th style='padding: 6px;'>Size</th>"
                "<th style='padding: 6px;'>Stato</th>"
                "<th style='padding: 6px;'>TS</th>"
                "<th style='padding: 6px;'>Flip Long H1</th>"
                "</tr></thead>"
                f"<tbody>{tab_rows}</tbody></table>",
                unsafe_allow_html=True
            )

        if st.button("🔄 Ricalcola Delta", key=f"btn_gr_ricalcola_{conto}", use_container_width=True, disabled=(not is_operativo or bool(long_attivo))):
            nuovo_delta = max(0, tot_long - tot_short)
            pz_rif = float(cfg.get("livello_1_prezzo") or pz_l1 or 0.0)
            if pz_rif > 0:
                nuovi_sc = calcola_scaglioni_interi(pz_rif, float(passo), int(size_u), int(nuovo_delta))
                new_cfg = cfg.copy()
                new_cfg["delta_totale"] = int(nuovo_delta)
                scrivi_json_sicuro(paths["config"], new_cfg)
                new_stato = stato.copy()
                new_stato["delta_totale"] = int(nuovo_delta)
                new_stato["scaglioni"] = nuovi_sc
                scrivi_json_sicuro(paths["stato"], new_stato)
                st.success(f"✅ Delta aggiornato a {nuovo_delta} mini.")
                time.sleep(0.4)
                st.rerun()

    st.markdown("<hr style='margin: 15px 0 10px 0; border-color: #334155;'>", unsafe_allow_html=True)
    with st.expander("📜 Registro Operazioni Chiuse da Goldrush", expanded=False):
        storico = stato.get("storico_operazioni", [])
        if storico:
            r_html = ""
            for op in reversed(storico[-30:]):
                pnl = op.get("pnl", 0.0)
                pnl_c = "#22c55e" if pnl >= 0 else "#ef4444"
                r_html += (
                    f"<tr style='border-bottom: 1px solid #1e293b; text-align: center;'>"
                    f"<td style='padding: 5px; color: #94a3b8;'>{op.get('data')}</td>"
                    f"<td style='padding: 5px;'>{op.get('scaglione')}</td>"
                    f"<td style='padding: 5px;'>{op.get('size')} mini</td>"
                    f"<td style='padding: 5px;'>{float(op.get('open', 0)):.2f}</td>"
                    f"<td style='padding: 5px;'>{float(op.get('close', 0)):.2f}</td>"
                    f"<td style='padding: 5px; color: {pnl_c}; font-weight: bold;'>{pnl:+.2f} €</td>"
                    f"<td style='padding: 5px; color: #94a3b8;'>{op.get('motivo')}</td>"
                    f"</tr>"
                )
            st.markdown(
                "<table style='width: 100%; border-collapse: collapse; font-size: 0.82rem; text-align: center;'>"
                "<thead><tr style='border-bottom: 2px solid #475569; color: #94a3b8;'>"
                "<th style='padding: 5px;'>Data</th><th style='padding: 5px;'>Livello</th><th style='padding: 5px;'>Size</th>"
                "<th style='padding: 5px;'>Open</th><th style='padding: 5px;'>Close</th><th style='padding: 5px;'>PnL</th><th style='padding: 5px;'>Evento</th>"
                "</tr></thead>"
                f"<tbody>{r_html}</tbody></table>",
                unsafe_allow_html=True
            )
        else:
            st.caption("Nessuna operazione ancora chiusa in questa sessione.")
