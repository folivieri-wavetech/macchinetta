import copy
import datetime
import json
import os
import time
import uuid

try:
    from zoneinfo import ZoneInfo

    _TZ_ROME = ZoneInfo("Europe/Rome")
except Exception:
    _TZ_ROME = datetime.timezone(datetime.timedelta(hours=1))

from .config import LEGACY_EUR_TO_USD_EPICS, get_default_oneshot_config, merge_oneshot_config, resolve_oneshot_execution_mode

FILE_ONESHOT_STATE = "oneshot_state.json"
FILE_ONESHOT_JOURNAL = "oneshot_journal.jsonl"
MAX_CANDELE_ONESHOT = 500
MAX_STORICO_CHIUSE = 500


def _resolve_file_path(conto: str, filename: str) -> str:
    if conto:
        cwd_base = os.path.basename(os.path.abspath(os.getcwd()))
        if cwd_base.upper() == str(conto).strip().upper():
            return filename
        return os.path.join(conto, filename)
    return filename


def _safe_candle_filename(nome: str, timeframe: str = "HOUR") -> str:
    clean = str(nome or "").replace("/", "_").replace(" ", "_").replace("-", "_")
    return f"candele_oneshot_{clean}_{str(timeframe).upper()}.json"


def _atomic_write_json(path: str, data: dict | list) -> bool:
    parent = os.path.dirname(path)
    if parent and not os.path.exists(parent):
        try:
            os.makedirs(parent, exist_ok=True)
        except Exception:
            pass
    tmp = f"{path}.tmp.{os.getpid()}_{uuid.uuid4().hex[:8]}"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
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
                json.dump(data, f, indent=2, ensure_ascii=False)
            return True
        except Exception:
            return False


def crea_stato_iniziale_oneshot(config: dict = None, conto: str = None) -> dict:
    """Crea la struttura iniziale di OneShot (Demo/Reale IG o Simulazione Ombra)."""
    cfg = merge_oneshot_config(config)
    cap = float(cfg.get("capital_eur", 15000.0) or 15000.0)
    return {
        "mode": resolve_oneshot_execution_mode(cfg, conto=conto),
        "config": cfg,
        "capital_eur": cap,
        "realised_pnl_eur": 0.0,
        "peak_equity_eur": cap,
        "day": {"key": "", "pnl_eur": 0.0, "losses_by_epic": {}},
        "daily_opens": {},
        "ranges": {},
        "working_orders": {},
        "positions": {},
        "closed": [],
        "last_processed_ts": {},
        "quotes": {},
        "counters": {
            "cycles": 0,
            "ranges": 0,
            "orders_placed": 0,
            "triggers": 0,
            "trades": 0,
            "skipped": 0,
            "errors": 0,
        },
        "ui_seq": 0,
        "runner_status": {"feed": "idle", "stream": "OFF"},
        "updated_at": 0.0,
    }


