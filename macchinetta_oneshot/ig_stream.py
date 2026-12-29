import threading
import time
import urllib.parse
import requests


def parse_tlcp_fields(raw_fields: str, prev_values: list, num_fields: int) -> list:
    """
    Decodifica una riga campi TLCP-2.1.0 di Lightstreamer mantenendo i valori
    invariati (campo vuoto o compressione '^N'), '#' -> None, '$' -> '' e
    decodifica percent-encoding.
    """
    tokens = raw_fields.split("|") if raw_fields != "" else [""]
    out = list(prev_values[:num_fields])
    while len(out) < num_fields:
        out.append(None)

    idx = 0
    for tok in tokens:
        if idx >= num_fields:
            break
        if tok.startswith("^") and len(tok) > 1 and tok[1:].isdigit():
            idx += int(tok[1:])
            continue
        if tok == "":
            idx += 1
            continue
        if tok == "#":
            out[idx] = None
        elif tok == "$":
            out[idx] = ""
        else:
            out[idx] = urllib.parse.unquote(tok)
        idx += 1
    return out[:num_fields]


def parse_tick_fields(values: list) -> dict | None:
    """Converte [BID, OFR, UTM] di CHART:{epic}:TICK in dict numerico valido."""
    if not values or len(values) < 2:
        return None
    try:
        bid = float(values[0]) if values[0] not in (None, "") else None
        ofr = float(values[1]) if values[1] not in (None, "") else None
    except (TypeError, ValueError):
        return None
    if not (bid and ofr and bid > 0 and ofr > 0):
        return None
    ts_ms = None
    if len(values) >= 3 and values[2] not in (None, ""):
        try:
            ts_ms = int(float(values[2]))
        except (TypeError, ValueError):
            ts_ms = None
    return {"bid": bid, "offer": ofr, "ts": ts_ms}


def parse_chart_hour_fields(values: list) -> dict | None:
    """Converte [BID_OPEN, BID_HIGH, BID_LOW, BID_CLOSE, CONS_END, UTM] in barra H1."""
    if not values or len(values) < 6:
        return None
    try:
        o_v = float(values[0]) if values[0] not in (None, "") else None
        h_v = float(values[1]) if values[1] not in (None, "") else None
        l_v = float(values[2]) if values[2] not in (None, "") else None
        c_v = float(values[3]) if values[3] not in (None, "") else None
    except (TypeError, ValueError):
        return None
    if None in (o_v, h_v, l_v, c_v) or min(o_v, h_v, l_v, c_v) <= 0:
        return None
    complete = str(values[4] or "").strip() == "1"
    ts_ms = None
    if values[5] not in (None, ""):
        try:
            ts_ms = int(float(values[5]))
        except (TypeError, ValueError):
            ts_ms = None
    if not ts_ms or ts_ms <= 0:
        return None
    return {
        "open": o_v,
        "high": h_v,
        "low": l_v,
        "close": c_v,
        "complete": complete,
        "ts": ts_ms,
    }


