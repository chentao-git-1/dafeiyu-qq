"""Synthetic names and frame descriptions, with no profile reads or image generation."""
import unittest

from dafeiyu.life import peer_looks as looks, portrait_traits as traits


class PhotoNameBoundaries(unittest.TestCase):
    def test_self_name_is_one_span_even_with_single_character_peers(self):
        for name,text in (("听","只拍听澜"),("澜","听澜穿着雨衣"),("陈","画陈听澜站在窗边"),
                          ("陈听","陈听澜站在窗边"),("澜","陈听澜的照片")):
            with self.subTest(name=name,text=text):
                index=traits.Index({"17":{"name":name}})
                self.assertEqual(list(index.mentions(text)),[])
                self.assertEqual(looks.subjects(index,text),[])
                self.assertEqual(index.resolve("画"+name+"站在窗边"),["17"])

    def test_aliases_and_request_fallback_use_the_same_boundaries(self):
        index=traits.Index({"17":{"name":"小湾","aliases":["听","澜","陈听"]},"28":{"name":"阿沫"}})
        self.assertEqual(index.subjects("两人并肩合影","画陈听澜和阿沫同框"),["28"])
        self.assertEqual(looks.subjects(index,"女孩站在窗边","只拍听澜"),[])
        self.assertEqual(looks.subjects(index,"女孩穿着雨衣","画听澜穿雨衣"),[])
        self.assertEqual(looks.subjects(index,"听澜和鱼友合照","画陈听澜和阿沫"),["28"])
        self.assertEqual(index.subjects("两人并肩",participants=["听澜"]),[])
        self.assertEqual(index.subjects("两人并肩",participants=["澜#17"]),["17"])
        self.assertEqual(index.resolve("鱼友陈听站在窗边"),["17"])
        self.assertNotIn("听澜",index.names)
        self.assertNotIn("陈听澜",index.names)

    def test_independent_mentions_keep_offsets_order_and_frame_roles(self):
        index=traits.Index({"17":{"name":"澜"},"28":{"name":"陈听"},"39":{"name":"阿沫"}})
        text="📷陈听澜站在窗边，澜#17和阿沫同框，陈听#28负责拍照，听澜穿风衣，澜坐着。"
        spans=[("17",text.index("澜#17"),4),("39",text.index("阿沫"),2),
               ("28",text.index("陈听#28"),5),("17",text.rindex("澜坐"),1)]
        self.assertEqual(list(index.mentions(text)),[(n,a,a+size) for n,a,size in spans])
        self.assertEqual(index.resolve(text),["17","39","28"])
        self.assertEqual(looks.subjects(index,text),["17","39"])
        self.assertEqual(looks.subjects(index,"陈听澜穿风衣，澜#17在镜头外"),[])

    def test_longer_registered_names_win_as_whole_labels(self):
        index=traits.Index({"17":{"name":"澜"},"28":{"name":"听澜月"},
                            "39":{"name":"陈听澜月"},"40":{"name":"阿沫","aliases":["小听澜"]}})
        text="听澜和听澜月、陈听澜月#39、小听澜同框"
        self.assertEqual([(n,text[a:b]) for n,a,b in index.mentions(text)],
                         [("28","听澜月"),("39","陈听澜月#39"),("40","小听澜")])
        self.assertEqual(looks.subjects(index,text),["28","39","40"])

    def test_alias_starting_earlier_cannot_take_part_of_a_full_name(self):
        index=traits.Index({"17":{"name":"澜"},"28":{"name":"小湾"},
                            "39":{"name":"和陈","aliases":["拍听","小陈听"]},"40":{"name":"听澜月"}})
        self.assertEqual(index.resolve("只拍听澜穿雨衣"),[])
        self.assertEqual(index.resolve("小湾和陈听澜站在一起"),["28"])
        self.assertEqual(index.resolve("小陈听澜站在窗边"),[])
        self.assertEqual(index.resolve("拍听澜月和和陈#39同框"),["40","39"])

    def test_ids_disambiguate_peers_without_splitting_self_names(self):
        index=traits.Index({"17":{"name":"澜"},"28":{"name":"小湾","aliases":["澜"]},"39":{"name":"听"}})
        self.assertEqual(index.resolve("画澜站在窗边"),[])
        self.assertEqual(list(index.mentions("陈听澜站在窗边",{"28"})),[])
        self.assertEqual(index.subjects("澜和听澜合影","画澜#28与听澜同框"),["28"])
        self.assertEqual(index.resolve("画澜#17和听#39，旁边是#28"),["17","39","28"])
        self.assertEqual(index.resolve("澜#39、听#17、#404、#1234567890123"),[])
        self.assertEqual(index.resolve("听海，风起波澜，画陌"),[])


if __name__=="__main__":unittest.main(argv=[__file__])