def carica_oneshot_state(conto: str = None) -> dict:
    """Carica lo stato persistente OneShot per il conto specificato."""
    path = _resolve_file_path(conto, FILE_ONESHOT_STATE)
    default_st = crea_stato_iniziale_oneshot()
    if not os.path.exists(path):
        return default_st
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return default_st
        merged = copy.deepcopy(default_st)
        for k in ("mode", "capital_eur", "realised_pnl_eur", "peak_equity_eur", "updated_at", "ui_seq"):
            if k in raw:
                merged[k] = raw[k]
        merged["config"] = merge_oneshot_config(raw.get("config"))
        raw_ver = int((raw.get("config") or {}).get("schema_version", 1) or 1)
        merged["mode"] = resolve_oneshot_execution_mode(merged["config"], conto=conto)
        if raw_ver < 7 or raw_ver < 15:
            new_cap = float(merged["config"].get("capital_eur", 15000.0) or 15000.0)
            merged["capital_eur"] = new_cap
            if raw_ver < 7:
                realised = float(merged.get("realised_pnl_eur", 0.0) or 0.0)
                merged["peak_equity_eur"] = round(new_cap + max(0.0, realised), 2)
        for dict_k in ("day", "daily_opens", "ranges", "working_orders", "positions", "last_processed_ts", "quotes", "counters", "runner_status"):
            if isinstance(raw.get(dict_k), dict):
                if dict_k in ("day", "counters"):
                    merged[dict_k].update(raw[dict_k])
                else:
                    merged[dict_k] = raw[dict_k]
        if raw_ver < 8:
            for d_name in ("ranges", "last_processed_ts", "quotes", "positions"):
                src = merged.get(d_name)
                if isinstance(src, dict):
                    for old_ep, new_ep in LEGACY_EUR_TO_USD_EPICS.items():
                        if old_ep in src:
                            val = src.pop(old_ep)
                            if isinstance(val, dict) and val.get("epic") == old_ep:
                                val["epic"] = new_ep
                            src.setdefault(new_ep, val)
            wo_src = merged.get("working_orders")
            if isinstance(wo_src, dict):
                for wo_k in list(wo_src.keys()):
                    wo_val = wo_src.get(wo_k)
                    if not isinstance(wo_val, dict):
                        continue
                    old_ep = wo_val.get("epic")
                    if old_ep in LEGACY_EUR_TO_USD_EPICS:
                        new_ep = LEGACY_EUR_TO_USD_EPICS[old_ep]
                        wo_src.pop(wo_k, None)
                        wo_val["epic"] = new_ep
                        new_k = wo_k.replace(old_ep, new_ep, 1)
                        wo_src.setdefault(new_k, wo_val)
        if isinstance(raw.get("closed"), list):
            merged["closed"] = raw["closed"]
        if raw_ver < 10:
            # Transizione H1 -> H2: azzera solo range/working/last_processed H1 obsoleti, preservando posizioni e storico.
            merged["ranges"] = {}
            merged["working_orders"] = {}
            merged["last_processed_ts"] = {}
        elif raw_ver < 12:
            if raw_ver < 11:
                # Allineamento DAX 40 a griglia 07:00
                dax_ep = "IX.D.DAX.IFMM.IP"
                if isinstance(merged.get("ranges"), dict):
                    merged["ranges"].pop(dax_ep, None)
                if isinstance(merged.get("last_processed_ts"), dict):
                    merged["last_processed_ts"].pop(dax_ep, None)
                if isinstance(merged.get("working_orders"), dict):
                    for k_wo in [k for k, v in merged["working_orders"].items() if (v or {}).get("epic") == dax_ep or str(k).startswith(f"{dax_ep}:")]:
                        merged["working_orders"].pop(k_wo, None)
            # Allineamento Spot Gold a griglia pari 00-22 H2: invalida range/working/last_processed dispari 01-22
            gold_ep = "CS.D.CFEGOLD.CEB.IP"
            if isinstance(merged.get("ranges"), dict):
                merged["ranges"].pop(gold_ep, None)
            if isinstance(merged.get("last_processed_ts"), dict):
                merged["last_processed_ts"].pop(gold_ep, None)
            if isinstance(merged.get("working_orders"), dict):
                for k_wo in [k for k, v in merged["working_orders"].items() if (v or {}).get("epic") == gold_ep or str(k).startswith(f"{gold_ep}:")]:
                    merged["working_orders"].pop(k_wo, None)

        # Inizializza/ricostruisci losses_by_epic dal giorno corrente se mancante nel file su disco
        day_obj = merged.get("day")
        raw_day = raw.get("day") if isinstance(raw.get("day"), dict) else {}
        if isinstance(day_obj, dict) and not isinstance(raw_day.get("losses_by_epic"), dict):
            dk = str(day_obj.get("key") or "")
            lmap = {}
            if dk:
                for tr in merged.get("closed", []):
                    if not isinstance(tr, dict) or tr.get("escluso_pfoglio"):
                        continue
                    ex_ts = tr.get("exit_ts")
                    ep_t = tr.get("epic")
                    if ep_t and ex_ts and float(tr.get("pnl_eur", 0.0) or 0.0) <= 0:
                        dt_ex = datetime.datetime.fromtimestamp(float(ex_ts) / 1000.0, tz=datetime.timezone.utc).astimezone(_TZ_ROME)
                        if dt_ex.strftime("%Y-%m-%d") == dk:
                            lmap[ep_t] = lmap.get(ep_t, 0) + 1
            day_obj["losses_by_epic"] = lmap
        return merged
    except Exception:
        return default_st


