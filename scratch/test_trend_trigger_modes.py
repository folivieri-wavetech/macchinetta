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
        # Protezione KJ55: se rimbalza sopra la Kijun (con KJ ancora sopra trigger), resta in attesa
        self.assertEqual(valuta_trigger_trend("SHORT", "LIMIT", 7355.0, 7365.00, kj_val=7363.91), (False, "waiting_kj"))

    def test_limit_auto_invalidation_when_kj_crosses_level(self):
        # SELL LIMIT @ 7352 con live 7326.91:
        # - se KJ55 scende a 7345 (< 7352), armamento bloccato e trigger live annullato subito senza stand-by
        ok_s_bad, msg_s_bad = valida_armamento_trigger_trend("SHORT", "LIMIT", 7352.0, 7326.91, kj_val=7345.0)
        self.assertFalse(ok_s_bad)
        self.assertIn("KJ55", msg_s_bad)
        self.assertEqual(valuta_trigger_trend("SHORT", "LIMIT", 7352.0, 7326.91, kj_val=7345.0), (False, "invalidated_kj"))
        self.assertEqual(valuta_trigger_trend("SHORT", "LIMIT", 7352.0, 7353.00, kj_val=7345.0), (False, "invalidated_kj"))
        # Uguaglianza limite KJ55 == trigger resta valida
        self.assertEqual(valuta_trigger_trend("SHORT", "LIMIT", 7352.0, 7352.00, kj_val=7352.0), (True, "triggered"))

        # BUY LIMIT @ 7380 con live 7405:
        # - se KJ55 sale a 7390 (> 7380), armamento bloccato e trigger live annullato subito senza stand-by
        ok_l_bad, msg_l_bad = valida_armamento_trigger_trend("LONG", "LIMIT", 7380.0, 7405.0, kj_val=7390.0)
        self.assertFalse(ok_l_bad)
        self.assertIn("KJ55", msg_l_bad)
        self.assertEqual(valuta_trigger_trend("LONG", "LIMIT", 7380.0, 7405.0, kj_val=7390.0), (False, "invalidated_kj"))
        self.assertEqual(valuta_trigger_trend("LONG", "LIMIT", 7380.0, 7379.0, kj_val=7390.0), (False, "invalidated_kj"))
        # Anche senza live_price disponibile in armamento, la coerenza LIMIT vs KJ55 viene controllata
        self.assertFalse(valida_armamento_trigger_trend("LONG", "LIMIT", 7380.0, None, kj_val=7390.0)[0])
        # Uguaglianza limite KJ55 == trigger resta valida
        self.assertEqual(valuta_trigger_trend("LONG", "LIMIT", 7380.0, 7380.0, kj_val=7380.0), (True, "triggered"))

        # Gli ordini STOP NON vengono invalidati se KJ55 si trova oltre il livello trigger
        self.assertTrue(valida_armamento_trigger_trend("SHORT", "STOP", 7340.0, 7355.0, kj_val=7330.0)[0])
        self.assertEqual(valuta_trigger_trend("SHORT", "STOP", 7340.0, 7335.0, kj_val=7330.0), (False, "waiting_kj"))
        self.assertTrue(valida_armamento_trigger_trend("LONG", "STOP", 7390.0, 7370.0, kj_val=7400.0)[0])
        self.assertEqual(valuta_trigger_trend("LONG", "STOP", 7390.0, 7395.0, kj_val=7400.0), (False, "waiting_kj"))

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