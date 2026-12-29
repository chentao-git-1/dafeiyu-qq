"""Offline host invitation, scheduler and kitchen checks. No network or live writes."""
from datetime import datetime
import unittest

import test_home_storage as kitchen
from data.plugins.dafeiyu_dialogue import dinner_guests, meeting_memory
from data.plugins.astrbot_plugin_fishworld import hosting, plans


def ts(text):
    return datetime.strptime(text,"%Y-%m-%d %H:%M").replace(tzinfo=plans.BEIJING).timestamp()


class Hosting(unittest.TestCase):
    def test_responding_guest_not_same_as_a_question(self):
        moment=ts("2026-12-27 15:03")
        def row(n,own,text):
            return dict(id=n,own=own,peer="123",name="小鱼",at=moment+n*60,
                        place="",channel="消息",words=text)
        offer=row(0,True,"我搬新家了，明天晚上六点来家里吃顿饭吧～")
        yes=row(1,False,"恭喜搬家！明天晚上六点，本鱼一定到～ 要不要带点什么菜过去？")
        done=row(2,False,"好嘞，那本鱼带道拿手的小菜过去！明晚六点见～")
        items=meeting_memory.project([offer,yes,done])
        self.assertEqual([(i["status"],i["due"])for i in items],[("已约好",ts("2026-12-28 18:00"))])
        self.assertEqual(items[0]["bring"],["小菜"])
        for text in ("明天六点我过去可以吗？","如果有空我就去。","我明早给你送瓶饮料。","我还不确定。"):
            self.assertFalse(any(x["status"]=="已约好"for x in meeting_memory.project([offer,row(1,False,text)])))
        final=dinner_guests.attendance([offer,yes,done,row(3,False,"临时有事，明晚来不了了。")])
        self.assertEqual(final[0]["status"],"不来")
        self.assertEqual(dinner_guests.roster(final)[items[0]["due"]]["已答应人数"],0)

    def test_reminders_and_replanning_do_not_consume_opening(self):
        now=ts("2026-12-27 15:00")
        when=ts("2026-12-28 18:00")
        p=plans.build_plan(dict(title="请朋友来新家吃饭",intent="明晚来家里吃乔迁饭",
                             start=hosting.stamp(when),until="2026-12-28 21:00"),now,now,[])
        self.assertEqual(p["due"],when)
        s={"world_plans":[p]}
        guests={when:{"已答应人数":8,"含自己预计用餐人数":9}}
        rows,tickets=hosting.context(s,now,guests,"",True)
        self.assertEqual(rows[0]["来客"]["含自己预计用餐人数"],9)
        offer=dict(hosting=tickets,plans=[p])
        draft=dict(op="prepare",id=p["id"],menu=["炒白菜"],list=["白菜一颗"],travel=25,cooking=30,shopping=20,
                   review_at="2026-12-28 15:18")
        self.assertTrue(hosting.accept(s,offer,draft,now))
        self.assertFalse(hosting.accept(s,offer,dict(draft,menu=[]),now))
        instant=ts(draft["review_at"])
        self.assertFalse(hosting.due_reviews(s,instant-1))
        self.assertTrue(hosting.due_reviews(s,instant))
        update,token=hosting.context(s,instant,guests,"",True)
        self.assertEqual(update[0]["按已有估计倒推的参考时刻"],"2026-12-28 16:45")
        self.assertTrue(hosting.accept(s,dict(plans=[p],hosting=token),None,instant))
        self.assertFalse(plans.select_plans(hosting.pending(s),[],when-1,True)[0])
        self.assertEqual(plans.select_plans(hosting.pending(s),[],when,False)[0],[p])
        self.assertFalse(hosting.consumed(s,[p]))
        self.assertFalse(hosting.pending(s))
        self.assertEqual(hosting.active(s,when+300),[p])
        self.assertFalse(hosting.active(s,p["until"]))

    def test_current_food_and_wallet_are_not_guesses(self):
        now=ts("2026-11-25 08:55")
        raw=kitchen.overview().replace("身体：不饿","身体：不饿\n钱包：224 贝")
        info=hosting.observed(raw,now)
        self.assertEqual(info["钱包贝数"],224)
        self.assertEqual(info["已见食材及食物（剔除明确不新鲜部分）"]["豆腐"],"2块")
        self.assertIn("豆腐",info["冰箱内（数量不叠加）"])
        self.assertFalse(hosting.observed(raw,now+600))
        self.assertNotIn("钱包贝数",hosting.observed(kitchen.overview()+"\n> 钱包：240 贝",now))
        market="这里能买（world_do 填商品 id，可填 count）：\n· 豆腐 tofu —— 6 贝\n· 大米 rice —— 10 贝，售罄"
        chosen={"list":["豆腐×2","大米×1","青菜"]}
        price=hosting.supplies(market,chosen,{"钱包贝数":9})
        self.assertEqual(price["已核价部分"]["小计贝"],12)
        self.assertEqual(price["本店已售罄"],["大米"])
        self.assertIn("预算提醒",price)
        dishes="做饭（world_do 填 cook- 加菜的 id）：\n· 炒青菜 cook-greens —— 15 分钟\n会做、现在差东西的：米饭 cook-rice（差大米）"
        facts=hosting.supplies(dishes,{"menu":["炒青菜","米饭"]},info)
        self.assertEqual(facts["所选菜谱标注分钟"],{"炒青菜":15})
        self.assertEqual(facts["菜谱明确短缺"],{"米饭":"大米"})


if __name__=="__main__":unittest.main(argv=["hosting"])
