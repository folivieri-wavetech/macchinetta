import os
import json
import time
import uuid
import requests

try:
    from Sistema.fuso_orario import now_it
except ImportError:
    from fuso_orario import now_it

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))


def _get_conto_dir(conto):
    base = os.path.join(ROOT_DIR, conto)
    if not os.path.exists(base):
        base = os.path.join("/data", conto)
    return base


def get_goldrush_fx_paths(conto="FIORDOK_DEMO"):
    cdir = _get_conto_dir(conto)
    return {
        "dir": cdir,
        "campagne": os.path.join(cdir, "campagne_goldrush_fx.json"),
        "log": os.path.join(cdir, "goldrush_fx.log"),
        "stato_sistema": os.path.join(cdir, "stato_sistema.json"),
        "radar_trend": os.path.join(cdir, "radar_trend.json"),
    }


def leggi_json_fx(path, default=None):
    if default is None:
        default = {}
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return default
    return default


def scrivi_json_fx(path, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.tmp.{os.getpid()}_{uuid.uuid4().hex[:8]}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def scrivi_log_fx(conto, strumento, msg):
    ora = now_it().strftime("%d/%m %H:%M:%S")
    riga = f"[{ora}] [GOLDRUSH_FX] [{strumento}] {msg}"
    print(riga)
    try:
        log_path = get_goldrush_fx_paths(conto)["log"]
        righe = []
        if os.path.exists(log_path):
            with open(log_path, "r", encoding="utf-8") as f:
                righe = f.readlines()
        righe.append(riga + "\n")
        if len(righe) > 2000:
            righe = righe[-2000:]
        with open(log_path, "w", encoding="utf-8") as f:
            f.writelines(righe)
    except Exception:
        pass


def carica_campagne_fx(conto="FIORDOK_DEMO"):
    path = get_goldrush_fx_paths(conto)["campagne"]
    data = leggi_json_fx(path, {})
    if not isinstance(data, dict):
        return {"attive": {}, "storico_campagne": []}
    data.setdefault("attive", {})
    data.setdefault("storico_campagne", [])
    return data


def salva_campagne_fx(conto, data):
    path = get_goldrush_fx_paths(conto)["campagne"]
    return scrivi_json_fx(path, data)


def _calcola_pnl_eur_stimato(cfg_s, direction, entry_px, close_px, size, get_eur_rate_fn, prezzi_live):
    if entry_px is None or close_px is None:
        return 0.0
    mult = float(cfg_s.get("moltiplicatore", 0.0001) or 0.0001)
    valore_punto = float(cfg_s.get("valore_punto", 1) or 1)
    valuta = cfg_s.get("valuta", "EUR")
    rate = float(get_eur_rate_fn(valuta, prezzi_live) or 1.0) if get_eur_rate_fn else 1.0
    diff = (float(close_px) - float(entry_px)) if direction == "LONG" else (float(entry_px) - float(close_px))
    pips = diff / mult
    return round(pips * float(size) * valore_punto * rate, 2)


def _archivia_campagna(store, nome, esito):
    camp = store["attive"].get(nome)
    if not camp:
        return
    camp["attivo"] = False
    camp["stato"] = "COMPLETATA"
    camp["esito"] = esito
    camp["chiusa_il"] = now_it().strftime("%d/%m %H:%M:%S")
    store["storico_campagne"].append(dict(camp))
    if len(store["storico_campagne"]) > 100:
        store["storico_campagne"] = store["storico_campagne"][-100:]
    del store["attive"][nome]


def _chiudi_e_archivia(
    conto,
    store,
    nome,
    camp,
    cfg_s,
    motivo,
    esito,
    close_ref_px,
    close_fn,
    get_eur_rate_fn,
    prezzi_live,
):
    pos = camp.get("posizione_aperta") or {}
    deal_id = pos.get("deal_id")
    pos_dir = pos.get("direzione")
    size = pos.get("size", camp.get("size", 1))
    entry_px = pos.get("entry_price")
    dec = int(cfg_s.get("decimali", 5))
    mult = float(cfg_s.get("moltiplicatore", 0.0001) or 0.0001)

    if deal_id:
        dir_chiusura = "SELL" if pos_dir == "LONG" else "BUY"
        ok = close_fn(nome, deal_id, dir_chiusura, size, f"[GR_FX {motivo}]")
        if not ok:
            scrivi_log_fx(conto, nome, f"⚠️ Chiusura IG ({motivo}) non ancora confermata per {deal_id}. Ritento al prossimo ciclo.")
            return False

    pnl_eur = _calcola_pnl_eur_stimato(cfg_s, pos_dir, entry_px, close_ref_px, size, get_eur_rate_fn, prezzi_live)
    pips = round((((close_ref_px - entry_px) if pos_dir == "LONG" else (entry_px - close_ref_px)) / mult), 1) if (entry_px and close_ref_px) else 0.0
    camp["pnl_totale_eur"] = round(float(camp.get("pnl_totale_eur", 0.0)) + pnl_eur, 2)
    camp.setdefault("storico_leg", []).append({
        "data": now_it().strftime("%d/%m %H:%M:%S"),
        "ciclo": camp.get("ciclo_num", 1),
        "fase": camp.get("stato"),
        "direzione": pos_dir,
        "size": size,
        "entry": round(float(entry_px), dec) if entry_px else None,
        "close": round(float(close_ref_px), dec) if close_ref_px else None,
        "pips": pips,
        "pnl_eur": pnl_eur,
        "motivo": motivo,
    })
    camp["posizione_aperta"] = None
    camp["signal_candle_active"] = False
    camp["signal_stop_price"] = None
    scrivi_log_fx(conto, nome, f"🏁 Uscita [{motivo}] {pos_dir} @ {close_ref_px:.{dec}f} ({pips:+.1f}p | {pnl_eur:+.2f} €). Campagna conclusa.")
    _archivia_campagna(store, nome, esito)
    return True


def _esegui_inversione_flip(
    conto,
    nome,
    camp,
    cfg_s,
    close_candle_px,
    open_fn,
    close_fn,
    get_eur_rate_fn,
    prezzi_live,
    exec_entry_hint=None,
):
    pos = camp.get("posizione_aperta") or {}
    deal_id = pos.get("deal_id")
    pos_dir = pos.get("direzione")
    size = pos.get("size", camp.get("size", 1))
    entry_px = float(pos.get("entry_price"))
    dec = int(cfg_s.get("decimali", 5))
    mult = float(cfg_s.get("moltiplicatore", 0.0001) or 0.0001)

    # 1. Chiudi gamba principale incassando >= +X pip
    dir_chiusura = "SELL" if pos_dir == "LONG" else "BUY"
    if deal_id:
        ok_close = close_fn(nome, deal_id, dir_chiusura, size, "[GR_FX INVERSIONE]")
        if not ok_close:
            scrivi_log_fx(conto, nome, f"⚠️ Chiusura gamba principale per inversione fallita. Ritento.")
            return False

    pnl_eur = _calcola_pnl_eur_stimato(cfg_s, pos_dir, entry_px, close_candle_px, size, get_eur_rate_fn, prezzi_live)
    pips_gain = round((((close_candle_px - entry_px) if pos_dir == "LONG" else (entry_px - close_candle_px)) / mult), 1)
    camp["pnl_totale_eur"] = round(float(camp.get("pnl_totale_eur", 0.0)) + pnl_eur, 2)
    camp.setdefault("storico_leg", []).append({
        "data": now_it().strftime("%d/%m %H:%M:%S"),
        "ciclo": camp.get("ciclo_num", 1),
        "fase": "FASE_1_IMPULSO",
        "direzione": pos_dir,
        "size": size,
        "entry": round(entry_px, dec),
        "close": round(float(close_candle_px), dec),
        "pips": pips_gain,
        "pnl_eur": pnl_eur,
        "motivo": "INVERSIONE_H1_H4",
    })
    camp["posizione_aperta"] = None
    camp["signal_candle_active"] = False
    camp["signal_stop_price"] = None

    # 2. Apri Flip nella direzione opposta
    flip_dir = "SHORT" if pos_dir == "LONG" else "LONG"
    ok_open, real_lvl, new_deal_id = open_fn(nome, cfg_s, flip_dir, size, "[GR_FX FLIP]")
    if not ok_open:
        scrivi_log_fx(conto, nome, f"❌ Errore apertura FLIP {flip_dir} su IG dopo monetizzazione! Campagna messa in pausa manuale.")
        camp["attivo"] = False
        camp["stato"] = "ERRORE_ORDINE_FLIP"
        return False

    flip_entry = float(real_lvl if real_lvl is not None else (exec_entry_hint if exec_entry_hint is not None else close_candle_px))
    y_pip = float(camp.get("y_stop_pip", 15.0))
    z_pip = float(camp.get("z_ritorno_pip", 25.0))

    if flip_dir == "LONG":
        flip_sl = round(flip_entry - y_pip * mult, dec)
        flip_tp = round(flip_entry + z_pip * mult, dec)
    else:
        flip_sl = round(flip_entry + y_pip * mult, dec)
        flip_tp = round(flip_entry - z_pip * mult, dec)

    camp["stato"] = "FASE_2_FLIP"
    camp["posizione_aperta"] = {
        "deal_id": new_deal_id,
        "direzione": flip_dir,
        "size": size,
        "entry_price": flip_entry,
        "sl_price": flip_sl,
        "tp_h_target": flip_tp,
        "opened_at": time.time(),
        "missed_count": 0,
    }
    scrivi_log_fx(
        conto,
        nome,
        f"⚡ INVERSIONE! Chiuso {pos_dir} ({pips_gain:+.1f}p | {pnl_eur:+.2f} €). Aperto FLIP {flip_dir} @ {flip_entry:.{dec}f} | SL tick: {flip_sl:.{dec}f} (-{y_pip}p) | TP candela: {flip_tp:.{dec}f} (+{z_pip}p)."
    )
    return True


def _esegui_riapertura_trend_da_sl_flip(
    conto,
    nome,
    camp,
    cfg_s,
    exec_px,
    open_fn,
    close_fn,
    get_eur_rate_fn,
    prezzi_live,
):
    pos = camp.get("posizione_aperta") or {}
    deal_id = pos.get("deal_id")
    flip_dir = pos.get("direzione")
    size = pos.get("size", camp.get("size", 1))
    flip_entry = float(pos.get("entry_price"))
    dec = int(cfg_s.get("decimali", 5))
    mult = float(cfg_s.get("moltiplicatore", 0.0001) or 0.0001)

    # 1. Chiudi Flip in SL tick-by-tick
    dir_chiusura = "SELL" if flip_dir == "LONG" else "BUY"
    if deal_id:
        ok_close = close_fn(nome, deal_id, dir_chiusura, size, "[GR_FX SL_FLIP]")
        if not ok_close:
            scrivi_log_fx(conto, nome, f"⚠️ Chiusura SL Flip non confermata da IG, ritento.")
            return False

    pnl_eur = _calcola_pnl_eur_stimato(cfg_s, flip_dir, flip_entry, exec_px, size, get_eur_rate_fn, prezzi_live)
    pips_loss = round((((exec_px - flip_entry) if flip_dir == "LONG" else (flip_entry - exec_px)) / mult), 1)
    camp["pnl_totale_eur"] = round(float(camp.get("pnl_totale_eur", 0.0)) + pnl_eur, 2)
    camp.setdefault("storico_leg", []).append({
        "data": now_it().strftime("%d/%m %H:%M:%S"),
        "ciclo": camp.get("ciclo_num", 1),
        "fase": "FASE_2_FLIP",
        "direzione": flip_dir,
        "size": size,
        "entry": round(flip_entry, dec),
        "close": round(float(exec_px), dec),
        "pips": pips_loss,
        "pnl_eur": pnl_eur,
        "motivo": "SL_FLIP_TICK",
    })
    camp["posizione_aperta"] = None

    # 2. Riapri nella direzione principale della campagna
    main_dir = camp.get("direzione")
    ok_open, real_lvl, new_deal_id = open_fn(nome, cfg_s, main_dir, size, "[GR_FX RIPRESA_TREND]")
    if not ok_open:
        scrivi_log_fx(conto, nome, f"❌ Errore riapertura {main_dir} post-SL Flip! Campagna fermata.")
        camp["attivo"] = False
        camp["stato"] = "ERRORE_ORDINE_RIPRESA"
        return False

    new_entry = float(real_lvl if real_lvl is not None else exec_px)
    camp["ciclo_num"] = int(camp.get("ciclo_num", 1)) + 1
    camp["stato"] = "FASE_1_IMPULSO"
    camp["signal_candle_active"] = False
    camp["signal_stop_price"] = None
    camp["posizione_aperta"] = {
        "deal_id": new_deal_id,
        "direzione": main_dir,
        "size": size,
        "entry_price": new_entry,
        "opened_at": time.time(),
        "missed_count": 0,
    }
    scrivi_log_fx(
        conto,
        nome,
        f"🔄 SL FLIP TOCCATO ({pips_loss:+.1f}p | {pnl_eur:+.2f} €). Riaperta gamba principale {main_dir} @ {new_entry:.{dec}f} (Ciclo #{camp['ciclo_num']})."
    )
    return True


def esegui_ciclo_goldrush_fx(
    conto,
    config_strumenti,
    prezzi_live,
    prezzi_bid_ask,
    candele_appena_chiuse,
    get_kj55_fn,
    open_fn,
    close_fn,
    get_eur_rate_fn=None,
    in_rollover=False,
    live_deal_ids=None,
    pos_mtime=0.0,
):
    """
    Elabora tutte le campagne Goldrush Forex attive sul conto DEMO specificato.
    - Partenza su KJ55 (A_MERCATO o SU_TRIGGER).
    - Gamba 1 protetta da Paracadute KJ55 (+/- 10p tick) + Candela Segnale KJ55 (Min/Max +/- 5p).
    - A chiusura candela H1/H4 >= +X pip -> monetizza e Flip contro-trend.
    - Flip protetto da SL tick-by-tick (-Y pip -> riapre Gamba Principale) e TP a chiusura H1/H4 (+Z pip -> conclude campagna).
    Zero notifiche ntfy su FIORDOK_DEMO.
    """
    if conto != "FIORDOK_DEMO" or not prezzi_live:
        return

    store = carica_campagne_fx(conto)
    attive = store.get("attive", {})
    if not attive:
        return

    modificato = False
    now_ts = time.time()

    for nome in list(attive.keys()):
        camp = attive.get(nome)
        if not camp or not camp.get("attivo", False):
            continue

        cfg_s = config_strumenti.get(nome, {})
        dec = int(cfg_s.get("decimali", 5))
        mult = float(cfg_s.get("moltiplicatore", 0.0001) or 0.0001)
        tf = camp.get("timeframe", "HOUR")
        tf_lbl = "H4" if tf == "HOUR_4" else "H1"

        px_mid = prezzi_live.get(nome)
        ba = (prezzi_bid_ask or {}).get(nome, {})
        bid = float(ba.get("bid") or px_mid or 0.0)
        ask = float(ba.get("offer") or ba.get("ask") or px_mid or 0.0)
        if bid <= 0 or ask <= 0:
            continue

        # Aggiorna KJ55 corrente del TF scelto
        kj_val = get_kj55_fn(nome, tf) if get_kj55_fn else None
        if kj_val is not None:
            camp["ultimo_kj"] = round(float(kj_val), dec)

        stato_c = camp.get("stato")

        # -----------------------------------------------------------------
        # 0. RICONCILIAZIONE POSIZIONE IG (se chiusa manualmente dal broker)
        # -----------------------------------------------------------------
        if live_deal_ids is not None and stato_c in ("FASE_1_IMPULSO", "FASE_2_FLIP"):
            pos = camp.get("posizione_aperta") or {}
            d_id = str(pos.get("deal_id") or "")
            opened_at = float(pos.get("opened_at") or 0.0)
            if d_id and (now_ts - opened_at) >= 45.0 and pos_mtime > opened_at:
                if d_id not in live_deal_ids:
                    pos["missed_count"] = int(pos.get("missed_count", 0)) + 1
                    modificato = True
                    if pos["missed_count"] >= 3:
                        scrivi_log_fx(conto, nome, f"ℹ️ Deal {d_id} non più presente su IG (chiusura manuale esterna). Campagna archiviata.")
                        camp["posizione_aperta"] = None
                        _archivia_campagna(store, nome, "CHIUSA_ESTERNA")
                        continue
                else:
                    if pos.get("missed_count", 0) != 0:
                        pos["missed_count"] = 0
                        modificato = True

        # -----------------------------------------------------------------
        # 1. STATO: ATTESA_INGRESSO (Subito a mercato o Trigger su livello)
        # -----------------------------------------------------------------
        if stato_c == "ATTESA_INGRESSO" and not in_rollover:
            mod_ing = camp.get("modalita_ingresso", "A_MERCATO")
            dir_c = camp.get("direzione", "LONG")
            size = camp.get("size", 1)
            scatta = False

            if mod_ing == "A_MERCATO":
                scatta = True
            else:
                trig = camp.get("trigger_price")
                cond = camp.get("trigger_condition", "GE" if dir_c == "LONG" else "LE")
                px_check = ask if dir_c == "LONG" else bid
                if trig is not None:
                    trig_f = float(trig)
                    if cond == "GE" and px_check >= trig_f:
                        scatta = True
                    elif cond == "LE" and px_check <= trig_f:
                        scatta = True

            if scatta:
                ok_open, real_lvl, deal_id = open_fn(nome, cfg_s, dir_c, size, f"[GR_FX START {tf_lbl}]")
                if ok_open:
                    entry_p = float(real_lvl if real_lvl is not None else (ask if dir_c == "LONG" else bid))
                    camp["stato"] = "FASE_1_IMPULSO"
                    camp["ciclo_num"] = 1
                    camp["signal_candle_active"] = False
                    camp["signal_stop_price"] = None
                    camp["posizione_aperta"] = {
                        "deal_id": deal_id,
                        "direzione": dir_c,
                        "size": size,
                        "entry_price": entry_p,
                        "opened_at": time.time(),
                        "missed_count": 0,
                    }
                    modificato = True
                    kj_info = f" | KJ55: {kj_val:.{dec}f}" if kj_val is not None else ""
                    scrivi_log_fx(conto, nome, f"🚀 START GOLDRUSH {tf_lbl}: Aperto {dir_c} {size} mini @ {entry_p:.{dec}f}{kj_info}.")
                else:
                    scrivi_log_fx(conto, nome, f"❌ Errore apertura iniziale {dir_c} su IG. Ritento al prossimo ciclo.")
                    modificato = True
            continue

        # -----------------------------------------------------------------
        # 2. CONTROLLI TICK-BY-TICK (intracandela)
        # -----------------------------------------------------------------
        if not in_rollover:
            if stato_c == "FASE_1_IMPULSO":
                pos = camp.get("posizione_aperta") or {}
                pos_dir = pos.get("direzione")
                paracadute_pip = float(camp.get("paracadute_kj_pip", 10.0))

                # 2a. Paracadute KJ55 tick-by-tick
                if kj_val is not None and paracadute_pip > 0:
                    kj_f = float(kj_val)
                    if pos_dir == "LONG":
                        sl_para = round(kj_f - paracadute_pip * mult, dec)
                        if bid <= sl_para:
                            _chiudi_e_archivia(
                                conto, store, nome, camp, cfg_s,
                                f"PARACADUTE_KJ55 ({sl_para:.{dec}f})", "STOP_PARACADUTE_KJ",
                                bid, close_fn, get_eur_rate_fn, prezzi_live
                            )
                            modificato = True
                            continue
                    elif pos_dir == "SHORT":
                        sl_para = round(kj_f + paracadute_pip * mult, dec)
                        if ask >= sl_para:
                            _chiudi_e_archivia(
                                conto, store, nome, camp, cfg_s,
                                f"PARACADUTE_KJ55 ({sl_para:.{dec}f})", "STOP_PARACADUTE_KJ",
                                ask, close_fn, get_eur_rate_fn, prezzi_live
                            )
                            modificato = True
                            continue

                # 2b. Stop confermato Candela Segnale KJ55 (Min/Max +/- 5 pip)
                if camp.get("signal_candle_active") and camp.get("signal_stop_price") is not None:
                    s_stop = float(camp["signal_stop_price"])
                    if (pos_dir == "LONG" and bid <= s_stop) or (pos_dir == "SHORT" and ask >= s_stop):
                        px_ex = bid if pos_dir == "LONG" else ask
                        _chiudi_e_archivia(
                            conto, store, nome, camp, cfg_s,
                            f"STOP_SEGNALE_KJ55 ({s_stop:.{dec}f})", "STOP_SEGNALE_KJ",
                            px_ex, close_fn, get_eur_rate_fn, prezzi_live
                        )
                        modificato = True
                        continue

            elif stato_c == "FASE_2_FLIP":
                pos = camp.get("posizione_aperta") or {}
                flip_dir = pos.get("direzione")
                flip_sl = pos.get("sl_price")
                if flip_sl is not None:
                    flip_sl_f = float(flip_sl)
                    sl_hit = (flip_dir == "LONG" and bid <= flip_sl_f) or (flip_dir == "SHORT" and ask >= flip_sl_f)
                    if sl_hit:
                        exec_px = ask if camp.get("direzione") == "LONG" else bid
                        _esegui_riapertura_trend_da_sl_flip(
                            conto, nome, camp, cfg_s, exec_px, open_fn, close_fn, get_eur_rate_fn, prezzi_live
                        )
                        modificato = True
                        continue

        # -----------------------------------------------------------------
        # 3. CONTROLLI A CHIUSURA CANDELA (H1 / H4)
        # -----------------------------------------------------------------
        closed_c = (candele_appena_chiuse or {}).get((nome, tf))
        if closed_c and not in_rollover:
            c_time = str(closed_c.get("snapshotTime", ""))
            if c_time and c_time != camp.get("last_candle_time", ""):
                camp["last_candle_time"] = c_time
                modificato = True

                c_close = float(closed_c["closePrice"]["bid"])
                c_high = float(closed_c["highPrice"]["bid"])
                c_low = float(closed_c["lowPrice"]["bid"])
                kj_closed = get_kj55_fn(nome, tf) if get_kj55_fn else kj_val
                if kj_closed is not None:
                    camp["ultimo_kj"] = round(float(kj_closed), dec)

                stato_c = camp.get("stato")
                pos = camp.get("posizione_aperta") or {}

                if stato_c == "FASE_1_IMPULSO":
                    pos_dir = pos.get("direzione")
                    entry_px = float(pos.get("entry_price"))
                    x_pip = float(camp.get("x_movimento_pip", 50.0))
                    gain_pips = ((c_close - entry_px) if pos_dir == "LONG" else (entry_px - c_close)) / mult

                    if gain_pips >= (x_pip - 1e-7):
                        # Ha esteso almeno +X pip a fine candela H1/H4 -> Monetizza e Flip!
                        hint_px = bid if pos_dir == "LONG" else ask
                        _esegui_inversione_flip(
                            conto, nome, camp, cfg_s, c_close, open_fn, close_fn, get_eur_rate_fn, prezzi_live, exec_entry_hint=hint_px
                        )
                        continue

                    # Altrimenti verifica chiusura oltre KJ55 -> Candela Segnale KJ55 (Min/Max +/- 5 pip)
                    if camp.get("usa_candela_segnale_kj", True) and kj_closed is not None:
                        kj_f = float(kj_closed)
                        if pos_dir == "LONG":
                            if c_close < kj_f:
                                stop_lvl = round(c_low - 5.0 * mult, dec)
                                if camp.get("signal_candle_active") and camp.get("signal_stop_price") is not None:
                                    camp["signal_stop_price"] = min(float(camp["signal_stop_price"]), stop_lvl)
                                else:
                                    camp["signal_candle_active"] = True
                                    camp["signal_stop_price"] = stop_lvl
                                scrivi_log_fx(conto, nome, f"⚠️ [{tf_lbl}] Chiusura {c_close:.{dec}f} < KJ55 ({kj_f:.{dec}f}). Candela Segnale attiva: Stop a {camp['signal_stop_price']:.{dec}f}")
                            else:
                                if camp.get("signal_candle_active"):
                                    scrivi_log_fx(conto, nome, f"✅ [{tf_lbl}] Prezzo rientrato sopra KJ55 ({c_close:.{dec}f}). Candela Segnale azzerata.")
                                camp["signal_candle_active"] = False
                                camp["signal_stop_price"] = None
                        elif pos_dir == "SHORT":
                            if c_close > kj_f:
                                stop_lvl = round(c_high + 5.0 * mult, dec)
                                if camp.get("signal_candle_active") and camp.get("signal_stop_price") is not None:
                                    camp["signal_stop_price"] = max(float(camp["signal_stop_price"]), stop_lvl)
                                else:
                                    camp["signal_candle_active"] = True
                                    camp["signal_stop_price"] = stop_lvl
                                scrivi_log_fx(conto, nome, f"⚠️ [{tf_lbl}] Chiusura {c_close:.{dec}f} > KJ55 ({kj_f:.{dec}f}). Candela Segnale attiva: Stop a {camp['signal_stop_price']:.{dec}f}")
                            else:
                                if camp.get("signal_candle_active"):
                                    scrivi_log_fx(conto, nome, f"✅ [{tf_lbl}] Prezzo rientrato sotto KJ55 ({c_close:.{dec}f}). Candela Segnale azzerata.")
                                camp["signal_candle_active"] = False
                                camp["signal_stop_price"] = None

                elif stato_c == "FASE_2_FLIP":
                    flip_dir = pos.get("direzione")
                    flip_entry = float(pos.get("entry_price"))
                    z_pip = float(camp.get("z_ritorno_pip", 25.0))
                    flip_gain_pips = ((c_close - flip_entry) if flip_dir == "LONG" else (flip_entry - c_close)) / mult

                    if flip_gain_pips >= (z_pip - 1e-7):
                        # TP del Flip raggiunto a fine candela H1/H4 -> incassa e conclude la campagna!
                        _chiudi_e_archivia(
                            conto, store, nome, camp, cfg_s,
                            f"TP_FLIP_{tf_lbl} (+{flip_gain_pips:.1f}p)", "TP_FLIP_COMPLETATO",
                            c_close, close_fn, get_eur_rate_fn, prezzi_live
                        )
                        continue
                    else:
                        scrivi_log_fx(
                            conto,
                            nome,
                            f"🕯️ [{tf_lbl}] Flip {flip_dir} chiuso a {c_close:.{dec}f} ({flip_gain_pips:+.1f}p vs target +{z_pip:.1f}p). Mantengo con SL tick @ {pos.get('sl_price'):.{dec}f}."
                        )

    if modificato:
        salva_campagne_fx(conto, store)
