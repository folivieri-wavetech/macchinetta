import os
import json
import time
import uuid
import datetime

try:
    from Sistema.fuso_orario import TZ_ITALIA, now_it
except ImportError:
    try:
        from fuso_orario import TZ_ITALIA, now_it
    except ImportError:
        try:
            from zoneinfo import ZoneInfo
            TZ_ITALIA = ZoneInfo("Europe/Rome")
        except Exception:
            TZ_ITALIA = datetime.timezone(datetime.timedelta(hours=1))
        def now_it():
            return datetime.datetime.now(TZ_ITALIA)

FILE_OMBRA = "ombra_trend.json"
CONTI_OMBRA_ABILITATI = ("DANY_DEMO", "BONGIOLO_DEMO", "FIORDOK_DEMO")


def _resolve_ombra_path(conto: str = None) -> str:
    """Restituisce il percorso del file ombra_trend.json per il conto specificato."""
    if conto:
        cwd_base = os.path.basename(os.path.abspath(os.getcwd()))
        if cwd_base.upper() == str(conto).strip().upper():
            return FILE_OMBRA
        return os.path.join(conto, FILE_OMBRA)
    return FILE_OMBRA


def calcola_tk_kj_locali_ombra(conto: str, nome: str, timeframe: str) -> tuple:
    """
    Recupera i valori correnti di TK21 e KJ55 dai file locali (radar_trend.json o candele_*.json)
    a zero chiamate API IG. Ritorna (tk21, kj55).
    """
    tf_val = str(timeframe or "HOUR").upper()
    tf_lbl = "H1" if tf_val == "HOUR" else ("H4" if tf_val == "HOUR_4" else "D1")
    clean = str(nome or "").replace("/", "_").replace(" ", "_")

    dirs_to_check = []
    if conto:
        cwd_base = os.path.basename(os.path.abspath(os.getcwd()))
        if cwd_base.upper() == str(conto).strip().upper():
            dirs_to_check.append(".")
        dirs_to_check.extend([conto, os.path.join("..", conto), os.path.join("/data", conto)])
    for alt in CONTI_OMBRA_ABILITATI:
        dirs_to_check.extend([alt, os.path.join("..", alt), os.path.join("/data", alt)])
    dirs_to_check.append(".")

    seen = set()
    ordered_dirs = []
    for d in dirs_to_check:
        if d not in seen:
            seen.add(d)
            ordered_dirs.append(d)

    # 1. Prova prima da radar_trend.json (certificato dal motore)
    for d in ordered_dirs:
        r_path = os.path.join(d, "radar_trend.json") if d != "." else "radar_trend.json"
        if os.path.exists(r_path):
            try:
                with open(r_path, "r", encoding="utf-8-sig") as f:
                    r_data = json.load(f).get("radar_trend", {})
                tf_info = r_data.get(nome, {}).get("timeframes", {}).get(tf_lbl, {})
                tk_v = tf_info.get("tk")
                kj_v = tf_info.get("kj")
                if tk_v is not None and kj_v is not None:
                    return float(tk_v), float(kj_v)
            except Exception:
                pass

    # 2. Fallback diretto dalle candele chiuse su disco
    for d in ordered_dirs:
        c_path = os.path.join(d, f"candele_{clean}_{tf_val}.json") if d != "." else f"candele_{clean}_{tf_val}.json"
        if os.path.exists(c_path):
            try:
                with open(c_path, "r", encoding="utf-8-sig") as f:
                    c_list = json.load(f)
                if isinstance(c_list, list) and len(c_list) >= 2:
                    highs, lows = [], []
                    for c in c_list[-55:]:
                        h = (float(c["highPrice"]["bid"]) + float(c["highPrice"]["ask"])) / 2.0
                        l = (float(c["lowPrice"]["bid"]) + float(c["lowPrice"]["ask"])) / 2.0
                        if 0 < h < 1e8 and 0 < l < 1e8:
                            highs.append(h)
                            lows.append(l)
                    if highs and lows:
                        kj_v = (max(highs) + min(lows)) / 2.0
                        h21 = highs[-21:] if len(highs) >= 21 else highs
                        l21 = lows[-21:] if len(lows) >= 21 else lows
                        tk_v = (max(h21) + min(l21)) / 2.0
                        return float(tk_v), float(kj_v)
            except Exception:
                pass

    return None, None


def carica_ombra(conto: str = None) -> dict:
    """Carica le operazioni Ombra attive e chiuse del conto."""
    path = _resolve_ombra_path(conto)
    default_data = {"attive": {}, "chiuse": []}
    if not os.path.exists(path):
        return default_data
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return default_data
        if "attive" not in data or not isinstance(data["attive"], dict):
            data["attive"] = {}
        if "chiuse" not in data or not isinstance(data["chiuse"], list):
            data["chiuse"] = []
        return data
    except Exception:
        return default_data


