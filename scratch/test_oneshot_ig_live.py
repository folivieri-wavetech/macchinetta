import datetime
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from Motore_OneShot import OneShotRunner
from macchinetta_oneshot import (
    HOUR_MS,
    OneShotEngine,
    OneShotIgLiveBroker,
    get_default_oneshot_config,
    resolve_oneshot_execution_mode,
    salva_oneshot_state,
)
from oneshot_deals_manager import (
    get_tutti_deal_oneshot_account,
    get_tutti_ordini_oneshot_account,
    is_deal_oneshot,
    is_ordine_oneshot,
    registra_deal_oneshot,
    registra_ordine_oneshot,
)


def _ts_rome(year: int, month: int, day: int, hour: int, minute: int = 0, sec: int = 0) -> int:
    try:
        from zoneinfo import ZoneInfo

        tz = ZoneInfo("Europe/Rome")
    except Exception:
        tz = datetime.timezone(datetime.timedelta(hours=1))
    return int(datetime.datetime(year, month, day, hour, minute, sec, tzinfo=tz).timestamp() * 1000)


class _FakeResp:
    def __init__(self, status_code: int, payload=None, text: str = ""):
        self.status_code = status_code
        self._payload = payload
        self.text = text if text else json.dumps(payload or {})

    def json(self):
        return self._payload


class _MockIgServer:
    def __init__(self):
        self.available_eur = 12000.0
        self.positions = []
        self.working_orders = []
        self.transactions = []
        self.confirms = {}
        self.calls = []
        self.wo_post_behaviors = []
        self.stop_update_ok = True
        self._seq = 100

    def request(self, metodo: str, url: str, headers: dict, payload=None, timeout=10, logger_func=None):
        self.calls.append((metodo.upper(), url, headers.get("_method"), payload))
        m = metodo.upper()
        path = url.split("/gateway/deal", 1)[-1]

        if m == "GET" and path == "/accounts":
            return _FakeResp(200, {"accounts": [{"accountId": "TESTACC", "balance": {"available": self.available_eur, "balance": 15000.0}}]})

        if m == "GET" and path == "/positions":
            return _FakeResp(200, {"positions": list(self.positions)})

        if m == "GET" and path == "/workingorders":
            return _FakeResp(200, {"workingOrders": list(self.working_orders)})

        if m == "GET" and path.startswith("/confirms/"):
            ref = path.split("/confirms/", 1)[1]
            data = self.confirms.get(ref)
            if data is None:
                return _FakeResp(404, {"errorCode": "error.confirms.not-found"})
            return _FakeResp(200, data)

        if m == "GET" and path.startswith("/history/transactions"):
            return _FakeResp(200, {"transactions": list(self.transactions)})

        if m == "POST" and path == "/workingorders/otc":
            ref = str((payload or {}).get("dealReference") or f"OS_{self._seq}")
            beh = self.wo_post_behaviors.pop(0) if self.wo_post_behaviors else "ACCEPT"
            if beh == "HTTP_400":
                return _FakeResp(400, {"errorCode": "error.invalid"}, text="ATTACHED_ORDER_LEVEL_ERROR")
            if beh == "REJECT_CONFIRM":
                self.confirms[ref] = {"dealStatus": "REJECTED", "reason": "ATTACHED_ORDER_LEVEL_ERROR"}
                return _FakeResp(200, {"dealReference": ref})
            self._seq += 1
            wo_id = f"DI_WO_{self._seq}"
            self.working_orders.append({
                "marketData": {"epic": payload["epic"]},
                "workingOrderData": {
                    "dealId": wo_id,
                    "dealReference": ref,
                    "direction": payload["direction"],
                    "orderSize": float(payload["size"]),
                    "orderLevel": float(payload["level"]),
                    "stopLevel": float(payload["stopLevel"]),
                    **({"limitLevel": float(payload["limitLevel"])} if payload.get("limitLevel") is not None else {}),
                },
            })
            self.confirms[ref] = {"dealStatus": "ACCEPTED", "dealId": wo_id}
            return _FakeResp(200, {"dealReference": ref})

        if m == "DELETE" and path.startswith("/workingorders/otc/"):
            d_id = path.split("/workingorders/otc/", 1)[1]
            self.working_orders = [w for w in self.working_orders if w["workingOrderData"]["dealId"] != d_id]
            return _FakeResp(200, {"dealReference": f"DEL_{d_id}"})

        if m == "PUT" and path.startswith("/positions/otc/"):
            d_id = path.split("/positions/otc/", 1)[1]
            self._seq += 1
            ref = f"TR_{self._seq}"
            if not self.stop_update_ok:
                self.confirms[ref] = {"dealStatus": "REJECTED", "reason": "STOP_DISTANCE"}
                return _FakeResp(200, {"dealReference": ref})
            for p in self.positions:
                if p["position"]["dealId"] == d_id:
                    if payload.get("stopLevel") is not None:
                        p["position"]["stopLevel"] = float(payload["stopLevel"])
                    if payload.get("limitLevel") is not None:
                        p["position"]["limitLevel"] = float(payload["limitLevel"])
            self.confirms[ref] = {"dealStatus": "ACCEPTED", "dealId": d_id}
            return _FakeResp(200, {"dealReference": ref})

        if m == "POST" and path == "/positions/otc" and headers.get("_method") == "DELETE":
            d_id = payload["dealId"]
            self.positions = [p for p in self.positions if p["position"]["dealId"] != d_id]
            self._seq += 1
            ref = f"CLS_{self._seq}"
            self.confirms[ref] = {"dealStatus": "ACCEPTED", "dealId": d_id, "level": 26445.0, "profit": 95.50}
            return _FakeResp(200, {"dealReference": ref})

        return _FakeResp(404, {})


