import os
import sys
import tempfile
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from oneshot_deals_manager import registra_deal_oneshot
from trend_deals_manager import filtra_posizioni_trend_ig, registra_deal_trend


class TestTrendStopIsolation(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()

    def test_trend_stop_only_targets_trend_deals_and_exact_epic(self):
        epic_gold_eur = "CS.D.CFEGOLD.CBE.IP"
        epic_gold_usd = "CS.D.CFEGOLD.CEB.IP"

        registra_deal_trend(self.test_dir, epic_gold_eur, "DEAL_TREND_CORE", label="Core Gold")
        registra_deal_oneshot(self.test_dir, epic_gold_eur, "DEAL_ONESHOT_SAME_EPIC", label="OneShot Same Epic")
        registra_deal_oneshot(self.test_dir, epic_gold_usd, "DEAL_ONESHOT_USD", label="OneShot USD")

        pos_ig = [
            {
                "market": {"epic": epic_gold_eur, "instrumentName": "Spot Gold (E1 Contract)"},
                "position": {"dealId": "DEAL_TREND_CORE", "direction": "BUY", "size": 4.0},
            },
            {
                "market": {"epic": epic_gold_eur, "instrumentName": "Spot Gold (E1 Contract)"},
                "position": {"dealId": "DEAL_ONESHOT_SAME_EPIC", "direction": "SELL", "size": 5.0},
            },
            {
                "market": {"epic": epic_gold_usd, "instrumentName": "Spot Gold ($1)"},
                "position": {"dealId": "DEAL_ONESHOT_USD", "direction": "BUY", "size": 5.0},
            },
            {
                "market": {"epic": epic_gold_eur, "instrumentName": "Spot Gold (E1 Contract)"},
                "position": {"dealId": "DEAL_RANGE_OR_MANUAL", "direction": "BUY", "size": 2.0},
            },
        ]

        dati_mem = {"posizioni_core": [{"ticket": "DEAL_TREND_CORE"}], "posizioni_incr": [{"ticket": "DEAL_TREND_INCR"}]}
        matched = filtra_posizioni_trend_ig(
            pos_ig,
            self.test_dir,
            "Spot Gold",
            epic=epic_gold_eur,
            dati_strumento=dati_mem,
            excluded_deals={"DEAL_ONESHOT_SAME_EPIC", "DEAL_ONESHOT_USD"},
        )
        self.assertEqual([p["position"]["dealId"] for p in matched], ["DEAL_TREND_CORE"])

    def test_trend_stop_does_not_hit_substring_epic_when_registry_shared(self):
        epic_gold_eur = "CS.D.CFEGOLD.CBE.IP"
        epic_gold_usd = "CS.D.CFEGOLD.CEB.IP"

        # Anche se per errore ci fosse un ticket in memoria senza filtro epic,
        # epic=epic_gold_eur deve scartare Spot Gold ($1) (nome contiene "Spot Gold").
        registra_deal_trend(self.test_dir, epic_gold_usd, "DEAL_WRONG_EPIC", label="Wrong Epic")

        pos_ig = [
            {
                "market": {"epic": epic_gold_usd, "instrumentName": "Spot Gold ($1)"},
                "position": {"dealId": "DEAL_WRONG_EPIC", "direction": "BUY", "size": 5.0},
            },
        ]
        matched = filtra_posizioni_trend_ig(pos_ig, self.test_dir, "Spot Gold", epic=epic_gold_eur)
        self.assertEqual(matched, [])

    def test_trend_stop_empty_when_no_trend_deals_exist(self):
        epic_us500_eur = "IX.D.SPTRD.IBE.IP"
        pos_ig = [
            {
                "market": {"epic": epic_us500_eur, "instrumentName": "US 500 Cash (1€)"},
                "position": {"dealId": "DEAL_MANUAL_ONLY", "direction": "BUY", "size": 5.0},
            },
        ]
        matched = filtra_posizioni_trend_ig(pos_ig, self.test_dir, "US 500 Cash", epic=epic_us500_eur, dati_strumento={})
        self.assertEqual(matched, [])


if __name__ == "__main__":
    unittest.main()
