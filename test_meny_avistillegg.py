import unittest
from meny_avistillegg import supplement


class Avis(unittest.TestCase):
    def setUp(self):
        self.base = {"edition": {}, "offers": [{"name":"Annen vare", "store":"KIWI"},
            {"store":"MENY","name":"Vare","catalogId":"N7llx6GE",
             "period":{"from":"2026-12-28","to":"2026-12-31"}}]}
        self.now = "2026-12-30"

    def test_coverage(self):
        data = supplement(self.base,self.now)
        rows = data["offers"][2:]
        self.assertEqual(len(rows),16)
        self.assertEqual(len({r["id"] for r in rows}),16)
        self.assertEqual(sum(r["priceOre"] is not None for r in rows),3)
        self.assertEqual(sum(bool(r.get("bundleLabel")) for r in rows),7)
        self.assertEqual(sum(r["memberRequired"] for r in rows),2)
        self.assertEqual(sum(bool(r.get("campaignDiscountPct")) for r in rows),4)
        self.assertEqual(supplement(data,self.now),data)
        self.assertEqual(supplement(data,"2027-01-01"),self.base)

    def test_wrong_catalog(self):
        self.base["offers"][1]["catalogId"]="ny"
        self.assertEqual(supplement(self.base,self.now),self.base)

    def test_api_match(self):
        row = dict(supplement(self.base,self.now)["offers"][-1])
        del row["verifiedBy"]
        self.base["offers"].append(row)
        self.assertEqual(len(supplement(self.base,self.now)["offers"]),18)