def salva_oneshot_state(conto: str, state: dict, bump_ui_seq: bool = False) -> bool:
    """Salva atomicamente lo stato OneShot aggiornando il timestamp."""
    if not isinstance(state, dict):
        return False
    if bump_ui_seq:
        state["ui_seq"] = int(state.get("ui_seq", 0) or 0) + 1
    state["updated_at"] = time.time()
    if isinstance(state.get("closed"), list) and len(state["closed"]) > MAX_STORICO_CHIUSE:
        state["closed"] = state["closed"][-MAX_STORICO_CHIUSE:]
    path = _resolve_file_path(conto, FILE_ONESHOT_STATE)
    return _atomic_write_json(path, state)


def azzera_oneshot_state(conto: str, preserva_storico: bool = True) -> dict:
    """Resetta posizioni/working order/finestre di OneShot preservando config ed eventualmente lo storico."""
    old = carica_oneshot_state(conto)
    cfg = copy.deepcopy(old.get("config") or get_default_oneshot_config())
    cap = float(cfg.get("capital_eur", 15000.0) or 15000.0)
    new_st = crea_stato_iniziale_oneshot(cfg, conto=conto)
    new_st["capital_eur"] = cap
    new_st["peak_equity_eur"] = cap
    new_st["ui_seq"] = int(old.get("ui_seq", 0) or 0) + 1
    if preserva_storico:
        chiuse = []
        for tr in old.get("closed", []):
            if isinstance(tr, dict):
                rec = dict(tr)
                rec["escluso_pfoglio"] = True
                chiuse.append(rec)
        new_st["closed"] = chiuse
    salva_oneshot_state(conto, new_st, bump_ui_seq=False)
    return new_st


def append_oneshot_journal(conto: str, event: dict, max_lines: int = 1000) -> bool:
    """Accoda un evento al diario JSONL di OneShot mantenendo il file compatto."""
    path = _resolve_file_path(conto, FILE_ONESHOT_JOURNAL)
    parent = os.path.dirname(path)
    if parent and not os.path.exists(parent):
        try:
            os.makedirs(parent, exist_ok=True)
        except Exception:
            pass
    rec = dict(event or {})
    rec.setdefault("ts", int(time.time() * 1000))
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        if os.path.exists(path) and os.path.getsize(path) > 512 * 1024:
            with open(path, "r", encoding="utf-8") as rf:
                lines = rf.readlines()
            if len(lines) > max_lines:
                with open(path, "w", encoding="utf-8") as wf:
                    wf.writelines(lines[-max_lines:])
        return True
    except Exception:
        return False


def leggi_oneshot_journal(conto: str, limit: int = 200) -> list:
    """Legge gli ultimi eventi registrati nel journal di OneShot (dal più recente)."""
    path = _resolve_file_path(conto, FILE_ONESHOT_JOURNAL)
    if not os.path.exists(path):
        return []
    out = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()
        for ln in reversed(lines[-limit:]):
            ln_s = ln.strip()
            if not ln_s:
                continue
            try:
                out.append(json.loads(ln_s))
            except Exception:
                pass
    except Exception:
        pass
    return out


def carica_candele_oneshot(conto: str, nome: str, timeframe: str = "HOUR") -> list:
    """Carica le candele locali accumulate in streaming per lo strumento OneShot."""
    path = _resolve_file_path(conto, _safe_candle_filename(nome, timeframe))
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def salva_candela_oneshot(conto: str, nome: str, candle: dict, timeframe: str = "HOUR") -> list:
    """Aggiunge o aggiorna una candela nello storico locale OneShot (0 chiamate REST)."""
    if not isinstance(candle, dict) or not candle.get("ts"):
        return carica_candele_oneshot(conto, nome, timeframe)
    candele = carica_candele_oneshot(conto, nome, timeframe)
    ts_val = int(candle["ts"])
    filtrate = [c for c in candele if int(c.get("ts", 0) or 0) != ts_val]
    filtrate.append(
        {
            "ts": ts_val,
            "open": float(candle["open"]),
            "high": float(candle["high"]),
            "low": float(candle["low"]),
            "close": float(candle["close"]),
        }
    )
    filtrate.sort(key=lambda c: int(c["ts"]))
    filtrate = filtrate[-MAX_CANDELE_ONESHOT:]
    path = _resolve_file_path(conto, _safe_candle_filename(nome, timeframe))
    _atomic_write_json(path, filtrate)
    return filtrate