def salva_ombra(conto: str, data: dict) -> bool:
    """Salva atomicamente lo stato Ombra su disco."""
    path = _resolve_ombra_path(conto)
    parent = os.path.dirname(path)
    if parent and not os.path.exists(parent):
        try:
            os.makedirs(parent, exist_ok=True)
        except Exception:
            pass
    tmp = f"{path}.tmp.{os.getpid()}_{uuid.uuid4().hex[:8]}"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            return True
        except Exception:
            return False


def calcola_pnl_eur_ombra(
    nome: str,
    direction: str,
    entry_price: float,
    current_price: float,
    size: float,
    prezzi_live: dict,
    config_strumenti: dict,
    get_eur_rate_fn
) -> float:
    """Calcola il controvalore P/L in EUR per una posizione Ombra."""
    try:
        c_cfg = config_strumenti.get(nome, {})
        mult = float(c_cfg.get("moltiplicatore", 0.0001) or 0.0001)
        valore_punto = float(c_cfg.get("valore_punto", 1.0) or 1.0)
        valuta = c_cfg.get("valuta", "USD")
        rate = float(get_eur_rate_fn(valuta, prezzi_live or {}) or 1.0)
        entry_f = float(entry_price or 0.0)
        curr_f = float(current_price or 0.0)
        sz_f = float(size or 0.0)
        if entry_f <= 0 or curr_f <= 0 or sz_f <= 0:
            return 0.0
        raw_diff = (curr_f - entry_f) if str(direction).upper() == "LONG" else (entry_f - curr_f)
        return round((raw_diff / mult) * sz_f * valore_punto * rate, 2)
    except Exception:
        return 0.0


def calcola_margine_ombra(campagna: dict, config_strumenti: dict) -> float:
    """Calcola il margine teorico utilizzato esclusivamente in Ombra (Core + Incrementi aperti)."""
    try:
        nome = campagna.get("nome", "")
        c_cfg = config_strumenti.get(nome, {})
        marg_u = float(c_cfg.get("margine_unitario", 300) or 300)
        tot_size = sum(float(p.get("size", 0) or 0) for p in campagna.get("posizioni_core", []))
        tot_size += sum(float(p.get("size", 0) or 0) for p in campagna.get("posizioni_incr", []))
        return round(tot_size * marg_u, 2)
    except Exception:
        return 0.0


def _parse_start_snap(data_inizio_str: str) -> str:
    """Converte 'YYYY-MM-DD HH[:MM]' o 'DD/MM/YYYY HH[:MM]' in 'YYYY/MM/DD HH:MM:00'."""
    s = str(data_inizio_str or "").strip()
    if not s:
        return ""
    parts = s.split()
    d_part = parts[0].replace("-", "/")
    if len(d_part) == 10 and d_part[2] == "/" and d_part[5] == "/":
        d_part = f"{d_part[6:10]}/{d_part[3:5]}/{d_part[0:2]}"
    t_part = parts[1] if len(parts) > 1 else "00:00"
    if t_part.isdigit():
        hh_mm = f"{int(t_part):02d}:00"
    elif ":" in t_part:
        hh, mm = (t_part.split(":") + ["00"])[:2]
        hh_mm = f"{int(hh):02d}:{int(mm):02d}"
    else:
        hh_mm = "00:00"
    return f"{d_part} {hh_mm}:00"


