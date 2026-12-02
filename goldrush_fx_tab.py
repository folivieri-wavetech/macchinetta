import os
import time
import streamlit as st

try:
    from Sistema.fuso_orario import now_it
except ImportError:
    from fuso_orario import now_it

from goldrush_fx_engine import (
    get_goldrush_fx_paths,
    leggi_json_fx,
    carica_campagne_fx,
    salva_campagne_fx,
)


def _carica_radar_fx(conto):
    paths = get_goldrush_fx_paths(conto)
    d = leggi_json_fx(paths["radar_trend"], {})
    return d.get("radar_trend", {}) if isinstance(d, dict) else {}


def _ottieni_kj_atr_live(conto, nome, tf_code, radar_data, load_candles_fn, calc_kj55_fn, calc_atr_fn, mult):
    tf_lbl = "H4" if tf_code == "HOUR_4" else "H1"
    kj_v = None
    atr_p = None

    tf_info = radar_data.get(nome, {}).get("timeframes", {}).get(tf_lbl, {})
    if tf_info:
        if tf_info.get("kj") is not None:
            kj_v = float(tf_info["kj"])
        if tf_info.get("atr21") is not None:
            atr_p = float(tf_info["atr21"])

    if (kj_v is None or atr_p is None) and load_candles_fn:
        candele = load_candles_fn(conto, nome, tf_code)
        if kj_v is None and calc_kj55_fn and candele:
            kj_c = calc_kj55_fn(candele, 55)
            if kj_c is not None:
                kj_v = float(kj_c)
        if atr_p is None and calc_atr_fn and candele:
            atr_raw = calc_atr_fn(candele, 21)
            if atr_raw is not None:
                atr_p = float(atr_raw) / mult

    return kj_v, atr_p


