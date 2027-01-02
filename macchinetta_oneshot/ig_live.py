import datetime
import json
import os
import re
import time
import uuid

from dotenv import dotenv_values

from ig_request_manager import ig_api_request
from oneshot_deals_manager import (
    get_tutti_deal_oneshot_account,
    get_tutti_ordini_oneshot_account,
    registra_deal_oneshot,
    registra_ordine_oneshot,
    rimuovi_deal_oneshot,
    rimuovi_ordine_oneshot,
)
from .config import eur_per_price_unit


def _parse_float_amount(val) -> float | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    if not s:
        return None
    # Gestisce stringhe IG tipo "€123.45", "-E45.20", "1,234.56"
    s_clean = s.replace(",", "")
    m = re.search(r"[-+]?\d+(?:\.\d+)?", s_clean)
    if not m:
        return None
    try:
        return float(m.group(0))
    except (TypeError, ValueError):
        return None


def _fmt_price(val: float, decimali: int) -> str:
    dec = max(0, int(decimali or 2))
    return f"{round(float(val), dec):.{dec}f}"


def _fmt_size(val: float) -> str:
    v = round(float(val), 4)
    return str(int(v)) if v.is_integer() else f"{v:g}"


class OneShotIgLiveBroker:
    """
    Adattatore di esecuzione reale IG (DEMO_IG / REALE_IG) per OneShot.
    - Piazza working orders OCO di tipo STOP con forceOpen=True fino a 3 tentativi (regola 3.5).
    - Verifica margine disponibile IG prima degli ingressi.
    - Gestisce aggiornamento stop TRAIL_0.5 su IG, cancellazione OCO opposto, chiusura EOD reale
      e riconciliazione bidirezionale continua con IG (GET /positions + GET /workingorders + history).
    """

    def __init__(
        self,
        conto_dir: str | None = None,
        logger_fn=None,
        request_fn=None,
    ):
        self.conto_dir = conto_dir
        self.logger_fn = logger_fn or (lambda _m: None)
        self._request_fn = request_fn or ig_api_request
        self._last_reconcile_s = 0.0
        self._force_reconcile = False
        self._last_account_check_s = 0.0
        self._cached_available_eur: float | None = None

    def _path(self, filename: str) -> str:
        if self.conto_dir:
            cwd_base = os.path.basename(os.path.abspath(os.getcwd()))
            if cwd_base.upper() == str(self.conto_dir).strip().upper():
                return filename
            return os.path.join(self.conto_dir, filename)
        return filename

    def _conto_name(self) -> str:
        if self.conto_dir:
            return os.path.basename(os.path.abspath(self.conto_dir))
        return os.path.basename(os.path.abspath(os.getcwd()))

    def _is_live_account(self) -> bool:
        return "_REALE" in self._conto_name().upper()

    def _base_url(self) -> str:
        return "https://api.ig.com/gateway/deal" if self._is_live_account() else "https://demo-api.ig.com/gateway/deal"

    def _read_credentials(self) -> tuple[dict, dict]:
        env_p = self._path(".env")
        env = dict(dotenv_values(env_p)) if os.path.exists(env_p) else {}
        for k in ("IG_API_KEY", "IG_ACCOUNT_ID", "IG_ENV"):
            if not env.get(k) and os.environ.get(k):
                env[k] = os.environ.get(k)
        tok = {}
        tok_p = self._path("token_ig.json")
        if os.path.exists(tok_p):
            try:
                with open(tok_p, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    tok = raw
            except Exception:
                tok = {}
        return env, tok

    def _headers(self, version: str = "2", method_override: str = None) -> dict | None:
        env, tok = self._read_credentials()
        api_key = str(env.get("IG_API_KEY") or "").strip()
        cst = str(tok.get("CST") or "").strip()
        xst = str(tok.get("X-SECURITY-TOKEN") or "").strip()
        if not (api_key and cst and xst):
            return None
        h = {
            "X-IG-API-KEY": api_key,
            "CST": cst,
            "X-SECURITY-TOKEN": xst,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Version": str(version),
        }
        if method_override:
            h["_method"] = str(method_override)
        return h

    def _req(self, metodo: str, path: str, version: str = "2", payload: dict = None, method_override: str = None, timeout: int = 10):
        h = self._headers(version=version, method_override=method_override)
        if not h:
            return None
        url = f"{self._base_url()}{path}"
        return self._request_fn(
            metodo,
            url,
            h,
            payload=payload,
            timeout=timeout,
            logger_func=lambda _s, m: self.logger_fn(str(m)),
        )

    def _confirm_deal(self, deal_ref: str, checks: int = 4, sleep_s: float = 0.8) -> tuple[bool | None, dict]:
        if not deal_ref:
            return None, {}
        for idx in range(checks):
            if idx > 0 or sleep_s > 0:
                time.sleep(sleep_s)
            r = self._req("GET", f"/confirms/{deal_ref}", version="1", timeout=8)
            if r is None:
                continue
            if r.status_code == 200:
                try:
                    data = r.json() or {}
                except Exception:
                    data = {}
                st = str(data.get("dealStatus") or "").upper()
                if st == "ACCEPTED":
                    return True, data
                if st == "REJECTED":
                    return False, data
            elif r.status_code == 404:
                continue
        return None, {}

    def request_immediate_reconcile(self) -> None:
        self._force_reconcile = True

    def list_positions(self) -> list[dict] | None:
        r = self._req("GET", "/positions", version="2", timeout=10)
        if r is not None and r.status_code == 200:
            try:
                return list((r.json() or {}).get("positions") or [])
            except Exception:
                return None
        return None

    def list_working_orders(self) -> list[dict] | None:
        r = self._req("GET", "/workingorders", version="2", timeout=10)
        if r is not None and r.status_code == 200:
            try:
                return list((r.json() or {}).get("workingOrders") or [])
            except Exception:
                return None
        return None

    def get_available_margin_eur(self, force_refresh: bool = False) -> float | None:
        now_s = time.time()
        if not force_refresh and self._cached_available_eur is not None and (now_s - self._last_account_check_s) < 15.0:
            return self._cached_available_eur
        r = self._req("GET", "/accounts", version="1", timeout=8)
        if r is not None and r.status_code == 200:
            try:
                env, tok = self._read_credentials()
                target_id = str(tok.get("accountId") or env.get("IG_ACCOUNT_ID") or "").strip()
                accounts = (r.json() or {}).get("accounts") or []
                acc = next((a for a in accounts if target_id and str(a.get("accountId", "")).strip() == target_id), None)
                if acc is None and accounts:
                    acc = accounts[0]
                if acc and isinstance(acc.get("balance"), dict):
                    avail = acc["balance"].get("available")
                    if avail is not None:
                        self._cached_available_eur = float(avail)
                        self._last_account_check_s = now_s
                        return self._cached_available_eur
            except Exception:
                pass
        st_p = self._path("stato_sistema.json")
        if os.path.exists(st_p) and (now_s - os.path.getmtime(st_p)) <= 60.0:
            try:
                with open(st_p, "r", encoding="utf-8") as f:
                    d = json.load(f)
                if d.get("disponibile") is not None:
                    return float(d["disponibile"])
            except Exception:
                pass
        return self._cached_available_eur

    def has_available_margin(self, required_margin_eur: float) -> tuple[bool, str]:
        avail = self.get_available_margin_eur(force_refresh=True)
        if avail is None:
            return True, ""  # Non bloccare se GET /accounts momentaneamente assente (c'e' gia' il cap 35%/70%)
        if float(required_margin_eur) > float(avail) + 1e-6:
            return False, f"ig_margin_insufficient (need {required_margin_eur:.2f} EUR > avail {avail:.2f} EUR)"
        return True, ""

    def place_working_order(
        self,
        market: dict,
        direction: str,
        boundary: float,
        size: float,
        stop_price: float,
        target_price: float | None,
    ) -> dict:
        """
        Regola 3.5: invia Working Order STOP OCO su IG con forceOpen=True fino a max 3 tentativi (2.5s tra tentativi).
        Solo se IG rifiuta tutte e 3 le volte ritorna ok=False per registrare skip.
        """
        epic = market["epic"]
        dec = int(market.get("decimali", 2) or 2)
        dir_ig = "BUY" if str(direction).upper() == "LONG" else "SELL"
        lvl_str = _fmt_price(boundary, dec)
        payload_base = {
            "epic": epic,
            "expiry": "-",
            "direction": dir_ig,
            "size": _fmt_size(size),
            "level": lvl_str,
            "type": "STOP",
            "timeInForce": "GOOD_TILL_CANCELLED",
            "forceOpen": True,
            "guaranteedStop": False,
            "currencyCode": str(market.get("currency") or "EUR"),
            "stopLevel": _fmt_price(stop_price, dec),
        }
        if target_price is not None:
            payload_base["limitLevel"] = _fmt_price(target_price, dec)

        last_reason = "ig_working_order_rejected"
        max_tentativi = 3
        posted_refs: list[str] = []

        for tentativo in range(1, max_tentativi + 1):
            if tentativo > 1:
                time.sleep(2.5)
                # Prima di ritentare verifica che il tentativo precedente non sia comunque entrato su IG
                wo_list = self.list_working_orders()
                if wo_list is not None:
                    existing = self._match_working_order(wo_list, posted_refs, epic, dir_ig, boundary, size)
                    if existing:
                        d_id = str(existing["workingOrderData"]["dealId"]).strip()
                        registra_ordine_oneshot(self.conto_dir, epic, d_id, f"{market['name']} {direction}")
                        self.logger_fn(f"✅ [IG WO RECUPERATO] {market['name']} {direction} id={d_id} @ {lvl_str}")
                        return {
                            "ok": True,
                            "deal_id": d_id,
                            "deal_reference": str(existing["workingOrderData"].get("dealReference") or posted_refs[-1]),
                        }

            deal_ref = f"OS_{uuid.uuid4().hex[:20].upper()}"
            posted_refs.append(deal_ref)
            payload = dict(payload_base, dealReference=deal_ref)
            r = self._req("POST", "/workingorders/otc", version="2", payload=payload, timeout=10)
            if r is not None and r.status_code == 200:
                try:
                    resp_ref = str((r.json() or {}).get("dealReference") or deal_ref).strip()
                except Exception:
                    resp_ref = deal_ref
                if resp_ref not in posted_refs:
                    posted_refs.append(resp_ref)

                accettato, c_data = self._confirm_deal(resp_ref, checks=4, sleep_s=0.8)
                if accettato is False:
                    last_reason = str(c_data.get("reason") or "IG_REJECTED")
                    self.logger_fn(
                        f"⚠️ [IG WO RIFIUTO {tentativo}/{max_tentativi}] {market['name']} {direction} @ {lvl_str}: {last_reason}"
                    )
                    if any(tok in last_reason.upper() for tok in ("MARKET_OFFLINE", "MARKET_CLOSED", "EDITS_ONLY", "INSUFFICIENT_FUNDS")):
                        break
                    continue

                wo_id = str(c_data.get("dealId") or "").strip() if isinstance(c_data, dict) else ""
                if not wo_id:
                    wo_list = self.list_working_orders()
                    if wo_list is not None:
                        matched = self._match_working_order(wo_list, [resp_ref, deal_ref], epic, dir_ig, boundary, size)
                        if matched:
                            wo_id = str(matched["workingOrderData"]["dealId"]).strip()
                    if not wo_id and accettato is None:
                        # Possibile fill istantaneo in apertura: verifica posizioni con dealReference
                        pos_list = self.list_positions()
                        if pos_list is not None:
                            matched_pos = self._match_position_by_ref(pos_list, [resp_ref, deal_ref], epic, dir_ig, size)
                            if matched_pos:
                                pos_id = str(matched_pos["position"]["dealId"]).strip()
                                registra_deal_oneshot(self.conto_dir, epic, pos_id, f"{market['name']} {direction}")
                                return {
                                    "ok": True,
                                    "deal_id": resp_ref,
                                    "deal_reference": resp_ref,
                                    "immediate_position": matched_pos,
                                }
                if wo_id:
                    registra_ordine_oneshot(self.conto_dir, epic, wo_id, f"{market['name']} {direction}")
                    self.logger_fn(f"✅ [IG WO PIAZZATO] {market['name']} {direction} id={wo_id} @ {lvl_str} (sz={payload['size']})")
                    return {"ok": True, "deal_id": wo_id, "deal_reference": resp_ref}
                last_reason = "ig_wo_no_deal_id"
                self.logger_fn(
                    f"⚠️ [IG WO CONFERMA ASSENTE {tentativo}/{max_tentativi}] {market['name']} {direction} @ {lvl_str}"
                )
            else:
                txt = (r.text[:180] if r is not None else "Timeout/Rete")
                last_reason = f"http_{r.status_code if r is not None else 'err'}:{txt}"
                self.logger_fn(
                    f"⚠️ [IG WO ERRORE {tentativo}/{max_tentativi}] {market['name']} {direction} @ {lvl_str}: {last_reason}"
                )

        self.logger_fn(f"🛑 [IG WO SKIP 3/3] {market['name']} {direction} rifiutato dopo 3 tentativi: {last_reason}")
        return {"ok": False, "reason": f"ig_reject_3:{last_reason[:80]}"}

    def _match_working_order(self, wo_list: list[dict], refs: list[str], epic: str, dir_ig: str, boundary: float, size: float) -> dict | None:
        ref_set = {str(x).strip() for x in refs if x}
        known_orders = get_tutti_ordini_oneshot_account(self.conto_dir)
        for o in wo_list:
            wod = o.get("workingOrderData") or {}
            if str(wod.get("dealReference") or "").strip() in ref_set:
                return o
        for o in wo_list:
            mkt = o.get("marketData") or {}
            wod = o.get("workingOrderData") or {}
            d_id = str(wod.get("dealId") or "").strip()
            if not d_id or d_id in known_orders:
                continue
            if (
                mkt.get("epic") == epic
                and wod.get("direction") == dir_ig
                and abs(float(wod.get("orderSize", wod.get("size", 0)) or 0) - float(size)) < 0.001
                and abs(float(wod.get("orderLevel", 0) or 0) - float(boundary)) < 1e-3
            ):
                return o
        return None

    def _match_position_by_ref(self, pos_list: list[dict], refs: list[str], epic: str, dir_ig: str, size: float) -> dict | None:
        ref_set = {str(x).strip() for x in refs if x}
        known_deals = get_tutti_deal_oneshot_account(self.conto_dir)
        for p in pos_list:
            pos = p.get("position") or {}
            if str(pos.get("dealReference") or "").strip() in ref_set:
                return p
        for p in pos_list:
            mkt = p.get("market") or {}
            pos = p.get("position") or {}
            d_id = str(pos.get("dealId") or "").strip()
            if not d_id or d_id in known_deals:
                continue
            if (
                mkt.get("epic") == epic
                and pos.get("direction") == dir_ig
                and abs(float(pos.get("size", 0) or 0) - float(size)) < 0.001
            ):
                return p
        return None

    def cancel_working_order(self, deal_id: str, epic: str = None, reason: str = "") -> bool:
        d_id = str(deal_id or "").strip()
        if not d_id:
            return True
        if d_id.startswith("OSWO_"):
            return True
        ok = False
        for tentativo in range(1, 4):
            r = self._req("DELETE", f"/workingorders/otc/{d_id}", version="2", timeout=8)
            if r is not None and r.status_code in (200, 404):
                ok = True
                break
            if r is not None and r.status_code == 400:
                txt = (r.text or "").lower()
                if "not-found" in txt or "not_found" in txt or "invalid" in txt:
                    ok = True
                    break
            if tentativo < 3:
                time.sleep(1.5)
        if not ok:
            wo_list = self.list_working_orders()
            if wo_list is not None and all(str((w.get("workingOrderData") or {}).get("dealId", "")).strip() != d_id for w in wo_list):
                ok = True
        if ok:
            rimuovi_ordine_oneshot(self.conto_dir, epic, d_id, reason or "cancelled")
            self.logger_fn(f"🗑️ [IG WO CANCELLATO] id={d_id} ({reason or 'cleanup'})")
        else:
            self.logger_fn(f"⚠️ [IG WO DELETE FALLITO] id={d_id}")
        return ok

    def update_position_stop(self, market: dict, pos: dict, new_stop: float) -> str:
        """
        Aggiorna lo Stop Loss su IG mantenendo invariato l'eventuale limitLevel (TP configurato).
        Ritorna 'ok' | 'not_found' | 'rejected'.
        """
        d_id = str(pos.get("deal_id") or pos.get("position_id") or "").strip()
        if not d_id or d_id.startswith("OS_"):
            return "rejected"
        dec = int(market.get("decimali", 2) or 2)
        payload = {"stopLevel": _fmt_price(new_stop, dec)}
        if pos.get("target") is not None:
            payload["limitLevel"] = _fmt_price(float(pos["target"]), dec)

        r = self._req("PUT", f"/positions/otc/{d_id}", version="2", payload=payload, timeout=10)
        if r is not None and r.status_code == 200:
            try:
                ref = str((r.json() or {}).get("dealReference") or "").strip()
            except Exception:
                ref = ""
            if ref:
                accettato, c_data = self._confirm_deal(ref, checks=3, sleep_s=0.7)
                if accettato is False:
                    reason = str(c_data.get("reason") or "")
                    if "NOT_FOUND" in reason.upper():
                        self.request_immediate_reconcile()
                        return "not_found"
                    self.logger_fn(f"⚠️ [IG TRAIL REJECT] {market['name']} ({d_id}): {reason}")
                    return "rejected"
            self.logger_fn(f"🛡️ [IG TRAIL AGGIORNATO] {market['name']} ({d_id}) SL -> {payload['stopLevel']}")
            return "ok"

        txt = (r.text or "") if r is not None else "Timeout"
        if r is not None and r.status_code in (400, 404) and ("not-found" in txt.lower() or "not_found" in txt.lower()):
            self.request_immediate_reconcile()
            return "not_found"
        self.logger_fn(f"⚠️ [IG TRAIL ERRORE] {market['name']} ({d_id}): {txt[:160]}")
        return "rejected"

    def close_position(self, market: dict, pos: dict, reason: str = "time", fx_to_eur_override: float = None) -> dict:
        """
        Chiude a mercato una posizione reale su IG. Ritorna dict {closed_ok, exit_fill, pnl_eur, reason}.
        """
        d_id = str(pos.get("deal_id") or pos.get("position_id") or "").strip()
        epic = market["epic"]
        dir_close = "SELL" if str(pos.get("direction")).upper() == "LONG" else "BUY"
        size_str = _fmt_size(float(pos["size"]))
        payload = {
            "dealId": d_id,
            "direction": dir_close,
            "size": size_str,
            "orderType": "MARKET",
        }
        already_gone = False
        for tentativo in range(1, 4):
            r = self._req("POST", "/positions/otc", version="1", method_override="DELETE", payload=payload, timeout=10)
            if r is not None and r.status_code == 200:
                try:
                    ref = str((r.json() or {}).get("dealReference") or "").strip()
                except Exception:
                    ref = ""
                if ref:
                    accettato, c_data = self._confirm_deal(ref, checks=4, sleep_s=0.8)
                    if accettato is False:
                        r_txt = str(c_data.get("reason") or "")
                        if any(tok in r_txt.upper() for tok in ("POSITION_NOT_FOUND", "DEAL_NOT_FOUND", "NOT_AVAILABLE")):
                            already_gone = True
                            break
                        if tentativo < 3:
                            time.sleep(2.0)
                            continue
                        return {"closed_ok": False, "error": r_txt}
                    exit_lvl = _parse_float_amount(c_data.get("level")) if isinstance(c_data, dict) else None
                    prof_eur = _parse_float_amount(c_data.get("profit")) if isinstance(c_data, dict) else None
                    rimuovi_deal_oneshot(self.conto_dir, epic, d_id, f"close:{reason}")
                    self.logger_fn(f"✅ [IG CHIUSURA {reason.upper()}] {market['name']} ({d_id}) exit={exit_lvl} profit={prof_eur}")
                    return {"closed_ok": True, "exit_fill": exit_lvl, "pnl_eur": prof_eur, "reason": reason}
                rimuovi_deal_oneshot(self.conto_dir, epic, d_id, f"close:{reason}")
                return {"closed_ok": True, "exit_fill": None, "pnl_eur": None, "reason": reason}
            txt = (r.text or "") if r is not None else "Timeout"
            if r is not None and r.status_code in (400, 404) and any(
                tok in txt.lower() for tok in ("deal-not-found", "position_not_found", "not_available_to_close")
            ):
                already_gone = True
                break
            if tentativo < 3:
                time.sleep(2.0)

        if already_gone:
            info = self.lookup_closed_deal(d_id, epic, market, pos, fx_to_eur_override=fx_to_eur_override)
            rimuovi_deal_oneshot(self.conto_dir, epic, d_id, "already_closed_on_ig")
            return {"closed_ok": True, **info}

        return {"closed_ok": False, "error": "ig_close_failed_3_attempts"}

    def lookup_closed_deal(
        self,
        deal_id: str,
        epic: str,
        market: dict,
        pos: dict,
        quotes: dict = None,
        fx_to_eur_override: float = None,
    ) -> dict:
        """
        Tenta di recuperare livello di chiusura e P/L reale da IG (/history/transactions),
        con fallback deterministico su stop / target / ultima quotazione.
        """
        now_dt = datetime.datetime.now(datetime.timezone.utc)
        from_dt = (now_dt - datetime.timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%S")
        r_tx = self._req(
            "GET",
            f"/history/transactions?type=ALL_DEAL&from={from_dt}&pageSize=50",
            version="2",
            timeout=10,
        )
        short_id = str(deal_id or "").strip()[-8:]
        entry_fill = float(pos.get("entry_fill", 0.0) or 0.0)
        sz = float(pos.get("size", 0.0) or 0.0)
        best_tx = None
        if r_tx is not None and r_tx.status_code == 200:
            try:
                txs = (r_tx.json() or {}).get("transactions") or []
            except Exception:
                txs = []
            for tx in txs:
                ref_s = str(tx.get("reference") or "").strip()
                op_lvl = _parse_float_amount(tx.get("openLevel"))
                sz_tx = _parse_float_amount(tx.get("size"))
                if short_id and ref_s.endswith(short_id):
                    best_tx = tx
                    break
                if (
                    tx.get("transactionType") == "DEAL"
                    and op_lvl is not None
                    and abs(op_lvl - entry_fill) < 0.05
                    and sz_tx is not None
                    and abs(abs(sz_tx) - sz) < 0.01
                ):
                    best_tx = tx
                    break

        exit_fill = None
        pnl_eur = None
        if best_tx:
            exit_fill = _parse_float_amount(best_tx.get("closeLevel"))
            raw_pnl_str = str(best_tx.get("profitAndLoss") or "")
            cur_tx = str(best_tx.get("currency") or "").upper()
            if "€" in raw_pnl_str or cur_tx == "EUR" or raw_pnl_str.startswith(("E", "-E")):
                pnl_eur = _parse_float_amount(raw_pnl_str)

        # Fallback exit_fill / motivo se transazione non ancora contabilizzata su IG
        stop_v = float(pos.get("stop", entry_fill))
        tgt_v = float(pos["target"]) if pos.get("target") is not None else None
        q = (quotes or {}).get(epic) or {}
        last_px = q.get("bid") if pos.get("direction") == "LONG" else (q.get("ask") or q.get("offer"))

        if exit_fill is None:
            if tgt_v is not None and last_px is not None:
                d_tgt = abs(float(last_px) - tgt_v)
                d_stp = abs(float(last_px) - stop_v)
                exit_fill = tgt_v if d_tgt <= d_stp else stop_v
            else:
                exit_fill = float(last_px) if last_px else stop_v

        # Determina exit_reason coerente
        tol = max(0.05, abs(entry_fill - float(pos.get("initial_stop", stop_v))) * 0.25)
        reason = "manual_ig"
        if tgt_v is not None and abs(float(exit_fill) - tgt_v) <= tol:
            reason = "target"
        elif abs(float(exit_fill) - stop_v) <= tol:
            reason = "stop"
        elif pnl_eur is not None:
            reason = "target" if pnl_eur > 0 else "stop"

        if pnl_eur is None:
            dir_sgn = 1 if str(pos.get("direction")).upper() == "LONG" else -1
            eur_u = eur_per_price_unit(market, fx_to_eur_override=fx_to_eur_override)
            pnl_eur = round(dir_sgn * (float(exit_fill) - entry_fill) * sz * eur_u, 2)

        return {"exit_fill": float(exit_fill), "pnl_eur": round(float(pnl_eur), 2), "reason": reason}

    def reconcile(self, engine, now_ms: int, fx_rates: dict[str, float] = None) -> tuple[bool, list[dict]]:
        """
        Riconciliazione bidirezionale con IG:
        1) Verifica fill dei Working Orders OCO pendenti e cancella subito il lato opposto su IG.
        2) Rileva posizioni chiuse lato server (SL/TP/manuale) e aggiorna storico/daily_limit/marchi.
        3) Adotta eventuali posizioni/ordini OS_* orfani al riavvio.
        """
        state = engine.state
        cfg = engine.config
        market_map = {m["epic"]: m for m in cfg.get("markets", [])}
        quotes = state.get("quotes") or {}
        has_active = bool((state.get("working_orders") or {}) or (state.get("positions") or {}))
        now_s = time.time()
        min_gap = 2.0 if self._force_reconcile else (8.0 if has_active else 45.0)
        if (now_s - self._last_reconcile_s) < min_gap:
            return False, []

        self._force_reconcile = False
        self._last_reconcile_s = now_s

        ig_positions = self.list_positions()
        ig_wos = self.list_working_orders()
        if ig_positions is None or ig_wos is None:
            return False, []

        journal_events: list[dict] = []
        mutated = False

        pos_by_id = {
            str((p.get("position") or {}).get("dealId", "")).strip(): p
            for p in ig_positions
            if (p.get("position") or {}).get("dealId")
        }
        wo_by_id = {
            str((w.get("workingOrderData") or {}).get("dealId", "")).strip(): w
            for w in ig_wos
            if (w.get("workingOrderData") or {}).get("dealId")
        }

        tracked_os_deals = get_tutti_deal_oneshot_account(self.conto_dir)
        tracked_os_orders = get_tutti_ordini_oneshot_account(self.conto_dir)

        # 1. Rileva fill/scomparsa Working Orders OCO e apertura posizioni su IG
        wo_map = state.get("working_orders") or {}
        epics_with_wo = sorted({str(o.get("epic")) for o in wo_map.values() if isinstance(o, dict) and o.get("epic")})
        for ep in epics_with_wo:
            mkt = market_map.get(ep)
            ep_wos = [(k, v) for k, v in list(wo_map.items()) if isinstance(v, dict) and v.get("epic") == ep]
            if not ep_wos:
                continue

            # Cerca eventuale nuova posizione IG riconducibile a questo epic/ordine OneShot
            matched_pos = None
            matched_wo = None
            for k, w in ep_wos:
                w_ref = str(w.get("deal_reference") or "").strip()
                w_dir_ig = "BUY" if str(w.get("direction")).upper() == "LONG" else "SELL"
                for d_id, ig_p in pos_by_id.items():
                    p_obj = ig_p.get("position") or {}
                    m_obj = ig_p.get("market") or {}
                    if m_obj.get("epic") != ep:
                        continue
                    already_tracked_elsewhere = any(
                        str((sp or {}).get("deal_id") or "") == d_id for sp in (state.get("positions") or {}).values()
                    )
                    if already_tracked_elsewhere:
                        continue
                    p_ref = str(p_obj.get("dealReference") or "").strip()
                    if (w_ref and p_ref == w_ref) or p_ref.startswith("OS_") or (d_id in tracked_os_deals):
                        if p_obj.get("direction") == w_dir_ig:
                            matched_pos = ig_p
                            matched_wo = (k, w)
                            break
                    elif (
                        p_obj.get("direction") == w_dir_ig
                        and abs(float(p_obj.get("size", 0) or 0) - float(w.get("size", 0) or 0)) < 0.001
                        and str(w.get("deal_id") or "") not in wo_by_id
                    ):
                        matched_pos = ig_p
                        matched_wo = (k, w)
                        break
                if matched_pos:
                    break

            if matched_pos and matched_wo and mkt:
                mutated = True
                m_key, m_ord = matched_wo
                p_obj = matched_pos["position"]
                d_id = str(p_obj["dealId"]).strip()
                fill_px = float(p_obj.get("level") or m_ord["boundary"])
                real_sz = float(p_obj.get("size") or m_ord["size"])
                stop_px = float(p_obj["stopLevel"]) if p_obj.get("stopLevel") is not None else float(m_ord["stop"])
                tgt_px = float(p_obj["limitLevel"]) if p_obj.get("limitLevel") is not None else m_ord.get("target")

                # Cancella immediatamente tutti gli ordini OCO residui su IG per questo epic
                for ok, ov in ep_wos:
                    wo_map.pop(ok, None)
                    ov_id = str(ov.get("deal_id") or "").strip()
                    if ok != m_key:
                        if ov_id in wo_by_id or ov.get("ig_live"):
                            self.cancel_working_order(ov_id, epic=ep, reason="oco_opposite_filled")
                        journal_events.append({
                            "kind": "order_cancelled",
                            "ts": now_ms,
                            "epic": ep,
                            "name": ov.get("name"),
                            "direction": ov.get("direction"),
                            "boundary": ov.get("boundary"),
                            "deal_id": ov_id,
                            "reason": "oco_opposite_filled",
                        })
                    else:
                        rimuovi_ordine_oneshot(self.conto_dir, ep, ov_id, "filled_into_position")

                registra_deal_oneshot(self.conto_dir, ep, d_id, f"{mkt['name']} {m_ord['direction']}")
                rng = (state.get("ranges") or {}).get(ep)
                if rng:
                    rng["status"] = "done"

                if ep not in (state.get("positions") or {}):
                    engine._open_position(
                        market=mkt,
                        direction=m_ord["direction"],
                        size=real_sz,
                        entry_ts=now_ms,
                        entry_fill=fill_px,
                        stop_price=stop_px,
                        target_price=tgt_px,
                        range_pct=float(m_ord.get("range_pct", 0.0) or 0.0),
                        notional_eur=float(m_ord.get("notional_eur", 0.0) or 0.0),
                        risk_eur=float(m_ord.get("risk_eur", 0.0) or 0.0),
                        journal_events=journal_events,
                        extra={
                            "deal_id": d_id,
                            "deal_reference": str(p_obj.get("dealReference") or m_ord.get("deal_reference") or ""),
                            "ig_live": True,
                        },
                        margin_eur=float(m_ord.get("margin_eur", 0.0) or 0.0),
                    )
                    # Assicura che pos["position_id"] / pos["deal_id"] porti il dealId IG reale
                    new_p = state["positions"].get(ep)
                    if new_p:
                        new_p["deal_id"] = d_id
                        new_p["ig_live"] = True
                        new_p["deal_reference"] = str(p_obj.get("dealReference") or m_ord.get("deal_reference") or "")
                        if m_ord.get("strategy_mode"):
                            new_p["strategy_mode"] = m_ord["strategy_mode"]
            else:
                # Pulisci eventuali ordini pendenti scomparsi da IG senza apertura
                for k, w in ep_wos:
                    w_id = str(w.get("deal_id") or "").strip()
                    if w.get("ig_live") and w_id and w_id not in wo_by_id:
                        wo_map.pop(k, None)
                        rimuovi_ordine_oneshot(self.conto_dir, ep, w_id, "disappeared_from_ig")
                        journal_events.append({
                            "kind": "order_cancelled",
                            "ts": now_ms,
                            "epic": ep,
                            "name": w.get("name"),
                            "direction": w.get("direction"),
                            "boundary": w.get("boundary"),
                            "deal_id": w_id,
                            "reason": "missing_on_ig",
                        })
                        mutated = True

        # 2. Rileva posizioni OneShot chiuse lato IG (SL / TP / Manuale)
        for ep, pos in list((state.get("positions") or {}).items()):
            d_id = str(pos.get("deal_id") or pos.get("position_id") or "").strip()
            if not d_id or d_id.startswith("OS_"):
                continue
            ig_p = pos_by_id.get(d_id)
            if ig_p is not None:
                # Aggiorna eventuale stopLevel modificato su IG manualmente se presente
                srv_stop = (ig_p.get("position") or {}).get("stopLevel")
                if srv_stop is not None and abs(float(srv_stop) - float(pos.get("stop", 0))) > 1e-6:
                    pos["stop"] = float(srv_stop)
                    mutated = True
                continue

            mkt = market_map.get(ep)
            if not mkt:
                continue
            fx_ovr = (fx_rates or {}).get(str(mkt.get("currency") or "EUR").upper())
            closed_info = self.lookup_closed_deal(d_id, ep, mkt, pos, quotes=quotes, fx_to_eur_override=fx_ovr)
            engine._close_position(
                mkt,
                pos,
                now_ms,
                closed_info["exit_fill"],
                closed_info["reason"],
                journal_events,
                fx_to_eur_override=fx_ovr,
                pnl_eur_override=closed_info.get("pnl_eur"),
            )
            rimuovi_deal_oneshot(self.conto_dir, ep, d_id, f"reconciled_{closed_info['reason']}")
            mutated = True

        # 3. Adotta eventuali posizioni IG marchiate OneShot (OS_ o active_deals) mancanti nello stato locale (recovery post-crash)
        for d_id, ig_p in pos_by_id.items():
            p_obj = ig_p.get("position") or {}
            m_obj = ig_p.get("market") or {}
            ep = str(m_obj.get("epic") or "").strip()
            p_ref = str(p_obj.get("dealReference") or "").strip()
            if not (d_id in tracked_os_deals or p_ref.startswith("OS_")):
                continue
            if ep in (state.get("positions") or {}):
                continue
            mkt = market_map.get(ep)
            if not mkt:
                continue
            dir_os = "LONG" if p_obj.get("direction") == "BUY" else "SHORT"
            entry_px = float(p_obj.get("level") or 0.0)
            sz_v = float(p_obj.get("size") or 0.0)
            stop_px = float(p_obj["stopLevel"]) if p_obj.get("stopLevel") is not None else entry_px
            tgt_px = float(p_obj["limitLevel"]) if p_obj.get("limitLevel") is not None else None
            fx_ovr = (fx_rates or {}).get(str(mkt.get("currency") or "EUR").upper())
            notional_v = round(entry_px * sz_v * eur_per_price_unit(mkt, fx_to_eur_override=fx_ovr), 2)
            margin_v = round(notional_v * (float(mkt.get("margin_pct", 5.0) or 5.0) / 100.0), 2)
            risk_v = round(abs(entry_px - stop_px) * sz_v * eur_per_price_unit(mkt, fx_to_eur_override=fx_ovr), 2)
            registra_deal_oneshot(self.conto_dir, ep, d_id, "adopted_on_reconcile")
            engine._open_position(
                market=mkt,
                direction=dir_os,
                size=sz_v,
                entry_ts=now_ms,
                entry_fill=entry_px,
                stop_price=stop_px,
                target_price=tgt_px,
                range_pct=0.0,
                notional_eur=notional_v,
                risk_eur=risk_v,
                journal_events=journal_events,
                extra={"deal_id": d_id, "deal_reference": p_ref, "ig_live": True},
                margin_eur=margin_v,
            )
            adopted_p = state["positions"].get(ep)
            if adopted_p:
                adopted_p["deal_id"] = d_id
                adopted_p["ig_live"] = True
                adopted_p["deal_reference"] = p_ref
                dir_sgn_a = 1 if dir_os == "LONG" else -1
                if dir_sgn_a * (float(stop_px) - float(entry_px)) > 0:
                    adopted_p["overnight_be_active"] = True
                    adopted_p["trail_active"] = True
                created_raw = str(p_obj.get("createdDateUTC") or p_obj.get("createdDate") or "").strip()
                if created_raw:
                    try:
                        import datetime as _dt
                        from zoneinfo import ZoneInfo as _ZI
                        _tz_r = _ZI("Europe/Rome")
                        for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
                            try:
                                dt_c = _dt.datetime.strptime(created_raw[:19], fmt).replace(tzinfo=_dt.timezone.utc)
                                ts_c = int(dt_c.timestamp() * 1000)
                                adopted_p["entry_ts"] = ts_c
                                adopted_p["entry_day_key"] = dt_c.astimezone(_tz_r).strftime("%Y-%m-%d")
                                break
                            except Exception:
                                continue
                    except Exception:
                        pass
            mutated = True

        # 4. Cancella eventuali Working Orders IG marcati OneShot rimasti orfani se una posizione e' gia' aperta su quell'epic
        for w_id, ig_w in wo_by_id.items():
            wod = ig_w.get("workingOrderData") or {}
            m_obj = ig_w.get("marketData") or {}
            ep = str(m_obj.get("epic") or "").strip()
            w_ref = str(wod.get("dealReference") or "").strip()
            if not (w_id in tracked_os_orders or w_ref.startswith("OS_")):
                continue
            tracked_here = any(str((v or {}).get("deal_id") or "") == w_id for v in wo_map.values())
            if ep in (state.get("positions") or {}) or not tracked_here:
                self.cancel_working_order(w_id, epic=ep, reason="orphan_cleanup")
                mutated = True

        return mutated, journal_events