def _aggrega_h1_in_h4(h1_list: list) -> list:
    """Aggrega candele H1 locali in candele H4 (confini 01, 05, 09, 13, 17, 21 ora IT) a 0 chiamate IG."""
    groups = {}
    order = []
    for rc in (h1_list or []):
        snap = str(rc.get("snapshotTime", ""))
        if len(snap) < 16:
            continue
        try:
            dt = datetime.datetime.strptime(snap[:19], "%Y/%m/%d %H:%M:%S")
        except Exception:
            continue
        min_tot = dt.hour * 60 + dt.minute
        b_min = ((min_tot - 60) // 240) * 240 + 60
        base = dt.replace(hour=0, minute=0, second=0, microsecond=0)
        b_dt = base + datetime.timedelta(minutes=b_min)
        b_key = b_dt.strftime("%Y/%m/%d %H:%M:00")
        if b_key not in groups:
            groups[b_key] = []
            order.append(b_key)
        groups[b_key].append(rc)

    out = []
    for b_key in order:
        grp = groups[b_key]
        if not grp:
            continue
        try:
            first, last = grp[0], grp[-1]
            out.append({
                "snapshotTime": b_key,
                "openPrice": first["openPrice"],
                "closePrice": last["closePrice"],
                "highPrice": {
                    "bid": max(float(x["highPrice"]["bid"]) for x in grp),
                    "ask": max(float(x["highPrice"]["ask"]) for x in grp),
                },
                "lowPrice": {
                    "bid": min(float(x["lowPrice"]["bid"]) for x in grp),
                    "ask": min(float(x["lowPrice"]["ask"]) for x in grp),
                },
            })
        except Exception:
            pass
    return out


def _carica_candele_locali_ombra(conto: str, nome: str, timeframe: str) -> list:
    """Carica le candele chiuse locali per lo strumento/TF (riaggregando H1 per H4 esteso se disponibile)."""
    tf_val = str(timeframe or "HOUR").upper()
    clean = str(nome or "").replace("/", "_").replace(" ", "_")

    dirs_to_check = []
    if conto:
        cwd_base = os.path.basename(os.path.abspath(os.getcwd()))
        if cwd_base.upper() == str(conto).strip().upper():
            dirs_to_check.append(".")
        dirs_to_check.extend([conto, os.path.join("..", conto), os.path.join("/data", conto)])
    for alt in CONTI_OMBRA_ABILITATI:
        dirs_to_check.extend([alt, os.path.join("..", alt), os.path.join("/data", alt)])
    dirs_to_check.append(".")

    seen = set()
    ordered_dirs = [d for d in dirs_to_check if not (d in seen or seen.add(d))]

    def _read_first(tf_code):
        fname = f"candele_{clean}_{tf_code}.json"
        for d in ordered_dirs:
            p = os.path.join(d, fname) if d != "." else fname
            if os.path.exists(p):
                try:
                    with open(p, "r", encoding="utf-8-sig") as f:
                        lst = json.load(f)
                    if isinstance(lst, list) and lst:
                        return lst
                except Exception:
                    pass
        return []

    primary = _read_first(tf_val)
    if tf_val == "HOUR_4":
        h1_raw = _read_first("HOUR")
        if h1_raw:
            h4_agg = _aggrega_h1_in_h4(h1_raw)
            merged = {str(c.get("snapshotTime", "")): c for c in h4_agg if c.get("snapshotTime")}
            for c in primary:
                st = str(c.get("snapshotTime", ""))
                if st:
                    merged[st] = c
            return [merged[k] for k in sorted(merged.keys())]
    return primary


def _livelli_intracandela_ombra(engine, p_from: float, p_to: float) -> list:
    """Genera i passaggi intracandela ordinati sui livelli attivi di Stop/BE per simulazione accurata."""
    if not engine.is_running or engine.current_direction == "FLAT":
        return []
    tk = engine.current_tk
    kj = engine.current_kj
    if tk is None or kj is None:
        return [p_to]

    pip_val = engine.config.get("pip_value") or 0.0001
    _, ref_val = engine._get_core_reference()
    ref_core = ref_val if ref_val is not None else kj
    sl_core_p, sl_incr_p, _ = engine._get_stop_params_pips()
    be_p, _, tp_p, _ = engine._get_increment_rules()

    lo, hi = min(p_from, p_to), max(p_from, p_to)
    levels = set()

    if engine.current_direction == "LONG":
        cands = [ref_core - sl_core_p * pip_val, engine.af_entry_stop_price, engine.signal_stop_price, tk - sl_incr_p * pip_val, engine.signal_stop_price_tk]
        for inc in engine.pm.increments:
            cands.append(inc.sl_price)
            if not getattr(inc, "be_active", False):
                cands.append(inc.entry_price + be_p * pip_val)
            if tp_p is not None:
                cands.append(inc.entry_price + tp_p * pip_val)
    else:
        cands = [ref_core + sl_core_p * pip_val, engine.af_entry_stop_price, engine.signal_stop_price, tk + sl_incr_p * pip_val, engine.signal_stop_price_tk]
        for inc in engine.pm.increments:
            cands.append(inc.sl_price)
            if not getattr(inc, "be_active", False):
                cands.append(inc.entry_price - be_p * pip_val)
            if tp_p is not None:
                cands.append(inc.entry_price - tp_p * pip_val)

    for lv in cands:
        if lv is not None and (lo - 1e-9) <= float(lv) <= (hi + 1e-9):
            levels.add(float(lv))

    ordered = sorted(levels, reverse=(p_to < p_from))
    if not ordered or abs(ordered[-1] - p_to) > 1e-9:
        ordered.append(p_to)
    return ordered


def _ricostruisci_campagna_da_storico(
    camp: dict,
    conto: str,
    prezzi_live: dict = None,
    config_strumenti: dict = None,
    get_eur_rate_fn=None,
) -> dict:
    """Simula offline su candele locali dalla Data Inizio all'ultima candela chiusa (0 chiamate IG)."""
    meta = {"replayed_candles": 0, "open_inc": 0, "closed_inc": 0, "realized_eur": 0.0, "core_stopped": False}
    try:
        from macchinetta_trend.core_engine import Candle, CoreEngine
    except (ImportError, ModuleNotFoundError):
        try:
            from core_engine import Candle, CoreEngine
        except (ImportError, ModuleNotFoundError):
            from .core_engine import Candle, CoreEngine

    nome = camp.get("nome", "")
    tf = camp.get("timeframe", "HOUR")
    direzione = camp.get("direzione", "LONG")
    c_all = _carica_candele_locali_ombra(conto, nome, tf)
    if not c_all:
        return meta

    start_snap = _parse_start_snap(camp.get("data_inizio", ""))
    if not start_snap:
        return meta

    is_day = (str(tf).upper() == "DAY")
    idx_start = None
    for idx, rc in enumerate(c_all):
        sn = str(rc.get("snapshotTime", ""))
        if not sn:
            continue
        if (is_day and sn[:10] >= start_snap[:10]) or (not is_day and sn >= start_snap):
            idx_start = idx
            break
    if idx_start is None:
        return meta

    c_cfg = (config_strumenti or {}).get(nome, {})
    nm_u = str(nome or "").upper()
    if c_cfg and "moltiplicatore" in c_cfg:
        pip_val = float(c_cfg.get("moltiplicatore") or 0.0001)
    else:
        pip_val = 0.01 if "JPY" in nm_u else (1.0 if any(k in nm_u for k in ("GOLD", "OIL", "US500", "NAS", "DAX", "GER", "UK100", "BTC")) else 0.0001)
    default_dec = 3 if pip_val == 0.01 else (2 if pip_val >= 1.0 else 5)
    dec = int(c_cfg.get("decimali", default_dec) or default_dec)
    default_vp = 100.0 if "JPY" in nm_u else 1.0
    valore_punto = float(c_cfg.get("valore_punto", default_vp) or default_vp)
    valuta = c_cfg.get("valuta", "JPY" if "JPY" in nm_u else ("EUR" if pip_val >= 1.0 else "USD"))
    rate = float(get_eur_rate_fn(valuta, prezzi_live or {}) or 1.0) if get_eur_rate_fn else 1.0

    def _raw_pnl_eur(raw_diff):
        return round((float(raw_diff or 0.0) / pip_val) * valore_punto * rate, 2)

    def _to_candle_obj(rc):
        return Candle(
            (float(rc["openPrice"]["bid"]) + float(rc["openPrice"]["ask"])) / 2.0,
            (float(rc["highPrice"]["bid"]) + float(rc["highPrice"]["ask"])) / 2.0,
            (float(rc["lowPrice"]["bid"]) + float(rc["lowPrice"]["ask"])) / 2.0,
            (float(rc["closePrice"]["bid"]) + float(rc["closePrice"]["ask"])) / 2.0,
        )

    seed_objs = []
    for rc in c_all[:idx_start][-100:]:
        try:
            seed_objs.append(_to_candle_obj(rc))
        except Exception:
            pass
    if len(seed_objs) < 2:
        return meta

    cfg = {
        "nome": nome,
        "size_i": float(camp.get("size", 1.0) or 1.0),
        "size_max": float(camp.get("size_max", 10.0) or 10.0),
        "scala": int(camp.get("scala", 2) or 2),
        "timeframe": tf,
        "tk_periods": 21,
        "kj_periods": 55,
        "min_body": int(camp.get("min_body", 10) or 10),
        "pip_value": pip_val,
        "max_kj_distance": 30.0,
        "max_entry_delay": 5,
        "auto_restart": False,
        "tp_kj_distance_h1": c_cfg.get("tp_kj_distance_h1", 100),
    }
    eng = CoreEngine(cfg)
    eng.seed_history(seed_objs)
    eng.current_tk = eng._calculate_donchian(21)
    eng.current_kj = eng._calculate_donchian(55)
    eng.start(float(camp["entry_price"]), direzione)
    if eng.pm.core_position:
        eng.pm.core_position.ticket = f"{camp['id']}_CORE"

    oid = camp["id"]
    storico = list(camp.get("storico", []))
    inc_chiusi = []
    pnl_real_inc = 0.0

    def _fmt_snap(sn_str):
        try:
            dt_s = datetime.datetime.strptime(sn_str[:16], "%Y/%m/%d %H:%M")
            return dt_s.strftime("%d/%m %H:%M")
        except Exception:
            return sn_str[:16]

    def _process_ev_replay(evs, sn_str):
        nonlocal pnl_real_inc
        t_lbl = _fmt_snap(sn_str)
        clr = next((e for e in (evs or []) if e.get("type") == "increments_cleared" and e.get("reason")), None)
        clr_r = clr.get("reason", "") if clr else ""
        rev = next((e for e in (evs or []) if e.get("type") == "reversal"), None)
        for ev in (evs or []):
            tp = ev.get("type")
            if tp == "increment_opened":
                pos = ev.get("position")
                if pos is not None:
                    pos.ticket = f"{oid}_INC_{uuid.uuid4().hex[:6].upper()}"
                    storico.append(f"[{t_lbl}] ➕ Ombra Open Incr {ev.get('direction', direzione)} ({pos.size:g}) @ {pos.entry_price:.{dec}f}")
            elif tp == "increment_be_activated":
                storico.append(f"[{t_lbl}] 🛡️ Ombra BE Incr ({ev.get('size', '')}) -> SL {float(ev.get('sl_price', 0)):.{dec}f}")
            elif tp in ("tp_increment", "fifo_close", "increment_closed"):
                p_eur = _raw_pnl_eur(ev.get("pnl", 0))
                pnl_real_inc = round(pnl_real_inc + p_eur, 2)
                c_px = ev.get("price") or ev.get("exit_price")
                sz_i = ev.get("size", "")
                r_i = ev.get("reason", "") or clr_r
                if tp == "tp_increment":
                    tag = f"🎯 Ombra TP Incr (+{ev.get('tp_pips', 0)}p)"
                elif r_i == "bancomat":
                    tag = "💰 Ombra Bancomat"
                elif tp == "fifo_close":
                    tag = "➖ Ombra FIFO Incr"
                elif r_i == "be_increment":
                    tag = "🛡️ Ombra BE Incr"
                elif r_i == "trailing_increment":
                    tag = "🎯 Ombra Trail Incr"
                elif "break_min" in r_i:
                    tag = "🛑 Ombra Stop TK21 (Break Min)"
                elif "break_max" in r_i:
                    tag = "🛑 Ombra Stop TK21 (Break Max)"
                elif "live_stop_tk" in r_i:
                    tag = "🛑 Ombra Paracadute TK21"
                else:
                    tag = "🛑 Ombra Close Incr"
                t_inc = ev.get("ticket")
                e_inc = None
                for p_cl in reversed(eng.pm.closed_positions):
                    if t_inc and getattr(p_cl, "ticket", None) == t_inc:
                        e_inc = getattr(p_cl, "entry_price", None)
                        break
                inc_chiusi.append({
                    "ticket": t_inc,
                    "direction": ev.get("direction", direzione),
                    "size": float(sz_i) if sz_i != "" else 0.0,
                    "entry": float(e_inc) if e_inc is not None else None,
                    "close": float(c_px) if isinstance(c_px, (int, float)) else None,
                    "pnl_eur": p_eur,
                    "motivo": tag,
                    "ora": t_lbl,
                })
                storico.append(f"[{t_lbl}] {tag} ({sz_i}) @ {float(c_px):.{dec}f} [{p_eur:+.2f} €]" if isinstance(c_px, (int, float)) else f"[{t_lbl}] {tag} ({sz_i}) [{p_eur:+.2f} €]")
            elif tp in ("signal_candle_kj", "signal_candle_core"):
                ref_n = "TK21" if ev.get("ref_line") == "TK" else "KJ55"
                storico.append(f"[{t_lbl}] 🔔 Ombra Candela Segnale {ref_n} -> Stop {float(ev.get('stop_price', 0)):.{dec}f}")
            elif tp == "signal_candle_tk":
                storico.append(f"[{t_lbl}] 🔔 Ombra Candela Segnale TK21 -> Stop {float(ev.get('stop_price', 0)):.{dec}f}")
            elif tp == "core_closed":
                meta["core_stopped"] = True
                meta["core_stop_snap"] = sn_str
                meta["core_stop_price"] = ev.get("price") or ev.get("exit_price")
                meta["core_stop_reason"] = (rev.get("reason", "") if rev else "") or "stop_core"
                meta["core_stop_pnl_eur"] = _raw_pnl_eur(ev.get("pnl", 0))

    last_snap = ""
    for rc in c_all[idx_start:]:
        sn = str(rc.get("snapshotTime", ""))
        try:
            c_obj = _to_candle_obj(rc)
        except Exception:
            continue
        meta["replayed_candles"] += 1
        last_snap = sn
        if meta["replayed_candles"] > 1:
            evs_open = eng.check_live_stops(c_obj.open)
            if evs_open:
                _process_ev_replay(evs_open, sn)
            if meta["core_stopped"]:
                break
        path_pts = [c_obj.open, c_obj.low, c_obj.high, c_obj.close] if c_obj.close >= c_obj.open else [c_obj.open, c_obj.high, c_obj.low, c_obj.close]
        prev_pt = path_pts[0]
        for target_pt in path_pts[1:]:
            for px in _livelli_intracandela_ombra(eng, prev_pt, target_pt):
                evs_l = eng.check_live_stops(px)
                if evs_l:
                    _process_ev_replay(evs_l, sn)
                if meta["core_stopped"]:
                    break
            if meta["core_stopped"]:
                break
            prev_pt = target_pt
        if meta["core_stopped"]:
            break
        evs_c = eng.on_candle_close(c_obj, next_open_price=c_obj.close)
        if evs_c:
            _process_ev_replay(evs_c, sn)

    if not meta["core_stopped"]:
        camp["posizioni_core"] = [eng.pm.core_position.to_dict()] if eng.pm.core_position else camp.get("posizioni_core", [])
        camp["posizioni_incr"] = [p.to_dict() for p in eng.pm.increments]
        camp["incrementi_chiusi"] = inc_chiusi[-50:]
        camp["pnl_realizzato_inc_eur"] = pnl_real_inc
        camp["trailing_sl_incr"] = eng.trailing_sl_incr
        camp["trailing_sl_core"] = eng.trailing_sl_core
        camp["signal_candle_active"] = bool(eng.signal_candle_active)
        camp["signal_stop_price"] = eng.signal_stop_price
        camp["signal_candle_tk_active"] = bool(eng.signal_candle_tk_active)
        camp["signal_stop_price_tk"] = eng.signal_stop_price_tk
        camp["current_tk"] = eng.current_tk
        camp["current_kj"] = eng.current_kj
        camp["core_ref_line"] = getattr(eng, "core_ref_line", "KJ")
        camp["core_ref_value"] = getattr(eng, "core_ref_value", None)
        camp["af_entry_stop_price"] = getattr(eng, "af_entry_stop_price", None)
        camp["af_entry_stop_kind"] = getattr(eng, "af_entry_stop_kind", None)
        camp["core_candles_elapsed"] = int(getattr(eng, "core_candles_elapsed", 0) or 0)
        if last_snap:
            camp["last_candle_time"] = last_snap
        camp["storico"] = storico[-80:]

    meta["open_inc"] = len(eng.pm.increments)
    meta["closed_inc"] = len(inc_chiusi)
    meta["realized_eur"] = pnl_real_inc
    return meta


def _costruisci_campagna_ombra(
    oid: str,
    conto: str,
    nome: str,
    timeframe: str,
    direzione: str,
    size: float,
    entry_price: float,
    data_inizio_str: str,
    size_max: float = 10.0,
    scala: int = 2,
    min_body: int = 10,
    evento_log: str = "Avvio Ombra Core",
    prezzi_live: dict = None,
    config_strumenti: dict = None,
    get_eur_rate_fn=None,
    ricostruisci_storico: bool = True,
) -> tuple:
    now_ts = time.time()
    ora_str = now_it().strftime("%d/%m %H:%M:%S")
    dir_clean = str(direzione).upper().strip()
    sz_clean = float(size)
    sz_max_clean = float(max(float(size_max), sz_clean))
    scala_clean = int(max(1, int(scala)))
    entry_clean = float(entry_price)

    tk_init, kj_init = calcola_tk_kj_locali_ombra(conto, nome, timeframe)

    camp = {
        "id": oid,
        "nome": nome,
        "timeframe": timeframe,
        "direzione": dir_clean,
        "size": sz_clean,
        "size_max": sz_max_clean,
        "scala": scala_clean,
        "min_body": int(min_body),
        "entry_price": entry_clean,
        "data_inizio": str(data_inizio_str),
        "created_ts": now_ts,
        "modified_ts": now_ts,
        "posizioni_core": [
            {
                "entry": entry_clean,
                "size": sz_clean,
                "type": "core",
                "direction": dir_clean,
                "ticket": f"{oid}_CORE",
                "opened_at": now_ts
            }
        ],
        "posizioni_incr": [],
        "incrementi_chiusi": [],
        "pnl_realizzato_inc_eur": 0.0,
        "trailing_sl_incr": None,
        "trailing_sl_core": None,
        "signal_candle_active": False,
        "signal_stop_price": None,
        "signal_candle_tk_active": False,
        "signal_stop_price_tk": None,
        "af_entry_stop_price": None,
        "af_entry_stop_kind": None,
        "current_tk": tk_init,
        "current_kj": kj_init,
        "core_candles_elapsed": 0,
        "last_candle_time": "",
        "storico": [
            f"[{ora_str}] 👤 {evento_log} {dir_clean} ({sz_clean:g}) @ {entry_clean} (Rif. Data: {data_inizio_str})"
        ]
    }
    meta = {"replayed_candles": 0, "open_inc": 0, "closed_inc": 0, "realized_eur": 0.0, "core_stopped": False}
    if ricostruisci_storico:
        meta = _ricostruisci_campagna_da_storico(
            camp=camp,
            conto=conto,
            prezzi_live=prezzi_live,
            config_strumenti=config_strumenti,
            get_eur_rate_fn=get_eur_rate_fn,
        )
    return camp, meta


def crea_operazione_ombra(
    conto: str,
    nome: str,
    timeframe: str,
    direzione: str,
    size: float,
    entry_price: float,
    data_inizio_str: str,
    size_max: float = 10.0,
    scala: int = 2,
    min_body: int = 10,
    prezzi_live: dict = None,
    config_strumenti: dict = None,
    get_eur_rate_fn=None,
    ricostruisci_storico: bool = True,
    return_meta: bool = False,
):
    """Crea e registra una nuova operazione Core Ombra ricostruendo eventuali incrementi dalle candele locali."""
    oid = f"OMBRA_{uuid.uuid4().hex[:8].upper()}"
    campagna, meta = _costruisci_campagna_ombra(
        oid=oid,
        conto=conto,
        nome=nome,
        timeframe=timeframe,
        direzione=direzione,
        size=size,
        entry_price=entry_price,
        data_inizio_str=data_inizio_str,
        size_max=size_max,
        scala=scala,
        min_body=min_body,
        evento_log="Avvio Ombra Core",
        prezzi_live=prezzi_live,
        config_strumenti=config_strumenti,
        get_eur_rate_fn=get_eur_rate_fn,
        ricostruisci_storico=ricostruisci_storico,
    )
    if meta.get("core_stopped"):
        return (None, meta) if return_meta else oid
    data = carica_ombra(conto)
    data["attive"][oid] = campagna
    salva_ombra(conto, data)
    return (oid, meta) if return_meta else oid


def aggiorna_operazione_ombra(
    conto: str,
    oid: str,
    nome: str,
    timeframe: str,
    direzione: str,
    size: float,
    entry_price: float,
    data_inizio_str: str,
    size_max: float = 10.0,
    scala: int = 2,
    min_body: int = 10,
    prezzi_live: dict = None,
    config_strumenti: dict = None,
    get_eur_rate_fn=None,
    ricostruisci_storico: bool = True,
    return_meta: bool = False,
):
    """Aggiorna una campagna Ombra attiva ricostruendo lo stato e gli incrementi dalle candele locali."""
    data = carica_ombra(conto)
    if oid not in data.get("attive", {}):
        return (False, {"error": "not_found"}) if return_meta else False
    campagna, meta = _costruisci_campagna_ombra(
        oid=oid,
        conto=conto,
        nome=nome,
        timeframe=timeframe,
        direzione=direzione,
        size=size,
        entry_price=entry_price,
        data_inizio_str=data_inizio_str,
        size_max=size_max,
        scala=scala,
        min_body=min_body,
        evento_log="Modifica Ombra Core (Ricalcolo Storico)",
        prezzi_live=prezzi_live,
        config_strumenti=config_strumenti,
        get_eur_rate_fn=get_eur_rate_fn,
        ricostruisci_storico=ricostruisci_storico,
    )
    if meta.get("core_stopped"):
        return (False, meta) if return_meta else False
    data["attive"][oid] = campagna
    ok = salva_ombra(conto, data)
    return (ok, meta) if return_meta else ok


def chiudi_ombra_su_storico(
    conto: str,
    oid: str,
    close_price: float,
    motivo: str,
    prezzi_live: dict,
    config_strumenti: dict,
    get_eur_rate_fn,
    pnl_core_override: float = None,
    updated_campagna: dict = None
) -> bool:
    """Sposta una campagna Ombra attiva nello storico delle chiuse calcolando i P/L finali."""
    data = carica_ombra(conto)
    campagna = data["attive"].pop(oid, None)
    if not campagna:
        return False
    if updated_campagna:
        campagna = updated_campagna

    nome = campagna.get("nome", "")
    ora_str = now_it().strftime("%d/%m %H:%M:%S")
    data_chiusura_str = now_it().strftime("%Y-%m-%d %H:%M:%S")

    core_list = campagna.get("posizioni_core", [])
    incr_list = campagna.get("posizioni_incr", [])
    px_close = float(close_price or 0.0)
    if px_close <= 0 and isinstance((prezzi_live or {}).get(nome), (int, float)):
        px_close = float(prezzi_live[nome])
    if px_close <= 0:
        px_close = float(campagna.get("entry_price", 0.0) or 0.0)

    if pnl_core_override is not None:
        pnl_core_eur = round(float(pnl_core_override), 2)
    else:
        pnl_core_eur = 0.0
        for cp in core_list:
            pnl_core_eur += calcola_pnl_eur_ombra(
                nome,
                cp.get("direction", campagna.get("direzione", "LONG")),
                cp.get("entry", campagna.get("entry_price", 0.0)),
                px_close,
                cp.get("size", campagna.get("size", 1.0)),
                prezzi_live,
                config_strumenti,
                get_eur_rate_fn
            )
        pnl_core_eur = round(pnl_core_eur, 2)

    pnl_inc_aperti_eur = 0.0
    for ip in incr_list:
        pnl_inc_aperti_eur += calcola_pnl_eur_ombra(
            nome,
            ip.get("direction", campagna.get("direzione", "LONG")),
            ip.get("entry", 0.0),
            px_close,
            ip.get("size", 1.0),
            prezzi_live,
            config_strumenti,
            get_eur_rate_fn
        )

    pnl_inc_tot_eur = round(float(campagna.get("pnl_realizzato_inc_eur", 0.0) or 0.0) + pnl_inc_aperti_eur, 2)
    pnl_totale_eur = round(pnl_core_eur + pnl_inc_tot_eur, 2)

    storico = list(campagna.get("storico", []))
    storico.append(f"[{ora_str}] 🏁 Chiusura Ombra Core ({motivo}) @ {px_close} [PnL Totale: {pnl_totale_eur:+.2f} €]")

    record_chiuso = {
        "id": oid,
        "nome": nome,
        "timeframe": campagna.get("timeframe", "HOUR"),
        "direzione": campagna.get("direzione", "LONG"),
        "size": float(campagna.get("size", 1.0)),
        "entry_price": float(campagna.get("entry_price", 0.0)),
        "close_price": px_close,
        "data_inizio": campagna.get("data_inizio", ""),
        "data_chiusura": data_chiusura_str,
        "motivo_chiusura": motivo,
        "pnl_core_eur": pnl_core_eur,
        "pnl_inc_eur": pnl_inc_tot_eur,
        "pnl_totale_eur": pnl_totale_eur,
        "incrementi_chiusi": list(campagna.get("incrementi_chiusi", []))[-50:],
        "storico": storico[-50:]
    }
    data["chiuse"].insert(0, record_chiuso)
    data["chiuse"] = data["chiuse"][:200]
    return salva_ombra(conto, data)


def elimina_operazione_attiva_ombra(conto: str, oid: str) -> bool:
    """Elimina definitivamente un'operazione Ombra attiva senza registrare P/L nello storico."""
    data = carica_ombra(conto)
    if oid not in data.get("attive", {}):
        return False
    data["attive"].pop(oid, None)
    return salva_ombra(conto, data)


def azzera_database_ombra(conto: str) -> bool:
    """Azzera le campagne Ombra attive e azzera i totali in Pfoglio preservando l'archivio storico delle chiuse."""
    data = carica_ombra(conto)
    data["attive"] = {}
    for c in data.get("chiuse", []):
        if isinstance(c, dict):
            c["escluso_pfoglio"] = True
    return salva_ombra(conto, data)


def calcola_pnl_storico_pfoglio(chiuse: list) -> float:
    """Somma il P/L delle sole operazioni chiuse successive all'ultimo reset Pfoglio."""
    return round(
        sum(
            float(c.get("pnl_totale_eur", 0) or 0)
            for c in (chiuse or [])
            if isinstance(c, dict) and not c.get("escluso_pfoglio")
        ),
        2,
    )


def elimina_storico_ombra(conto: str, oid: str = None) -> bool:
    """Elimina una singola voce o l'intero storico delle operazioni Ombra chiuse."""
    data = carica_ombra(conto)
    if oid:
        data["chiuse"] = [c for c in data["chiuse"] if c.get("id") != oid]
    else:
        data["chiuse"] = []
    return salva_ombra(conto, data)