@st.fragment(run_every=8)
def renderizza_tab_goldrush_fx(
    conto,
    config_strumenti,
    get_eur_rate_fn=None,
    load_candles_fn=None,
    calc_kj55_fn=None,
    calc_atr_fn=None,
):
    paths = get_goldrush_fx_paths(conto)
    st_sys = leggi_json_fx(paths["stato_sistema"], {})
    prezzi_live = st_sys.get("prezzi_live", {})
    prezzi_bid_ask = st_sys.get("prezzi_bid_ask", {})
    radar_data = _carica_radar_fx(conto)
    store = carica_campagne_fx(conto)
    attive = store.get("attive", {})
    storico_camp = store.get("storico_campagne", [])

    ruolo = st.session_state.get("ruolo", "VIEWER")
    is_operativo = (ruolo in ["MANAGER", "REGISTA", "OWNER", "GUEST"])
    help_viewer = "Disabilitato: profilo Viewer non operativo" if not is_operativo else None

    st.markdown(
        """
        <div style='display: flex; align-items: center; justify-content: space-between; margin-top: -10px; margin-bottom: 10px;'>
            <div>
                <h1 style='color: #38bdf8; margin: 0; font-size: 1.75rem; font-weight: 800;'>⚡ Goldrush FX Multi-Timeframe (KJ55 + Inversione H1/H4)</h1>
                <p style='color: #94a3b8; margin: 2px 0 0 0; font-size: 0.86rem;'>Partenza su KJ55 con Paracadute • Inversione automatica a chiusura H1/H4 (+X pip) • Flip con SL tick (-Y pip) e TP chiusura H1/H4 (+Z pip) • <i>Zero notifiche ntfy</i></p>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    n_attive = len(attive)
    n_fase1 = sum(1 for c in attive.values() if c.get("stato") == "FASE_1_IMPULSO")
    n_fase2 = sum(1 for c in attive.values() if c.get("stato") == "FASE_2_FLIP")
    pnl_realizzato_tot = sum(float(c.get("pnl_totale_eur", 0.0)) for c in attive.values()) + sum(
        float(c.get("pnl_totale_eur", 0.0)) for c in storico_camp
    )

    m1, m2, m3, m4 = st.columns(4)
    cards = [
        ("⚡ Campagne Attive", f"{n_attive}", "Strumenti in esecuzione", "#38bdf8"),
        ("🎯 Fase 1 (Impulso)", f"{n_fase1}", "Protette da Paracadute KJ55", "#facc15"),
        ("🔄 Fase 2 (Flip)", f"{n_fase2}", "SL tick (-Y) / TP candela (+Z)", "#a78bfa"),
        ("💰 PnL Realizzato", f"{pnl_realizzato_tot:+.2f} €", f"{len(storico_camp)} campagne concluse", "#22c55e" if pnl_realizzato_tot >= 0 else "#ef4444"),
    ]
    for col_m, (tit, val, sub, clr) in zip((m1, m2, m3, m4), cards):
        with col_m:
            st.markdown(
                f"<div style='background: #0f172a; border: 1px solid #1e293b; border-radius: 6px; padding: 8px 12px; min-height: 62px; text-align: center;'>"
                f"<div style='color: #94a3b8; font-size: 0.72rem; font-weight: 600; text-transform: uppercase;'>{tit}</div>"
                f"<div style='color: {clr}; font-size: 1.15rem; font-weight: 800; margin-top: 2px;'>{val}</div>"
                f"<div style='color: #64748b; font-size: 0.68rem; margin-top: 2px;'>{sub}</div>"
                f"</div>",
                unsafe_allow_html=True,
            )

    st.markdown("<hr style='margin: 10px 0; border-color: #334155;'>", unsafe_allow_html=True)

    col_left, col_right = st.columns([5.0, 7.0])

    # =========================================================================
    # COLONNA SINISTRA: CONFIGURAZIONE NUOVA CAMPAGNA GOLDRUSH
    # =========================================================================
    with col_left:
        st.markdown("<h4 style='color: #38bdf8; margin-bottom: 8px;'>🚀 Avvia Nuova Campagna Goldrush</h4>", unsafe_allow_html=True)

        lista_strumenti = list(config_strumenti.keys())
        default_idx = lista_strumenti.index("GBP/JPY") if "GBP/JPY" in lista_strumenti else 0
        c_sel1, c_sel2 = st.columns([2, 1])
        with c_sel1:
            strum_sel = st.selectbox("1. Strumento", lista_strumenti, index=default_idx, key=f"grfx_strum_{conto}")
        with c_sel2:
            tf_lbl_sel = st.selectbox("2. Timeframe", ["H1", "H4"], index=0, key=f"grfx_tf_{conto}")

        tf_code_sel = "HOUR_4" if tf_lbl_sel == "H4" else "HOUR"
        cfg_s = config_strumenti.get(strum_sel, {})
        dec = int(cfg_s.get("decimali", 5))
        mult = float(cfg_s.get("moltiplicatore", 0.0001) or 0.0001)

        ba_s = prezzi_bid_ask.get(strum_sel, {})
        bid_s = ba_s.get("bid") or prezzi_live.get(strum_sel)
        ask_s = ba_s.get("offer") or ba_s.get("ask") or prezzi_live.get(strum_sel)
        mid_s = ((float(bid_s) + float(ask_s)) / 2.0) if (bid_s and ask_s) else None

        kj_s, atr_s = _ottieni_kj_atr_live(
            conto, strum_sel, tf_code_sel, radar_data, load_candles_fn, calc_kj55_fn, calc_atr_fn, mult
        )

        # Box riepilogo live Prezzo + KJ55 + ATR(21)
        bid_txt = f"{float(bid_s):.{dec}f}" if bid_s else "--"
        ask_txt = f"{float(ask_s):.{dec}f}" if ask_s else "--"
        kj_txt = f"{kj_s:.{dec}f}" if kj_s is not None else "--"
        atr_txt = f"{int(round(atr_s))} pip" if atr_s is not None else "--"

        dir_suggerita = "LONG"
        kj_badge = "<span style='color: #94a3b8;'>KJ55 non disponibile</span>"
        if mid_s is not None and kj_s is not None:
            dist_kj_p = (mid_s - kj_s) / mult
            if mid_s >= kj_s:
                dir_suggerita = "LONG"
                kj_badge = f"<span style='color: #22c55e; font-weight: 700;'>🟢 Prezzo SOPRA KJ55 ({dist_kj_p:+.1f}p) -> Consigliato LONG</span>"
            else:
                dir_suggerita = "SHORT"
                kj_badge = f"<span style='color: #ef4444; font-weight: 700;'>🔴 Prezzo SOTTO KJ55 ({dist_kj_p:+.1f}p) -> Consigliato SHORT</span>"

        st.markdown(
            f"<div style='background: rgba(14, 165, 233, 0.08); border: 1px solid rgba(56, 189, 248, 0.35); border-radius: 8px; padding: 10px 12px; margin-bottom: 10px; font-size: 0.80rem;'>"
            f"<div style='display: flex; justify-content: space-between; margin-bottom: 4px;'>"
            f"<span><b>Bid/Ask:</b> <span style='color:#fa8072;'>{bid_txt}</span> / <span style='color:#22c55e;'>{ask_txt}</span></span>"
            f"<span><b>KJ55 ({tf_lbl_sel}):</b> <span style='color:#FFD700; font-weight:700;'>{kj_txt}</span></span>"
            f"<span><b>ATR(21):</b> <span style='color:#38bdf8;'>{atr_txt}</span></span>"
            f"</div>"
            f"<div>{kj_badge}</div>"
            f"</div>",
            unsafe_allow_html=True,
        )

        # Auto-aggiorna direzione consigliata da KJ55 al cambio strumento/TF (lasciando libera scelta all'utente)
        combo_key = f"{strum_sel}_{tf_lbl_sel}"
        if st.session_state.get(f"grfx_last_combo_{conto}") != combo_key:
            st.session_state[f"grfx_last_combo_{conto}"] = combo_key
            st.session_state[f"grfx_dir_{conto}"] = dir_suggerita
            if kj_s is not None:
                st.session_state[f"grfx_trig_{conto}"] = round(float(kj_s), dec)

        c_d1, c_d2, c_d3 = st.columns([1.2, 1.0, 1.3])
        with c_d1:
            dir_sel = st.radio(
                "3. Direzione (Decidi tu)",
                ["LONG", "SHORT"],
                horizontal=True,
                key=f"grfx_dir_{conto}",
                disabled=not is_operativo,
            )
        with c_d2:
            size_sel = st.number_input(
                "4. Size (Contratti)",
                min_value=1,
                max_value=50,
                value=1,
                step=1,
                key=f"grfx_size_{conto}",
                disabled=not is_operativo,
            )
        with c_d3:
            mod_ing = st.selectbox(
                "5. Ingresso",
                ["Subito a Mercato", "Su Livello Trigger"],
                key=f"grfx_mod_{conto}",
                disabled=not is_operativo,
            )

        trig_val = None
        if mod_ing == "Su Livello Trigger":
            def_trig = st.session_state.get(f"grfx_trig_{conto}")
            if def_trig is None:
                def_trig = round(float(kj_s if kj_s is not None else (mid_s or 1.0)), dec)
            trig_val = st.number_input(
                f"🎯 Livello Trigger Ingresso ({strum_sel})",
                min_value=0.0,
                max_value=100000.0,
                value=float(def_trig),
                step=float(mult * 5),
                format=f"%.{dec}f",
                key=f"grfx_trig_{conto}",
                disabled=not is_operativo,
            )
            if mid_s is not None and trig_val:
                if dir_sel == "LONG":
                    modo_t = "Breakout sopra" if trig_val >= float(ask_s or mid_s) else "Pullback fino a"
                else:
                    modo_t = "Breakout sotto" if trig_val <= float(bid_s or mid_s) else "Pullback fino a"
                st.caption(f"Trigger {dir_sel}: **{modo_t} {trig_val:.{dec}f}**")

        st.markdown("<div style='color: #38bdf8; font-weight: 700; font-size: 0.84rem; margin: 8px 0 4px 0;'>⚙️ Parametri Standard Goldrush (X / Y / Z + Paracadute KJ55)</div>", unsafe_allow_html=True)
        p1, p2, p3, p4 = st.columns(4)
        with p1:
            x_pip = st.number_input("X Mov. (pip)", min_value=5.0, max_value=300.0, value=50.0, step=5.0, format="%.0f", key=f"grfx_x_{conto}", help="Guadagno minimo a chiusura H1/H4 per monetizzare e girare Flip")
        with p2:
            z_pip = st.number_input("Z Ritorno (pip)", min_value=5.0, max_value=200.0, value=25.0, step=5.0, format="%.0f", key=f"grfx_z_{conto}", help="TP del Flip valutato SOLO a chiusura H1/H4 (conclude campagna)")
        with p3:
            y_pip = st.number_input("Y Stop Flip", min_value=2.0, max_value=100.0, value=15.0, step=1.0, format="%.0f", key=f"grfx_y_{conto}", help="SL tick-by-tick del Flip: al tocco riapre nella direzione principale")
        with p4:
            para_pip = st.number_input("Parac. KJ55", min_value=1.0, max_value=100.0, value=10.0, step=1.0, format="%.0f", key=f"grfx_para_{conto}", help="Stop tick-by-tick oltre KJ55 sulla gamba iniziale")

        usa_sig_kj = st.checkbox("Attiva anche Candela Segnale KJ55 (Min/Max +/- 5p a fine candela)", value=True, key=f"grfx_sigkj_{conto}")

        gia_attiva = strum_sel in attive
        if gia_attiva:
            st.warning(f"⚠️ Esiste già una campagna Goldrush attiva su **{strum_sel}**. Fermala a destra prima di riavviarla.")

        if st.button(
            f"⚡ AVVIA GOLDRUSH {strum_sel} ({dir_sel} {tf_lbl_sel})",
            key=f"btn_start_grfx_{conto}",
            type="primary",
            use_container_width=True,
            disabled=(not is_operativo or gia_attiva or not mid_s),
            help=help_viewer or ("Prezzo live non disponibile" if not mid_s else None),
        ):
            mod_code = "A_MERCATO" if mod_ing == "Subito a Mercato" else "SU_TRIGGER"
            trig_cond = None
            if mod_code == "SU_TRIGGER" and trig_val is not None and mid_s is not None:
                ref_px = float(ask_s or mid_s) if dir_sel == "LONG" else float(bid_s or mid_s)
                if dir_sel == "LONG":
                    trig_cond = "GE" if float(trig_val) >= ref_px else "LE"
                else:
                    trig_cond = "LE" if float(trig_val) <= ref_px else "GE"

            store["attive"][strum_sel] = {
                "strumento": strum_sel,
                "timeframe": tf_code_sel,
                "direzione": dir_sel,
                "size": int(size_sel),
                "modalita_ingresso": mod_code,
                "trigger_price": round(float(trig_val), dec) if trig_val is not None else None,
                "trigger_condition": trig_cond,
                "x_movimento_pip": float(x_pip),
                "z_ritorno_pip": float(z_pip),
                "y_stop_pip": float(y_pip),
                "paracadute_kj_pip": float(para_pip),
                "usa_candela_segnale_kj": bool(usa_sig_kj),
                "attivo": True,
                "stato": "ATTESA_INGRESSO",
                "ciclo_num": 0,
                "ultimo_kj": round(float(kj_s), dec) if kj_s is not None else None,
                "posizione_aperta": None,
                "signal_candle_active": False,
                "signal_stop_price": None,
                "last_candle_time": "",
                "pnl_totale_eur": 0.0,
                "storico_leg": [],
                "avviata_il": now_it().strftime("%d/%m %H:%M:%S"),
            }
            salva_campagne_fx(conto, store)
            st.success(f"⚡ Campagna Goldrush avviata su {strum_sel} ({dir_sel} {tf_lbl_sel})!")
            time.sleep(0.4)
            st.rerun()

    # =========================================================================
    # COLONNA DESTRA: MONITORAGGIO CAMPAGNE ATTIVE
    # =========================================================================
    with col_right:
        st.markdown("<h4 style='color: #FFD700; margin-bottom: 8px;'>📋 Campagne Goldrush Attive</h4>", unsafe_allow_html=True)

        if not attive:
            st.info("Nessuna campagna Goldrush attiva su FIORDOK_DEMO. Configura uno strumento a sinistra e premi AVVIA.")
        else:
            for nome_c, camp in list(attive.items()):
                cfg_c = config_strumenti.get(nome_c, {})
                dec_c = int(cfg_c.get("decimali", 5))
                mult_c = float(cfg_c.get("moltiplicatore", 0.0001) or 0.0001)
                valuta_c = cfg_c.get("valuta", "EUR")
                vp_c = float(cfg_c.get("valore_punto", 1) or 1)
                rate_c = float(get_eur_rate_fn(valuta_c, prezzi_live) or 1.0) if get_eur_rate_fn else 1.0

                tf_c = camp.get("timeframe", "HOUR")
                tf_lbl_c = "H4" if tf_c == "HOUR_4" else "H1"
                stato_c = camp.get("stato", "ATTESA_INGRESSO")
                pos = camp.get("posizione_aperta")

                ba_c = prezzi_bid_ask.get(nome_c, {})
                bid_c = float(ba_c.get("bid") or prezzi_live.get(nome_c) or 0.0)
                ask_c = float(ba_c.get("offer") or ba_c.get("ask") or prezzi_live.get(nome_c) or 0.0)

                kj_c = camp.get("ultimo_kj")
                if kj_c is None:
                    kj_c, _ = _ottieni_kj_atr_live(conto, nome_c, tf_c, radar_data, load_candles_fn, calc_kj55_fn, calc_atr_fn, mult_c)

                badge_col = "#38bdf8" if stato_c == "FASE_2_FLIP" else ("#22c55e" if stato_c == "FASE_1_IMPULSO" else "#facc15")

                with st.container(border=True):
                    hc1, hc2 = st.columns([3.8, 1.2], vertical_alignment="center")
                    with hc1:
                        st.markdown(
                            f"<div style='display:flex; align-items:center; gap:8px; flex-wrap:wrap;'>"
                            f"<span style='color:#FFD700; font-weight:800; font-size:1.02rem;'>{nome_c} [{tf_lbl_c}]</span>"
                            f"<span style='background:rgba(56,189,248,0.15); color:{badge_col}; border:1px solid {badge_col}; border-radius:4px; padding:1px 6px; font-size:0.72rem; font-weight:700;'>{stato_c}</span>"
                            f"<span style='color:#94a3b8; font-size:0.76rem;'>Base: <b>{camp.get('direzione')}</b> • Size: <b>{camp.get('size')}</b> • Ciclo #{camp.get('ciclo_num', 0)}</span>"
                            f"</div>",
                            unsafe_allow_html=True,
                        )
                    with hc2:
                        if st.button("🛑 STOP", key=f"btn_stop_grfx_{conto}_{nome_c}", use_container_width=True, disabled=not is_operativo, help="Ferma la gestione automatica senza chiudere posizioni su IG"):
                            camp["attivo"] = False
                            camp["stato"] = "FERMATA_MANUALE"
                            camp["esito"] = "STOP_MANUALE"
                            camp["chiusa_il"] = now_it().strftime("%d/%m %H:%M:%S")
                            store["storico_campagne"].append(dict(camp))
                            del store["attive"][nome_c]
                            salva_campagne_fx(conto, store)
                            st.info(f"🛑 Campagna {nome_c} fermata (eventuali posizioni restano manuali su IG).")
                            time.sleep(0.3)
                            st.rerun()

                    if stato_c == "ATTESA_INGRESSO":
                        trig_txt = f"Trigger @ {float(camp['trigger_price']):.{dec_c}f}" if camp.get("trigger_price") else "In attesa prossimo tick a mercato"
                        st.caption(f"⏳ {trig_txt} | Regole: X={camp.get('x_movimento_pip'):.0f}p / Y={camp.get('y_stop_pip'):.0f}p / Z={camp.get('z_ritorno_pip'):.0f}p | Paracadute KJ55: {camp.get('paracadute_kj_pip'):.0f}p")

                    elif pos:
                        p_dir = pos.get("direzione")
                        p_entry = float(pos.get("entry_price", 0.0))
                        p_sz = pos.get("size", 1)
                        px_exit_live = bid_c if p_dir == "LONG" else ask_c
                        pips_live = (((px_exit_live - p_entry) if p_dir == "LONG" else (p_entry - px_exit_live)) / mult_c) if (px_exit_live and p_entry) else 0.0
                        eur_live = pips_live * float(p_sz) * vp_c * rate_c
                        col_p = "#22c55e" if pips_live >= 0 else "#ef4444"

                        if stato_c == "FASE_1_IMPULSO":
                            x_pip_c = float(camp.get("x_movimento_pip", 50.0))
                            para_p = float(camp.get("paracadute_kj_pip", 10.0))
                            flip_lvl = (p_entry + x_pip_c * mult_c) if p_dir == "LONG" else (p_entry - x_pip_c * mult_c)
                            para_str = "--"
                            if kj_c is not None:
                                para_lvl = (float(kj_c) - para_p * mult_c) if p_dir == "LONG" else (float(kj_c) + para_p * mult_c)
                                para_str = f"{para_lvl:.{dec_c}f}"
                            sig_str = f" | ⚠️ Stop Segnale: <b>{float(camp['signal_stop_price']):.{dec_c}f}</b>" if camp.get("signal_candle_active") and camp.get("signal_stop_price") else ""
                            st.markdown(
                                f"<div style='font-size:0.82rem; line-height:1.5; margin-top:4px;'>"
                                f"<b>Posizione:</b> <span style='color:#38bdf8;'>{p_dir} {p_sz}</span> @ <b>{p_entry:.{dec_c}f}</b> &nbsp;|&nbsp; "
                                f"<b>Live:</b> {px_exit_live:.{dec_c}f} (<span style='color:{col_p}; font-weight:700;'>{pips_live:+.1f}p / {eur_live:+.2f} €</span>)<br>"
                                f"<b>Target Flip ({tf_lbl_c} &ge; +{x_pip_c:.0f}p):</b> <span style='color:#38bdf8;'>{flip_lvl:.{dec_c}f}</span> &nbsp;|&nbsp; "
                                f"<b>KJ55:</b> <span style='color:#FFD700;'>{f'{float(kj_c):.{dec_c}f}' if kj_c else '--'}</span> &nbsp;|&nbsp; "
                                f"<b>Paracadute (-{para_p:.0f}p):</b> <span style='color:#ef4444;'>{para_str}</span>{sig_str}"
                                f"</div>",
                                unsafe_allow_html=True,
                            )
                        else:
                            sl_f = float(pos.get("sl_price", 0.0))
                            tp_f = float(pos.get("tp_h_target", 0.0))
                            st.markdown(
                                f"<div style='font-size:0.82rem; line-height:1.5; margin-top:4px;'>"
                                f"<b>Posizione FLIP:</b> <span style='color:#a78bfa;'>{p_dir} {p_sz}</span> @ <b>{p_entry:.{dec_c}f}</b> &nbsp;|&nbsp; "
                                f"<b>Live:</b> {px_exit_live:.{dec_c}f} (<span style='color:{col_p}; font-weight:700;'>{pips_live:+.1f}p / {eur_live:+.2f} €</span>)<br>"
                                f"<b>SL Tick (-{camp.get('y_stop_pip'):.0f}p):</b> <span style='color:#ef4444; font-weight:700;'>{sl_f:.{dec_c}f}</span> (al tocco riapre {camp.get('direzione')}) &nbsp;|&nbsp; "
                                f"<b>TP Fine {tf_lbl_c} (+{camp.get('z_ritorno_pip'):.0f}p):</b> <span style='color:#22c55e; font-weight:700;'>{tp_f:.{dec_c}f}</span>"
                                f"</div>",
                                unsafe_allow_html=True,
                            )

                    legs = camp.get("storico_leg", [])
                    if legs:
                        with st.expander(f"Dettaglio gambe chiuse ({len(legs)}) • Realizzato: {camp.get('pnl_totale_eur', 0.0):+.2f} €", expanded=False):
                            rows_l = ""
                            for lg in legs:
                                clr_l = "#22c55e" if float(lg.get("pips", 0)) >= 0 else "#ef4444"
                                rows_l += (
                                    f"<tr style='border-bottom:1px solid #1e293b; text-align:center;'>"
                                    f"<td>{lg.get('data')}</td><td>#{lg.get('ciclo')} {lg.get('direzione')}</td>"
                                    f"<td>{lg.get('entry')} -> {lg.get('close')}</td>"
                                    f"<td style='color:{clr_l}; font-weight:bold;'>{lg.get('pips'):+.1f}p ({lg.get('pnl_eur'):+.2f} €)</td>"
                                    f"<td>{lg.get('motivo')}</td>"
                                    f"</tr>"
                                )
                            st.markdown(
                                f"<table style='width:100%; font-size:0.78rem; border-collapse:collapse;'>"
                                f"<thead><tr style='color:#94a3b8; border-bottom:1px solid #475569;'><th>Ora</th><th>Gamba</th><th>Prezzi</th><th>Risultato</th><th>Motivo</th></tr></thead>"
                                f"<tbody>{rows_l}</tbody></table>",
                                unsafe_allow_html=True,
                            )

    st.markdown("<hr style='margin: 12px 0 8px 0; border-color: #334155;'>", unsafe_allow_html=True)

    with st.expander(f"📜 Storico Campagne Goldrush Concluse ({len(storico_camp)})", expanded=False):
        if storico_camp:
            r_html = ""
            for sc_c in reversed(storico_camp[-30:]):
                pnl_c = float(sc_c.get("pnl_totale_eur", 0.0))
                col_c = "#22c55e" if pnl_c >= 0 else "#ef4444"
                tf_sc = "H4" if sc_c.get("timeframe") == "HOUR_4" else "H1"
                r_html += (
                    f"<tr style='border-bottom: 1px solid #1e293b; text-align: center;'>"
                    f"<td style='padding:4px;'>{sc_c.get('avviata_il', '-')} -> {sc_c.get('chiusa_il', '-')}</td>"
                    f"<td style='padding:4px; font-weight:bold;'>{sc_c.get('strumento')} [{tf_sc}]</td>"
                    f"<td style='padding:4px;'>{sc_c.get('direzione')} ({sc_c.get('size')})</td>"
                    f"<td style='padding:4px;'>{sc_c.get('ciclo_num', 0)}</td>"
                    f"<td style='padding:4px; color:{col_c}; font-weight:bold;'>{pnl_c:+.2f} €</td>"
                    f"<td style='padding:4px; color:#94a3b8;'>{sc_c.get('esito')}</td>"
                    f"</tr>"
                )
            st.markdown(
                "<table style='width:100%; border-collapse:collapse; font-size:0.80rem; text-align:center;'>"
                "<thead><tr style='border-bottom:2px solid #475569; color:#94a3b8;'>"
                "<th style='padding:4px;'>Periodo</th><th style='padding:4px;'>Cross</th><th style='padding:4px;'>Dir (Size)</th>"
                "<th style='padding:4px;'>Cicli</th><th style='padding:4px;'>PnL Totale</th><th style='padding:4px;'>Esito Finale</th>"
                "</tr></thead>"
                f"<tbody>{r_html}</tbody></table>",
                unsafe_allow_html=True,
            )
        else:
            st.caption("Nessuna campagna conclusa finora su FIORDOK_DEMO.")

    with st.expander("💻 Log Live Goldrush FX (FIORDOK_DEMO)", expanded=False):
        if os.path.exists(paths["log"]):
            try:
                with open(paths["log"], "r", encoding="utf-8") as f_log:
                    lines = f_log.readlines()[-40:]
                st.code("".join(reversed(lines)) if lines else "Log vuoto.", language="text")
            except Exception as e_l:
                st.caption(f"Impossibile leggere log: {e_l}")
        else:
            st.caption("Nessun evento Goldrush ancora registrato.")
