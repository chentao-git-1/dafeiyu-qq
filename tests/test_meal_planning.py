"""Exercise the meal calculator with native-format receipts, without a QQ or city connection."""
import unittest
from datetime import datetime
import test_home_storage as kitchen
from data.plugins.astrbot_plugin_fishworld import hosting, plans, meal_evidence as ev, meal_planner as calc

NOW=datetime(2026,11,25,8,55,tzinfo=plans.BEIJING).timestamp()
ARRIVE=NOW+9*3600+300
MENU="""做饭（world_do 填 cook- 加菜的 id，count 做几份）：
· 白米饭 cook-white-rice —— 大米 1｜电饭煲一次 6 份｜一份 32 分钟｜够做 5 份
· 甲菜 cook-first —— 猪肉 2、青菜 1｜油盐｜锅一次 2 份｜一份 15 分钟
· 乙菜 cook-next —— 猪肉 1｜砂锅一次 1 份｜一份 20 分钟
会做、现在差东西的：丙菜 cook-other（差粉条、大酱）"""
SHOP="""在这里能买（world_do 填 id，count 是买几件）：
· 做饭用：猪肉 pork 18 贝、青菜 greens 5 贝、大米 rice 30 贝一袋（10 份）（中件）、大白菜 cabbage 8 贝一颗（4 份）"""
FOOD="大米 rice 1 袋（用了一些，还剩 5 份）、猪肉 pork 1 份、青菜 greens 1 把"
PLATES="· 白米饭（特别好吃） eat-dish-202 —— 自己做的，15 分钟，在冰箱里，凉了"


class Dinner(unittest.TestCase):
    def setUp(self):
        self.b={}
        ev.shelves(self.b,"潮汐生活超市 · 生鲜区",SHOP,NOW)
        ev.opening(self.b,"菜市场",["06:00","13:00"],NOW)
        ev.opening(self.b,"潮汐生活超市",["08:00","22:00"],NOW)
        ev.receipt(self.b,"菜市场","你买了 1 袋大米（一袋 10 份），花了 20 贝。",NOW-3600)
        self.raw=kitchen.overview(stock="青菜 greens 1 把（1 格）",food=FOOD,plates=PLATES,extra=MENU)
        self.assertTrue(ev.capture(self.b,self.raw,NOW))
        self.m={"menu":["白米饭","甲菜","乙菜"],"portions":{"甲菜":3,"乙菜":2},"list":["猪肉×2"]}

    def test_guests_actual_receipt_and_portions(self):
        a=calc.calculate(self.b,self.m,{"已答应人数":8},NOW,ARRIVE,224)
        self.assertEqual(a["未定部分的试算（未写入决定）"]["白米饭"],9)
        need=a["用料核对"]
        self.assertEqual(need["已知菜谱合计用量"],{"大米":8,"猪肉":8,"青菜":3})
        self.assertEqual(need["按库存尚缺（食材份数）"],{"大米":3,"猪肉":7,"青菜":2})
        # A promise and a replay are not inventory changes.
        ev.capture(self.b,self.raw+"\n> 你的食材（做饭用）：青菜 greens 9 把",NOW+5)
        self.assertEqual(self.b["pantry"]["stock"]["青菜"],1)
        self.m["list"].append("青菜×2")
        ev.capture(self.b,self.raw.replace("青菜 greens 1 把","青菜 greens 4 把"),NOW+10)
        ev.capture(self.b,self.raw.replace("青菜 greens 1 把","青菜 greens 4 把"),NOW+10)
        more=calc.calculate(self.b,self.m,{"已答应人数":10},NOW+10,ARRIVE,224)
        self.assertEqual(more["未定部分的试算（未写入决定）"]["白米饭"],11)
        self.assertNotIn("青菜",more["用料核对"]["按库存尚缺（食材份数）"])
        self.assertEqual(more["用料核对"]["库存已增加（已计入，不另加）"]["青菜"],3)
        self.assertEqual(more["采购比较"]["按这餐缺口可少买（原件数、试算件数，未改清单）"]["青菜"],[2,0])
        self.assertIn("青菜×2",self.m["list"])
        self.assertNotEqual(calc.signature(a),calc.signature(more))
        self.assertNotIn("白米饭",self.m["portions"])

    def test_two_stove_dishes_and_parallel_cooker(self):
        a=calc.calculate(self.b,self.m,{"已答应人数":8},NOW,ARRIVE,224)
        timetable=a["分锅参考"]
        self.assertEqual(timetable["已知批次估时分钟"],70)
        lanes=timetable["可并行，同一栏依次"]
        self.assertEqual([r["批次"]for r in lanes["灶台"]],[2,2])
        self.assertEqual(lanes["电饭煲"][0]["末批份数"],2)
        self.assertEqual(lanes["电饭煲"][0]["批次"],2)
        repeat=calc.calculate(self.b,self.m,{"已答应人数":8},NOW+60,ARRIVE,224)
        self.assertEqual(calc.signature(a),calc.signature(repeat))
        self.assertNotIn("商店",calc.brief(a)["采购比较"])

    def test_quotes_hours_missing_price_and_free_choices(self):
        day=calc.compare(self.b,self.m,{"大米":4},{"粉条":["丙菜"]},NOW,ARRIVE,12)
        self.assertEqual(day["尚无单价"],["粉条"])
        self.assertEqual(day["已核价部分合计"],56)
        self.assertEqual(day["缺口贝"],44)
        self.m["shop_at"]=NOW+6*3600
        late=calc.compare(self.b,self.m,{"大米":4},{},NOW,ARRIVE,224)
        self.assertEqual(late["已核价部分合计"],66)
        change=hosting.changes(dict(portions={"甲菜":0,"白米饭":12},per_person={"菜":1.5}),{"until":ARRIVE+60},NOW,self.m)
        self.assertEqual(change["portions"],{"甲菜":0,"乙菜":2,"白米饭":12})
        self.assertEqual(change["per_person"],{"菜":1.5})
        self.assertNotIn("menu",change)


if __name__=="__main__":unittest.main(argv=["planning"])