def _parse_candle_entry(rc: dict) -> dict | None:
    if not isinstance(rc, dict):
        return None
    if rc.get("ts") is not None and all(k in rc for k in ("open", "high", "low", "close")):
        try:
            o_p, h_p, l_p, c_p = float(rc["open"]), float(rc["high"]), float(rc["low"]), float(rc["close"])
            if all(0 < v < 1e8 for v in (o_p, h_p, l_p, c_p)):
                return {"ts": int(rc["ts"]), "open": o_p, "high": h_p, "low": l_p, "close": c_p}
        except (TypeError, ValueError):
            return None
        return None

    snap_utc = str(rc.get("snapshotTimeUTC") or "").strip()
    snap_loc = str(rc.get("snapshotTime") or "").strip()
    dt = None
    if snap_utc:
        try:
            dt = datetime.datetime.strptime(snap_utc[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc)
        except Exception:
            dt = None
    if dt is None and snap_loc:
        for fmt in ("%Y/%m/%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                dt = datetime.datetime.strptime(snap_loc[:19], fmt).replace(tzinfo=_TZ_ROME)
                break
            except Exception:
                pass
    if dt is None:
        return None
    try:
        o_p = (float(rc["openPrice"]["bid"]) + float(rc["openPrice"]["ask"])) / 2.0
        h_p = (float(rc["highPrice"]["bid"]) + float(rc["highPrice"]["ask"])) / 2.0
        l_p = (float(rc["lowPrice"]["bid"]) + float(rc["lowPrice"]["ask"])) / 2.0
        c_p = (float(rc["closePrice"]["bid"]) + float(rc["closePrice"]["ask"])) / 2.0
        if all(0 < v < 1e8 for v in (o_p, h_p, l_p, c_p)):
            return {"ts": int(dt.timestamp() * 1000), "open": o_p, "high": h_p, "low": l_p, "close": c_p}
    except (KeyError, TypeError, ValueError):
        return None
    return None


def carica_candele_backtest_oneshot(conto: str, nome: str, timeframe: str = "HOUR") -> tuple[list[dict], str]:
    """Unisce archivio profondo OneShot, candele IG condivise e streaming locale (0 chiamate IG)."""
    clean = str(nome or "").replace("/", "_").replace(" ", "_").replace("-", "_")
    tf_u = str(timeframe or "HOUR").upper()
    fn_bt = f"candele_oneshot_bt_{clean}_{tf_u}.json"
    fn_std = f"candele_{clean}_{tf_u}.json"

    base_dirs = []
    for d in (
        os.path.join(conto, "Logs_e_Cache") if conto else "",
        conto or "",
        "Logs_e_Cache",
        os.path.join("..", "Logs_e_Cache"),
        "/data/Logs_e_Cache",
        ".",
        "/data",
    ):
        if d:
            norm = os.path.normpath(d)
            if norm not in base_dirs:
                base_dirs.append(norm)

    merged: dict[int, dict] = {}
    has_archive = False
    for fname, mark_arch in ((fn_bt, True), (fn_std, False)):
        for d in base_dirs:
            p = os.path.join(d, fname) if d != "." else fname
            if not os.path.exists(p):
                continue
            try:
                with open(p, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                added = 0
                for rc in (raw or []):
                    bar = _parse_candle_entry(rc)
                    if bar:
                        merged[bar["ts"]] = bar
                        added += 1
                if mark_arch and added > 0:
                    has_archive = True
            except Exception:
                pass

    c_stream = carica_candele_oneshot(conto, nome, timeframe)
    for rc in (c_stream or []):
        bar = _parse_candle_entry(rc)
        if bar:
            merged[bar["ts"]] = bar

    if not merged:
        return [], "Nessuna candela locale"
    out = [merged[k] for k in sorted(merged.keys())]
    src = "Archivio IG + Streaming" if (has_archive and c_stream) else ("Archivio IG locale" if has_archive else ("Streaming OneShot locale" if c_stream else "Storico locale"))
    return out, f"{src} ({len(out)} H1)"


def _rome_day_and_hour(ts_ms: float) -> tuple[str, int, int]:
    dt = datetime.datetime.fromtimestamp(float(ts_ms) / 1000.0, tz=_TZ_ROME)
    return dt.strftime("%Y-%m-%d"), dt.hour, dt.weekday()


def _carica_candele_oneshot_con_sibling_demo(conto: str, nome: str, timeframe: str = "HOUR") -> list[dict]:
    """Carica candele locali OneShot integrando eventuali conti Demo fratelli nello stesso workspace (0 API IG)."""
    curr_dir = os.path.abspath(conto) if conto else os.path.abspath(os.getcwd())
    parent_dir = os.path.dirname(curr_dir)
    merged: dict[int, dict] = {}
    for sib in ("BONGIOLO_DEMO", "DANY_DEMO", "FIORDOK_DEMO"):
        sib_dir = os.path.join(parent_dir, sib)
        if not os.path.isdir(sib_dir) or os.path.normcase(os.path.abspath(sib_dir)) == os.path.normcase(curr_dir):
            continue
        for rc in (carica_candele_oneshot(sib_dir, nome, timeframe) or []):
            bar = _parse_candle_entry(rc)
            if bar:
                merged[bar["ts"]] = bar
    for rc in (carica_candele_oneshot(conto, nome, timeframe) or []):
        bar = _parse_candle_entry(rc)
        if bar:
            merged[bar["ts"]] = bar
    return [merged[k] for k in sorted(merged.keys())]


def carica_candele_daily_per_oneshot(conto: str, nome_strumento: str) -> tuple[list[dict], str]:
    """Costruisce/carica barre Daily Europe/Rome (solo feriali) senza chiamate API IG /prices.

    Ordine di priorità per ciascun giorno operativo (weekday < 5):
      1) Barre costruite da candele H1 reali (candele_oneshot_*_HOUR.json / candele_*_HOUR.json / cache bt)
         con almeno 4 barre orarie (evita barre residue domenicali da 1 ora).
      2) Barre salvate direttamente in candele_oneshot_<nome>_DAY.json (es. live tracker OneShot)
         e cache locali *_DAY.json per completare eventuali giorni storici mancanti.
    """
    day_bars: dict[str, dict] = {}
    sources_used: list[str] = []

    # 1) Cache DAY (OneShot tracker / Trend / bt storica) come base storica
    day_raw, src_day = carica_candele_backtest_oneshot(conto, nome_strumento, timeframe="DAY")
    if day_raw:
        sources_used.append(src_day)
        for b in day_raw:
            ts_iso = str(b.get("ts_iso", "") or "")
            if len(ts_iso) >= 10 and ts_iso[4] == "-":
                dk = ts_iso[:10]
                try:
                    wk = datetime.date.fromisoformat(dk).weekday()
                    ts_day = int(
                        datetime.datetime(int(dk[:4]), int(dk[5:7]), int(dk[8:10]), 0, 0, tzinfo=_TZ_ROME).timestamp()
                        * 1000
                    )
                except Exception:
                    dk, _, wk = _rome_day_and_hour(b["ts"])
                    ts_day = int(b["ts"])
            else:
                dk, _, wk = _rome_day_and_hour(b["ts"])
                ts_day = int(b["ts"])
            if wk >= 5 or dk.endswith("-12-25") or dk.endswith("-01-01"):
                continue
            hi = float(b["high"])
            lo = float(b["low"])
            if hi <= lo:
                continue
            day_bars[dk] = {
                "ts": ts_day,
                "day_key": dk,
                "open": float(b["open"]),
                "high": hi,
                "low": lo,
                "close": float(b["close"]),
                "w": max(0.0, hi - lo),
            }

    # 2) Cache HOUR aggregata in Europe/Rome (base archivio/backtest + conto)
    def _aggregate_h1_into_day_bars(bars_list: list[dict]) -> None:
        by_day: dict[str, list[dict]] = {}
        for b in (bars_list or []):
            try:
                dk, _, wk = _rome_day_and_hour(b["ts"])
            except Exception:
                continue
            if wk >= 5:
                continue
            by_day.setdefault(dk, []).append(b)
        for dk, hbs in by_day.items():
            if len(hbs) < 4 or dk.endswith("-12-25") or dk.endswith("-01-01"):
                continue
            hbs.sort(key=lambda x: x["ts"])
            hi = max(float(x["high"]) for x in hbs)
            lo = min(float(x["low"]) for x in hbs)
            if hi <= lo:
                continue
            dt_0 = datetime.datetime.fromtimestamp(float(hbs[0]["ts"]) / 1000.0, tz=_TZ_ROME)
            ts_day = int(datetime.datetime(dt_0.year, dt_0.month, dt_0.day, 0, 0, tzinfo=_TZ_ROME).timestamp() * 1000)
            day_bars[dk] = {
                "ts": ts_day,
                "day_key": dk,
                "open": float(hbs[0]["open"]),
                "high": hi,
                "low": lo,
                "close": float(hbs[-1]["close"]),
                "w": max(0.0, hi - lo),
            }

    h1_raw, src_h1 = carica_candele_backtest_oneshot(conto, nome_strumento, timeframe="HOUR")
    if h1_raw:
        sources_used.append(src_h1)
        _aggregate_h1_into_day_bars(h1_raw)

    # 3) Precedenza alle candele H1 accumulate localmente (inclusi eventuali conti Demo fratelli)
    live_h1 = _carica_candele_oneshot_con_sibling_demo(conto, nome_strumento, timeframe="HOUR")
    if live_h1:
        _aggregate_h1_into_day_bars(live_h1)

    # 4) Massima priorita' ai giorni salvati esplicitamente da OneShot Live Tracker (se completi)
    live_day = _carica_candele_oneshot_con_sibling_demo(conto, nome_strumento, timeframe="DAY")
    if live_day:
        sources_used.append(f"OneShot DAY ({len(live_day)})")
        for b in live_day:
            try:
                dk, _, wk = _rome_day_and_hour(b["ts"])
            except Exception:
                continue
            if wk >= 5 or dk.endswith("-12-25") or dk.endswith("-01-01"):
                continue
            hi = float(b["high"])
            lo = float(b["low"])
            if hi <= lo:
                continue
            day_bars[dk] = {
                "ts": int(b["ts"]),
                "day_key": dk,
                "open": float(b["open"]),
                "high": hi,
                "low": lo,
                "close": float(b["close"]),
                "w": max(0.0, hi - lo),
            }

    seq = [day_bars[k] for k in sorted(day_bars.keys())]
    src_label = " + ".join(sources_used) if sources_used else "Nessuna"
    return seq, f"{src_label} ({len(seq)} D1)"


def get_today_open_from_hour_cache(conto: str, nome_strumento: str, today_key: str) -> float | None:
    """Recupera l'Open odierno (00:00 Europe/Rome o prima barra disponibile) dalle candele H1 locali."""
    if not today_key:
        return None
    candidates: list[dict] = list(carica_candele_oneshot(conto, nome_strumento, timeframe="HOUR") or [])
    if not any(_rome_day_and_hour(b["ts"])[0] == today_key for b in candidates if isinstance(b, dict) and b.get("ts")):
        sib_h1 = _carica_candele_oneshot_con_sibling_demo(conto, nome_strumento, timeframe="HOUR")
        if sib_h1:
            candidates = sib_h1
    if not candidates:
        h1_bt, _ = carica_candele_backtest_oneshot(conto, nome_strumento, timeframe="HOUR")
        candidates.extend(h1_bt or [])
    today_bars = []
    for b in candidates:
        try:
            dk, hr, _ = _rome_day_and_hour(b["ts"])
        except Exception:
            continue
        if dk == today_key:
            today_bars.append((hr, float(b["ts"]), float(b["open"])))
    if not today_bars:
        return None
    today_bars.sort(key=lambda x: (x[0], x[1]))
    return float(today_bars[0][2])
