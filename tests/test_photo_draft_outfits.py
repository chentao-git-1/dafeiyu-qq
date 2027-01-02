"""Synthetic drafts and assembled cast guidance only, with no city or model calls."""
import copy
import json
import unittest

from dafeiyu.life import peer_looks as looks, portrait_traits as traits


def person(role="小湾#101", outfit="格子睡衣"):
    row = {"角色": role, "鱼世界名片": {"外貌": "圆脸，茶色短发"}}
    if outfit:
        row["本次查到的衣饰"] = {"穿着": outfit, "配饰": "银色发夹"}
    return row


def current(*rows):
    return looks.guidance(rows, "当下场景")


class DraftOutfits(unittest.TestCase):
    def test_explicit_self_only_blocks_request_fallback_but_not_a_real_peer(self):
        index = traits.Index({"9": {"name": "阿沫"}})
        for name in ("听澜", "陈听澜"):
            for draft in (f"只拍{name}站在窗边", f"仅{name}坐在桌前", f"{name}的单人照，站在窗边"):
                self.assertEqual(looks.subjects(index, draft, "画阿沫"), [])
            self.assertEqual(looks.subjects(index, f"{name}和阿沫#9合影", "画阿沫"), ["9"])
        self.assertEqual(looks.subjects(index, "短发女孩站在窗边", "画阿沫"), ["9"])

    def test_observation_is_not_a_change(self):
        for request in ("帮我拍她穿的衣服", "看看她穿着的外套", "拍她穿的那件毛衣", "看看她穿什么衣服",
                        "帮我拍她今天穿上的衣服"):
            with self.subTest(request=request):
                self.assertEqual(looks.mode("小湾在窗边", request, False), "当下场景")
        for request in ("给她换上浅蓝长裙", "今天给小湾穿上紫色连衣裙", "让小湾改穿红色外套",
                        "拍她穿的衣服，再把她换成蓝色裙子", "沿用原图的造型", "给小湾换成棉服",
                        "请让她穿蓝色夹克", "今天给她穿上棉袄", "今天让她穿红毛衣"):
            with self.subTest(request=request):
                self.assertEqual(looks.mode("小湾", request, False), "指定造型")
        self.assertEqual(looks.mode("小湾", "帮我拍她穿的衣服", True), "指定造型")
        self.assertEqual(looks.mode("小湾", "照实际穿搭拍", True), "当下场景")
        self.assertEqual(looks.mode("小湾", "拍她昨天穿的衣服", False), "回忆或复刻")
        self.assertEqual(looks.mode("梦里的小湾", "拍下她穿的衣服", False), "自由创作")

    def test_only_clothing_is_removed_across_connected_layers(self):
        text = "小湾一个人睡在沙发上，身上裹着棉服，里面是毛衣，牛仔裤，围巾搭在旁边"
        guide = current(person())
        for behind in (True, False):
            cleaned = looks.reconcile_draft(text, guide, photographer_only=behind)
            self.assertEqual(cleaned, "小湾一个人睡在沙发上，围巾搭在旁边")
            self.assertEqual(looks.reconcile_draft(cleaned, guide, photographer_only=behind), cleaned)
        self.assertIn("格子睡衣", guide)
        self.assertIn("银色发夹", guide)

    def test_old_layers_separated_by_appearance_in_a_single_shot(self):
        guide = current(person())
        for garment in ("旧棉服", "厚棉服", "一件浅棕色的薄棉服", "灰毛衣"):
            text = f"小湾穿着{garment}和牛仔裤，在窗边翻书"
            self.assertEqual(looks.reconcile_draft(text, guide), "小湾，在窗边翻书")
        text = "小湾一个人睡在沙发上，头发散开，身上裹着浅棕色棉服，里面是毛衣，牛仔裤，围巾搭在旁边"
        for behind in (False, True):
            self.assertEqual(looks.reconcile_draft(text, guide, photographer_only=behind),
                             "小湾一个人睡在沙发上，头发散开，围巾搭在旁边")
        props = "小湾一个人睡在沙发上，怀里是玩偶，身上裹着棉服，里面是毛衣，旁边摆着牛仔裤"
        self.assertEqual(looks.reconcile_draft(props, guide, photographer_only=True), props)

    def test_verified_prefix_other_people_and_props_survive(self):
        prefix = "陈听澜此刻的生活照。取景地点：图书馆。听澜的实际穿着是姜黄色毛衣。动作与场景："
        text = ("听澜穿着姜黄色毛衣靠在窗边，小湾#101穿着青绿薄毛衣和白裤子伸手拿书，"
                "小河穿着蓝色夹克，路人穿着灰色大衣，椅背搭着黑棉服，小湾抱着红色毛衣")
        guide = current(person(), person("小河#202", None))
        self.assertEqual(looks.reconcile_draft(prefix + text, guide),
                         prefix + text.replace("穿着青绿薄毛衣和白裤子", ""))

    def test_same_name_and_group_do_not_transfer_evidence(self):
        guide = current(person("小湾#101"), person("小湾#202", "蓝色夹克"))
        text = "小湾#101穿着蓝色夹克看书，小湾#202穿着蓝色夹克喝茶，小湾穿着毛衣，听澜穿着毛衣"
        self.assertEqual(looks.reconcile_draft(text, guide), text.replace("穿着蓝色夹克看书", "看书"))
        for text in ("小湾#303穿着毛衣", "小湾和听澜并肩，穿着毛衣", "她穿着棉服", "穿着红外套"):
            self.assertEqual(looks.reconcile_draft(text, guide, photographer_only=True), text)

    def test_explicit_wearers_in_the_same_clause(self):
        guide = current(person(), person("蓝团#202", "蓝色夹克"))
        text = "小湾穿着旧棉服和蓝团穿着蓝色夹克一起合影，听澜手里拿着毛衣"
        self.assertEqual(looks.reconcile_draft(text, guide), text.replace("穿着旧棉服", ""))
        text = "小湾穿着旧棉服和听澜合影"
        self.assertEqual(looks.reconcile_draft(text, guide), "小湾和听澜合影")
        for text in ("小湾和蓝团穿着红毛衣", "小湾和听澜穿着外套", "小湾捧着纸箱，里面是毛衣",
                     "小湾抱着娃娃，身上裹着棉服", "让小湾穿红毛衣", "别让小湾穿红毛衣", "小湾穿红外套要拍清楚"):
            self.assertEqual(looks.reconcile_draft(text, guide), text)

    def test_specific_conflicts_and_explicit_cues(self):
        guide = current(person(outfit="靛蓝色夹克"))
        text = "小湾穿着红色夹克坐在窗边，头戴毛线帽，手里拿着黄色毛衣"
        self.assertEqual(looks.reconcile_draft(text, guide), text.replace("穿着红色夹克", ""))
        for text in ("小湾穿着蓝色夹克喝茶", "小湾穿着夹克靠窗", "小湾穿着靛蓝色夹克",
                     "小湾不穿毛衣", "小湾换成蓝裙子", "小湾要穿红毛衣", "小湾穿着的毛衣要拍清楚",
                     "小湾身上裹着毯子，牛仔裤放在沙发上", "小湾拿着穿着红毛衣的玩偶",
                     "小湾跟听澜合影，穿着红毛衣", "听澜穿着红毛衣，小湾拿着蓝衬衫"):
            with self.subTest(text=text):
                self.assertEqual(looks.reconcile_draft(text, guide), text)
        text = "她穿着黄色毛衣坐在窗边"
        self.assertEqual(looks.reconcile_draft(text, guide), text)
        self.assertEqual(looks.reconcile_draft(text, guide, photographer_only=True), "她坐在窗边")

    def test_missing_evidence_and_creative_modes_are_untouched(self):
        text = "小湾穿着黄色毛衣看书"
        for brief in ("", "{", "{}", "[]", "旧版", current(person(outfit=None)),
                      current(person(outfit="未核实")), current(person("小河#202")),
                      current({"角色":"小湾#101", "本次查到的衣饰":{"配饰":"发卡"}}),
                      *(looks.guidance([person()], mode) for mode in ("回忆或复刻", "指定造型", "自由创作"))):
            with self.subTest(brief=brief[-60:]):
                self.assertEqual(looks.reconcile_draft(text, brief, photographer_only=True), text)

    def test_mixed_biography_is_filtered_only_in_the_current_projection(self):
        row = person()
        row["鱼世界名片"] = {"外貌":"茶色短发的女孩平时穿酒红色大衣，琥珀色眼睛",
                             "标志":"常穿红色夹克的女孩戴着圆框眼镜"}
        row["鱼友自述"] = {"外貌":"银色长发，圆脸，平时穿粉裙"}
        row["我的想象"] = {"标志":"猫耳，身穿橙色外套，腰间有蓝色尾鳍"}
        row["听澜本次画法"] = "格子睡衣袖口卷起"
        other = person("小河#202", None)
        other["鱼世界名片"] = copy.deepcopy(row["鱼世界名片"])
        original = copy.deepcopy(row)
        brief = current(row, other)
        first, second = json.loads(brief[brief.index("{"):])["出镜鱼友"]
        self.assertNotRegex(str(first), "大衣|夹克|粉裙|外套")
        for detail in ("茶色短发", "女孩", "琥珀色眼睛", "圆框眼镜", "银色长发", "圆脸",
                       "猫耳", "蓝色尾鳍", "格子睡衣袖口卷起", "银色发夹"):
            self.assertIn(detail, str(first))
        self.assertEqual(second, other)
        self.assertEqual(row, original)
        for mode in ("回忆或复刻", "指定造型", "自由创作"):
            self.assertIn("酒红色大衣", looks.guidance([row], mode))

    def test_card_keeps_non_wearable_details_and_props(self):
        row = person()
        row["鱼世界名片"] = {"外貌":"圆脸女孩穿海军蓝棉服，手里抱着穿着毛衣的玩偶",
                             "标志":"银色长发平时穿一件厚实的外套戴眼镜"}
        guide = current(row)
        self.assertNotRegex(guide, "棉服|外套")
        self.assertIn("圆脸女孩，手里抱着穿着毛衣的玩偶", guide)
        self.assertIn("银色长发戴眼镜", guide)


if __name__ == "__main__":
    unittest.main(argv=[__file__])
