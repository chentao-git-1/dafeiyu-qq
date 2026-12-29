"""Ordinary departures, deliberate choices and ambiguous home inventory, offline."""
import unittest

import test_departure_bag as bag
import test_home_storage as home
from dafeiyu.world.home_storage import Home


CHUM="玉米窝料 chum-corn 1 袋（用了一些，还剩 4 份）（带在身上）"
BAIT="面饵 bait-dough 1 袋（用了一些，还剩 2 份）（身上带着 1 袋，用了一些，还剩 1 份）"
STORED="面饵 bait-dough 1 袋（用了一些，还剩 1 份）（1 格）"
RICE="白米饭（好吃） dish-11、dish-12、dish-13、dish-14、白米饭（特别好吃） dish-15、dish-16"
VEG="番茄 tomato 2 个、青菜 greens 1 把、土豆 potato 2 个"


def shelf(held=BAIT,stored=STORED,space=56):
    return Home.read(home.overview("客厅",held={"bait-dough":held},cabinet=stored,space=space),"家 · 客厅")


def kitchen(stock=RICE,slots=19,plates=""):
    raw=home.overview(stock=stock,food=VEG,slots=slots,plates=plates)
    return Home.read(raw,"家 · 厨房")


class Inventory(unittest.TestCase):
    def test_open_packets_are_proved_by_parts_but_moved_as_packets(self):
        h=shelf()
        move,=h.put_away("图书馆")
        self.assertEqual(move.arguments(),{"id":"leave-bait-dough","count":1})
        self.assertFalse(h.put_away("面饵"))
        self.assertFalse(h.put_away("钓鱼"))
        self.assertFalse(h.put_away("",{"bait-dough"}))
        self.assertFalse(shelf(space=60).put_away())
        merged=BAIT.split("（身上")[0]
        self.assertTrue(move.seen_in_stock(h,shelf(merged,merged+"（1 格）")))
        self.assertFalse(move.seen_in_stock(h,shelf(merged,STORED)))
        self.assertFalse(move.seen_in_stock(h,h))

    def test_incomplete_or_contradictory_parts_do_not_override_the_packet_count(self):
        for held,stored in (
            (BAIT.replace("2 份","3 份"),STORED),(BAIT.replace("2 份","1 份"),STORED),
            (BAIT.split("（身上")[0],STORED),(BAIT,STORED.replace("1 份","1 只")),
            (BAIT,STORED.replace("1 袋","1 盒")),(BAIT,STORED.replace("面饵","鱼饵")),
            (BAIT,STORED.replace("（用了一些，还剩 1 份）","")),
            (BAIT.replace("身上带着 1 袋","身上带着 0 袋"),STORED),
            (BAIT.replace("bait-dough","cat-food"),STORED.replace("bait-dough","cat-food")),
        ):
            with self.subTest(held=held,stored=stored):
                self.assertFalse(shelf(held,stored).put_away())

    def test_chum_is_gear_even_if_food_words_appear(self):
        h=shelf(CHUM.replace("玉米","虾肉"),"空的")
        self.assertEqual([x.action for x in h.put_away("去菜园")],["leave-chum-corn"])
        self.assertNotIn("chum-corn",h.foods(for_storage=True))
        for plan in ("钓鱼","打窝","窝料","chum-corn"):
            self.assertFalse(h.put_away(plan))
        self.assertFalse(h.put_away("",{"rod-bamboo"}))
        self.assertFalse(shelf().put_away("",{"chum-corn"}))

    def test_dish_groups_keep_all_ids_and_only_chill_the_outside_plate(self):
        h=kitchen("鸡蛋 egg 1 个（1 格）、"+RICE+"、牛奶 milk 1 瓶（1 格）",
                  plates="· 白米饭（好吃） eat-dish-11、eat-dish-12、eat-dish-17 —— 3 盘")
        self.assertEqual(h.fridge_free,6)
        self.assertEqual(set(h.cold),{"dish-"+str(n) for n in range(11,17)}|{"egg","milk"})
        self.assertEqual(h.cold["dish-12"].name,"白米饭（好吃）")
        self.assertEqual(h.cold["dish-16"].name,"白米饭（特别好吃）")
        self.assertEqual([m.action for m in h.refrigerate()],
                         ["fridge-dish-17","fridge-tomato","fridge-greens","fridge-potato"])
        self.assertFalse(kitchen(slots=25).refrigerate())

    def test_unclear_lists_do_not_authorize_storage(self):
        for bad in ("dish-12、dish-13","青菜 greens 1 把、dish-12",RICE+"、dish-11",
                    RICE+"、馒头 dish-14",RICE+"、dish-xx",RICE+"、…",RICE+"、"):
            with self.subTest(stock=bad):
                h=kitchen(bad)
                self.assertIsNone(h.fridge_free)
                self.assertFalse(h.refrigerate())

    def test_stale_evidence_does_not_spread_to_other_plates(self):
        raw=home.overview(stock=RICE,food=VEG,plates="· 白米饭 eat-dish-12 —— 不新鲜了，在冰箱里")
        raw=raw.replace("不想要的东西可以扔掉","world_do 填 throw- 加 id 扔掉，count 是扔几件")
        h=Home.read(raw,"家 · 厨房")
        self.assertEqual([m.arguments() for m in h.discard()],[{"id":"throw-dish-12"}])
        unclear=Home.read(raw.replace("dish-16。","dish-16（不新鲜了）。"),"家 · 厨房")
        self.assertEqual(unclear.stale_count(unclear.cold["dish-15"]),-1)
        self.assertEqual([m.action for m in unclear.discard()],["throw-dish-12"])
        self.assertIn("fridge-greens",[m.action for m in unclear.refrigerate()])


