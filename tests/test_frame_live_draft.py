"""Synthetic two-person shots with a multi-item outfit in a single verified field."""
import copy
import unittest

from dafeiyu.life import peer_looks as looks


OWN = "蓝白格子睡衣和睡裤、灰色毛绒拖鞋"
COAT = "卡其色灯芯绒翻领短棉服"
KNIT = "燕麦色圆领毛衣"
SCARF = "燕麦色粗针织围巾"
WORN = "深灰色针织围巾"
LIVE = KNIT + "；墨绿色百褶长裙；棕色鞋，戴着一顶黑色毛线帽，围着一条" + WORN + "，戴着一双黑色棉手套"
SHOT = (f"听澜和小湾坐在长椅上，听澜穿{OWN}，蓝紫色长发披在肩膀，"
        f"小湾蓝色长发发尾微卷、发夹、鱼鳍、蓝眼睛，穿{COAT}、{KNIT}，围着{SCARF}，两人看着夕阳")


def peer(tag="小湾#101", worn=LIVE, accessories=""):
    return {"角色": tag, "本次查到的衣饰": {"穿着": worn, "配饰": accessories}}


def render(draft, *rows, request="拍你们俩吧"):
    mode = looks.mode(draft, request, False)
    guide = looks.guidance(rows, mode, subject=draft, request=request)
    return looks.reconcile_draft(draft, guide)


class LiveDraft(unittest.TestCase):
    def test_only_the_conflicting_layer_and_scarf_change(self):
        prefix = f"陈听澜此刻的生活照。取景地点：长椅。听澜的实际穿着是{OWN}。动作与场景："
        actual = SHOT.replace(COAT + "、", "").replace(SCARF, WORN)
        row = peer()
        before = copy.deepcopy(row)
        for head in ("", prefix):
            self.assertEqual(render(head + SHOT, row), head + actual)
            self.assertEqual(render(head + actual, row), head + actual)
        self.assertEqual(row, before)
        self.assertEqual(render(SHOT, peer(worn=COAT + "；" + LIVE)), SHOT.replace(SCARF, WORN))

    def test_colours_are_local_to_the_item_not_the_whole_card(self):
        text = "小湾穿着红色圆领毛衣翻书，听澜在旁边"
        self.assertEqual(render(text, peer(worn="米白色圆领毛衣；红色长裙，围着一条红色围巾")),
                         "小湾翻书，听澜在旁边")
        self.assertEqual(render(text, peer(worn="圆领毛衣；深灰色长裙")), text)
        self.assertEqual(render(text, peer(worn="红色圆领毛衣；深灰色长裙")), text)
        self.assertEqual(render("小湾围着" + SCARF, peer(worn=KNIT, accessories=WORN)), "小湾围着" + WORN)

    def test_no_change_without_positive_unambiguous_scarf_evidence(self):
        text = "小湾围着" + SCARF
        for value in ("", "未核实", "围着一条针织围巾", "手里拿着" + WORN, "没有围着" + WORN,
                      "围巾挂在椅背上", "围着一条" + WORN + "，围着一条红色围巾"):
            for row in (peer(worn=KNIT + "，" + value), peer(worn=KNIT, accessories=value)):
                with self.subTest(value=value):
                    self.assertEqual(render(text, row), text)
        self.assertEqual(render(text, peer(accessories="红色围巾")), text)
        self.assertEqual(render(SHOT, peer(worn="未核实")), SHOT)

    def test_conjunctions_do_not_turn_held_removed_or_foreign_items_into_worn_ones(self):
        text = "小湾围着" + SCARF
        for prefix in ("手里拎着棉帽和", "手里拿着灰毛衣、", "没有戴手套和", "拿着一顶黑色毛线帽与",
                       "陈听澜的毛衣和", "摘下帽子、"):
            evidence = prefix + WORN
            for row in (peer(worn=KNIT + "，" + evidence), peer(worn=KNIT, accessories=evidence)):
                with self.subTest(evidence=evidence, field=row["本次查到的衣饰"]):
                    self.assertEqual(render(text, row), text)
        for row in (peer(), peer(worn=KNIT + "；" + WORN), peer(worn=KNIT, accessories=WORN)):
            self.assertEqual(render(text, row), "小湾围着" + WORN)

    def test_props_commands_negation_and_other_people_survive(self):
        for text in (f"小湾拿着{COAT}和{SCARF}", f"小湾把{COAT}搭在椅背上，手里拎着{SCARF}",
                     f"小湾没有穿{COAT}，不围着{SCARF}", f"小湾抱着穿着{COAT}的玩偶",
                     f"让小湾穿{COAT}，围着{SCARF}", f"小湾和听澜并肩，围着{SCARF}",
                     f"听澜围着{SCARF}，小湾看着她", f"小湾旁边的店员围着{SCARF}",
                     f"小湾的{COAT}挂在墙上，听澜拿着{SCARF}"):
            with self.subTest(text=text):
                self.assertEqual(render(text, peer()), text)

    def test_designated_and_borrowed_looks_and_multiple_sitters(self):
        for request in ("让小湾穿上卡其色棉服，搭配燕麦色围巾", "沿用原图", "复刻昨天的照片", "画梦里的场景"):
            self.assertEqual(render(SHOT, peer(), request=request), SHOT)
        borrowed = SHOT.replace(f"穿{COAT}、{KNIT}", "穿着听澜那件雾蓝加绒长褙子")
        self.assertEqual(render(borrowed, peer()), borrowed)
        text = f"小湾#101围着{SCARF}，小湾#202围着{SCARF}，小湾围着{SCARF}"
        self.assertEqual(render(text, peer(), peer("小湾#202", KNIT + "，围着一条" + SCARF)),
                         text.replace(SCARF, WORN, 1))


if __name__ == "__main__":
    unittest.main(argv=[__file__])
