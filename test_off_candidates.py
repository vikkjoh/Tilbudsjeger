import unittest
from off_candidates import match
o=dict(store='KIWI',id='demo',brand='Eksempel',name='Melk',package='1 l',basis='package')
r=dict(brands='Eksempel',quantity='1L',code='1234567890123',countries_tags=['en:norway'],
       product_name=[dict(lang='nb',text='Melk')],images=[dict(key='front_nb',rev=2,imgid=1),dict(key='1',uploader='tester')])
class Tests(unittest.TestCase):
    def test_strict(self):
        self.assertEqual(match(o,[r])['author'],'tester')
        for patch in [dict(variant='lett'),dict(package='2 l'),dict(brand='Annet'),dict(package=None),dict(name='Melk/juice')]:
            self.assertIsNone(match(dict(o,**patch),[r]))
    def test_ambiguous(self):
        self.assertIsNone(match(o,[r,dict(r,code='1234567890124')]))
        for patch in [dict(images=[]),dict(countries_tags=[]),dict(product_name=[dict(lang='nb',text='Melk lett')])]:
            self.assertIsNone(match(o,[dict(r,**patch)]))