class Departure(unittest.IsolatedAsyncioTestCase):
    call=home.Trip.call
    home_turn=home.Trip.home_turn
    no_replay=home.Trip.no_replay
    ids=home.Trip.ids
    snapshot=bag.Departure.snapshot
    trip=bag.Departure.trip

    def setUp(self):
        bag.Departure.setUp(self)
        self.held={"chum-corn":CHUM,"bait-dough":BAIT,"headlamp":"头灯 headlamp 1 个（带在身上）"}
        self.shelf={"bait-dough":STORED}
        self.cold={"dish-11":RICE}
        self.stock=VEG
        self.used=19
        self.space=56

    async def send(self,tool_name,arguments,read_timeout_seconds):
        if tool_name=="world_do" and arguments["id"]=="leave-bait-dough":
            self.assertEqual(self.room,"客厅")
            self.assertEqual(arguments["count"],1)
            self.mutations.append(dict(arguments))
            self.actions.append(tool_name)
            mode=self.overrides.get("leave-bait-dough")
            if mode=="refuse":
                return home.base.native.result("[E_RULE] 这次不能放入")
            self.held["bait-dough"]=BAIT.split("（身上")[0]
            if mode!="incomplete":
                self.shelf["bait-dough"]=self.held["bait-dough"]+"（1 格）"
            if mode:
                return home.base.native.result("好的。已经收好了。"+self.world.footer())
            return home.base.native.result("好的，你把 1 袋面饵放进了储物柜。"+self.world.footer())
        return await bag.Departure.send(self,tool_name,arguments,read_timeout_seconds)

    async def test_leave_home_once_with_gear_and_food_put_away(self):
        await self.trip()
        self.assertEqual(self.ids(),["leave-chum-corn","leave-bait-dough","fridge-tomato","fridge-greens","fridge-potato"])
        self.assertEqual(self.plugin.review_stats["storage_leave"],2)
        self.assertEqual(self.plugin.review_stats["storage_fridge"],3)

    async def test_choosing_specific_items_protects_just_those(self):
        await self.trip(keep_items="带玉米窝料和青菜")
        self.assertEqual(self.ids(),["leave-bait-dough","fridge-tomato","fridge-potato"])

    async def test_fishing_protects_both(self):
        await self.trip(keep_items="去钓鱼")
        self.assertEqual(self.ids(),["fridge-tomato","fridge-greens","fridge-potato"])

    async def test_specific_bait_and_private_departure_keep_other_choices_independent(self):
        await self.trip(private=True,keep_items="带面饵和番茄")
        self.assertEqual(self.ids(),["leave-chum-corn","fridge-greens","fridge-potato"])

    async def test_unfamiliar_receipt_requires_a_proven_merge(self):
        self.overrides["leave-bait-dough"]="alternate"
        await self.trip()
        self.assertEqual(self.plugin.review_stats["storage_observed"],1)
        self.assertEqual(self.ids().count("leave-bait-dough"),1)

    async def test_unmatched_remainder_cannot_confirm_or_repeat_a_move(self):
        self.overrides["leave-bait-dough"]="incomplete"
        await self.trip()
        self.assertEqual(self.plugin.review_stats["storage_observed"],0)
        self.assertEqual(self.plugin.review_stats["storage_leave"],1)
        self.assertEqual(self.ids().count("leave-bait-dough"),1)

    async def test_rejected_bait_does_not_block_the_kitchen_or_trip(self):
        self.overrides["leave-bait-dough"]="refuse"
        await self.trip()
        self.assertEqual(self.ids().count("leave-bait-dough"),1)
        self.assertEqual(self.plugin.review_stats["storage_leave"],1)
        self.assertEqual(self.plugin.review_stats["storage_fridge"],3)

    async def test_no_tidy_is_still_a_valid_choice(self):
        await self.trip(skip_tidy=True)
        self.assertFalse(self.visits)
        self.assertFalse(self.mutations)


if __name__=="__main__":
    unittest.main(argv=[__file__])
