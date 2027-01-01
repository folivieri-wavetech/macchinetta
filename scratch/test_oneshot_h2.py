import datetime
import json
import os
import sys
import tempfile
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from Motore_OneShot import OneShotRunner, is_market_paused_oneshot, is_rollover_oneshot, is_weekend_oneshot
from macchinetta_oneshot import (
    aggregate_candles_to_timeframe,
    carica_candele_backtest_oneshot,
    carica_candele_oneshot,
    carica_oneshot_state,
    get_default_oneshot_config,
    is_hourly_range_hour,
    run_backtest_oneshot,
    salva_oneshot_state,
)


def _ts_rome(year, month, day, hour, minute=0, second=0):
    from zoneinfo import ZoneInfo

    dt = datetime.datetime(year, month, day, hour, minute, second, tzinfo=ZoneInfo("Europe/Rome"))
    return int(dt.timestamp() * 1000)


class TestOneShotH2(unittest.TestCase):
    def test_h2_range_hours_and_alignment(self):
        cfg = get_default_oneshot_config()
        by_name = {m["name"]: m for m in cfg["markets"]}

        dax = by_name["DAX 40"]
        gold = by_name["Spot Gold"]
        us5 = by_name["US 500 Cash"]

        self.assertEqual([h for h in range(24) if is_hourly_range_hour(dax, h)], [7, 9, 11, 13, 15])
        self.assertEqual([h for h in range(24) if is_hourly_range_hour(gold, h)], [0, 2, 4, 6, 8, 10, 12, 14, 16, 18])
        self.assertEqual([h for h in range(24) if is_hourly_range_hour(us5, h)], [13, 15, 17])

    def test_h2_live_assembly_restart_recovery_trailing_and_eod(self):
        cfg = get_default_oneshot_config()
        cfg["enabled"] = True
        dax_ep = "IX.D.DAX.IFMM.IP"

        with tempfile.TemporaryDirectory() as tmp:
            salva_oneshot_state(tmp, {"mode": "OMBRA_SIM", "config": cfg}, bump_ui_seq=False)
            with open(os.path.join(tmp, "stato_sistema.json"), "w", encoding="utf-8") as f:
                json.dump({"prezzi_live": {"EUR/USD": 1.0638}, "prezzi_bid_ask": {}, "posizioni_totali": []}, f)

            runner1 = OneShotRunner(conto_dir=tmp, enable_network=False)
            t_07 = _ts_rome(2026, 12, 29, 7, 0)
            runner1._stream_queue.append(("candle", dax_ep, 26300.0, 26350.0, 26290.0, 26340.0, True, t_07))
            runner1._stream_queue.append(("quote", dax_ep, 26340.0, 26342.0, _ts_rome(2026, 12, 29, 8, 0, 2)))
            runner1.step_cycle(_ts_rome(2026, 12, 29, 8, 0, 2))
            self.assertEqual(runner1.state["working_orders"], {})
            self.assertEqual(len(carica_candele_oneshot(tmp, "DAX 40", "HOUR")), 1)

            # Simula riavvio pod tra le 08:00 e le 09:00: nuovo runner recupera la 07:00 da disco
            runner2 = OneShotRunner(conto_dir=tmp, enable_network=False)
            t_08 = _ts_rome(2026, 12, 29, 8, 0)
            runner2._stream_queue.append(("candle", dax_ep, 26340.0, 26410.0, 26330.0, 26380.0, True, t_08))
            runner2._stream_queue.append(("quote", dax_ep, 26378.0, 26380.0, _ts_rome(2026, 12, 29, 9, 0, 3)))
            runner2.step_cycle(_ts_rome(2026, 12, 29, 9, 0, 3))

            self.assertEqual(len(runner2.state["working_orders"]), 2)
            rng = runner2.state["ranges"][dax_ep]
            self.assertEqual(rng["high"], 26410.0)
            self.assertEqual(rng["low"], 26290.0)
            self.assertEqual(rng["tf_hours"], 2)
            self.assertEqual(rng["expires_at"], _ts_rome(2026, 12, 29, 11, 0))

            # Breakout LONG alle 09:20 @ 26410.0 (stop dist = 60 -> SL 26350, TP 26530)
            runner2._stream_queue.append(("quote", dax_ep, 26409.0, 26411.0, _ts_rome(2026, 12, 29, 9, 20)))
            runner2.step_cycle(_ts_rome(2026, 12, 29, 9, 20))
            self.assertIn(dax_ep, runner2.state["positions"])
            pos = runner2.state["positions"][dax_ep]
            self.assertAlmostEqual(pos["stop"], 26350.0, places=2)

            # Fine H1 delle 09:00 (alle 10:00) SENZA tick >= +0.5R e con close solo +15: anche se bar.high=26470 (pre-entry), NON deve scattare trailing falso
            runner2._stream_queue.append(("quote", dax_ep, 26425.0, 26427.0, _ts_rome(2026, 12, 29, 9, 55)))
            runner2._stream_queue.append(("candle", dax_ep, 26400.0, 26470.0, 26395.0, 26425.0, True, _ts_rome(2026, 12, 29, 9, 0)))
            runner2.step_cycle(_ts_rome(2026, 12, 29, 10, 0, 2))
            self.assertFalse(runner2.state["positions"][dax_ep]["trail_active"])

            # Nella H1 10-11 (dopo l'ingresso) tocca +85 punti (26495) -> alla chiusura H1 delle 11:00 scatta subito TRAIL_0.5 -> SL = 26410 + 85 - 30 = 26465
            runner2._stream_queue.append(("candle", dax_ep, 26425.0, 26495.0, 26420.0, 26485.0, True, _ts_rome(2026, 12, 29, 10, 0)))
            runner2._stream_queue.append(("quote", dax_ep, 26484.0, 26486.0, _ts_rome(2026, 12, 29, 11, 0, 2)))
            runner2.step_cycle(_ts_rome(2026, 12, 29, 11, 0, 2))
            self.assertTrue(runner2.state["positions"][dax_ep]["trail_active"])
            self.assertAlmostEqual(runner2.state["positions"][dax_ep]["stop"], 26410.0 + 85.0 - 30.0, places=2)

            # Alle 17:00 DAX 07-19 resta ancora aperto; chiusura EOD alle 19:00:01
            runner2._stream_queue.append(("quote", dax_ep, 26490.0, 26492.0, _ts_rome(2026, 12, 29, 17, 0, 1)))
            runner2.step_cycle(_ts_rome(2026, 12, 29, 17, 0, 1))
            self.assertIn(dax_ep, runner2.state["positions"])

            runner2._stream_queue.append(("quote", dax_ep, 26490.0, 26492.0, _ts_rome(2026, 12, 29, 19, 0, 1)))
            runner2.step_cycle(_ts_rome(2026, 12, 29, 19, 0, 1))
            self.assertEqual(runner2.state["positions"], {})
            self.assertEqual(len(runner2.state["closed"]), 1)
            self.assertEqual(runner2.state["closed"][0]["exit_reason"], "time")

            # Verifica inoltre attivazione TS GIA' alla chiusura della 1a candela H1 se live_mfe >= +0.5R post-entry
            runner3 = OneShotRunner(conto_dir=tmp, enable_network=False)
            runner3.state["positions"][dax_ep] = {
                "epic": dax_ep,
                "name": "DAX 40",
                "direction": "LONG",
                "size": 2.0,
                "mode": "OMBRA_SIM",
                "entry_ts": _ts_rome(2026, 12, 29, 13, 15),
                "entry_fill": 26400.0,
                "stop": 26340.0,
                "initial_stop": 26340.0,
                "target": 26520.0,
                "range_pct": 0.4,
                "notional_eur": 52800.0,
                "margin_eur": 2640.0,
                "risk_eur": 120.0,
                "position_id": "OS_FIRSTH1",
                "trail_active": False,
                "trail_mfe": 0.0,
                "live_mfe": 0.0,
                "live_mfe_tracked": False,
            }
            runner3._stream_queue.append(("quote", dax_ep, 26450.0, 26452.0, _ts_rome(2026, 12, 29, 13, 40)))
            runner3.step_cycle(_ts_rome(2026, 12, 29, 13, 40))
            runner3._stream_queue.append(("candle", dax_ep, 26395.0, 26455.0, 26390.0, 26420.0, True, _ts_rome(2026, 12, 29, 13, 0)))
            runner3.step_cycle(_ts_rome(2026, 12, 29, 14, 0, 2))
            self.assertTrue(runner3.state["positions"][dax_ep]["trail_active"])
            self.assertAlmostEqual(runner3.state["positions"][dax_ep]["stop"], 26400.0 + 50.0 - 30.0, places=2)

    def test_rollover_and_sunday_evening_pause_until_0002(self):
        # Domenica 2026-12-27 22:00 e 23:30: pausa totale fino alle 00:02 (riapertura Gold 00-22)
        sun_2200 = _ts_rome(2026, 12, 27, 22, 0, 5)
        sun_2330 = _ts_rome(2026, 12, 27, 23, 30, 0)
        mon_0001 = _ts_rome(2026, 12, 28, 0, 1, 59)
        mon_0002 = _ts_rome(2026, 12, 28, 0, 2, 0)
        tue_2244 = _ts_rome(2026, 12, 29, 22, 44, 59)
        tue_2245 = _ts_rome(2026, 12, 29, 22, 45, 0)

        self.assertTrue(is_rollover_oneshot(sun_2200))
        self.assertTrue(is_market_paused_oneshot(sun_2200))
        self.assertTrue(is_market_paused_oneshot(sun_2330))
        self.assertTrue(is_market_paused_oneshot(mon_0001))
        self.assertFalse(is_market_paused_oneshot(mon_0002))
        self.assertFalse(is_market_paused_oneshot(tue_2244))
        self.assertTrue(is_market_paused_oneshot(tue_2245))
        self.assertFalse(is_weekend_oneshot(tue_2245))

        cfg = get_default_oneshot_config()
        cfg["enabled"] = True
        gold_ep = "CS.D.CFEGOLD.CEB.IP"
        with tempfile.TemporaryDirectory() as tmp:
            salva_oneshot_state(tmp, {"mode": "OMBRA_SIM", "config": cfg}, bump_ui_seq=False)
            runner = OneShotRunner(conto_dir=tmp, enable_network=False)

            # Domenica 22:00 - 23:59 + Lunedi 00:01:59: tick/candele domenicali completamente ignorati
            runner._stream_queue.append(("quote", gold_ep, 3550.0, 3551.0, sun_2200))
            runner._stream_queue.append(("candle", gold_ep, 3540.0, 3560.0, 3535.0, 3555.0, True, _ts_rome(2026, 12, 27, 22, 0)))
            runner.step_cycle(sun_2200)
            self.assertEqual(runner.state["runner_status"]["stream"], "PAUSA_ROLLOVER")
            self.assertEqual(runner.state["ranges"], {})
            self.assertEqual(carica_candele_oneshot(tmp, "Spot Gold", "HOUR"), [])

            runner._stream_queue.append(("quote", gold_ep, 3552.0, 3553.0, mon_0001))
            runner.step_cycle(mon_0001)
            self.assertEqual(runner.state["runner_status"]["stream"], "PAUSA_ROLLOVER")

            # Dalle 00:02 esce dalla pausa; eventuale snapshot tardivo candela domenica 23:00 viene comunque scartato
            runner._stream_queue.append(("candle", gold_ep, 3555.0, 3570.0, 3545.0, 3565.0, True, _ts_rome(2026, 12, 27, 23, 0)))
            runner._stream_queue.append(("quote", gold_ep, 3564.0, 3565.0, mon_0002))
            runner.step_cycle(mon_0002)
            self.assertEqual(runner._stream_status, "OFF")
            self.assertEqual(carica_candele_oneshot(tmp, "Spot Gold", "HOUR"), [])

            # Chiusura candela Lunedi 00:00 (alle 01:00) si salva normalmente senza blocchi
            runner._stream_queue.append(("candle", gold_ep, 3564.0, 3568.0, 3560.0, 3566.0, True, _ts_rome(2026, 12, 28, 0, 0)))
            runner.step_cycle(_ts_rome(2026, 12, 28, 1, 0, 2))
            self.assertEqual(len(carica_candele_oneshot(tmp, "Spot Gold", "HOUR")), 1)

    def test_daily_loss_limit_locks_market_for_day_and_resets_next_day(self):
        from oneshot_tab import _build_sintesi_strumenti_html

        cfg = get_default_oneshot_config()
        cfg["enabled"] = True
        dax_ep = "IX.D.DAX.IFMM.IP"
        with tempfile.TemporaryDirectory() as tmp:
            salva_oneshot_state(tmp, {"mode": "OMBRA_SIM", "config": cfg}, bump_ui_seq=False)
            runner = OneShotRunner(conto_dir=tmp, enable_network=False)
            runner.engine.state["positions"][dax_ep] = {
                "epic": dax_ep,
                "name": "DAX 40",
                "direction": "LONG",
                "size": 2.0,
                "mode": "OMBRA_SIM",
                "entry_ts": _ts_rome(2026, 12, 29, 9, 10),
                "entry_fill": 26410.0,
                "stop": 26350.0,
                "initial_stop": 26350.0,
                "target": 26530.0,
                "range_pct": 0.45,
                "notional_eur": 52820.0,
                "margin_eur": 2641.0,
                "risk_eur": 120.0,
                "position_id": "OS_LOSS1",
                "trail_active": False,
                "trail_mfe": 0.0,
                "live_mfe": 0.0,
                "live_mfe_tracked": True,
            }
            # Scatta STOP alle 09:30 -> 1 loss su DAX oggi
            runner.engine.on_live_tick(dax_ep, 26349.0, 26351.0, _ts_rome(2026, 12, 29, 9, 30))
            self.assertEqual(runner.state["day"]["losses_by_epic"].get(dax_ep), 1)
            self.assertTrue(runner.engine._is_daily_loss_locked(dax_ep, "2026-12-29"))

            # Alla B1 successiva (11:00) NON piazza ordini e marca status="daily_limit"
            runner._stream_queue.append(("candle", dax_ep, 26350.0, 26400.0, 26320.0, 26380.0, True, _ts_rome(2026, 12, 29, 9, 0)))
            runner._stream_queue.append(("candle", dax_ep, 26380.0, 26420.0, 26340.0, 26390.0, True, _ts_rome(2026, 12, 29, 10, 0)))
            runner._stream_queue.append(("quote", dax_ep, 26389.0, 26391.0, _ts_rome(2026, 12, 29, 11, 0, 2)))
            runner.step_cycle(_ts_rome(2026, 12, 29, 11, 0, 2))
            self.assertEqual(runner.state["working_orders"], {})
            self.assertEqual(runner.state["ranges"][dax_ep]["status"], "daily_limit")

            # Verifica rendering badge UI "Stop giornaliero" senza RICALCOLO
            mkt_map = {m["epic"]: m for m in cfg["markets"] if m.get("enabled")}
            html_dl = _build_sintesi_strumenti_html(
                enabled_markets=[mkt_map[dax_ep]],
                ranges=runner.state["ranges"],
                quotes_st={},
                prezzi_live={},
                positions={},
                closed_pf=runner.state["closed"],
                markets_by_epic=mkt_map,
                eq_live=15000.0,
                now_ms=_ts_rome(2026, 12, 29, 11, 5),
                working_orders={},
            )
            self.assertIn("Stop giornaliero", html_dl)
            self.assertNotIn("RICALCOLO", html_dl)

            # Giorno successivo (30/12): il contatore loss si azzera
            runner.engine.roll_day_if_needed("2026-12-30")
            self.assertFalse(runner.engine._is_daily_loss_locked(dax_ep, "2026-12-30"))
            self.assertEqual(runner.state["day"]["losses_by_epic"], {})

    def test_day_rollover_clears_previous_day_ranges_in_engine_and_ui(self):
        import time as py_time
        from macchinetta_oneshot import rome_parts
        from oneshot_tab import _build_sintesi_strumenti_html

        cfg = get_default_oneshot_config()
        cfg["enabled"] = True
        dax_ep = "IX.D.DAX.IFMM.IP"
        gold_ep = "CS.D.CFEGOLD.CEB.IP"

        with tempfile.TemporaryDirectory() as tmp:
            salva_oneshot_state(tmp, {
                "mode": "OMBRA_SIM",
                "config": cfg,
                "day": {"key": "2026-12-30", "pnl_eur": 123.0},
                "ranges": {
                    dax_ep: {
                        "day_key": "2026-12-30",
                        "high": 26634.5,
                        "low": 26533.8,
                        "status": "ambiguous",
                    },
                    gold_ep: {
                        "day_key": "2026-12-31",
                        "high": 3576.99,
                        "low": 3528.15,
                        "status": "done",
                    },
                },
            }, bump_ui_seq=False)
            runner = OneShotRunner(conto_dir=tmp, enable_network=False)
            # Anche durante PAUSA_ROLLOVER (00:05 del 31/12) pulisce il range del 30/12 preservando 31/12
            runner.step_cycle(_ts_rome(2026, 12, 31, 0, 5, 0))
            st_after = carica_oneshot_state(tmp)
            self.assertEqual(st_after["day"], {"key": "2026-12-31", "pnl_eur": 0.0, "losses_by_epic": {}})
            self.assertNotIn(dax_ep, st_after["ranges"])
            self.assertIn(gold_ep, st_after["ranges"])

        # Verifica filtro difensivo UI + Finestra OPEN/CLOSE + RICALCOLO in _build_sintesi_strumenti_html
        # Alle 19:05 DAX (07-19) e' CLOSE e Gold (00-22) e' OPEN
        now_ms_ui = _ts_rome(2026, 12, 31, 19, 5, 0)
        today_k = "2026-12-31"
        mkt_map = {m["epic"]: m for m in cfg["markets"] if m.get("enabled")}
        # Con ordine pendente su Gold: mostra il range attivo di oggi e filtra DAX di ieri
        html_wo = _build_sintesi_strumenti_html(
            enabled_markets=[mkt_map[dax_ep], mkt_map[gold_ep]],
            ranges={
                dax_ep: {"day_key": "2020-01-01", "high": 26634.5, "low": 26533.8, "status": "ambiguous"},
                gold_ep: {"day_key": today_k, "high": 3576.99, "low": 3528.15, "status": "waiting"},
            },
            quotes_st={},
            prezzi_live={},
            positions={},
            closed_pf=[],
            markets_by_epic=mkt_map,
            eq_live=15000.0,
            now_ms=now_ms_ui,
            working_orders={"W1": {"epic": gold_ep, "direction": "LONG"}},
        )
        self.assertNotIn("26533.8", html_wo)
        self.assertNotIn("Finestra saltata", html_wo)
        self.assertIn("3528.15–3576.99", html_wo)
        self.assertIn(">CLOSE<", html_wo)
        self.assertIn(">OPEN<", html_wo)

        # Senza ordini né posizioni su Gold OPEN alle 19:05: nasconde il vecchio range e mostra RICALCOLO ore 20.00
        html_recalc = _build_sintesi_strumenti_html(
            enabled_markets=[mkt_map[dax_ep], mkt_map[gold_ep]],
            ranges={
                dax_ep: {"day_key": today_k, "high": 26634.5, "low": 26533.8, "status": "done"},
                gold_ep: {"day_key": today_k, "high": 3576.99, "low": 3528.15, "status": "done"},
            },
            quotes_st={},
            prezzi_live={},
            positions={},
            closed_pf=[],
            markets_by_epic=mkt_map,
            eq_live=15000.0,
            now_ms=now_ms_ui,
            working_orders={},
        )
        self.assertNotIn("3528.15–3576.99", html_recalc)
        self.assertIn("RICALCOLO", html_recalc)
        self.assertIn("ore 20.00", html_recalc)

    def test_real_12m_ig_archives_run_backtest_oneshot(self):
        cfg = get_default_oneshot_config()
        candles = {}
        for m in cfg["markets"]:
            if not m.get("enabled"):
                continue
            bars_m, _ = carica_candele_backtest_oneshot("DANY_DEMO", m["name"], "HOUR")
            if bars_m:
                candles[m["epic"]] = bars_m
        self.assertEqual(len(candles), 3)
        bt = run_backtest_oneshot(candles, cfg)
        self.assertAlmostEqual(bt["pnl_totale_eur"], 25761.01, places=1)
        self.assertEqual(bt["trades"], 1302)
        self.assertAlmostEqual(bt["win_rate_pct"], 54.8, places=1)
        self.assertAlmostEqual(bt["max_dd_pct"], -8.54, places=1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
