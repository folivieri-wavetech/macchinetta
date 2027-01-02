from collections import deque
import copy
import datetime
import hashlib
import io
import json
import os
import socket
import sys
import time
import uuid

from dotenv import dotenv_values

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from ig_request_manager import ig_api_request
from macchinetta_oneshot import (
    HOUR_MS,
    LEGACY_EUR_TO_USD_EPICS,
    IgLightstreamerTLCP,
    OneShotEngine,
    OneShotIgLiveBroker,
    append_oneshot_journal,
    azzera_oneshot_state,
    carica_candele_daily_per_oneshot,
    carica_candele_oneshot,
    carica_oneshot_state,
    get_today_open_from_hour_cache,
    market_timeframe_hours,
    merge_oneshot_config,
    normalize_strategy_mode,
    resolve_oneshot_execution_mode,
    rome_parts,
    salva_candela_oneshot,
    salva_oneshot_state,
)
try:
    from Sistema.notifiche_manager import invia_notifica as _invia_notifica_ntfy
except ImportError:
    try:
        from notifiche_manager import invia_notifica as _invia_notifica_ntfy
    except ImportError:
        _invia_notifica_ntfy = None
from oneshot_deals_manager import get_tutti_deal_oneshot_account

FILE_LIVE_TRACKER_ONESHOT = "oneshot_live_tracker.json"
FILE_LOG_ONESHOT = "oneshot_runner.log"
FILE_TOKEN = "token_ig.json"
FILE_STATO_SISTEMA = "stato_sistema.json"
FILE_LEDGER = ".ig_rate_limit_ledger.json"

FX_CONVERSION_EPICS = {
    "EUR/USD": "CS.D.EURUSD.CEBM.IP",
    "EUR/CHF": "CS.D.EURCHF.MINI.IP",
    "EUR/JPY": "CS.D.EURJPY.MINI.IP",
    "EUR/GBP": "CS.D.EURGBP.MINI.IP",
}


try:
    from zoneinfo import ZoneInfo

    _TZ_ROME = ZoneInfo("Europe/Rome")
except Exception:
    _TZ_ROME = datetime.timezone(datetime.timedelta(hours=1))


def _rome_dt(now_ms: int) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(float(now_ms) / 1000.0, tz=datetime.timezone.utc).astimezone(_TZ_ROME)


def is_weekend_oneshot(now_ms: int) -> bool:
    """True nel weekend (Sabato, Venerdì >= 23:00 Roma, Domenica < 22:00 Roma)."""
    dt = _rome_dt(now_ms)
    wd = dt.weekday()
    if wd == 5:
        return True
    if wd == 4 and dt.hour >= 23:
        return True
    if wd == 6 and dt.hour < 22:
        return True
    return False


def is_rollover_oneshot(now_ms: int) -> bool:
    """
    True nella finestra di Rollover notturno / apertura domenica:
    - Domenica sera: 21:58 - 23:59:59
    - Lun-Ven sera/notte: 22:45 - 23:59:59 e 00:00 - 00:01:59 (riapre alle 00:02 per Gold 00-22)
    """
    dt = _rome_dt(now_ms)
    t = dt.time()
    wd = dt.weekday()
    if wd == 6 and t >= datetime.time(21, 58):
        return True
    if wd in (0, 1, 2, 3, 4) and (t >= datetime.time(22, 45) or t < datetime.time(0, 2)):
        return True
    return False


def is_holiday_oneshot(now_ms: int) -> bool:
    """True nei giorni festivi di chiusura totale mercati (Natale 25/12 e Capodanno 01/01)."""
    dt = _rome_dt(now_ms)
    return (dt.month == 12 and dt.day == 25) or (dt.month == 1 and dt.day == 1)


def is_market_paused_oneshot(now_ms: int) -> bool:
    """True quando OneShot è in pausa Weekend, Festivo (25/12, 01/01) o Rollover."""
    return is_weekend_oneshot(now_ms) or is_holiday_oneshot(now_ms) or is_rollover_oneshot(now_ms)


def is_paused_candle_start(bar_ts_ms: int) -> bool:
    """True per candele H1 il cui inizio cade nel weekend, in festivo (25/12, 01/01), Domenica o >= 22:45."""
    dt = _rome_dt(bar_ts_ms)
    if (dt.month == 12 and dt.day == 25) or (dt.month == 1 and dt.day == 1):
        return True
    wd = dt.weekday()
    if wd in (5, 6):
        return True
    if wd == 4 and dt.hour >= 23:
        return True
    if dt.time() >= datetime.time(22, 45):
        return True
    return False