class IgLightstreamerTLCP:
    """
    Client leggero puro-Python per IG Markets Lightstreamer (TLCP-2.1.0 via requests).
    Sottoscrive CHART:{epic}:TICK (quotazioni BID/OFR live) e CHART:{epic}:HOUR
    (candele H1 con flag CONS_END=1) a zero chiamate REST storiche /prices.
    """

    def __init__(
        self,
        endpoint: str,
        account_id: str,
        cst: str,
        xst: str,
        api_key: str,
        epics: list[str],
        on_quote=None,
        on_candle=None,
        on_status=None,
        logger_fn=None,
    ):
        self.endpoint = (endpoint or "https://demo-apd.marketdatasystems.com").rstrip("/")
        self.account_id = str(account_id or "").strip()
        self.cst = str(cst or "").strip()
        self.xst = str(xst or "").strip()
        self.api_key = str(api_key or "").strip()
        self.epics = sorted(set(str(e).strip() for e in (epics or []) if e))
        self.on_quote = on_quote
        self.on_candle = on_candle
        self.on_status = on_status
        self.logger_fn = logger_fn or (lambda msg: None)

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._reconnect_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._active_resp = None
        self._session_id: str | None = None
        self._ctrl_base: str = self.endpoint
        self._req_seq = 0
        self._subs: dict[int, dict] = {}
        self._last_event_ts: float = 0.0
        self._connected: bool = False

    @property
    def connected(self) -> bool:
        return self._connected and not self._stop_event.is_set()

    @property
    def last_event_ts(self) -> float:
        return self._last_event_ts

    def update_credentials(self, endpoint: str, account_id: str, cst: str, xst: str, api_key: str) -> bool:
        new_ep = (endpoint or self.endpoint).rstrip("/")
        with self._lock:
            changed = (
                new_ep != self.endpoint
                or str(account_id or "").strip() != self.account_id
                or str(cst or "").strip() != self.cst
                or str(xst or "").strip() != self.xst
                or str(api_key or "").strip() != self.api_key
            )
            if changed:
                self.endpoint = new_ep
                self.account_id = str(account_id or "").strip()
                self.cst = str(cst or "").strip()
                self.xst = str(xst or "").strip()
                self.api_key = str(api_key or "").strip()
        if changed:
            self._reconnect_event.set()
            self._close_active_resp()
        return changed

    def update_epics(self, epics: list[str]) -> bool:
        clean = sorted(set(str(e).strip() for e in (epics or []) if e))
        with self._lock:
            changed = clean != self.epics
            if changed:
                self.epics = clean
        if changed:
            self._reconnect_event.set()
            self._close_active_resp()
        return changed

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="OneShot-LS-TLCP", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._reconnect_event.set()
        self._destroy_session()
        self._close_active_resp()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        self._connected = False

    def _close_active_resp(self) -> None:
        resp = self._active_resp
        self._active_resp = None
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass

    def _headers(self) -> dict:
        return {
            "Content-Type": "application/x-www-form-urlencoded",
            "X-IG-API-KEY": self.api_key,
            "CST": self.cst,
            "X-SECURITY-TOKEN": self.xst,
        }

    def _emit_status(self, st: str) -> None:
        if self.on_status:
            try:
                self.on_status(st)
            except Exception:
                pass

    def _destroy_session(self) -> None:
        sid = self._session_id
        ctrl = self._ctrl_base
        if not sid:
            return
        try:
            self._req_seq += 1
            requests.post(
                f"{ctrl}/lightstreamer/control.txt?LS_protocol=TLCP-2.1.0",
                data={"LS_session": sid, "LS_reqId": str(self._req_seq), "LS_op": "destroy"},
                headers=self._headers(),
                timeout=4,
            )
        except Exception:
            pass
        self._session_id = None

    def _subscribe_all(self, sid: str, ctrl_base: str, epics: list[str]) -> bool:
        if not epics:
            return True
        self._subs = {}
        ok_count = 0
        next_sub = 1
        for ep in epics:
            for kind, mode, item, fields in (
                ("tick", "DISTINCT", f"CHART:{ep}:TICK", ["BID", "OFR", "UTM"]),
                ("hour", "MERGE", f"CHART:{ep}:HOUR", ["BID_OPEN", "BID_HIGH", "BID_LOW", "BID_CLOSE", "CONS_END", "UTM"]),
            ):
                sub_id = next_sub
                next_sub += 1
                self._req_seq += 1
                self._subs[sub_id] = {
                    "kind": kind,
                    "epics": [ep],
                    "fields": list(fields),
                    "cache": {},
                }
                payload = {
                    "LS_session": sid,
                    "LS_reqId": str(self._req_seq),
                    "LS_op": "add",
                    "LS_subId": str(sub_id),
                    "LS_mode": mode,
                    "LS_group": item,
                    "LS_schema": " ".join(fields),
                    "LS_snapshot": "true",
                }
                r = requests.post(
                    f"{ctrl_base}/lightstreamer/control.txt?LS_protocol=TLCP-2.1.0",
                    data=payload,
                    headers=self._headers(),
                    timeout=10,
                )
                txt = (r.text or "").strip() if r is not None else ""
                if r is None or r.status_code != 200 or "REQERR" in txt:
                    self._subs.pop(sub_id, None)
                    self.logger_fn(f"⚠️ Lightstreamer {ep} ({kind}) rifiutato ({getattr(r, 'status_code', None)}): {txt[:120]}")
                else:
                    ok_count += 1
        return ok_count > 0

    def _handle_line(self, line: str) -> str | None:
        if not line:
            return None
        if line == "PROBE":
            self._last_event_ts = time.time()
            return "PROBE"
        if line.startswith("CONOK,"):
            parts = line.split(",")
            sid = parts[1].strip() if len(parts) > 1 else ""
            ctrl_host = parts[4].strip() if len(parts) > 4 else ""
            self._session_id = sid
            if ctrl_host and ctrl_host != "*":
                parsed = urllib.parse.urlparse(self.endpoint)
                scheme = parsed.scheme or "https"
                self._ctrl_base = f"{scheme}://{ctrl_host}".rstrip("/")
            else:
                self._ctrl_base = self.endpoint
            return "CONOK"
        if line.startswith("SUBOK,"):
            self._last_event_ts = time.time()
            return "SUBOK"
        if line.startswith("LOOP"):
            return "LOOP"
        if line.startswith("END,"):
            self.logger_fn(f"ℹ️ Lightstreamer END: {line}")
            return "END"
        if line.startswith("CONERR,"):
            self.logger_fn(f"⚠️ Lightstreamer CONERR: {line}")
            return "CONERR"
        if line.startswith("U,"):
            parts = line.split(",", 3)
            if len(parts) < 4:
                return None
            try:
                sub_id = int(parts[1])
                item_idx = int(parts[2])
            except ValueError:
                return None
            sub = self._subs.get(sub_id)
            if not sub or item_idx < 1 or item_idx > len(sub["epics"]):
                return None
            epic = sub["epics"][item_idx - 1]
            prev = sub["cache"].get(item_idx, [])
            vals = parse_tlcp_fields(parts[3], prev, len(sub["fields"]))
            sub["cache"][item_idx] = vals
            self._last_event_ts = time.time()
            if sub["kind"] == "tick":
                q = parse_tick_fields(vals)
                if q and self.on_quote:
                    self.on_quote(epic, q["bid"], q["offer"], q["ts"] or int(time.time() * 1000))
            elif sub["kind"] == "hour":
                bar = parse_chart_hour_fields(vals)
                if bar and self.on_candle:
                    self.on_candle(epic, bar["open"], bar["high"], bar["low"], bar["close"], bar["complete"], bar["ts"])
            return "U"
        return None

    def _run_loop(self) -> None:
        backoff = 3.0
        while not self._stop_event.is_set():
            self._reconnect_event.clear()
            with self._lock:
                ep = self.endpoint
                acc = self.account_id
                cst = self.cst
                xst = self.xst
                key = self.api_key
                epics = list(self.epics)

            if not (acc and cst and xst and key and epics):
                self._connected = False
                self._emit_status("WAIT_CREDENTIALS")
                self._stop_event.wait(3.0)
                continue

            resp = None
            try:
                self._emit_status("CONNECTING")
                url = f"{ep}/lightstreamer/create_session.txt?LS_protocol=TLCP-2.1.0"
                body = {
                    "LS_adapter_set": "DEFAULT",
                    "LS_cid": "mgQkwtwdysogQz2BJ4Ji kOj2Bg",
                    "LS_user": acc,
                    "LS_password": f"CST-{cst}|XST-{xst}",
                    "LS_polling": "false",
                }
                resp = requests.post(url, data=body, headers=self._headers(), stream=True, timeout=(10, 65))
                self._active_resp = resp
                if resp.status_code != 200:
                    self.logger_fn(f"⚠️ Lightstreamer HTTP {resp.status_code}")
                    self._connected = False
                    self._emit_status(f"HTTP_{resp.status_code}")
                    self._stop_event.wait(backoff)
                    backoff = min(60.0, backoff * 1.7)
                    continue

                subscribed = False
                for raw_ln in resp.iter_lines(decode_unicode=True):
                    if self._stop_event.is_set() or self._reconnect_event.is_set():
                        break
                    line = (raw_ln or "").strip()
                    if not line:
                        continue
                    tag = self._handle_line(line)
                    if tag == "CONOK" and self._session_id and not subscribed:
                        ok_sub = self._subscribe_all(self._session_id, self._ctrl_base, epics)
                        subscribed = ok_sub
                        self._connected = ok_sub
                        if ok_sub:
                            backoff = 3.0
                            self._last_event_ts = time.time()
                            self._emit_status("CONNECTED")
                            self.logger_fn(f"📡 Lightstreamer TLCP connesso ({len(epics)} strumenti in streaming TICK+HOUR)")
                        else:
                            self._emit_status("SUB_ERROR")
                            break
                    elif tag in ("LOOP", "END", "CONERR"):
                        self._connected = False
                        self._emit_status(tag)
                        break
            except Exception as e:
                if not self._stop_event.is_set():
                    self.logger_fn(f"ℹ️ Stream Lightstreamer interrotto: {e}")
                    self._emit_status("DISCONNECTED")
            finally:
                self._connected = False
                self._destroy_session()
                if resp is not None:
                    try:
                        resp.close()
                    except Exception:
                        pass
                self._active_resp = None

            if not self._stop_event.is_set() and not self._reconnect_event.is_set():
                self._stop_event.wait(backoff)
                backoff = min(60.0, backoff * 1.7)
