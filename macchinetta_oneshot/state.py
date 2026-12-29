import copy
import json
import os
import time
import uuid

from .config import LEGACY_EUR_TO_USD_EPICS, get_default_oneshot_config, merge_oneshot_config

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


def crea_stato_iniziale_oneshot(config: dict = None) -> dict:
    """Crea la struttura iniziale isolata di OneShot (stile Ombra)."""
    cfg = merge_oneshot_config(config)
    cap = float(cfg.get("capital_eur", 15000.0) or 15000.0)
    return {
        "mode": cfg.get("execution_mode", "OMBRA_SIM"),
        "config": cfg,
        "capital_eur": cap,
        "realised_pnl_eur": 0.0,
        "peak_equity_eur": cap,
        "day": {"key": "", "pnl_eur": 0.0},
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
        if raw_ver < 7:
            new_cap = float(merged["config"].get("capital_eur", 15000.0) or 15000.0)
            merged["capital_eur"] = new_cap
            realised = float(merged.get("realised_pnl_eur", 0.0) or 0.0)
            merged["peak_equity_eur"] = round(new_cap + max(0.0, realised), 2)
        for dict_k in ("day", "ranges", "working_orders", "positions", "last_processed_ts", "quotes", "counters", "runner_status"):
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
    new_st = crea_stato_iniziale_oneshot(cfg)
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
