import os
import sys
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from macchinetta_trend.core_engine import Candle, CoreEngine


def _seed_flat_h1_engine(kj_level=1.2110, atr21_pips=12.0, size_i=4):
    eng = CoreEngine({
        "nome": "AUD/NZD",
        "timeframe": "HOUR",
        "pip_value": 0.0001,
        "size_i": size_i,
        "size_max": 10,
        "scala": 2,
        "auto_restart": True,
        "atr21_pips": atr21_pips,
        "max_kj_distance": None,
        "tk_periods": 21,
        "kj_periods": 55,
    })
    # Finestra Donchian 55 stabile (ancore +-60p al centro finestra cosi' KJ55 resta a kj_level durante il test)
    candles = [Candle(kj_level, kj_level + 0.0010, kj_level - 0.0010, kj_level) for _ in range(25)]
    candles.extend(Candle(kj_level, kj_level + 0.0060, kj_level - 0.0060, kj_level) for _ in range(5))
    candles.extend(Candle(kj_level, kj_level + 0.0010, kj_level - 0.0010, kj_level) for _ in range(25))
    eng.seed_history(candles)
    eng.is_running = True
    eng.current_direction = "FLAT"
    return eng


class TestTrendAntiFrulloEscape(unittest.TestCase):
    def test_level1_resets_after_two_consecutive_escaped_candles_and_enters_full_size_on_pullback(self):
        # Con ATR21=12 su H1, max_dist = 20.0 pip attorno a KJ (1.2110).
        eng = _seed_flat_h1_engine(kj_level=1.2110, atr21_pips=12.0, size_i=4)
        eng.af_level = 1
        eng.af_box_low = 1.2096
        eng.af_box_high = 1.2120
        eng.af_box_kj_ref = 1.2108

        # 1a candela in fuga (+22.4 pip rispetto a KJ 1.2110): non entra e resta af_level=1 (escape=1)
        kj_now = eng._calculate_donchian(55)
        self.assertAlmostEqual(kj_now, 1.2110, places=5)
        c1_close = round(kj_now + 0.00224, 5)
        ev1 = eng.on_candle_close(Candle(kj_now, c1_close + 0.0002, kj_now, c1_close), next_open_price=c1_close)
        self.assertEqual(ev1, [])
        self.assertEqual(eng.af_level, 1)
        self.assertEqual(eng.af_escape_candles, 1)

        # 2a candela consecutiva in fuga (+26.0 pip > 20.0 pip): reset Anti-Frullo!
        kj_after_1 = eng._calculate_donchian(55)
        c2_close = round(kj_after_1 + 0.00260, 5)
        ev2 = eng.on_candle_close(Candle(c1_close, c2_close + 0.0002, c1_close, c2_close), next_open_price=c2_close)
        self.assertEqual(ev2, [])
        self.assertEqual(eng.af_level, 0)
        self.assertEqual(eng.af_escape_candles, 0)
        self.assertIsNone(eng.af_box_high)

        # Pullback successivo entro <= 20.0 pip e chiusura verde: deve entrare a size PIENA (4, non Sonda 1)
        kj_after_2 = eng._calculate_donchian(55)
        c3_close = round(kj_after_2 + 0.00150, 5)
        ev3 = eng.on_candle_close(Candle(c3_close - 0.0003, c3_close + 0.0001, c3_close - 0.0004, c3_close), next_open_price=c3_close)
        auto_evs = [e for e in ev3 if e.get("type") == "auto_start"]
        self.assertEqual(len(auto_evs), 1)
        self.assertEqual(auto_evs[0]["size"], 4)
        self.assertFalse(auto_evs[0]["is_probe"])

    def test_single_spike_followed_by_pullback_preserves_level1_sonda(self):
        eng = _seed_flat_h1_engine(kj_level=1.2110, atr21_pips=12.0, size_i=4)
        eng.af_level = 1
        eng.af_box_low = 1.2096
        eng.af_box_high = 1.2120
        eng.af_box_kj_ref = 1.2108

        # Candela 1: spike > 20 pip (escape=1)
        kj1 = eng._calculate_donchian(55)
        c1_close = round(kj1 + 0.00230, 5)
        eng.on_candle_close(Candle(kj1, c1_close + 0.0001, kj1, c1_close), next_open_price=c1_close)
        self.assertEqual(eng.af_level, 1)
        self.assertEqual(eng.af_escape_candles, 1)

        # Candela 2: rientra rossa ma sopra KJ entro <= 20 pip -> non entra ma azzera escape mantenendo Liv.1
        kj2 = eng._calculate_donchian(55)
        c2_close = round(kj2 + 0.00120, 5)
        eng.on_candle_close(Candle(c2_close + 0.0004, c2_close + 0.0005, c2_close, c2_close), next_open_price=c2_close)
        self.assertEqual(eng.af_level, 1)
        self.assertEqual(eng.af_escape_candles, 0)

        # Candela 3: chiude verde <= 20 pip -> entra con Sonda 25% (size=1)
        kj3 = eng._calculate_donchian(55)
        c3_close = round(kj3 + 0.00150, 5)
        ev3 = eng.on_candle_close(Candle(c3_close - 0.0002, c3_close + 0.0001, c3_close - 0.0003, c3_close), next_open_price=c3_close)
        auto_evs = [e for e in ev3 if e.get("type") == "auto_start"]
        self.assertEqual(len(auto_evs), 1)
        self.assertEqual(auto_evs[0]["size"], 1)
        self.assertTrue(auto_evs[0]["is_probe"])

    def test_level2_resets_after_two_candles_beyond_brk_max_dist(self):
        # Con ATR21=12 su H1: max_cap=18p, brk_max_dist = 30.0 pip.
        eng = _seed_flat_h1_engine(kj_level=1.2110, atr21_pips=12.0, size_i=4)
        eng.af_level = 2
        eng.af_box_low = 1.2096
        eng.af_box_high = 1.2122
        eng.af_box_kj_ref = 1.2108

        # Candela dentro brk_max_dist (25p) ma body piccolo (<3p) non deve incrementare escape
        kj1 = eng._calculate_donchian(55)
        c1_c = round(kj1 + 0.00250, 5)
        eng.on_candle_close(Candle(c1_c - 0.0001, c1_c + 0.0001, c1_c - 0.0002, c1_c), next_open_price=c1_c)
        self.assertEqual(eng.af_level, 2)
        self.assertEqual(eng.af_escape_candles, 0)

        # Due candele consecutive > brk_max_dist (34p > 30p) -> sbloccano Box Liv.2
        kj2 = eng._calculate_donchian(55)
        c2_c = round(kj2 + 0.00340, 5)
        eng.on_candle_close(Candle(c2_c - 0.0005, c2_c + 0.0001, c2_c - 0.0006, c2_c), next_open_price=c2_c)
        self.assertEqual(eng.af_level, 2)
        self.assertEqual(eng.af_escape_candles, 1)

        kj3 = eng._calculate_donchian(55)
        c3_c = round(kj3 + 0.00340, 5)
        eng.on_candle_close(Candle(c3_c - 0.0005, c3_c + 0.0001, c3_c - 0.0006, c3_c), next_open_price=c3_c)
        self.assertEqual(eng.af_level, 0)
        self.assertEqual(eng.af_escape_candles, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
