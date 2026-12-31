import os
import sys
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from macchinetta_trend.core_engine import Candle, CoreEngine


def _make_gold_h1_engine(nome="Spot Gold", tf="HOUR", auto_restart=False, atr21=14.0):
    eng = CoreEngine({
        "nome": nome,
        "timeframe": tf,
        "pip_value": 1.0,
        "size_i": 4,
        "size_max": 10,
        "scala": 2,
        "auto_restart": auto_restart,
        "atr21_pips": atr21,
        "tk_periods": 21,
        "kj_periods": 55,
    })
    # KJ55 stabile a 3567.0 (50..100 span intorno a 3567: low=3517, high=3617 -> mediana 3567.0)
    # TK21 intorno a 3545..3567: manteniamo TK <= 3555 (forbice <= 40p) mettendo ultime 21 barre in [3530, 3560] -> TK=3545
    candles = []
    for i in range(34):
        hi = 3617.0 if i == 10 else 3570.0
        lo = 3517.0 if i == 12 else 3564.0
        candles.append(Candle(3567.0, hi, lo, 3567.0))
    for i in range(21):
        candles.append(Candle(3550.0, 3560.0, 3530.0, 3545.0))
    eng.seed_history(candles)
    eng.current_tk = eng._calculate_donchian(21)
    eng.current_kj = eng._calculate_donchian(55)
    return eng


