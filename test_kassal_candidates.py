import unittest
from unittest.mock import patch
from kassal_candidates import identify, photo, collect

offer = dict(id='sample', store='REMA 1000', name='Grandiosa Original',
             brand='Grandiosa', package='575 g', basis='package')
row = dict(ean='7039010019804', name='Grandiosa Original 575g', brand='Orkla')
product = dict(code=row['ean'], product_name=offer['name'], brands='Orkla', quantity='575 g',
               images={'front_nb':dict(imgid='1',rev=86),'1':dict(uploader='sample')})


class Tests(unittest.TestCase):
    def test_duplicates(self):
        self.assertEqual(identify(offer, dict(data=[row,row])), row['ean'])

    def test_ambiguous(self):
        self.assertIsNone(identify(offer, dict(data=[row,dict(row,ean='7037150123016')])))
        self.assertIsNone(identify(offer, dict(data=[row],meta={'last_page':2})))

    def test_reject(self):
        for change in [dict(ean='7039010019805'),dict(name='Grandiosa Original 500g'),
                       dict(name='Grandiosa Original Mini 575g'),dict(name='Original 575g'),
                       dict(weight=500, weight_unit='g'),dict(is_medicine=True)]:
            self.assertIsNone(identify(offer,dict(data=[dict(row, **change)])))

    def test_off(self):
        self.assertIsNone(photo(offer,row['ean'],dict(product,quantity='500g')))
        self.assertIsNone(photo(offer,row['ean'],dict(product,code='7037150123016')))

    @patch('kassal_candidates.time.sleep')
    @patch('kassal_candidates.get',side_effect=[dict(data=[row]),dict(product=product)])
    def test_scope(self, get, sleep):
        result = collect(dict(edition={},offers=[offer,offer]), 'sample')
        self.assertEqual(len(result['rows']),2)
        self.assertEqual(get.call_count,2)
        self.assertTrue(get.call_args_list[0].args[0].startswith('https://kassal.app/'))
        self.assertEqual(get.call_args_list[1].args[1],{})
