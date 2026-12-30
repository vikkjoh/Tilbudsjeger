"""Tester med fiktive avisdata, uten nett eller API-nøkkel."""
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch, Mock

import mobil_aviski as m

MON = datetime(2027,1,4,5,tzinfo=m.OSLO)
THU = datetime(2027,1,7,5,tzinfo=m.OSLO)
PERIOD = {"from":"2027-01-04","to":"2027-01-10"}
URL = m.meny.IMAGE_BASE + "?page=1"


def raw(**values):
    row = dict.fromkeys(m.reader.ROW["properties"])
    row.update(name="Melk", brand="Tine", package="1,5 l", price="20,90",
               price_basis="package", evidence="Melk 20,90", member=False,
               uncertain=False, type="product", conditions=[])
    row.update(values)
    return row


def add(data, rows, review, store="KIWI"):
    m.accept(data,store,"abc",1,URL,PERIOD,"2027-01-04",rows,review)


class Tests(unittest.TestCase):
    def test_oslo(self):
        self.assertTrue(m.scheduled(MON))
        self.assertTrue(m.scheduled(THU))
        self.assertFalse(m.scheduled(MON.replace(day=5)))
        self.assertFalse(m.scheduled(MON.replace(day=10)))

    def test_duplicate(self):
        rows,review=[],[]
        add(raw(),rows,review)
        add(raw(),rows,review)
        self.assertEqual(len(rows),1)
        self.assertFalse(review)
        for changes in (dict(package="15 l"),dict(conditions=["Kun med kupong"]),
                        dict(price_basis="kg"),dict(price="24,90"),dict(before_price="29,90"),
                        dict(name="Melk original")):
            add(raw(**changes),rows,review)
        self.assertEqual(len(rows),1)
        self.assertEqual(len(review),6)
        add(raw(),rows,review,"MENY")
        self.assertEqual(len(rows),2)

    def test_campaign(self):
        rows,review=[],[]
        add(raw(name="Bleier",evidence="Bleier 2 for 1",price=None,bundle_label="2 for 1",type="campaign"),rows,review)
        add(raw(name="Taco",evidence="Taco 40 % bonus",price=None,bonus_pct=40,member=True),rows,review)
        add(raw(name="Pizza",evidence="Pizza 30 %",price=None,discount_pct=30),rows,review)
        self.assertEqual([r["priceOre"] for r in rows],[None]*3)
        self.assertEqual(rows[1]["section"],"MEDLEMSFORDELER")
        self.assertEqual(rows[2]["campaignDiscountPct"],30)

    def test_reject(self):
        rows,review=[],[]
        for r in [raw(uncertain=True),raw(evidence=None),raw(price="0"),raw(price="2 for 50"),
                  raw(price="2090"),raw(price=None,bundle_label=" "),raw(before_price="9,90–24,90"),raw(valid_to="2027-01-03"),raw(price_basis="unknown")]:
            add(r,rows,review)
        self.assertEqual(len(review),9)
        self.assertFalse(rows)

    def test_pages_without_prices(self):
        feed={"offers":[dict(store="KIWI",catalogId="abc")]}
        catalog=dict(id="abc",dealer_id=m.kiwi.DEALER_ID,run_from="2027-01-04T00:00:00+01:00",
                     run_till="2027-01-11T00:00:00+01:00",page_count=2)
        with patch.object(m.kiwi,"get_json",side_effect=[[catalog],[{"zoom":URL},{"zoom":URL+"2"}]]):
            result=list(m.catalogs("KIWI",feed,MON))
            self.assertEqual(len(result[0][2]),2)
            self.assertEqual(result[0][1],PERIOD)

    def test_cache_and_rebuild(self):
        feed={"offers":[]}
        response=Mock()
        response.json.return_value={"status":"completed","output":[{"content":[{
          "type":"output_text","text":json.dumps(dict(offers=[raw()],unclear=[]))}]}]}
        with patch.dict(m.os.environ,OPENAI_API_KEY="offline"), tempfile.TemporaryDirectory() as d, patch.object(m.vision,"CACHE",Path(d)), \
             patch.object(m.vision,"report",dict(calls=0,usage={},hits=0)), \
             patch.object(m,"catalogs",return_value=[("abc",PERIOD,[{"zoom":URL}])]), \
             patch.object(m.vision,"image",return_value=b"fake"), \
             patch.object(m.reader.requests,"post",return_value=response) as post:
            a=m.enhance(feed,MON,[])
            b=m.enhance(feed,THU,[])
            self.assertEqual(a,b)
            self.assertEqual(len(a["offers"]),2)
            self.assertEqual(post.call_count,1)
            with patch.object(m.vision,"image",return_value=b"changed"):
                m.enhance(feed,THU,[])
            self.assertEqual(post.call_count,2)

    def test_failed_page(self):
        feed={"offers":[{"store":"Extra","id":"old"}]}
        with patch.object(m,"catalogs",return_value=[("abc",PERIOD,[{"zoom":URL}])]), \
             patch.object(m.vision,"image",side_effect=OSError):
            review=[]
            with self.assertRaises(RuntimeError):
                m.enhance(feed,MON,review)
            self.assertEqual(len(feed["offers"]),1)
            self.assertEqual(len(review),2)

    def test_main_guards(self):
        with tempfile.TemporaryDirectory() as d, patch.object(m,"ROOT",Path(d)/"offers.json"), \
             patch.object(m.requests,"get") as get, patch.object(m,"datetime") as clock, \
             patch.dict(m.os.environ,APPROVED_RUN="yes",OPENAI_API_KEY="offline"):
            m.ROOT.write_text('{"edition":{},"offers":[]}')
            clock.now.return_value=MON.replace(day=6)
            m.main()
            get.assert_not_called()
            clock.now.return_value=MON
            with patch.dict(m.os.environ,APPROVED_RUN="no"):
                m.main()
                get.assert_not_called()
            get.return_value.json.return_value={"id":"wrong"}
            with self.assertRaises(ValueError):
                m.main()

    def test_keep_manual_and_api(self):
        rows,review=[],[]
        add(raw(),rows,review)
        rows[0].update(id="manual",verifiedBy="meny-flyer-v1")
        add(raw(),rows,review)
        add(raw(name="Ost",brand="Ost AS",package="200 g"),rows,review)
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[0]["id"],"manual")
        self.assertEqual(rows[1]["priceOre"],2090)