class OneShotRunner:
    """
    Motore runner isolato per OneShot (ORB B1 finestre orarie) su IG Demo/Reale o Simulazione Ombra.
    Usa Lightstreamer TLCP (CHART:TICK + CHART:HOUR) con fallback adattivo su batch GET /markets,
    costruisce in locale le candele H1 degli indici a ZERO chiamate /prices e gestisce ordini IG reali.
    """

    def __init__(self, conto_dir: str | None = None, enable_network: bool = True, ig_broker=None):
        self.conto_dir = conto_dir
        self.enable_network = enable_network

        self.state = carica_oneshot_state(self.conto_dir)
        self.ig_broker = ig_broker if ig_broker is not None else (
            OneShotIgLiveBroker(conto_dir=self.conto_dir, logger_fn=self.log) if self.enable_network else None
        )
        self.engine = OneShotEngine(self.state, self.state.get("config"), ig_executor=self.ig_broker)
        self.state["mode"] = self._effective_mode()
        self._ui_seq = int(self.state.get("ui_seq", 0) or 0)

        self._stream_queue: deque = deque(maxlen=4000)
        self._stream_closed_bars: dict[str, set[int]] = {}
        self._h1_buckets: dict[str, dict[tuple[str, int], dict[int, dict]]] = {}
        self._latest_quotes: dict[str, dict] = {}
        self._market_status: dict[str, str] = {}
        self._live_tracker: dict[str, dict] = self._load_tracker()
        self._d1_history_cache: dict[tuple[str, str], list[dict]] = {}
        self._tracker_dirty = False
        self._last_tracker_save_s = 0.0

        self._stream_client: IgLightstreamerTLCP | None = None
        self._stream_status = "OFF"
        self._session_meta_cache: dict[tuple[str, str], dict] = {}
        self._last_rest_poll_s = 0.0
        self._last_idle_hb_s = 0.0
        self._last_save_s = 0.0

    def _path(self, filename: str) -> str:
        if self.conto_dir:
            cwd_base = os.path.basename(os.path.abspath(os.getcwd()))
            if cwd_base.upper() == str(self.conto_dir).strip().upper():
                return filename
            return os.path.join(self.conto_dir, filename)
        return filename

    def log(self, msg: str) -> None:
        ts_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{ts_str}] [OneShot] {msg}"
        try:
            print(line, flush=True)
        except Exception:
            pass
        p = self._path(FILE_LOG_ONESHOT)
        try:
            parent = os.path.dirname(p)
            if parent and not os.path.exists(parent):
                os.makedirs(parent, exist_ok=True)
            with open(p, "a", encoding="utf-8") as f:
                f.write(line + "\n")
            if os.path.exists(p) and os.path.getsize(p) > 512 * 1024:
                with open(p, "r", encoding="utf-8") as rf:
                    lines = rf.readlines()
                with open(p, "w", encoding="utf-8") as wf:
                    wf.writelines(lines[-1000:])
        except Exception:
            pass

    def _atomic_write_json(self, filename: str, data: dict) -> None:
        p = self._path(filename)
        parent = os.path.dirname(p)
        if parent and not os.path.exists(parent):
            try:
                os.makedirs(parent, exist_ok=True)
            except Exception:
                pass
        tmp = f"{p}.tmp.{os.getpid()}_{uuid.uuid4().hex[:8]}"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            os.replace(tmp, p)
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass

    def _load_tracker(self) -> dict:
        p = self._path(FILE_LIVE_TRACKER_ONESHOT)
        if not os.path.exists(p):
            return {}
        try:
            with open(p, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                return {}
            for old_ep in LEGACY_EUR_TO_USD_EPICS:
                if old_ep in raw:
                    raw.pop(old_ep, None)
                    self._tracker_dirty = True
            return raw
        except Exception:
            return {}

    def _save_tracker_if_due(self, force: bool = False) -> None:
        now_s = time.time()
        if not self._tracker_dirty:
            return
        if not force and (now_s - self._last_tracker_save_s) < 10.0:
            return
        self._atomic_write_json(FILE_LIVE_TRACKER_ONESHOT, self._live_tracker)
        self._tracker_dirty = False
        self._last_tracker_save_s = now_s

    def _read_env_and_token(self) -> tuple[dict, dict]:
        env_path = self._path(".env")
        env = dict(dotenv_values(env_path)) if os.path.exists(env_path) else {}
        for k in ("IG_API_KEY", "IG_ACCOUNT_ID", "IG_ENV"):
            if not env.get(k) and os.environ.get(k):
                env[k] = os.environ.get(k)
        tok = {}
        tok_path = self._path(FILE_TOKEN)
        if os.path.exists(tok_path):
            try:
                with open(tok_path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    tok = raw
            except Exception:
                tok = {}
        return env, tok

    def _is_live_account(self) -> bool:
        base = os.path.basename(os.path.abspath(self.conto_dir or os.getcwd()))
        return "_REALE" in base.upper()

    def _base_rest_url(self) -> str:
        return "https://api.ig.com/gateway/deal" if self._is_live_account() else "https://demo-api.ig.com/gateway/deal"

    def _default_ls_url(self) -> str:
        return "https://apd.marketdatasystems.com" if self._is_live_account() else "https://demo-apd.marketdatasystems.com"

    def _resolve_session_meta(self, env: dict, tok: dict) -> tuple[str, str]:
        """Recupera endpoint Lightstreamer e accountId con al massimo UNA GET /session v1 per token."""
        cst = str(tok.get("CST") or "").strip()
        xst = str(tok.get("X-SECURITY-TOKEN") or "").strip()
        api_key = str(env.get("IG_API_KEY") or "").strip()
        acc_id = str(tok.get("accountId") or env.get("IG_ACCOUNT_ID") or "").strip()
        ls_ep = self._default_ls_url()
        if not (cst and xst and api_key):
            return ls_ep, acc_id

        key = (cst, xst)
        cached = self._session_meta_cache.get(key)
        if cached:
            return cached.get("ls", ls_ep), cached.get("acc", acc_id) or acc_id

        if self.enable_network:
            try:
                h = {
                    "X-IG-API-KEY": api_key,
                    "CST": cst,
                    "X-SECURITY-TOKEN": xst,
                    "Version": "1",
                    "Accept": "application/json",
                }
                r = ig_api_request(
                    "GET",
                    f"{self._base_rest_url()}/session?fetchSessionTokens=false",
                    h,
                    timeout=8,
                    logger_func=lambda _s, m: self.log(m),
                )
                if r and r.status_code == 200:
                    data = r.json() or {}
                    ls_ep = str(data.get("lightstreamerEndpoint") or ls_ep).rstrip("/")
                    acc_id = str(data.get("currentAccountId") or data.get("accountId") or acc_id).strip()
            except Exception as e:
                self.log(f"ℹ️ GET /session meta fallback default ({e})")

        self._session_meta_cache = {key: {"ls": ls_ep, "acc": acc_id}}
        return ls_ep, acc_id

    def _effective_mode(self, cfg: dict = None) -> str:
        c = cfg if cfg is not None else (self.state.get("config") or {})
        return resolve_oneshot_execution_mode(c, conto=self.conto_dir)

    def _sync_ui_changes(self) -> None:
        disk = carica_oneshot_state(self.conto_dir)
        disk_seq = int(disk.get("ui_seq", 0) or 0)
        if disk_seq == self._ui_seq:
            return
        self._ui_seq = disk_seq
        old_strat = normalize_strategy_mode((self.state.get("config") or {}).get("strategy_mode"))
        new_cfg = merge_oneshot_config(disk.get("config"))
        new_strat = normalize_strategy_mode(new_cfg.get("strategy_mode"))

        if old_strat != new_strat:
            # Cambio modalità (H2 <-> D1): annulla subito eventuali pendenti (anche su IG) e range residui
            now_ms_sw = int(time.time() * 1000)
            wo_map = self.state.get("working_orders") or {}
            if wo_map:
                for k_wo, wo_v in list(wo_map.items()):
                    wo_map.pop(k_wo, None)
                    wo_id = str((wo_v or {}).get("deal_id") or "").strip()
                    if self.engine.is_live_ig() and self.ig_broker is not None and wo_id:
                        self.ig_broker.cancel_working_order(wo_id, epic=(wo_v or {}).get("epic", ""), reason=f"strategy_switch_{new_strat}")
                    append_oneshot_journal(self.conto_dir, {
                        "kind": "order_cancelled",
                        "ts": now_ms_sw,
                        "epic": (wo_v or {}).get("epic", ""),
                        "name": (wo_v or {}).get("name", ""),
                        "direction": (wo_v or {}).get("direction", ""),
                        "boundary": (wo_v or {}).get("boundary"),
                        "deal_id": wo_id,
                        "reason": f"strategy_switch_{old_strat}_to_{new_strat}",
                    })
            self.state["ranges"] = {}
            self.state["daily_opens"] = {}
            self.log(f"🔀 Cambio strategia OneShot: {old_strat} -> {new_strat} (pendenti e range azzerati, posizioni aperte preservate).")

        is_disk_reset = (
            not (disk.get("positions") or {})
            and not (disk.get("working_orders") or {})
            and not (disk.get("last_processed_ts") or {})
            and int((disk.get("counters") or {}).get("cycles", 0) or 0) == 0
        )
        if is_disk_reset and old_strat == new_strat:
            self.state = disk
            self.engine = OneShotEngine(self.state, self.state.get("config"), ig_executor=self.ig_broker)
            self.state["mode"] = self._effective_mode()
            self._live_tracker = {}
            self._h1_buckets = {}
            self._d1_history_cache.clear()
            self._tracker_dirty = True
            self.log("🧨 Reset database/stato rilevato dalla Dashboard: stato OneShot riallineato.")
            return

        self.state["config"] = new_cfg
        self.state["capital_eur"] = float(disk.get("capital_eur", new_cfg.get("capital_eur", 15000.0)) or 15000.0)
        self.state["peak_equity_eur"] = max(
            float(disk.get("peak_equity_eur", self.state["capital_eur"]) or self.state["capital_eur"]),
            self.state["capital_eur"] + max(0.0, float(self.state.get("realised_pnl_eur", 0.0) or 0.0)),
        )
        self.state["ui_seq"] = disk_seq
        self._h1_buckets.clear()
        self._d1_history_cache.clear()
        self.engine = OneShotEngine(self.state, new_cfg, ig_executor=self.ig_broker)
        self.state["mode"] = self._effective_mode(new_cfg)
        self.log(f"🔄 Parametri / toggle OneShot ricaricati dalla Dashboard (Modo: {self.state['mode']} · Strategia: {new_strat}).")

    def _save_state_safely(self, force: bool = False) -> None:
        now_s = time.time()
        if not force and (now_s - self._last_save_s) < 5.0:
            return
        disk = carica_oneshot_state(self.conto_dir)
        disk_seq = int(disk.get("ui_seq", 0) or 0)
        if disk_seq != self._ui_seq:
            self._sync_ui_changes()
            return
        self.state["mode"] = self._effective_mode()
        self.state["ui_seq"] = self._ui_seq
        self.state["runner_status"] = {
            "feed": "PAUSA" if self._stream_status.startswith("PAUSA_") else ("LS+FALLBACK" if (self._stream_client and self._stream_client.connected) else "FALLBACK_POLL"),
            "stream": self._stream_status,
            "heartbeat": round(now_s, 1),
        }
        salva_oneshot_state(self.conto_dir, self.state, bump_ui_seq=False)
        self._last_save_s = now_s

    def _stop_stream(self) -> None:
        if self._stream_client is not None:
            try:
                self._stream_client.stop()
            except Exception:
                pass
            self._stream_client = None
        self._stream_status = "OFF"

    def _ensure_stream(self, enabled_epics: list[str]) -> None:
        if not self.enable_network:
            return
        env, tok = self._read_env_and_token()
        cst = str(tok.get("CST") or "").strip()
        xst = str(tok.get("X-SECURITY-TOKEN") or "").strip()
        api_key = str(env.get("IG_API_KEY") or "").strip()
        if not (cst and xst and api_key):
            self._stream_status = "NO_TOKEN"
            return

        ls_ep, acc_id = self._resolve_session_meta(env, tok)
        if not acc_id:
            self._stream_status = "NO_ACC"
            return

        sub_epics = sorted(set(enabled_epics) | set(FX_CONVERSION_EPICS.values()))
        if self._stream_client is None:
            self._stream_client = IgLightstreamerTLCP(
                endpoint=ls_ep,
                account_id=acc_id,
                cst=cst,
                xst=xst,
                api_key=api_key,
                epics=sub_epics,
                on_quote=lambda ep, b, o, ts: self._stream_queue.append(("quote", ep, b, o, ts)),
                on_candle=lambda ep, o, h, l, c, comp, ts: self._stream_queue.append(("candle", ep, o, h, l, c, comp, ts)),
                on_status=self._on_stream_status,
                logger_fn=self.log,
            )
            self._stream_client.start()
        else:
            self._stream_client.update_credentials(ls_ep, acc_id, cst, xst, api_key)
            self._stream_client.update_epics(sub_epics)

    def _on_stream_status(self, st: str) -> None:
        self._stream_status = str(st or "UNKNOWN")

    def _read_stato_sistema(self) -> tuple[dict, dict, set]:
        """Legge quote FX e posizioni reali IG da stato_sistema.json a zero chiamate API."""
        p = self._path(FILE_STATO_SISTEMA)
        if not os.path.exists(p):
            return {}, {}, set()
        try:
            age_s = time.time() - os.path.getmtime(p)
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return {}, {}, set()
        except Exception:
            return {}, {}, set()

        oneshot_deals = get_tutti_deal_oneshot_account(self.conto_dir)
        ext_epics = set()
        for pos in data.get("posizioni_totali") or []:
            if not isinstance(pos, dict):
                continue
            ep = pos.get("market", {}).get("epic")
            p_obj = pos.get("position", {}) or {}
            d_id = str(p_obj.get("dealId", "")).strip()
            d_ref = str(p_obj.get("dealReference", "")).strip()
            if ep and d_id not in oneshot_deals and not d_ref.startswith("OS_"):
                ext_epics.add(ep)

        bid_ask = (data.get("prezzi_bid_ask") or {}) if age_s <= 60.0 else {}
        prezzi_live = (data.get("prezzi_live") or {}) if age_s <= 60.0 else {}
        return prezzi_live, bid_ask, ext_epics

    def _ledger_recent_count(self) -> int:
        p = self._path(FILE_LEDGER)
        if not os.path.exists(p):
            return 0
        try:
            now = time.time()
            with open(p, "r", encoding="utf-8") as f:
                ts_list = json.load(f)
            if not isinstance(ts_list, list):
                return 0
            return sum(1 for t in ts_list if isinstance(t, (int, float)) and (now - t) <= 60.0)
        except Exception:
            return 0

    def _poll_fallback_markets(self, epics: list[str], now_ms: int) -> None:
        """Fallback snapshot via batch GET /markets?epics=... (0 chiamate /prices, rispetta priorità Motore)."""
        if not self.enable_network or not epics:
            return
        env, tok = self._read_env_and_token()
        cst = str(tok.get("CST") or "").strip()
        xst = str(tok.get("X-SECURITY-TOKEN") or "").strip()
        api_key = str(env.get("IG_API_KEY") or "").strip()
        if not (cst and xst and api_key):
            return

        has_active = bool(self.state.get("working_orders") or self.state.get("positions"))
        min_gap = 12.0 if has_active else 20.0
        now_s = time.time()
        if (now_s - self._last_rest_poll_s) < min_gap:
            return
        if self._ledger_recent_count() >= 16:
            return

        self._last_rest_poll_s = now_s
        h = {
            "X-IG-API-KEY": api_key,
            "CST": cst,
            "X-SECURITY-TOKEN": xst,
            "Version": "1",
            "Accept": "application/json",
        }
        epics_str = ",".join(epics)
        base_url = self._base_rest_url()
        r = ig_api_request("GET", f"{base_url}/markets?epics={epics_str}", h, timeout=8, logger_func=lambda _s, m: self.log(m))
        if r is not None and r.status_code in (400, 404):
            h["Version"] = "2"
            r = ig_api_request("GET", f"{base_url}/markets?epics={epics_str}", h, timeout=8, logger_func=lambda _s, m: self.log(m))

        if r and r.status_code == 200:
            for m in (r.json() or {}).get("marketDetails", []):
                ep = (m.get("instrument") or {}).get("epic")
                snap = m.get("snapshot") or {}
                bid = snap.get("bid")
                ask = snap.get("offer")
                st_mkt = snap.get("marketStatus")
                if ep and st_mkt:
                    self._market_status[ep] = str(st_mkt).strip().upper()
                if ep and bid is not None and ask is not None:
                    try:
                        b_f = float(bid)
                        a_f = float(ask)
                        if b_f > 0 and a_f > 0:
                            self._latest_quotes[ep] = {
                                "bid": b_f,
                                "offer": a_f,
                                "ts": now_ms,
                                "source": "REST_MARKETS",
                                "status": str(st_mkt or "").strip().upper(),
                            }
                    except (TypeError, ValueError):
                        pass

    def _compute_fx_to_eur_map(self, shared_prezzi: dict) -> dict[str, float]:
        """Calcola i tassi correnti verso EUR usando quote live o stato_sistema."""
        rates: dict[str, float] = {"EUR": 1.0}

        def _mid(ep: str, fallback_name: str = None) -> float | None:
            q = self._latest_quotes.get(ep)
            if q and q.get("bid") and q.get("offer"):
                return (float(q["bid"]) + float(q["offer"])) / 2.0
            if fallback_name and isinstance(shared_prezzi.get(fallback_name), (int, float)):
                v = float(shared_prezzi[fallback_name])
                if v > 0:
                    return v
            return None

        eur_usd = _mid(FX_CONVERSION_EPICS["EUR/USD"], "EUR/USD")
        eur_jpy = _mid(FX_CONVERSION_EPICS["EUR/JPY"], "EUR/JPY")
        eur_chf = _mid(FX_CONVERSION_EPICS["EUR/CHF"])
        eur_gbp = _mid(FX_CONVERSION_EPICS["EUR/GBP"], "EUR/GBP")
        usd_chf = shared_prezzi.get("USD/CHF")

        if eur_usd and eur_usd > 0:
            rates["USD"] = 1.0 / eur_usd
        if eur_chf and eur_chf > 0:
            rates["CHF"] = 1.0 / eur_chf
        elif eur_usd and isinstance(usd_chf, (int, float)) and usd_chf > 0:
            rates["CHF"] = 1.0 / (eur_usd * float(usd_chf))
        if eur_jpy and eur_jpy > 0:
            rates["JPY"] = 1.0 / eur_jpy
        if eur_gbp and eur_gbp > 0:
            rates["GBP"] = 1.0 / eur_gbp
        return rates

    def _fx_override_for(self, market: dict, fx_rates: dict[str, float]) -> float | None:
        ccy = str(market.get("currency") or "EUR").upper()
        return fx_rates.get(ccy)

    def _notify_live_event(self, ev: dict, nm: str, market_map: dict) -> None:
        if not self.enable_network or not self.engine.is_live_ig() or _invia_notifica_ntfy is None:
            return
        env, _ = self._read_env_and_token()
        topic = str(env.get("ONESHOT_NTFY_TOPIC") or env.get("NTFY_TOPIC") or "").strip()
        if not topic:
            return
        conto_lbl = os.path.basename(os.path.abspath(self.conto_dir or os.getcwd()))
        kind = ev.get("kind")
        dec = int((market_map.get(ev.get("epic", "")) or {}).get("decimali", 2) or 2)
        if kind == "order_placed":
            titolo = f"🎯 OneShot OCO: {nm}"
            msg = f"{ev.get('direction', '')} STOP @ {float(ev.get('boundary', 0)):.{dec}f} | sz {ev.get('size')} | SL {float(ev.get('stop', 0)):.{dec}f}"
            if ev.get("target") is not None:
                msg += f" | TP {float(ev['target']):.{dec}f}"
            _invia_notifica_ntfy(topic, titolo, msg, tags="dart", prioritario=False, prefisso_conto=conto_lbl, chiave_dedup=f"os_wo_{ev.get('deal_id')}", cooldown_dedup_sec=30)
        elif kind == "open":
            titolo = f"✅ OneShot APERTO: {nm}"
            msg = f"{ev.get('direction', '')} sz {ev.get('size')} @ {float(ev.get('entry_fill', 0)):.{dec}f} | SL {float(ev.get('stop', 0)):.{dec}f}"
            if ev.get("target") is not None:
                msg += f" | TP {float(ev['target']):.{dec}f}"
            _invia_notifica_ntfy(topic, titolo, msg, tags="chart_with_upwards_trend", prioritario=True, prefisso_conto=conto_lbl, chiave_dedup=f"os_open_{ev.get('deal_id') or ev.get('position_id')}", cooldown_dedup_sec=30)
        elif kind == "trail_update":
            if ev.get("reason") == "d1_overnight_be":
                titolo = f"🌙 OneShot D1 OVERNIGHT BE: {nm}"
                msg = f"Posizione mantenuta overnight · SL a BE: {float(ev.get('old_stop', 0)):.{dec}f} -> {float(ev.get('new_stop', 0)):.{dec}f}"
            else:
                titolo = f"🛡️ OneShot TRAIL_0.5: {nm}"
                msg = f"SL aggiornato su IG: {float(ev.get('old_stop', 0)):.{dec}f} -> {float(ev.get('new_stop', 0)):.{dec}f}"
            _invia_notifica_ntfy(topic, titolo, msg, tags="shield", prioritario=False, prefisso_conto=conto_lbl, chiave_dedup=f"os_tr_{ev.get('epic')}_{round(float(ev.get('new_stop', 0)), dec)}", cooldown_dedup_sec=20)
        elif kind == "close":
            pnl = float(ev.get("pnl_eur", 0.0) or 0.0)
            titolo = f"🏁 OneShot CHIUSO: {nm} ({ev.get('exit_reason', '-')})"
            msg = f"{ev.get('direction', '')} sz {ev.get('size')} @ {float(ev.get('exit_fill', 0)):.{dec}f} | P/L: {pnl:+.2f} EUR"
            _invia_notifica_ntfy(topic, titolo, msg, tags="white_check_mark" if pnl >= 0 else "octagonal_sign", prioritario=True, prefisso_conto=conto_lbl, chiave_dedup=f"os_cls_{ev.get('epic')}_{ev.get('exit_ts')}", cooldown_dedup_sec=20)
        elif kind == "skip":
            rs = str(ev.get("reason") or "")
            if rs.startswith(("ig_reject_3", "ig_margin_insufficient")):
                titolo = f"⚠️ OneShot SKIP IG: {nm}"
                msg = f"{ev.get('direction', '')} rifiutato: {rs}"
                _invia_notifica_ntfy(topic, titolo, msg, tags="warning", prioritario=False, prefisso_conto=conto_lbl, chiave_dedup=f"os_skip_{ev.get('epic')}_{ev.get('direction')}", cooldown_dedup_sec=60)

    def _record_journal(self, events: list[dict], market_map: dict) -> bool:
        mutated = False
        for ev in events:
            append_oneshot_journal(self.conto_dir, ev)
            kind = ev.get("kind")
            if kind in ("open", "close", "order_placed", "order_cancelled", "skip", "ambiguous", "trail_update", "trail_skip", "range"):
                mutated = True
            if kind in ("open", "close", "order_placed", "skip", "ambiguous", "trail_update", "trail_skip"):
                nm = ev.get("name") or market_map.get(ev.get("epic", ""), {}).get("name", ev.get("epic", ""))
                self.log(f"[{kind.upper()}] {nm} dir={ev.get('direction', '-')} motivo={ev.get('reason') or ev.get('exit_reason') or ev.get('boundary') or '-'}")
                self._notify_live_event(ev, nm, market_map)
        return mutated
        return mutated

    def _assemble_tf_bar_on_h1_close(self, epic: str, mkt: dict, bar_h1: dict) -> dict | None:
        """
        Aggrega a caldo le candele H1 nel timeframe dello strumento (H1 diretto o H2 allineato
        a range_start_hour_rome), recuperando da disco eventuali H1 precedenti della stessa finestra.
        """
        tf_h = market_timeframe_hours(mkt)
        ts_v = int(bar_h1["ts"])
        if tf_h <= 1:
            return {**bar_h1, "end_ts": ts_v + HOUR_MS, "tf_hours": 1}

        day_key, hour_rome = rome_parts(ts_v)
        start_h = int(mkt.get("range_start_hour_rome", 9))
        if hour_rome < start_h:
            return None

        b_hr = start_h + ((hour_rome - start_h) // tf_h) * tf_h
        ep_buckets = self._h1_buckets.setdefault(epic, {})
        b_key = (day_key, b_hr)
        bucket = ep_buckets.setdefault(b_key, {})
        bucket[hour_rome] = bar_h1

        if len(ep_buckets) > 12:
            for old_k in sorted(ep_buckets.keys())[:-8]:
                ep_buckets.pop(old_k, None)

        if hour_rome != (b_hr + tf_h - 1):
            return None

        req_hrs = range(b_hr, b_hr + tf_h)
        if not all(h in bucket for h in req_hrs):
            for c in carica_candele_oneshot(self.conto_dir, mkt["name"], timeframe="HOUR"):
                if not isinstance(c, dict) or c.get("ts") is None:
                    continue
                c_dk, c_hr = rome_parts(int(c["ts"]))
                if c_dk == day_key and c_hr in req_hrs and c_hr not in bucket:
                    bucket[c_hr] = {
                        "ts": int(c["ts"]),
                        "open": float(c["open"]),
                        "high": float(c["high"]),
                        "low": float(c["low"]),
                        "close": float(c["close"]),
                    }

        if not all(h in bucket for h in req_hrs):
            return None

        ordered = [bucket[h] for h in req_hrs]
        return {
            "ts": int(ordered[0]["ts"]),
            "end_ts": int(ordered[-1]["ts"]) + HOUR_MS,
            "open": float(ordered[0]["open"]),
            "high": max(float(x["high"]) for x in ordered),
            "low": min(float(x["low"]) for x in ordered),
            "close": float(ordered[-1]["close"]),
            "tf_hours": tf_h,
        }

    def _process_closed_bar(
        self,
        epic: str,
        bar: dict,
        now_ms: int,
        ext_epics: set,
        fx_rates: dict[str, float],
        market_map: dict,
    ) -> bool:
        mkt = market_map.get(epic)
        if not mkt:
            return False
        if is_paused_candle_start(int(bar["ts"])):
            return False
        bar_h1 = {
            "ts": int(bar["ts"]),
            "open": float(bar["open"]),
            "high": float(bar["high"]),
            "low": float(bar["low"]),
            "close": float(bar["close"]),
        }
        salva_candela_oneshot(self.conto_dir, mkt["name"], bar_h1, timeframe="HOUR")
        if self.engine.strategy_mode() == "D1":
            return False
        q = self._latest_quotes.get(epic, {})
        mutated = False
        if epic in (self.engine.state.get("positions") or {}):
            trail_evs = self.engine.on_h1_trailing_close(
                epic=epic,
                bar_h1=bar_h1,
                now_ts=now_ms,
                bid_live=q.get("bid"),
                offer_live=q.get("offer"),
                fx_to_eur_override=self._fx_override_for(mkt, fx_rates),
            )
            if self._record_journal(trail_evs, market_map):
                mutated = True

        bar_for_engine = self._assemble_tf_bar_on_h1_close(epic, mkt, bar_h1)
        if not bar_for_engine:
            return mutated
        evs = self.engine.on_hour_bar_closed(
            epic=epic,
            bar=bar_for_engine,
            now_ts=now_ms,
            bid_live=q.get("bid"),
            offer_live=q.get("offer"),
            fx_to_eur_override=self._fx_override_for(mkt, fx_rates),
            external_open_epics=ext_epics,
        )
        if self._record_journal(evs, market_map):
            mutated = True
        return mutated

    def _update_local_h1_bar(
        self,
        epic: str,
        bid: float,
        offer: float,
        tick_ts_ms: int,
        now_ms: int,
        ext_epics: set,
        fx_rates: dict[str, float],
        market_map: dict,
    ) -> bool:
        mkt_st = self._market_status.get(epic)
        if mkt_st and mkt_st != "TRADEABLE":
            return False
        if is_market_paused_oneshot(now_ms):
            return False

        curr_bar_ts = (int(now_ms) // HOUR_MS) * HOUR_MS
        px = float(bid)
        tr = self._live_tracker.get(epic)
        if not tr:
            self._live_tracker[epic] = {"bar_ts": curr_bar_ts, "open": px, "high": px, "low": px, "close": px}
            self._tracker_dirty = True
            return False

        prev_ts = int(tr.get("bar_ts", curr_bar_ts))
        if prev_ts == curr_bar_ts:
            tr["high"] = max(float(tr["high"]), px)
            tr["low"] = min(float(tr["low"]), px)
            tr["close"] = px
            self._tracker_dirty = True
            return False

        if prev_ts < curr_bar_ts:
            closed_set = self._stream_closed_bars.get(epic, set())
            mutated = False
            # Lascia 3s di priorità a Lightstreamer CHART:HOUR CONS_END=1 allo scoccare dell'ora
            grace_ok = (now_ms - curr_bar_ts) >= 3000 or not (self._stream_client and self._stream_client.connected)
            if prev_ts not in closed_set:
                if not grace_ok:
                    return False
                bar = {
                    "ts": prev_ts,
                    "open": float(tr["open"]),
                    "high": float(tr["high"]),
                    "low": float(tr["low"]),
                    "close": float(tr["close"]),
                }
                mutated = self._process_closed_bar(epic, bar, now_ms, ext_epics, fx_rates, market_map)
            self._live_tracker[epic] = {"bar_ts": curr_bar_ts, "open": px, "high": px, "low": px, "close": px}
            self._tracker_dirty = True
            return mutated
        return False

    def _drain_stream_events(
        self,
        now_ms: int,
        ext_epics: set,
        fx_rates: dict[str, float],
        market_map: dict,
    ) -> bool:
        mutated = False
        closed_candles = []
        while self._stream_queue:
            ev = self._stream_queue.popleft()
            kind = ev[0]
            if kind == "quote":
                _, ep, bid, offer, q_ts = ev
                self._latest_quotes[ep] = {"bid": float(bid), "offer": float(offer), "ts": int(q_ts or now_ms), "source": "LS"}
            elif kind == "candle":
                _, ep, o_v, h_v, l_v, c_v, complete, bar_ts = ev
                bar_ts_i = int(bar_ts)
                if complete and int(now_ms) >= (bar_ts_i + HOUR_MS - 5000):
                    closed_candles.append((bar_ts_i, ep, float(o_v), float(h_v), float(l_v), float(c_v)))
                else:
                    curr_bar_ts = (int(now_ms) // HOUR_MS) * HOUR_MS
                    if bar_ts_i == curr_bar_ts:
                        tr = self._live_tracker.get(ep)
                        if not tr or int(tr.get("bar_ts", 0)) != bar_ts_i:
                            self._live_tracker[ep] = {"bar_ts": bar_ts_i, "open": float(o_v), "high": float(h_v), "low": float(l_v), "close": float(c_v)}
                        else:
                            tr["open"] = float(o_v)
                            tr["high"] = max(float(tr["high"]), float(h_v))
                            tr["low"] = min(float(tr["low"]), float(l_v))
                            tr["close"] = float(c_v)
                        self._tracker_dirty = True

        closed_candles.sort(key=lambda item: (item[0], item[1]))
        for bar_ts_i, ep, o_v, h_v, l_v, c_v in closed_candles:
            self._stream_closed_bars.setdefault(ep, set()).add(bar_ts_i)
            # Mantiene leggero il set storico chiuso
            if len(self._stream_closed_bars[ep]) > 32:
                self._stream_closed_bars[ep] = set(sorted(self._stream_closed_bars[ep])[-16:])
            bar = {"ts": bar_ts_i, "open": o_v, "high": h_v, "low": l_v, "close": c_v}
            if ep in market_map:
                if self._process_closed_bar(ep, bar, now_ms, ext_epics, fx_rates, market_map):
                    mutated = True
            tr = self._live_tracker.get(ep)
            if tr and int(tr.get("bar_ts", 0)) <= bar_ts_i:
                self._live_tracker.pop(ep, None)
                self._tracker_dirty = True
        return mutated

    def _flush_daily_trackers(self, market_map: dict, current_day_key: str | None = None) -> None:
        """Persiste su candele_oneshot_*_DAY.json eventuali barre giornaliere chiuse/rollate (zero API /prices)."""
        d1_keys = [k for k in list(self._live_tracker.keys()) if str(k).startswith("__d1__")]
        for tr_key in d1_keys:
            ep = tr_key[6:]
            tr = self._live_tracker.get(tr_key)
            if not isinstance(tr, dict):
                self._live_tracker.pop(tr_key, None)
                continue
            dk_tr = str(tr.get("day_key") or "")
            if current_day_key is not None and dk_tr == current_day_key:
                continue
            self._live_tracker.pop(tr_key, None)
            self._tracker_dirty = True
            mkt = market_map.get(ep) or next(
                (m for m in (self.state.get("config", {}).get("markets") or []) if m.get("epic") == ep),
                None,
            )
            if not mkt or not dk_tr:
                continue
            try:
                if datetime.date.fromisoformat(dk_tr).weekday() >= 5:
                    continue
            except Exception:
                continue
            if float(tr.get("high", 0.0) or 0.0) > float(tr.get("low", 0.0) or 0.0):
                bar_d = {
                    "ts": int(tr["ts"]),
                    "open": float(tr["open"]),
                    "high": float(tr["high"]),
                    "low": float(tr["low"]),
                    "close": float(tr["close"]),
                    "complete": True,
                }
                salva_candela_oneshot(self.conto_dir, mkt["name"], bar_d, timeframe="DAY")
                self._d1_history_cache = {k: v for k, v in self._d1_history_cache.items() if k[0] != ep}

    def _update_daily_tracker_and_session(
        self,
        epic: str,
        bid: float,
        offer: float,
        now_ms: int,
        ext_epics: set,
        fx_rates: dict[str, float],
        market_map: dict,
    ) -> bool:
        """Traccia la candela Daily live Europe/Rome e in modalità D1 arma i trigger a inizio sessione."""
        mkt = market_map.get(epic)
        if not mkt:
            return False
        mkt_st = self._market_status.get(epic)
        if mkt_st and mkt_st != "TRADEABLE":
            return False
        if is_market_paused_oneshot(now_ms):
            return False

        dt_now = _rome_dt(now_ms)
        if dt_now.weekday() >= 5:
            return False
        day_key = dt_now.strftime("%Y-%m-%d")
        hour_rome = dt_now.hour
        dec = int(mkt.get("decimali", 2) or 2)
        mid = round((float(bid) + float(offer)) / 2.0, dec)
        if mid <= 0:
            return False

        tr_key = f"__d1__{epic}"
        tr = self._live_tracker.get(tr_key)
        if tr and str(tr.get("day_key") or "") != day_key:
            self._flush_daily_trackers(market_map, current_day_key=day_key)
            tr = None
        if not tr:
            ts_day_0 = int(datetime.datetime(dt_now.year, dt_now.month, dt_now.day, 0, 0, tzinfo=dt_now.tzinfo).timestamp() * 1000)
            self._live_tracker[tr_key] = {
                "day_key": day_key,
                "ts": ts_day_0,
                "open": mid,
                "high": mid,
                "low": mid,
                "close": mid,
            }
            self._tracker_dirty = True
        else:
            tr["high"] = max(float(tr["high"]), mid)
            tr["low"] = min(float(tr["low"]), mid)
            tr["close"] = mid
            self._tracker_dirty = True

        if self.engine.strategy_mode() != "D1":
            return False
        existing_rng = (self.state.get("ranges") or {}).get(epic)
        if existing_rng and existing_rng.get("day_key") == day_key:
            return False
        strat = (self.state.get("config") or {}).get("strategy") or {}
        eod_h = int(strat.get("eod_hour_rome", mkt.get("eod_hour_rome", 22)) or 22)
        if bool(strat.get("respect_eod", True)) and hour_rome >= eod_h:
            return False

        mutated = False
        daily_opens = self.state.setdefault("daily_opens", {})
        open_entry = daily_opens.get(epic)
        if not isinstance(open_entry, dict) or open_entry.get("day_key") != day_key:
            cached_open = get_today_open_from_hour_cache(self.conto_dir, mkt["name"], day_key) if hour_rome >= 1 else None
            open_today = float(cached_open) if cached_open and cached_open > 0 else mid
            daily_opens[epic] = {
                "day_key": day_key,
                "open": round(open_today, dec),
                "ts": int(now_ms),
                "source": "hour_cache_00" if (cached_open and cached_open > 0) else "live_open",
            }
            mutated = True
        else:
            open_today = float(open_entry["open"])

        cache_k = (epic, day_key)
        if cache_k not in self._d1_history_cache:
            d_bars, _ = carica_candele_daily_per_oneshot(self.conto_dir, mkt["name"])
            self._d1_history_cache[cache_k] = d_bars
        daily_bars = self._d1_history_cache[cache_k]

        intraday_crossed = False
        if hour_rome >= 1 and daily_opens[epic].get("source") == "hour_cache_00":
            completed_prev = [b for b in daily_bars if str(b.get("day_key") or "") < day_key]
            if len(completed_prev) >= 2:
                b1 = completed_prev[-1]
                w_b1 = max(0.0, float(b1["high"]) - float(b1["low"]))
                k_open = float(strat.get("k_open_mult", 0.45) or 0.45)
                if w_b1 > 0:
                    hi_today_h1 = [b for b in carica_candele_oneshot(self.conto_dir, mkt["name"], "HOUR") if rome_parts(b["ts"])[0] == day_key]
                    if hi_today_h1:
                        max_h = max(float(x["high"]) for x in hi_today_h1)
                        min_l = min(float(x["low"]) for x in hi_today_h1)
                        if max_h >= open_today + k_open * w_b1 or min_l <= open_today - k_open * w_b1:
                            intraday_crossed = True

        evs = self.engine.on_daily_session_ready(
            epic=epic,
            daily_bars=daily_bars,
            open_today=open_today,
            now_ts=now_ms,
            bid_live=float(bid),
            offer_live=float(offer),
            fx_to_eur_override=self._fx_override_for(mkt, fx_rates),
            external_open_epics=ext_epics,
            intraday_crossed=intraday_crossed,
        )
        if self._record_journal(evs, market_map):
            mutated = True
        return mutated

    def _sweep_eod(self, now_ms: int, fx_rates: dict[str, float], market_map: dict) -> bool:
        """Assicura la chiusura EOD anche se non arrivano nuovi tick esattamente allo scoccare dell'ora EOD."""
        if not bool(self.state.get("config", {}).get("strategy", {}).get("respect_eod", True)):
            return False
        mutated = False
        day_key, hour_rome = rome_parts(now_ms)
        wk = _rome_dt(now_ms).weekday()
        strat = self.state.get("config", {}).get("strategy") or {}
        close_friday = bool(strat.get("close_friday_eod", True))

        for ep, pos in list((self.state.get("positions") or {}).items()):
            mkt = market_map.get(ep)
            if not mkt:
                continue
            pos_day = pos.get("entry_day_key") or rome_parts(pos["entry_ts"])[0]
            pos_mode = normalize_strategy_mode(pos.get("strategy_mode") or self.engine.strategy_mode())
            eod_h_pos = int(strat.get("eod_hour_rome", 22) if pos_mode == "D1" else mkt.get("eod_hour_rome", 17))
            if pos_mode == "D1":
                if pos.get("overnight_be_active"):
                    due_d1 = bool(close_friday and wk == 4 and hour_rome >= eod_h_pos)
                else:
                    due_d1 = bool(hour_rome >= eod_h_pos or pos_day != day_key)
                if not due_d1:
                    continue
            elif not (hour_rome >= eod_h_pos or pos_day != day_key):
                continue

            q = self._latest_quotes.get(ep) or (self.state.get("quotes") or {}).get(ep) or {}
            bid = q.get("bid") or pos["entry_fill"]
            offer = q.get("offer") or q.get("ask") or pos["entry_fill"]
            evs = self.engine.on_live_tick(
                ep, float(bid), float(offer), now_ms, fx_to_eur_override=self._fx_override_for(mkt, fx_rates)
            )
            if self._record_journal(evs, market_map):
                mutated = True

        for _, order in list((self.state.get("working_orders") or {}).items()):
            ep = order.get("epic")
            mkt = market_map.get(ep)
            if not mkt:
                continue
            ord_mode = normalize_strategy_mode(order.get("strategy_mode") or self.engine.strategy_mode())
            eod_h_ord = int(strat.get("eod_hour_rome", 22) if ord_mode == "D1" else mkt.get("eod_hour_rome", 17))
            if hour_rome >= eod_h_ord or order.get("day_key") != day_key:
                q = self._latest_quotes.get(ep) or (self.state.get("quotes") or {}).get(ep) or {}
                bid = q.get("bid") or order["boundary"]
                offer = q.get("offer") or q.get("ask") or order["boundary"]
                evs = self.engine.on_live_tick(ep, float(bid), float(offer), now_ms)
                if self._record_journal(evs, market_map):
                    mutated = True
        return mutated

    def step_cycle(self, now_ms: int | None = None) -> bool:
        """Esegue un singolo ciclo deterministico (streaming + fallback + tick + barre H1 + EOD)."""
        if now_ms is None:
            now_ms = int(time.time() * 1000)

        self._sync_ui_changes()
        cfg = self.state.get("config") or {}
        if not bool(cfg.get("enabled", False)):
            self._stop_stream()
            self._stream_queue.clear()
            now_s = time.time()
            if (now_s - self._last_idle_hb_s) >= 30.0:
                self._save_state_safely(force=True)
                self._last_idle_hb_s = now_s
            return False

        market_map = {m["epic"]: m for m in cfg.get("markets", []) if m.get("enabled", False)}
        enabled_epics = list(market_map.keys())
        if not enabled_epics:
            self._stop_stream()
            return False

        day_rolled = self.engine.roll_day_if_needed(rome_parts(now_ms)[0])

        if is_market_paused_oneshot(now_ms):
            pause_lbl = "PAUSA_FESTIVO" if is_holiday_oneshot(now_ms) else ("PAUSA_ROLLOVER" if is_rollover_oneshot(now_ms) else "PAUSA_WEEKEND")
            entered_pause = self._stream_status != pause_lbl
            self._stop_stream()
            self._stream_queue.clear()
            self._latest_quotes.clear()
            self._stream_status = pause_lbl
            if self._live_tracker:
                self._flush_daily_trackers(market_map, current_day_key=None)
                self._live_tracker.clear()
                self._tracker_dirty = True
            self._save_tracker_if_due(force=True)
            mutated_pause = bool(day_rolled)
            if self.state.get("positions") or self.state.get("working_orders"):
                if self._sweep_eod(now_ms, {}, market_map):
                    mutated_pause = True
            now_s = time.time()
            if entered_pause or mutated_pause or (now_s - self._last_idle_hb_s) >= 30.0:
                if entered_pause:
                    self.log(f"⏸️ OneShot in {pause_lbl} (nessuna acquisizione tick/candele fino a fine pausa).")
                self._save_state_safely(force=True)
                self._last_idle_hb_s = now_s
            return mutated_pause

        if self._stream_status.startswith("PAUSA_"):
            self._stream_status = "OFF"

        self.state.setdefault("counters", {})["cycles"] = int(self.state["counters"].get("cycles", 0) or 0) + 1
        shared_prezzi, shared_bid_ask, ext_epics = self._read_stato_sistema()

        # Alimenta quote condivise da stato_sistema.json a zero API (solo se lo strumento usa lo stesso EPIC di Trend/Range)
        usd_override_epics = set(LEGACY_EUR_TO_USD_EPICS.values())
        for ep, mkt in market_map.items():
            if ep in usd_override_epics:
                continue
            ba = shared_bid_ask.get(mkt["name"])
            if isinstance(ba, dict) and ba.get("bid") and ba.get("ask"):
                existing_q = self._latest_quotes.get(ep)
                if existing_q and existing_q.get("source") == "LS" and (now_ms - int(existing_q.get("ts", 0))) <= 15_000:
                    existing_q["status"] = ba.get("status")
                    continue
                self._latest_quotes[ep] = {
                    "bid": float(ba["bid"]),
                    "offer": float(ba["ask"]),
                    "ts": now_ms,
                    "source": "SHARED_STATO",
                    "status": ba.get("status"),
                }

        # Assicura streaming Lightstreamer attivo
        self._ensure_stream(enabled_epics)

        # Fallback batch GET /markets solo per epic senza quote fresche e mai in pausa weekend/rollover
        if not is_market_paused_oneshot(now_ms):
            missing = []
            for ep in enabled_epics:
                q = self._latest_quotes.get(ep)
                if not q or (now_ms - int(q.get("ts", 0))) > 18_000:
                    missing.append(ep)
            # Includi eventuali coppie conversione EUR/USD e EUR/CHF se mancanti o stantie
            for conv_ep in (FX_CONVERSION_EPICS["EUR/USD"], FX_CONVERSION_EPICS["EUR/CHF"]):
                cq = self._latest_quotes.get(conv_ep)
                if not cq or (now_ms - int(cq.get("ts", 0))) > 60_000:
                    missing.append(conv_ep)
            if missing:
                self._poll_fallback_markets(sorted(set(missing)), now_ms)

        fx_rates = self._compute_fx_to_eur_map(shared_prezzi)
        mutated = bool(day_rolled)
        if self.engine.is_live_ig() and self.ig_broker is not None:
            rec_mut, rec_evs = self.ig_broker.reconcile(self.engine, now_ms, fx_rates=fx_rates)
            if self._record_journal(rec_evs, market_map):
                mutated = True
            if rec_mut:
                mutated = True

        if self._drain_stream_events(now_ms, ext_epics, fx_rates, market_map):
            mutated = True
        fx_rates = self._compute_fx_to_eur_map(shared_prezzi)

        for ep, mkt in market_map.items():
            q = self._latest_quotes.get(ep)
            if not q:
                continue
            bid = float(q["bid"])
            offer = float(q["offer"])
            q_ts = int(q.get("ts", now_ms))
            if self._update_local_h1_bar(ep, bid, offer, q_ts, now_ms, ext_epics, fx_rates, market_map):
                mutated = True
            if self._update_daily_tracker_and_session(ep, bid, offer, now_ms, ext_epics, fx_rates, market_map):
                mutated = True
            evs = self.engine.on_live_tick(
                ep, bid, offer, now_ms, fx_to_eur_override=self._fx_override_for(mkt, fx_rates)
            )
            if self._record_journal(evs, market_map):
                mutated = True

        if self._sweep_eod(now_ms, fx_rates, market_map):
            mutated = True

        if self.engine.is_live_ig() and self.ig_broker is not None and self.ig_broker._force_reconcile:
            rec_mut2, rec_evs2 = self.ig_broker.reconcile(self.engine, now_ms, fx_rates=fx_rates)
            if self._record_journal(rec_evs2, market_map):
                mutated = True
            if rec_mut2:
                mutated = True

        self._save_tracker_if_due(force=mutated)
        self._save_state_safely(force=mutated)
        return mutated


def _acquire_single_instance_lock(conto: str) -> socket.socket | None:
    porta = 20000 + int(hashlib.md5(f"{conto}_ONESHOT".encode()).hexdigest(), 16) % 40000
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", porta))
        return s
    except socket.error:
        return None


def main():
    if hasattr(sys.stdout, "buffer"):
        try:
            sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", line_buffering=True)
            sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", line_buffering=True)
        except Exception:
            pass

    if len(sys.argv) < 2:
        print("🚨 ERRORE: Specifica la cartella del conto (es. python Motore_OneShot.py FIORDOK_DEMO)")
        sys.exit(1)

    nome_conto = sys.argv[1].strip()
    if not os.path.isdir(nome_conto):
        print(f"🚨 ERRORE: Cartella conto '{nome_conto}' non trovata.")
        sys.exit(1)

    os.chdir(nome_conto)
    lock_sock = _acquire_single_instance_lock(nome_conto)
    if lock_sock is None:
        print(f"🚨 ERRORE CRITICO: Motore_OneShot per '{nome_conto}' già in esecuzione.")
        sys.exit(1)

    runner = OneShotRunner(conto_dir=None, enable_network=True)
    eff_mode = runner._effective_mode()
    runner.log(f"🎯 Avvio Motore OneShot per conto {nome_conto} (Modalità: {eff_mode} · 0 /prices)...")

    try:
        while True:
            try:
                runner.step_cycle()
            except Exception as e:
                runner.log(f"⚠️ Errore ciclo OneShot: {e}")
            is_enabled = bool((runner.state.get("config") or {}).get("enabled", False))
            paused_now = is_market_paused_oneshot(int(time.time() * 1000))
            time.sleep(2.0 if (is_enabled and not paused_now) else 5.0)
    except KeyboardInterrupt:
        runner.log("🛑 Motore OneShot arrestato manualmente.")
    finally:
        runner._stop_stream()
        runner._save_tracker_if_due(force=True)
        runner._save_state_safely(force=True)


if __name__ == "__main__":
    main()