class TestOneShotIgLiveIntegration(unittest.TestCase):
    def setUp(self):
        self.ntfy_calls = []
        patcher = patch(
            "Motore_OneShot._invia_notifica_ntfy",
            side_effect=lambda topic, *a, **kw: self.ntfy_calls.append((topic, a, kw)),
        )
        self._ntfy_patcher = patcher
        patcher.start()
        self.addCleanup(patcher.stop)

    def _setup_tmp_account(self, folder_suffix: str = "DEMO"):
        base_tmp = tempfile.mkdtemp()
        acc_dir = os.path.join(base_tmp, f"TEST_{folder_suffix}")
        os.makedirs(acc_dir, exist_ok=True)
        with open(os.path.join(acc_dir, ".env"), "w", encoding="utf-8") as f:
            topic = "UNIT_TEST_REALE_PRIVATE" if folder_suffix == "REALE" else "UNIT_TEST_DEMO_ALERT"
            f.write(f"IG_API_KEY=testkey\nIG_ACCOUNT_ID=TESTACC\nNTFY_TOPIC={topic}\n")
        with open(os.path.join(acc_dir, "token_ig.json"), "w", encoding="utf-8") as f:
            json.dump({"CST": "cst123", "X-SECURITY-TOKEN": "xst123", "accountId": "TESTACC"}, f)
        return acc_dir

    def test_mode_resolution_demo_vs_reale_vs_ombra(self):
        cfg = get_default_oneshot_config()
        self.assertEqual(resolve_oneshot_execution_mode(cfg, "DANY_DEMO"), "DEMO_IG")
        self.assertEqual(resolve_oneshot_execution_mode(cfg, "TEST_REALE"), "REALE_IG")
        cfg_om = dict(cfg, execution_mode="OMBRA_SIM")
        self.assertEqual(resolve_oneshot_execution_mode(cfg_om, "TEST_REALE"), "OMBRA_SIM")

    def test_full_ig_live_lifecycle_3retry_oco_trailing_and_server_close(self):
        acc_dir = self._setup_tmp_account("DEMO")
        srv = _MockIgServer()
        # 1a direzione (LONG) rifiutata 3 volte su IG -> SKIP; 2a direzione (SHORT) fallisce 1 volta poi passa al 2o tentativo
        srv.wo_post_behaviors = ["REJECT_CONFIRM", "HTTP_400", "REJECT_CONFIRM", "REJECT_CONFIRM", "ACCEPT"]

        cfg = get_default_oneshot_config()
        cfg["enabled"] = True
        cfg["execution_mode"] = "LIVE_IG"
        salva_oneshot_state(acc_dir, {"config": cfg}, bump_ui_seq=False)

        with patch("macchinetta_oneshot.ig_live.time.sleep", return_value=None):
            broker = OneShotIgLiveBroker(conto_dir=acc_dir, request_fn=srv.request)
            runner = OneShotRunner(conto_dir=acc_dir, enable_network=True, ig_broker=broker)
            runner.state["config"] = cfg
            runner.engine = OneShotEngine(runner.state, cfg, ig_executor=broker)

            dax_ep = "IX.D.DAX.IFMM.IP"
            b1_start = _ts_rome(2027, 1, 4, 7, 0, 0)
            b1_end = _ts_rome(2027, 1, 4, 9, 0, 0)
            mkt_map = {m["epic"]: m for m in cfg["markets"] if m.get("enabled")}

            runner._process_closed_bar(dax_ep, {"ts": b1_start, "open": 26350.0, "high": 26410.0, "low": 26310.0, "close": 26390.0}, b1_start + HOUR_MS + 100, set(), {"EUR": 1.0}, mkt_map)
            runner._process_closed_bar(dax_ep, {"ts": b1_start + HOUR_MS, "open": 26390.0, "high": 26420.0, "low": 26300.0, "close": 26400.0}, b1_end + 1000, set(), {"EUR": 1.0}, mkt_map)

            # Verifica: 5 POST /workingorders/otc (3 LONG falliti + 2 SHORT riuscito), 1 ordine attivo e registrato
            wo_posts = [c for c in srv.calls if c[0] == "POST" and c[1].endswith("/workingorders/otc")]
            self.assertEqual(len(wo_posts), 5)
            self.assertTrue(all(c[3]["forceOpen"] is True for c in wo_posts))
            self.assertTrue(all(str(c[3]["dealReference"]).startswith("OS_") for c in wo_posts))
            self.assertEqual(len(runner.state["working_orders"]), 1)
            wo_short = runner.state["working_orders"][f"{dax_ep}:SHORT"]
            self.assertTrue(wo_short["ig_live"])
            self.assertIn(wo_short["deal_id"], get_tutti_ordini_oneshot_account(acc_dir))

            # Simula fill su IG: working order sparisce da IG e appare posizione aperta IG con OS_ dealReference
            srv.working_orders.clear()
            pos_deal_id = "DI_POS_991"
            srv.positions.append({
                "market": {"epic": dax_ep},
                "position": {
                    "dealId": pos_deal_id,
                    "dealReference": wo_short["deal_reference"],
                    "direction": "SELL",
                    "size": wo_short["size"],
                    "level": 26299.0,
                    "stopLevel": wo_short["stop"],
                    "limitLevel": wo_short["target"],
                },
            })
            broker._last_reconcile_s = 0.0
            mut, rec_evs = broker.reconcile(runner.engine, b1_end + 120_000, {"EUR": 1.0})
            self.assertTrue(mut)
            self.assertTrue(any(e["kind"] == "open" for e in rec_evs))
            self.assertIn(dax_ep, runner.state["positions"])
            self.assertEqual(runner.state["positions"][dax_ep]["deal_id"], pos_deal_id)
            self.assertTrue(is_deal_oneshot(acc_dir, pos_deal_id, dax_ep))
            self.assertNotIn(wo_short["deal_id"], get_tutti_ordini_oneshot_account(acc_dir))

            # Verifica live_mfe tracciato in LIVE_IG senza simulare chiusure locali, poi TRAIL_0.5 H1 con PUT IG
            runner.engine.on_live_tick(dax_ep, 26220.0, 26221.0, b1_end + 600_000)
            h1_evs = runner.engine.on_h1_trailing_close(
                dax_ep,
                {"ts": b1_end, "open": 26299.0, "high": 26305.0, "low": 26220.0, "close": 26230.0},
                b1_end + HOUR_MS + 1000,
                bid_live=26230.0,
                offer_live=26231.0,
            )
            self.assertTrue(any(e["kind"] == "trail_update" for e in h1_evs))
            put_calls = [c for c in srv.calls if c[0] == "PUT" and f"/positions/otc/{pos_deal_id}" in c[1]]
            self.assertEqual(len(put_calls), 1)
            # Controllo critico: limitLevel preservato insieme a stopLevel!
            self.assertIn("limitLevel", put_calls[0][3])
            self.assertIn("stopLevel", put_calls[0][3])

            # Verifica chiusura lato IG in STOP -> reconcile legge /history/transactions, sblocca active_deals e applica max_losses_day
            srv.positions.clear()
            srv.transactions.append({
                "transactionType": "DEAL",
                "reference": pos_deal_id,
                "openLevel": "26299.0",
                "closeLevel": str(runner.state["positions"][dax_ep]["stop"]),
                "size": f"-{wo_short['size']}",
                "profitAndLoss": "€-115.20",
                "currency": "EUR",
            })
            broker._last_reconcile_s = 0.0
            mut2, cls_evs = broker.reconcile(runner.engine, b1_end + HOUR_MS + 120_000, {"EUR": 1.0})
            self.assertTrue(mut2)
            self.assertTrue(any(e["kind"] == "close" for e in cls_evs))
            self.assertFalse(is_deal_oneshot(acc_dir, pos_deal_id, dax_ep))
            self.assertAlmostEqual(runner.state["realised_pnl_eur"], -115.20, places=2)
            self.assertEqual(runner.state["day"]["losses_by_epic"].get(dax_ep), 1)

    def test_margin_guard_and_oco_opposite_cancellation(self):
        acc_dir = self._setup_tmp_account("REALE")
        srv = _MockIgServer()
        cfg = get_default_oneshot_config()
        cfg["enabled"] = True
        cfg["execution_mode"] = "LIVE_IG"

        # Verifica insufficient available margin blocca prima di inviare a IG
        srv.available_eur = 50.0
        with patch("macchinetta_oneshot.ig_live.time.sleep", return_value=None):
            broker = OneShotIgLiveBroker(conto_dir=acc_dir, request_fn=srv.request)
            st = {"config": cfg, "capital_eur": 15000.0, "realised_pnl_eur": 0.0, "peak_equity_eur": 15000.0, "day": {"key": "2027-01-04", "pnl_eur": 0.0, "losses_by_epic": {}}, "ranges": {}, "working_orders": {}, "positions": {}, "closed": [], "counters": {"skipped": 0, "orders_placed": 0, "ranges": 0, "triggers": 0, "trades": 0, "cycles": 0, "errors": 0}}
            eng = OneShotEngine(st, cfg, ig_executor=broker)
            gold_ep = "CS.D.CFEGOLD.CEB.IP"
            b1_start = _ts_rome(2027, 1, 4, 0, 0, 0)
            evs_skip = eng.on_hour_bar_closed(gold_ep, {"ts": b1_start, "open": 3560.0, "high": 3580.0, "low": 3550.0, "close": 3570.0, "tf_hours": 2}, b1_start + 2 * HOUR_MS + 1000)
            self.assertTrue(any(e.get("reason", "").startswith("ig_margin_insufficient") for e in evs_skip if e["kind"] == "skip"))
            self.assertFalse(any(c[0] == "POST" for c in srv.calls))

            # Ripristina margine -> piazza entrambi OCO, poi uno scatta e cancella immediatamente l'opposto su IG
            srv.available_eur = 12000.0
            srv.positions.clear()
            st["last_processed_ts"] = {}
            eng.on_hour_bar_closed(gold_ep, {"ts": b1_start + 4 * HOUR_MS, "open": 3560.0, "high": 3580.0, "low": 3550.0, "close": 3570.0, "tf_hours": 2}, b1_start + 6 * HOUR_MS + 1000)
            # Imposta manualmente barra in finestra valida 00:00 via nuovo giorno o range diretto
            st["last_processed_ts"] = {}
            st["ranges"] = {}
            eng.on_hour_bar_closed(gold_ep, {"ts": b1_start, "open": 3560.0, "high": 3580.0, "low": 3550.0, "close": 3570.0, "tf_hours": 2}, b1_start + 2 * HOUR_MS + 1000)
            self.assertIn(f"{gold_ep}:LONG", st["working_orders"])
            self.assertIn(f"{gold_ep}:SHORT", st["working_orders"])
            wo_long = st["working_orders"][f"{gold_ep}:LONG"]
            wo_short = st["working_orders"][f"{gold_ep}:SHORT"]

            # Simula entrata LONG -> reconcile deve cancellare SHORT su IG
            srv.working_orders = [w for w in srv.working_orders if w["workingOrderData"]["dealId"] != wo_long["deal_id"]]
            srv.positions.append({
                "market": {"epic": gold_ep},
                "position": {
                    "dealId": "DI_GOLD_LONG_1",
                    "dealReference": wo_long["deal_reference"],
                    "direction": "BUY",
                    "size": wo_long["size"],
                    "level": 3580.5,
                    "stopLevel": wo_long["stop"],
                    "limitLevel": wo_long["target"],
                },
            })
            broker._last_reconcile_s = 0.0
            mut, _ = broker.reconcile(eng, b1_start + 2 * HOUR_MS + 10_000, {"USD": 0.94})
            self.assertTrue(mut)
            self.assertEqual(len(srv.working_orders), 0)
            self.assertFalse(is_ordine_oneshot(acc_dir, wo_short["deal_id"], gold_ep))
            self.assertTrue(is_deal_oneshot(acc_dir, "DI_GOLD_LONG_1", gold_ep))

            # Chiusura EOD reale -> POST /positions/otc _method=DELETE
            eod_ts = _ts_rome(2027, 1, 4, 22, 0, 5)
            evs_eod = eng.on_live_tick(gold_ep, 3595.0, 3596.0, eod_ts, fx_to_eur_override=0.94)
            self.assertTrue(any(e["kind"] == "close" for e in evs_eod))
            del_pos_calls = [c for c in srv.calls if c[0] == "POST" and c[1].endswith("/positions/otc") and c[2] == "DELETE"]
            self.assertEqual(len(del_pos_calls), 1)
            self.assertEqual(len(st["positions"]), 0)
            self.assertFalse(is_deal_oneshot(acc_dir, "DI_GOLD_LONG_1", gold_ep))

    def test_cross_strategy_isolation_and_ntfy_channels(self):
        # 1. Protezione working orders OCO per Motore Range (checklist 3.4) e riconoscimento ruolo in Dashboard (checklist 3.3)
        from oneshot_deals_manager import filtra_ordini_esclusi_oneshot, registra_ordine_oneshot as reg_ord
        from Dashboard import calcola_ruolo_posizione

        tmp_acc = self._setup_tmp_account("REALE")
        reg_ord(tmp_acc, "CS.D.EURUSD.CEBM.IP", "WO_ONESHOT_1", "test")
        registra_deal_oneshot(tmp_acc, "IX.D.DAX.IFMM.IP", "DEAL_ONESHOT_1", "test")

        orders = [
            {"marketData": {"epic": "CS.D.EURUSD.CEBM.IP"}, "workingOrderData": {"dealId": "WO_ONESHOT_1", "dealReference": "RNG_BAD"}},
            {"marketData": {"epic": "CS.D.EURUSD.CEBM.IP"}, "workingOrderData": {"dealId": "WO_OS_REF_ONLY", "dealReference": "OS_AAA"}},
            {"marketData": {"epic": "CS.D.EURUSD.CEBM.IP"}, "workingOrderData": {"dealId": "WO_RANGE_1", "dealReference": "RNG_BBB"}},
        ]
        filtered = filtra_ordini_esclusi_oneshot(orders, account_dir=tmp_acc, epic="CS.D.EURUSD.CEBM.IP")
        self.assertEqual([o["workingOrderData"]["dealId"] for o in filtered], ["WO_RANGE_1"])

        role_html = calcola_ruolo_posizione("DAX 40", "BUY", 0.8, {"timeframe_hours": 2}, {"dealId": "DEAL_ONESHOT_1"}, conto=tmp_acc)
        self.assertIn("OneShot", role_html)
        self.assertIn("[H2]", role_html)

        # 2. Canale NTFY separato su conto _REALE rispetto ai conti Demo (sempre mockato, zero invii reali)
        self.ntfy_calls.clear()
        runner_reale = OneShotRunner(conto_dir=tmp_acc, enable_network=True, ig_broker=OneShotIgLiveBroker(conto_dir=tmp_acc))
        cfg_r = get_default_oneshot_config()
        cfg_r["execution_mode"] = "LIVE_IG"
        runner_reale.state["config"] = cfg_r
        runner_reale.engine = OneShotEngine(runner_reale.state, cfg_r, ig_executor=runner_reale.ig_broker)
        runner_reale._notify_live_event({"kind": "open", "epic": "IX.D.DAX.IFMM.IP", "direction": "LONG", "size": 0.8, "entry_fill": 26400.0, "stop": 26350.0, "target": 26500.0}, "DAX 40", {"IX.D.DAX.IFMM.IP": {"decimali": 1}})
        self.assertEqual([t[0] for t in self.ntfy_calls], ["UNIT_TEST_REALE_PRIVATE"])

    def test_orphan_adoption_on_restart_and_dashboard_pfoglio_context(self):
        from Dashboard import _get_oneshot_pfoglio_context

        acc_dir = self._setup_tmp_account("DEMO")
        srv = _MockIgServer()
        cfg = get_default_oneshot_config()
        cfg["enabled"] = True
        cfg["execution_mode"] = "LIVE_IG"
        us_ep = "IX.D.SPTRD.IEB.IP"

        # Simula riavvio pod: IG ha una posizione aperta OS_ e un WO orfano sullo stesso epic, stato locale vuoto
        srv.positions.append({
            "market": {"epic": us_ep},
            "position": {
                "dealId": "DI_US_ORPHAN",
                "dealReference": "OS_ORPHAN_REF",
                "direction": "BUY",
                "size": 4.0,
                "level": 7280.0,
                "stopLevel": 7265.0,
                "limitLevel": 7310.0,
            },
        })
        srv.working_orders.append({
            "marketData": {"epic": us_ep},
            "workingOrderData": {
                "dealId": "DI_WO_STALE",
                "dealReference": "OS_STALE_WO",
                "direction": "SELL",
                "orderSize": 4.0,
                "orderLevel": 7250.0,
            },
        })

        with patch("macchinetta_oneshot.ig_live.time.sleep", return_value=None):
            broker = OneShotIgLiveBroker(conto_dir=acc_dir, request_fn=srv.request)
            st = {"config": cfg, "capital_eur": 15000.0, "realised_pnl_eur": 0.0, "peak_equity_eur": 15000.0, "day": {"key": "2027-01-04", "pnl_eur": 0.0, "losses_by_epic": {}}, "ranges": {}, "working_orders": {}, "positions": {}, "closed": [], "counters": {"skipped": 0, "orders_placed": 0, "ranges": 0, "triggers": 0, "trades": 0, "cycles": 0, "errors": 0}}
            eng = OneShotEngine(st, cfg, ig_executor=broker)
            mut, evs = broker.reconcile(eng, _ts_rome(2027, 1, 4, 15, 5, 0), {"USD": 0.94})
            self.assertTrue(mut)
            self.assertIn(us_ep, st["positions"])
            self.assertEqual(st["positions"][us_ep]["deal_id"], "DI_US_ORPHAN")
            self.assertTrue(is_deal_oneshot(acc_dir, "DI_US_ORPHAN", us_ep))
            self.assertEqual(len(srv.working_orders), 0)
            self.assertTrue(any(e["kind"] == "open" for e in evs))

        salva_oneshot_state(acc_dir, {**st, "quotes": {us_ep: {"bid": 7285.0, "ask": 7286.0}}}, bump_ui_seq=False)
        os_cfg_map, os_quotes, os_deals, _ = _get_oneshot_pfoglio_context(acc_dir)
        self.assertIn(us_ep, os_cfg_map)
        self.assertEqual(os_cfg_map[us_ep]["name"], "US 500 Cash (1 USD)")
        self.assertIn("US 500 Cash (1 USD)", os_quotes)
        self.assertIn("DI_US_ORPHAN", os_deals)


if __name__ == "__main__":
    unittest.main()
