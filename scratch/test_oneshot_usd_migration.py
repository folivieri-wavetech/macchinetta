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
    OneShotEngine,
    carica_candele_backtest_oneshot,
    carica_oneshot_state,
    compute_proportional_min_size,
    get_default_oneshot_config,
    merge_oneshot_config,
    salva_candela_oneshot,
    validate_working_order_constraints,
)


class TestOneShotUsdMigration(unittest.TestCase):
    def test_defaults_use_usd_epics_for_gold_and_us500(self):
        cfg = get_default_oneshot_config()
        self.assertEqual(cfg["schema_version"], 15)
        self.assertTrue(cfg["auto_scale_min_size"])
        self.assertEqual(cfg["execution_mode"], "LIVE_IG")
        self.assertFalse(cfg["compound"])
        self.assertFalse(cfg["strategy"]["require_min_working_dist"])
        self.assertAlmostEqual(cfg["risk_per_trade_pct"], 0.80, places=2)
        self.assertAlmostEqual(cfg["strategy"]["target_r"], 3.0, places=2)
        self.assertEqual(cfg["strategy"]["trail_timeframe_hours"], 1)
        self.assertEqual(cfg["strategy"]["max_losses_per_day_per_market"], 1)
        by_name = {m["name"]: m for m in cfg["markets"]}

        self.assertEqual(by_name["DAX 40"]["epic"], "IX.D.DAX.IFMM.IP")
        self.assertEqual(by_name["DAX 40"]["currency"], "EUR")
        self.assertEqual(by_name["DAX 40"]["min_size"], 0.8)
        self.assertEqual(by_name["DAX 40"]["timeframe_hours"], 2)
        self.assertEqual(by_name["DAX 40"]["range_start_hour_rome"], 7)
        self.assertEqual(by_name["DAX 40"]["eod_hour_rome"], 19)

        self.assertEqual(by_name["Spot Gold"]["epic"], "CS.D.CFEGOLD.CEB.IP")
        self.assertEqual(by_name["Spot Gold"]["currency"], "USD")
        self.assertEqual(by_name["Spot Gold"]["min_size"], 4.0)
        self.assertEqual(by_name["Spot Gold"]["min_stop_dist"], 1.0)
        self.assertEqual(by_name["Spot Gold"]["timeframe_hours"], 2)
        self.assertEqual(by_name["Spot Gold"]["range_start_hour_rome"], 0)
        self.assertEqual(by_name["Spot Gold"]["eod_hour_rome"], 22)

    def test_v10_and_v11_state_migrate_cleanly_to_v12(self):
        tmp = tempfile.mkdtemp()
        v10_state = {
            "mode": "OMBRA_SIM",
            "capital_eur": 15000.0,
            "realised_pnl_eur": 477.35,
            "ranges": {
                "IX.D.DAX.IFMM.IP": {"day_key": "2026-12-31", "high": 26500.0, "low": 26400.0},
                "CS.D.CFEGOLD.CEB.IP": {"day_key": "2026-12-31", "high": 3560.0, "low": 3530.0},
            },
            "working_orders": {
                "IX.D.DAX.IFMM.IP:LONG": {"epic": "IX.D.DAX.IFMM.IP", "direction": "LONG"},
                "CS.D.CFEGOLD.CEB.IP:LONG": {"epic": "CS.D.CFEGOLD.CEB.IP", "direction": "LONG"},
            },
            "config": {
                "schema_version": 10,
                "compound": True,
                "risk_per_trade_pct": 0.75,
                "enabled": True,
                "markets": [
                    {"epic": "IX.D.DAX.IFMM.IP", "name": "DAX 40", "timeframe_hours": 2, "range_start_hour_rome": 8, "eod_hour_rome": 22, "enabled": True},
                    {"epic": "CS.D.CFEGOLD.CEB.IP", "name": "Spot Gold", "timeframe_hours": 2, "range_start_hour_rome": 1, "eod_hour_rome": 22, "enabled": True},
                ],
            },
        }
        with open(os.path.join(tmp, "oneshot_state.json"), "w", encoding="utf-8") as f:
            json.dump(v10_state, f)

        loaded = carica_oneshot_state(tmp)
        self.assertEqual(loaded["config"]["schema_version"], 15)
        self.assertEqual(loaded["config"]["execution_mode"], "LIVE_IG")
        self.assertFalse(loaded["config"]["strategy"]["require_min_working_dist"])
        self.assertAlmostEqual(loaded["config"]["strategy"]["target_r"], 3.0, places=2)
        self.assertEqual(loaded["mode"], "DEMO_IG")
        self.assertFalse(loaded["config"]["compound"])
        self.assertAlmostEqual(loaded["config"]["risk_per_trade_pct"], 0.80, places=2)
        self.assertEqual(loaded["config"]["strategy"]["trail_timeframe_hours"], 1)
        self.assertEqual(loaded["config"]["strategy"]["max_losses_per_day_per_market"], 1)
        by_name = {m["name"]: m for m in loaded["config"]["markets"]}
        self.assertEqual(by_name["DAX 40"]["range_start_hour_rome"], 7)
        self.assertEqual(by_name["DAX 40"]["eod_hour_rome"], 19)
        self.assertEqual(by_name["Spot Gold"]["range_start_hour_rome"], 0)
        self.assertEqual(by_name["Spot Gold"]["eod_hour_rome"], 22)
        self.assertNotIn("IX.D.DAX.IFMM.IP", loaded["ranges"])
        self.assertNotIn("CS.D.CFEGOLD.CEB.IP", loaded["ranges"])
        self.assertNotIn("IX.D.DAX.IFMM.IP:LONG", loaded["working_orders"])
        self.assertNotIn("CS.D.CFEGOLD.CEB.IP:LONG", loaded["working_orders"])

        # Anche un v11 preserva DAX e invalida solo Gold 01-22 -> 00-22 ricostruendo losses_by_epic del giorno
        v11_state = {
            "mode": "OMBRA_SIM",
            "capital_eur": 15000.0,
            "realised_pnl_eur": -110.0,
            "day": {"key": "2027-01-01", "pnl_eur": -110.0},
            "closed": [{"epic": "IX.D.SPTRD.IEB.IP", "exit_ts": 1798794000000, "pnl_eur": -110.0}],
            "ranges": {
                "IX.D.SPTRD.IEB.IP": {"day_key": "2027-01-01", "high": 7300.0, "low": 7270.0},
                "CS.D.CFEGOLD.CEB.IP": {"day_key": "2027-01-01", "high": 3560.0, "low": 3530.0},
            },
            "working_orders": {
                "CS.D.CFEGOLD.CEB.IP:LONG": {"epic": "CS.D.CFEGOLD.CEB.IP", "direction": "LONG"},
            },
            "config": {
                "schema_version": 11,
                "enabled": True,
                "compound": True,
                "risk_per_trade_pct": 0.75,
                "markets": [
                    {"epic": "IX.D.DAX.IFMM.IP", "name": "DAX 40", "timeframe_hours": 2, "range_start_hour_rome": 7, "eod_hour_rome": 17, "enabled": True},
                    {"epic": "CS.D.CFEGOLD.CEB.IP", "name": "Spot Gold", "timeframe_hours": 2, "range_start_hour_rome": 1, "eod_hour_rome": 22, "enabled": True},
                    {"epic": "IX.D.SPTRD.IEB.IP", "name": "US 500 Cash", "timeframe_hours": 2, "range_start_hour_rome": 13, "eod_hour_rome": 22, "enabled": True},
                ],
            },
        }
        with open(os.path.join(tmp, "oneshot_state.json"), "w", encoding="utf-8") as f:
            json.dump(v11_state, f)
        loaded11 = carica_oneshot_state(tmp)
        self.assertEqual(loaded11["config"]["schema_version"], 15)
        self.assertEqual(loaded11["config"]["execution_mode"], "LIVE_IG")
        self.assertFalse(loaded11["config"]["strategy"]["require_min_working_dist"])
        self.assertAlmostEqual(loaded11["config"]["strategy"]["target_r"], 3.0, places=2)
        self.assertIn("IX.D.SPTRD.IEB.IP", loaded11["ranges"])
        self.assertNotIn("CS.D.CFEGOLD.CEB.IP", loaded11["ranges"])
        self.assertEqual(loaded11["day"]["losses_by_epic"].get("IX.D.SPTRD.IEB.IP"), 1)

        by_name11 = {m["name"]: m for m in loaded11["config"]["markets"]}
        self.assertEqual(by_name11["US 500 Cash"]["epic"], "IX.D.SPTRD.IEB.IP")
        self.assertEqual(by_name11["US 500 Cash"]["timeframe_hours"], 2)
        self.assertEqual(by_name11["US 500 Cash"]["range_start_hour_rome"], 13)
        self.assertEqual(by_name11["US 500 Cash"]["eod_hour_rome"], 22)
        self.assertEqual(by_name11["DAX 40"]["eod_hour_rome"], 19)
        self.assertEqual(by_name11["DAX 40"]["min_size"], 0.8)
        self.assertEqual(by_name11["Spot Gold"]["range_start_hour_rome"], 0)
        self.assertEqual(by_name11["Spot Gold"]["eod_hour_rome"], 22)
        self.assertEqual(by_name11["Spot Gold"]["min_size"], 4.0)
        self.assertEqual(by_name11["US 500 Cash"]["min_size"], 4.0)

    def test_v7_state_migrates_preserving_capital_closed_and_enabled(self):
        tmp = tempfile.mkdtemp()
        v7_state = {
            "mode": "OMBRA_SIM",
            "capital_eur": 15000.0,
            "realised_pnl_eur": 119.87,
            "peak_equity_eur": 15250.0,
            "closed": [{"epic": "CS.D.CFEGOLD.CBE.IP", "pnl_eur": 119.87}],
            "ranges": {"IX.D.SPTRD.IBE.IP": {"low": 7380.0, "high": 7390.0}},
            "config": {
                "schema_version": 7,
                "enabled": True,
                "capital_eur": 15000.0,
                "risk_per_trade_pct": 0.75,
                "markets": [
                    {"epic": "IX.D.DAX.IFMM.IP", "name": "DAX 40", "currency": "EUR", "enabled": True, "min_size": 1.0},
                    {"epic": "IX.D.SPTRD.IBE.IP", "name": "US 500 Cash", "currency": "EUR", "fx_to_eur": 1.0, "enabled": True, "min_size": 5.0, "min_stop_dist": 1.0},
                    {"epic": "CS.D.CFEGOLD.CBE.IP", "name": "Spot Gold", "currency": "EUR", "fx_to_eur": 1.0, "enabled": True, "min_size": 5.0, "min_stop_dist": 1.0},
                ],
            },
        }
        with open(os.path.join(tmp, "oneshot_state.json"), "w", encoding="utf-8") as f:
            json.dump(v7_state, f)

        loaded = carica_oneshot_state(tmp)
        self.assertEqual(loaded["config"]["schema_version"], 15)
        self.assertEqual(loaded["config"]["execution_mode"], "LIVE_IG")
        self.assertTrue(loaded["config"]["enabled"])
        self.assertAlmostEqual(loaded["config"]["strategy"]["target_r"], 3.0, places=2)
        self.assertFalse(loaded["config"]["compound"])
        self.assertAlmostEqual(loaded["config"]["risk_per_trade_pct"], 0.80, places=2)
        self.assertEqual(loaded["capital_eur"], 15000.0)
        self.assertEqual(loaded["realised_pnl_eur"], 119.87)
        self.assertEqual(len(loaded["closed"]), 1)
        # v9 -> v10 pulisce range H1 obsoleti mantenendo config e storico
        self.assertEqual(loaded["ranges"], {})
        self.assertEqual(loaded["working_orders"], {})

        by_name = {m["name"]: m for m in loaded["config"]["markets"]}
        self.assertEqual(by_name["DAX 40"]["timeframe_hours"], 2)
        self.assertEqual(by_name["DAX 40"]["range_start_hour_rome"], 7)
        self.assertEqual(by_name["DAX 40"]["eod_hour_rome"], 19)
        self.assertEqual(by_name["US 500 Cash"]["epic"], "IX.D.SPTRD.IEB.IP")
        self.assertEqual(by_name["US 500 Cash"]["currency"], "USD")
        self.assertEqual(by_name["US 500 Cash"]["min_stop_dist"], 2.0)
        self.assertEqual(by_name["US 500 Cash"]["timeframe_hours"], 2)
        self.assertEqual(by_name["US 500 Cash"]["range_start_hour_rome"], 13)
        self.assertEqual(by_name["US 500 Cash"]["eod_hour_rome"], 22)
        self.assertEqual(by_name["Spot Gold"]["epic"], "CS.D.CFEGOLD.CEB.IP")
        self.assertEqual(by_name["Spot Gold"]["currency"], "USD")
        self.assertEqual(by_name["Spot Gold"]["timeframe_hours"], 2)
        self.assertEqual(by_name["Spot Gold"]["range_start_hour_rome"], 0)
        self.assertEqual(by_name["Spot Gold"]["eod_hour_rome"], 22)

    def test_us500_min_stop_2_0_enforced_and_runner_skips_eur_shared_quotes(self):
        cfg = get_default_oneshot_config()
        us500 = next(m for m in cfg["markets"] if m["name"] == "US 500 Cash")
        ok, reason = validate_working_order_constraints("LONG", 7390.0, 7388.5, 7393.0, us500, offer_live=7385.0)
        self.assertFalse(ok)
        self.assertIn("2", reason)

        tmp = tempfile.mkdtemp()
        cfg["enabled"] = True
        with open(os.path.join(tmp, "oneshot_state.json"), "w", encoding="utf-8") as f:
            json.dump({"mode": "OMBRA_SIM", "config": cfg}, f)
        with open(os.path.join(tmp, "stato_sistema.json"), "w", encoding="utf-8") as f:
            json.dump(
                {
                    "prezzi_live": {"Spot Gold": 3541.7, "US 500 Cash": 7388.7},
                    "prezzi_bid_ask": {
                        "Spot Gold": {"bid": 3541.71, "ask": 3543.17, "status": "TRADEABLE"},
                        "US 500 Cash": {"bid": 7388.74, "ask": 7390.24, "status": "TRADEABLE"},
                    },
                    "posizioni_totali": [],
                },
                f,
            )

        runner = OneShotRunner(conto_dir=tmp, enable_network=False)
        runner.step_cycle(now_ms=1798580000000)
        self.assertNotIn("CS.D.CFEGOLD.CEB.IP", runner._latest_quotes)
        self.assertNotIn("IX.D.SPTRD.IEB.IP", runner._latest_quotes)

    def test_backtest_loader_merges_deep_archive_and_streaming(self):
        tmp = tempfile.mkdtemp()
        arch_dir = os.path.join(tmp, "Logs_e_Cache")
        os.makedirs(arch_dir, exist_ok=True)
        bt_bars = [
            {
                "snapshotTime": "2026/10/01 09:00:00",
                "snapshotTimeUTC": "2026-10-01T07:00:00",
                "openPrice": {"bid": 24000.0, "ask": 24002.0},
                "highPrice": {"bid": 24050.0, "ask": 24052.0},
                "lowPrice": {"bid": 23980.0, "ask": 23982.0},
                "closePrice": {"bid": 24030.0, "ask": 24032.0},
            }
        ]
        with open(os.path.join(arch_dir, "candele_oneshot_bt_DAX_40_HOUR.json"), "w", encoding="utf-8") as f:
            json.dump(bt_bars, f)

        # Streaming bar later in time must be merged instead of masking archive
        salva_candela_oneshot(
            tmp,
            "DAX 40",
            {"ts": 1798578000000, "open": 26488.0, "high": 26495.0, "low": 26480.0, "close": 26483.0},
            "HOUR",
        )
        old_cwd = os.getcwd()
        try:
            os.chdir(tmp)
            bars, lbl = carica_candele_backtest_oneshot(tmp, "DAX 40", "HOUR")
        finally:
            os.chdir(old_cwd)
        self.assertEqual(len(bars), 2)
        self.assertEqual(bars[0]["ts"], 1790838000000)
        self.assertEqual(bars[1]["ts"], 1798578000000)
        self.assertIn("Archivio IG + Streaming", lbl)

    def test_v14_migrates_to_v15_and_auto_scales_min_size_by_capital(self):
        cfg_v14_custom = {
            "schema_version": 14,
            "enabled": True,
            "capital_eur": 10000.0,
            "compound": True,
            "strategy": {"target_r": 2.0, "max_losses_per_day_per_market": 0},
        }
        migrated = merge_oneshot_config(cfg_v14_custom)
        self.assertEqual(migrated["schema_version"], 15)
        self.assertTrue(migrated["enabled"])
        self.assertEqual(migrated["capital_eur"], 10000.0)
        # I parametri standard vengono congelati ai valori ufficiali
        self.assertFalse(migrated["compound"])
        self.assertAlmostEqual(migrated["strategy"]["target_r"], 3.0, places=2)
        self.assertEqual(migrated["strategy"]["max_losses_per_day_per_market"], 1)
        by_name_10k = {m["name"]: m for m in migrated["markets"]}
        self.assertEqual(by_name_10k["DAX 40"]["min_size"], 0.5)
        self.assertEqual(by_name_10k["Spot Gold"]["min_size"], 2.6)
        self.assertEqual(by_name_10k["US 500 Cash"]["min_size"], 2.6)

        # Verifica scala proporzionale su altri capitali e rispetto minimi reali IG
        dax_m = {"epic": "IX.D.DAX.IFMM.IP", "name": "DAX 40"}
        gold_m = {"epic": "CS.D.CFEGOLD.CEB.IP", "name": "Spot Gold"}
        us_m = {"epic": "IX.D.SPTRD.IEB.IP", "name": "US 500 Cash"}

        self.assertEqual(compute_proportional_min_size(dax_m, 15000.0), 0.8)
        self.assertEqual(compute_proportional_min_size(gold_m, 15000.0), 4.0)
        self.assertEqual(compute_proportional_min_size(us_m, 15000.0), 4.0)

        self.assertEqual(compute_proportional_min_size(dax_m, 5000.0), 0.5)   # pavimento IG 0.5
        self.assertEqual(compute_proportional_min_size(gold_m, 5000.0), 1.3)
        self.assertEqual(compute_proportional_min_size(us_m, 5000.0), 1.3)

        self.assertEqual(compute_proportional_min_size(dax_m, 3000.0), 0.5)   # pavimento IG 0.5
        self.assertEqual(compute_proportional_min_size(gold_m, 3000.0), 0.8)
        self.assertEqual(compute_proportional_min_size(us_m, 3000.0), 1.0)    # pavimento IG 1.0

        self.assertEqual(compute_proportional_min_size(dax_m, 30000.0), 1.6)
        self.assertEqual(compute_proportional_min_size(gold_m, 30000.0), 8.0)
        self.assertEqual(compute_proportional_min_size(us_m, 30000.0), 8.0)

        # In v15 anche cambiare solo capital_eur aggiorna automaticamente min_size
        cfg_20k = merge_oneshot_config({"schema_version": 15, "capital_eur": 20000.0})
        by_name_20k = {m["name"]: m for m in cfg_20k["markets"]}
        self.assertEqual(by_name_20k["DAX 40"]["min_size"], 1.0)
        self.assertEqual(by_name_20k["Spot Gold"]["min_size"], 5.3)
        self.assertEqual(by_name_20k["US 500 Cash"]["min_size"], 5.3)


if __name__ == "__main__":
    unittest.main()
