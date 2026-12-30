import os
import sys
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from macchinetta_trend.core_engine import valida_armamento_trigger_trend, valuta_trigger_trend


class TestTrendTriggerModes(unittest.TestCase):
    def test_us500_sell_limit_arm_and_evaluation(self):
        # Live 7328.89, KJ55 7363.91, livello utente 7355
        ok_lim, msg_lim = valida_armamento_trigger_trend("SHORT", "LIMIT", 7355.0, 7328.89, kj_val=7363.91)
        self.assertTrue(ok_lim)
        self.assertIsNone(msg_lim)

        # Se per errore l'utente lascia STOP su 7355 (sopra live), la UI deve bloccare per evitare ingresso immediato
        ok_stop_bad, msg_stop_bad = valida_armamento_trigger_trend("SHORT", "STOP", 7355.0, 7328.89, kj_val=7363.91)
        self.assertFalse(ok_stop_bad)
        self.assertIn("LIMIT", msg_stop_bad)

        # Valutazione live SELL LIMIT @ 7355 con KJ 7363.91
        self.assertEqual(valuta_trigger_trend("SHORT", "LIMIT", 7355.0, 7328.89, kj_val=7363.91), (False, "waiting_price"))
        self.assertEqual(valuta_trigger_trend("SHORT", "LIMIT", 7355.0, 7355.00, kj_val=7363.91), (True, "triggered"))
        self.assertEqual(valuta_trigger_trend("SHORT", "LIMIT", 7355.0, 7358.00, kj_val=7363.91), (True, "triggered"))
        # Protezione KJ55: se rimbalza sopra la Kijun, non entra SHORT
        self.assertEqual(valuta_trigger_trend("SHORT", "LIMIT", 7355.0, 7365.00, kj_val=7363.91), (False, "waiting_kj"))

    def test_all_four_trigger_modes_and_legacy_default(self):
        # BUY STOP (> live & >= KJ)
        self.assertTrue(valida_armamento_trigger_trend("LONG", "STOP", 1.1050, 1.1000)[0])
        self.assertFalse(valida_armamento_trigger_trend("LONG", "STOP", 1.0950, 1.1000)[0])
        self.assertEqual(valuta_trigger_trend("LONG", "STOP", 1.1050, 1.1040, kj_val=1.1010), (False, "waiting_price"))
        self.assertEqual(valuta_trigger_trend("LONG", "STOP", 1.1050, 1.1052, kj_val=1.1010), (True, "triggered"))

        # BUY LIMIT (< live & >= KJ)
        self.assertTrue(valida_armamento_trigger_trend("LONG", "LIMIT", 1.1020, 1.1050)[0])
        self.assertFalse(valida_armamento_trigger_trend("LONG", "LIMIT", 1.1080, 1.1050)[0])
        self.assertEqual(valuta_trigger_trend("LONG", "LIMIT", 1.1020, 1.1040, kj_val=1.1000), (False, "waiting_price"))
        self.assertEqual(valuta_trigger_trend("LONG", "LIMIT", 1.1020, 1.1020, kj_val=1.1000), (True, "triggered"))
        self.assertEqual(valuta_trigger_trend("LONG", "LIMIT", 1.1020, 1.0990, kj_val=1.1000), (False, "waiting_kj"))

        # SELL STOP (< live & <= KJ) + default legacy None -> STOP
        self.assertTrue(valida_armamento_trigger_trend("SHORT", "STOP", 1.0950, 1.1000)[0])
        self.assertEqual(valuta_trigger_trend("SHORT", None, 1.0950, 1.0960, kj_val=1.1000), (False, "waiting_price"))
        self.assertEqual(valuta_trigger_trend("SHORT", None, 1.0950, 1.0949, kj_val=1.1000), (True, "triggered"))


if __name__ == "__main__":
    unittest.main(verbosity=2)