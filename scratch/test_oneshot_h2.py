import datetime
import json
import os
import sys
import tempfile
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from Motore_OneShot import OneShotRunner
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

        self.assertEqual([h for h in range(24) if is_hourly_range_hour(dax, h)], [8, 10, 12, 14, 16, 18])
        self.assertEqual([h for h in range(24) if is_hourly_range_hour(gold, h)], [1, 3, 5, 7, 9, 11, 13, 15, 17])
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
            t_08 = _ts_rome(2026, 12, 29, 8, 0)
            runner1._stream_queue.append(("candle", dax_ep, 26300.0, 26350.0, 26290.0, 26340.0, True, t_08))
            runner1._stream_queue.append(("quote", dax_ep, 26340.0, 26342.0, _ts_rome(2026, 12, 29, 9, 0, 2)))
            runner1.step_cycle(_ts_rome(2026, 12, 29, 9, 0, 2))
            self.assertEqual(runner1.state["working_orders"], {})
            self.assertEqual(len(carica_candele_oneshot(tmp, "DAX 40", "HOUR")), 1)

            # Simula riavvio pod tra le 09:00 e le 10:00: nuovo runner recupera la 08:00 da disco
            runner2 = OneShotRunner(conto_dir=tmp, enable_network=False)
            t_09 = _ts_rome(2026, 12, 29, 9, 0)
            runner2._stream_queue.append(("candle", dax_ep, 26340.0, 26410.0, 26330.0, 26380.0, True, t_09))
            runner2._stream_queue.append(("quote", dax_ep, 26378.0, 26380.0, _ts_rome(2026, 12, 29, 10, 0, 3)))
            runner2.step_cycle(_ts_rome(2026, 12, 29, 10, 0, 3))

            self.assertEqual(len(runner2.state["working_orders"]), 2)
            rng = runner2.state["ranges"][dax_ep]
            self.assertEqual(rng["high"], 26410.0)
            self.assertEqual(rng["low"], 26290.0)
            self.assertEqual(rng["tf_hours"], 2)
            self.assertEqual(rng["expires_at"], _ts_rome(2026, 12, 29, 12, 0))

            # Breakout LONG alle 10:20 @ 26410.0 (stop dist = 60 -> SL 26350, TP 26530)
            runner2._stream_queue.append(("quote", dax_ep, 26409.0, 26411.0, _ts_rome(2026, 12, 29, 10, 20)))
            runner2.step_cycle(_ts_rome(2026, 12, 29, 10, 20))
            self.assertIn(dax_ep, runner2.state["positions"])
            pos = runner2.state["positions"][dax_ep]
            self.assertAlmostEqual(pos["stop"], 26350.0, places=2)

            # Fine H1 delle 10:00 (alle 11:00): H2 10-12 NON e' chiusa -> nessun trailing prematuro
            runner2._stream_queue.append(("candle", dax_ep, 26410.0, 26470.0, 26400.0, 26460.0, True, _ts_rome(2026, 12, 29, 10, 0)))
            runner2.step_cycle(_ts_rome(2026, 12, 29, 11, 0, 2))
            self.assertFalse(runner2.state["positions"][dax_ep]["trail_active"])

            # Fine H1 delle 11:00 (alle 12:00): H2 10-12 e' la barra dell'entry -> skippa trailing su questa barra
            runner2._stream_queue.append(("candle", dax_ep, 26460.0, 26480.0, 26420.0, 26465.0, True, _ts_rome(2026, 12, 29, 11, 0)))
            runner2.step_cycle(_ts_rome(2026, 12, 29, 12, 0, 2))
            self.assertFalse(runner2.state["positions"][dax_ep]["trail_active"])

            # Barra H2 completa successiva 12-14 raggiunge +50 punti (>= 0.5R=30) -> attiva TRAIL_0.5 -> SL = 26410 + 50 - 30 = 26430
            runner2._stream_queue.append(("candle", dax_ep, 26465.0, 26490.0, 26440.0, 26475.0, True, _ts_rome(2026, 12, 29, 12, 0)))
            runner2.step_cycle(_ts_rome(2026, 12, 29, 13, 0, 2))
            runner2._stream_queue.append(("candle", dax_ep, 26475.0, 26495.0, 26450.0, 26485.0, True, _ts_rome(2026, 12, 29, 13, 0)))
            runner2._stream_queue.append(("quote", dax_ep, 26484.0, 26486.0, _ts_rome(2026, 12, 29, 14, 0, 2)))
            runner2.step_cycle(_ts_rome(2026, 12, 29, 14, 0, 2))
            self.assertTrue(runner2.state["positions"][dax_ep]["trail_active"])
            self.assertAlmostEqual(runner2.state["positions"][dax_ep]["stop"], 26410.0 + 85.0 - 30.0, places=2)

            # Chiusura EOD alle 22:00:01
            runner2._stream_queue.append(("quote", dax_ep, 26490.0, 26492.0, _ts_rome(2026, 12, 29, 22, 0, 1)))
            runner2.step_cycle(_ts_rome(2026, 12, 29, 22, 0, 1))
            self.assertEqual(runner2.state["positions"], {})
            self.assertEqual(len(runner2.state["closed"]), 1)
            self.assertEqual(runner2.state["closed"][0]["exit_reason"], "time")

    def test_real_4m_ig_archives_run_backtest_oneshot(self):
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
        self.assertAlmostEqual(bt["pnl_totale_eur"], 24624.15, places=1)
        self.assertEqual(bt["trades"], 568)
        self.assertAlmostEqual(bt["win_rate_pct"], 51.9, places=1)
        self.assertAlmostEqual(bt["max_dd_pct"], -9.74, places=1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
