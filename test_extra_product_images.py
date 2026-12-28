import unittest
from extra_product_images import single, title, page_matches

class Page:
    def get_text(self,*args,**kwargs):
        return {'blocks':[{'lines':[{'bbox':(40,175,120,190),'spans':[{'text':'Test melk','font':'ExtraRound-Medium','size':16}]}]}]}
    def get_image_info(self,**kwargs):
        return self.images

class Tests(unittest.TestCase):
    def test_guard(self):
        p=Page()
        o={'brand':'Test','name':'melk','package':'1 l','basis':'package','priceOre':100}
        p.images=[dict(xref=1,bbox=(10,10,150,145))]
        self.assertEqual(list(page_matches(p,[o])),[(1,o)])
        for patch in [dict(brand='other'),dict(package='1-2 l'),dict(name='melk/juice'),dict(variant='lett'),dict(package=None)]:
            self.assertFalse(list(page_matches(p,[dict(o,**patch)])))
        self.assertFalse(list(page_matches(p,[o,dict(o,package='2 l')])))
        p.images.append(dict(xref=2,bbox=(45,1,143,140)))
        self.assertFalse(list(page_matches(p,[o])))