class TestTrendGoldH1HybridStop(unittest.TestCase):
    def test_short_3558_kj_3567_sets_cap_3573_and_triggers_cap_event(self):
        eng = _make_gold_h1_engine(nome="Spot Gold", tf="HOUR", auto_restart=False)
        self.assertAlmostEqual(eng.current_kj, 3567.0, places=2)
        self.assertAlmostEqual(eng.current_tk, 3545.0, places=2)

        eng.start(3558.0, "SHORT")
        self.assertAlmostEqual(eng.af_entry_stop_price, 3573.0, places=2)
        self.assertEqual(eng.af_entry_stop_kind, "gold_cap")

        # Non deve chiudersi a 3572.9 (sotto Cap 3573)
        ev_hold = eng.check_live_stops(3572.9)
        self.assertEqual(ev_hold, [])
        self.assertEqual(eng.current_direction, "SHORT")

        # Scatta a 3573.0 (KJ + 6p = rischio 15p)
        ev_hit = eng.check_live_stops(3573.0)
        rev = next((e for e in ev_hit if e.get("type") == "reversal"), None)
        self.assertIsNotNone(rev)
        self.assertEqual(rev.get("reason"), "live_stop_entry_cap")
        self.assertAlmostEqual(rev.get("paracadute_pips"), 6.0, places=1)
        self.assertEqual(rev.get("cap_pips"), 15)
        self.assertEqual(eng.current_direction, "FLAT")

    def test_short_far_entry_respects_kj_plus_5_floor(self):
        eng = _make_gold_h1_engine(nome="Spot Gold", tf="HOUR", auto_restart=False)
        # Entry a 3550 (dist 17p da KJ 3567): 3550+15=3565 < 3572 -> pavimento KJ+5 = 3572
        eng.start(3550.0, "SHORT")
        self.assertAlmostEqual(eng.af_entry_stop_price, 3572.0, places=2)
        self.assertEqual(eng.af_entry_stop_kind, "gold_cap")

        self.assertEqual(eng.check_live_stops(3571.5), [])
        ev_hit = eng.check_live_stops(3572.0)
        rev = next((e for e in ev_hit if e.get("type") == "reversal"), None)
        self.assertIsNotNone(rev)
        self.assertEqual(rev.get("reason"), "live_stop_entry_cap")
        self.assertAlmostEqual(rev.get("paracadute_pips"), 5.0, places=1)

    def test_short_near_entry_within_5p_keeps_standard_kj_10p(self):
        eng = _make_gold_h1_engine(nome="Spot Gold", tf="HOUR", auto_restart=False)
        # Entry a 3564 (dist 3p da KJ 3567): 3564+15=3579 > 3577 -> nessuno stop extra
        eng.start(3564.0, "SHORT")
        self.assertIsNone(eng.af_entry_stop_price)
        self.assertIsNone(eng.af_entry_stop_kind)

        self.assertEqual(eng.check_live_stops(3576.9), [])
        ev_hit = eng.check_live_stops(3577.0)
        rev = next((e for e in ev_hit if e.get("type") == "reversal"), None)
        self.assertIsNotNone(rev)
        self.assertEqual(rev.get("reason"), "live_stop_kj")

    def test_long_symmetry_and_confirmation_release(self):
        eng = _make_gold_h1_engine(nome="Spot Gold", tf="HOUR", auto_restart=False)
        # LONG a 3576 (KJ 3567, dist 9p): 3576-15=3561 (KJ - 6p)
        eng.start(3576.0, "LONG")
        self.assertAlmostEqual(eng.af_entry_stop_price, 3561.0, places=2)
        self.assertEqual(eng.af_entry_stop_kind, "gold_cap")

        # Candela H1 chiude verde sopra KJ, TK e >= 5p oltre entry (3576+6=3582) -> sgancia Cap
        c_conf = Candle(3576.0, 3583.0, 3575.0, 3582.0)
        ev_c = eng.on_candle_close(c_conf, next_open_price=3582.0)
        clr = next((e for e in ev_c if e.get("type") == "af_entry_stop_cleared"), None)
        self.assertIsNotNone(clr)
        self.assertEqual(clr.get("entry_stop_kind"), "gold_cap")
        self.assertIsNone(eng.af_entry_stop_price)
        self.assertIsNone(eng.af_entry_stop_kind)

        # Dopo lo sgancio, ritraccio a 3560 (oltre vecchio Cap 3561 ma sopra KJ-10 = 3557) resta aperto!
        self.assertEqual(eng.check_live_stops(3560.0), [])

    def test_anti_frullo_probe_interaction_on_gold_h1(self):
        eng = _make_gold_h1_engine(nome="Spot Gold", tf="HOUR", auto_restart=True)
        # Liv.1 Sonda a 3558 (KJ 3567): AF +-10p = 3568 >= KJ (piu' stretto di Cap 3573) -> usa AF 3568
        eng.af_level = 1
        eng.af_probe_active = True
        eng.start(3558.0, "SHORT", size_override=1, is_af=True)
        self.assertAlmostEqual(eng.af_entry_stop_price, 3568.0, places=2)
        self.assertEqual(eng.af_entry_stop_kind, "af")

        # Liv.1 Sonda troppo lontana a 3550: AF 3560 < KJ 3567 (scartato da AF Opzione 1) -> subentra Gold Cap floor 3572
        eng2 = _make_gold_h1_engine(nome="Spot Gold", tf="HOUR", auto_restart=True)
        eng2.af_level = 1
        eng2.af_probe_active = True
        eng2.start(3550.0, "SHORT", size_override=1, is_af=True)
        self.assertAlmostEqual(eng2.af_entry_stop_price, 3572.0, places=2)
        self.assertEqual(eng2.af_entry_stop_kind, "gold_cap")

    def test_scope_excludes_us500_forex_and_gold_h4_d1(self):
        for nome, tf in (
            ("Spot Gold", "HOUR_4"),
            ("Spot Gold", "DAY"),
            ("US 500 Cash", "HOUR"),
            ("AUD/NZD", "HOUR"),
        ):
            eng = _make_gold_h1_engine(nome=nome, tf=tf, auto_restart=False, atr21=28.0)
            if nome == "AUD/NZD":
                eng.config["pip_value"] = 0.0001
            eng.start(3558.0, "SHORT")
            self.assertIsNone(eng.af_entry_stop_price, f"{nome} {tf} non deve attivare Cap Gold H1")
            self.assertIsNone(eng.af_entry_stop_kind)

    def test_motore_trend_state_sync_and_reason_formatting(self):
        from unittest.mock import patch
        prev_cwd = os.getcwd()
        try:
            os.chdir(ROOT_DIR)
            with patch.object(sys, "argv", ["Motore_Trend.py", "FIORDOK_DEMO"]):
                import Motore_Trend as mt
        finally:
            os.chdir(prev_cwd)

        eng = _make_gold_h1_engine(nome="Spot Gold", tf="HOUR", auto_restart=False)
        eng.start(3558.0, "SHORT")
        st_dict = mt._af_state_dict(eng)
        self.assertAlmostEqual(st_dict["af_entry_stop_price"], 3573.0, places=2)
        self.assertEqual(st_dict["af_entry_stop_kind"], "gold_cap")

        eng_reloaded = _make_gold_h1_engine(nome="Spot Gold", tf="HOUR", auto_restart=False)
        eng_reloaded.is_running = True
        eng_reloaded.current_direction = "SHORT"
        mt._sync_af_state_from_mem(eng_reloaded, st_dict, "SHORT")
        self.assertAlmostEqual(eng_reloaded.af_entry_stop_price, 3573.0, places=2)
        self.assertEqual(eng_reloaded.af_entry_stop_kind, "gold_cap")

        lbl_cap = mt._formatta_motivo_chiusura_ombra("live_stop_entry_cap", buf_p=5, paracadute_p=6.0)
        self.assertEqual(lbl_cap, "Paracadute Cap 15p (KJ+6.0p)")

    def test_ombra_intracandle_levels_include_gold_cap_stop(self):
        from macchinetta_trend.ombra_manager import _livelli_intracandela_ombra

        eng = _make_gold_h1_engine(nome="Spot Gold", tf="HOUR", auto_restart=False)
        eng.start(3558.0, "SHORT")
        lvls = _livelli_intracandela_ombra(eng, 3565.0, 3576.0)
        self.assertIn(3573.0, lvls)


if __name__ == "__main__":
    unittest.main(verbosity=2)
