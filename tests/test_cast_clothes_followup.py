"""Only the named wearer can substitute borrowed clothes in the current frame."""
import copy
import json
import unittest

from dafeiyu.life import peer_looks as looks


SHOT = ("听澜自己的家里，客厅沙发旁，小湾穿着听澜那件雾蓝色绒面长褙子，"
        "白色绒边，下面灰粉色裙子，蓝色长发，坐在沙发上，中景")


def peer(role="小湾#101", outfit="棕色棉服和牛仔裤"):
    return {"角色": role, "鱼世界名片": {"外貌": "圆脸，茶色短发"},
            "本次查到的衣饰": {"穿着": outfit, "配饰": "银色耳饰"}}


def project(rows, subject, request="再来一张"):
    mode = looks.mode(subject, request, False)
    brief = looks.guidance(rows, mode, subject=subject, request=request)
    packet = json.loads(brief[brief.index("{"):])
    return packet, brief


class BorrowedClothes(unittest.TestCase):
    def test_fleece_coat_and_skirt_keep_their_spelling_and_exclude_the_trim(self):
        for skirt in ("百迭裙", "百叠裙", "百褶裙"):
            for draft, real in (
                (f"小湾穿上了听澜那件雾蓝加绒长褙子，白绒毛滚边贴着手，配灰粉{skirt}，站在客厅",
                 "小湾，白绒毛滚边贴着手，站在客厅"),
                (f"小湾穿着听澜那件雾蓝加绒长褙子，白绒毛滚边，下面灰粉{skirt}，坐在沙发",
                 "小湾，坐在沙发"),
            ):
                with self.subTest(draft=draft):
                    label = f"雾蓝加绒长褙子、灰粉{skirt}"
                    packet, guide = project([peer()], draft, "只拍小湾试穿你的衣服")
                    row, = packet["出镜鱼友"]
                    self.assertEqual(row.get("借穿衣物"), label)
                    self.assertEqual(looks.borrowed_garment(label), label)
                    self.assertEqual(looks.reconcile_draft(draft, guide), draft)
                    extra = "，另一只手拿着书，小河穿着绿色夹克，椅背挂着灰粉百迭裙"
                    people = [peer(), peer("小河#202", "绿色夹克")]
                    _, guide = project(people, draft + extra, "按小湾实际穿搭拍")
                    self.assertEqual(looks.reconcile_draft(draft + extra, guide), real + extra)

    def test_a_new_actor_or_prop_breaks_the_garment_pair(self):
        top = "小湾穿着听澜那件雾蓝加绒长褙子"
        for tail in ("，白绒毛滚边贴着小河的手，配灰粉百迭裙", "，白绒毛滚边，灰粉百迭裙放在桌上",
                     "，白绒毛滚边，另一只手拿着灰粉百叠裙", "，白绒毛滚边，小河穿灰粉百迭裙"):
            draft = top + tail
            row, = project([peer()], draft)[0]["出镜鱼友"]
            self.assertEqual(row.get("借穿衣物"), "雾蓝加绒长褙子")
            _, guide = project([peer()], draft, "按小湾实际穿搭拍")
            self.assertEqual(looks.reconcile_draft(draft, guide), "小湾" + tail)
        for value in ("白绒毛滚边", "雾蓝加绒长褙子、白绒毛滚边贴着手", "雾蓝加绒长褙子、灰粉百迭裙、短裙"):
            self.assertEqual(looks.borrowed_garment(value), "")

    def test_owner_is_not_a_second_wearer(self):
        for action, label in (("穿着听澜那件雾蓝色绒面长褙子", "雾蓝色绒面长褙子"),
                              ("穿上了听澜那件雾蓝色绒面长褙子", "雾蓝色绒面长褙子"),
                              ("穿着陈听澜的长褙子", "长褙子"), ("借穿听澜的灰粉色襦裙", "灰粉色襦裙"),
                              ("试穿听澜的百褶裙", "百褶裙")):
            subject = SHOT.replace("穿着听澜那件雾蓝色绒面长褙子", action)
            rows = [peer()]
            original = copy.deepcopy(rows)
            with self.subTest(action=action):
                self.assertEqual(looks.borrowed_roles(rows, subject, "再来一张"), {"小湾#101"})
                packet, brief = project(rows, subject)
                self.assertEqual(packet["场景类型"], "当下场景")
                row, = packet["出镜鱼友"]
                self.assertIs(row["本轮借穿"], True)
                self.assertEqual(row["借穿衣物"], label + ("、灰粉色裙子" if "褙子" in label else ""))
                self.assertEqual(row["鱼世界名片"], original[0]["鱼世界名片"])
                self.assertEqual(row["本次查到的衣饰"], {"配饰":"银色耳饰"})
                self.assertNotIn("棕色棉服", brief)
                self.assertEqual(looks.reconcile_draft(subject, brief), subject)
                self.assertEqual(rows, original)

    def test_another_sitter_keeps_their_own_current_outfit(self):
        rows = [peer("小河#202", "绿色夹克"), peer()]
        shot = SHOT + "，另一只手拿着书，听澜在镜中，小河穿着红毛衣站在窗边"
        packet, brief = project(rows, shot, "拍三人同框")
        other, wearer = packet["出镜鱼友"]
        self.assertEqual(other, rows[0])
        self.assertTrue(wearer["本轮借穿"])
        self.assertEqual(looks.reconcile_draft(shot, brief), shot.replace("穿着红毛衣", ""))
        self.assertEqual(looks.borrowed_roles(rows, "小湾和小河在沙发旁", "让小河试穿你的长褙子"), {"小河#202"})

    def test_same_name_needs_the_tag_and_an_ambiguous_pronoun_is_not_a_selection(self):
        rows = [peer(), peer("小湾#202", "绿色夹克")]
        self.assertEqual(looks.borrowed_roles(rows, SHOT, ""), set())
        self.assertEqual(looks.borrowed_roles(rows, SHOT.replace("小湾", "小湾#202"), ""), {"小湾#202"})
        self.assertEqual(looks.borrowed_roles(rows, SHOT.replace("小湾", "她"), ""), set())
        self.assertEqual(looks.borrowed_roles(rows, SHOT.replace("小湾", "小湾#404"), ""), set())
        self.assertEqual(looks.borrowed_roles(rows, SHOT.replace("小湾", "小河#101"), ""), set())

    def test_explicit_live_request_removes_only_the_bound_loan(self):
        for draft in (SHOT, SHOT.replace("穿着", "穿上了"),
                      SHOT.replace("雾蓝色绒面长褙子，白色绒边，下面灰粉色裙子", "长褙子，灰粉裙")):
            text = draft + "，听澜站在旁边，椅背挂着灰粉裙"
            packet, guide = project([peer()], text, "按小湾实际穿搭拍")
            self.assertEqual(packet["出镜鱼友"], [peer()])
            self.assertEqual(looks.reconcile_draft(text, guide),
                             "听澜自己的家里，客厅沙发旁，小湾，蓝色长发，坐在沙发上，中景，听澜站在旁边，椅背挂着灰粉裙")

    def test_hint_is_restricted_to_garments_not_prose(self):
        for draft in ("小湾穿着听澜那件特殊款式外套，坐在沙发旁", "小湾试穿听澜的衣服"):
            row, = project([peer()], draft)[0]["出镜鱼友"]
            self.assertTrue(row["本轮借穿"])
            self.assertNotIn("借穿衣物", row)
        row, = project([peer()], "小湾穿着听澜的长褙子，灰粉裙放在桌边")[0]["出镜鱼友"]
        self.assertEqual(row["借穿衣物"], "长褙子")

    def test_only_generic_requests_take_details_from_the_same_named_current_wearer(self):
        generic = "只拍小湾试穿你的衣服"
        row, = project([peer()], SHOT, generic)[0]["出镜鱼友"]
        self.assertEqual(row["借穿衣物"], "雾蓝色绒面长褙子、灰粉色裙子")
        for specified in ("长褙子", "红色外套"):
            row, = project([peer()], SHOT, "让小湾试穿你的" + specified)[0]["出镜鱼友"]
            self.assertEqual(row["借穿衣物"], specified)
        for draft in (SHOT.replace("小湾", "小河"), SHOT.replace("小湾", "她"),
                      SHOT.replace("穿着", "没有穿着"), SHOT + "，小湾穿着听澜的红色外套",
                      SHOT + "\n本轮完整画面描述：小湾坐在窗边"):
            row = project([peer(), peer("小河#202")], draft, generic)[0]["出镜鱼友"][0]
            self.assertTrue(row["本轮借穿"])
            self.assertNotIn("借穿衣物", row)
        other, wearer = project([peer(), peer("小河#202")], SHOT, "小河试穿你的长褙子")[0]["出镜鱼友"]
        self.assertNotIn("本轮借穿", other)
        self.assertEqual(wearer["借穿衣物"], "长褙子")

    def test_review_only_accepts_one_or_two_exact_controlled_terms(self):
        for label in ("褙子", "灰粉裙", "雾蓝色绒面长褙子、灰粉色百褶裙", "蓝色襦裙"):
            self.assertEqual(looks.borrowed_garment(label), label)
        for value in (None, 1, True, [], {}, "", "长褙子、", "、长褙子", "褙子、、灰粉裙",
                      "褙子、红裙、白衬衫", "褙子,灰粉色裙子", "褙子，灰粉色裙子", "长褙子和裙子",
                      "小湾穿着长褙子", "长褙子，坐在沙发旁", "听澜#102的裙子", "长褙子\n", "裙" * 65):
            self.assertEqual(looks.borrowed_garment(value), "")

    def test_location_colours_props_ordinary_dress_and_negation(self):
        for text in ("听澜的家，小湾穿着雾蓝色绒面长褙子，下面灰粉色裙子",
                     "小湾穿着鱼尾裙，听澜系着围裙", "小湾拿着听澜的褙子", "小湾帮听澜穿上裙子",
                     "小湾不穿听澜的褙子", "小湾没有试穿听澜的百褶裙", "小湾穿着自己的衣服",
                     "听澜在小湾身旁穿上自己的褙子", "小湾看着穿着听澜的长褙子的玩偶"):
            with self.subTest(text=text):
                self.assertEqual(looks.borrowed_roles([peer()], text, ""), set())
                self.assertEqual(project([peer()], text)[0]["出镜鱼友"], [peer()])
        for request in ("按鱼友实际穿搭拍", "按小湾现在的实穿拍", "不要让小湾穿听澜的裙子", "不要借穿"):
            self.assertFalse(looks.borrowed_roles([peer()], SHOT, request))
            self.assertEqual(project([peer()], SHOT, request)[0]["出镜鱼友"], [peer()])

    def test_costume_memory_and_creative_requests_keep_their_modes(self):
        for request, mode in (("给小湾换成紫色连衣裙", "指定造型"), ("沿用原图", "指定造型"),
                              ("复刻昨天的照片", "回忆或复刻"), ("想象梦里的样子", "自由创作")):
            packet, _ = project([peer()], "小湾坐在沙发上", request)
            self.assertEqual(packet["场景类型"], mode)
            self.assertNotIn("本轮借穿", packet["出镜鱼友"][0])


if __name__ == "__main__":
    unittest.main(argv=[__file__])
