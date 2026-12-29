"""Focused offline replay, no connection to QQ or the city."""
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, main
import test_autonomous_actions as harness
from data.plugins.astrbot_plugin_fishworld import commitments as c, promise_progress as progress, meal_evidence, meal_planner
from data.plugins.dafeiyu_dialogue import action_continuity as actions
from dafeiyu.world import shared_actions as shared, drink_receipts, receipts
from dafeiyu.world.action_checks import Route

SHOP="""在这里能买（world_do 填 id，count 是买几件）：
· 做饭用：猪肉 pork 18 贝、鸡蛋 egg 2 贝（你有 5 个）、番茄 tomato 4 贝、大白菜 cabbage 8 贝一颗（4 份）（中件）
· 吃的喝的：牛奶 milk 6 贝、罐装咖啡 can-coffee 8 贝、茶 tea 9 贝（售罄）"""
EGG="你买了 5 个鸡蛋，花了 10 贝，还剩 210 贝。"
COFFEE="你买了 1 罐罐装咖啡，花了 8 贝，还剩 190 贝。"


class Evening(IsolatedAsyncioTestCase):
    setUp=harness.Actions.setUp
    turn=harness.Actions.turn
    call=harness.Actions.call
    snapshot=harness.Actions.snapshot

    def bound(self):
        b=self.state["binding"]
        b.update(message_type="FriendMessage",platform_id=b["umo"].split(":")[0],session_id=b["sender_id"],self_id="abc")
        self.state["key_hash"]="a"*64
        m=dict(opened=self.clock+86400,created=self.clock-1,list=["鸡蛋×10","青菜"])
        self.state["dinner_preparation"]={"m":m}
        return m

    def test_shelf_payment_replay_and_overlapping_turns(self):
        m=self.bound()
        menu=actions.NativeMenu(SHOP)
        self.assertEqual(menu.resolve("鸡蛋",set()),("egg",""))
        self.assertEqual(menu.options.products["egg"].unit_price,2)
        self.assertTrue(menu.options.products["tea"].sold_out)
        self.assertTrue(menu.options.products["cabbage"].counted)
        self.assertTrue(c.create(self.state,4,c.note_steps("去超市买菜"),self.clock-1,{"turn":"x"}))
        def paid(line,id="egg"):
            return progress.receipt(self.state,4,"world_do",dict(id=id),line,self.clock,"1")
        self.assertFalse(paid("> "+EGG))
        self.assertFalse(paid("[E_RULE] "+EGG))
        self.assertFalse(paid(COFFEE,"can-coffee"))
        self.assertTrue(paid(EGG))
        self.assertFalse(paid(EGG))
        book=meal_evidence.scoped(self.state,4)
        self.assertEqual(shared.summary(book,m),{"鸡蛋":5})
        self.assertTrue(meal_evidence.receipt(book,"潮汐生活超市",EGG,self.clock))
        self.assertTrue(meal_evidence.receipt(book,"潮汐生活超市","你买了 1 颗大白菜（一颗 4 份），花了 8 贝。",self.clock))
        calc=meal_planner.compare(book,m,{},{},self.clock,m["opened"],210)
        self.assertEqual(calc["分店参考（店、件数）"]["鸡蛋"][1],5)
        session=shared.Session()
        old,other={},{}
        session.begin(old)
        session.begin(other)
        session.observe_purchase(self.state,other,"egg",EGG,self.clock,"1")
        args=dict(id="egg",count=6)
        msg=session.quantity_note(self.state,book,old,menu,args,self.clock)
        self.assertIn("11 件",msg)
        self.assertIn("还差 5",msg)
        self.assertEqual(args["count"],6)
        self.assertFalse(session.quantity_note(self.state,book,old,menu,dict(id="egg",count=5),self.clock))
        self.assertTrue(paid(EGG.replace("210","200")))
        self.assertEqual(shared.summary(book,m),{"鸡蛋":10})
        self.assertEqual(m["list"],["鸡蛋×10","青菜"])

    def test_empty_weed_and_real_catches(self):
        self.bound()
        for j in range(2):
            c.create(self.state,4,c.note_steps("去钓两竿"+("，再去超市买菜" if not j else "")),self.clock,{"turn":str(j)})
        def signal(i,s):return dict(kind="done",text="钓鱼："+s,t=int(self.clock+i)*1000)
        fish=signal(1,"钓上来一条鲈鱼（得到 1 条鲈鱼）")
        weed=signal(2,"等了好一会儿，只钓上来一缕海草")
        early=signal(3,"还没等到鱼咬钩就收回了竿")
        empty=signal(4,"收竿时钩上空空")
        self.assertIsNone(progress.receive(self.state,[dict(weed,**{"from":3}),early],self.clock+10))
        out=progress.receive(self.state,[weed,fish,weed,empty,signal(5,"钓上来一条小杂鱼（得到 1 条小杂鱼）")],self.clock+10)
        rows=list(out["plans"].values())
        self.assertEqual([r["steps"][0]["count"]for r in rows],[2,2])
        self.assertIn("海草",rows[0]["steps"][0]["last"])
        self.assertIn("空竿",rows[1]["steps"][0]["casts"][0]["result"])
        self.state[c.KEY]=out
        self.assertIsNone(progress.receive(self.state,[weed,empty],self.clock+15))

    async def test_private_immediate_read_and_route_handoff(self):
        e,req=self.turn("到超市了没",auto=False)
        await self.call(e,req,"world_now",after="my-cursor",wait=20)
        self.assertEqual(self.world.calls[-1],("world_now",{"after":"my-cursor"}))
        world,req2=self.turn(auto=True)
        await self.call(world,req2,"world_now",after="another",wait=20)
        self.assertEqual(self.world.calls[-1][1],dict(after="another"))
        self.assertEqual(world.get_extra("dafeiyu_world_action_turn")["resume_on"],"其他变化")
        s=shared.Session()
        a,b={"auto":False},{"auto":True}
        s.begin(a);s.begin(b)
        route=Route(destination="潮汐生活超市",target="tide-mart",seen=self.clock,eta=self.clock+60)
        s.moved(a,route,self.clock)
        move=dict(place="beach-s",by="walk")
        self.assertIn("潮汐生活超市",s.reconsider(b,route,move,self.clock))
        self.assertFalse(s.reconsider(b,route,move,self.clock))
        s.moved(a,route,self.clock)
        self.assertFalse(s.reconsider(b,route,move,self.clock,True))

    def test_paid_started_finished_are_distinct(self):
        self.bound()
        e,_=self.turn("喝喝吧",auto=False)
        ledger=receipts.ledger_for(self.plugin)
        tool=NS(name="world_do",mcp_server_name="fish-world")
        def feed(code,body):
            ledger.pending(self.plugin.context,e,tool,dict(id=code),self.clock)
            ledger.observe(self.plugin.context,e,tool,dict(id=code),body,False,self.clock)
        def say(s,h="喝了吗？"):
            return ledger.wording(self.plugin.context,e,s,h,self.clock)
        feed("can-coffee",COFFEE)
        self.assertNotIn("第一口苦",say("买到了，8 贝，正好路上慢慢喝\n第一口苦得我皱了下眉，凉得倒挺醒神～","喝喝吧"))
        self.assertNotIn("灌了两口",say("真喝了，买了罐 8 贝的，边走边灌了两口"))
        self.assertEqual(say("等到家再喝。"),"等到家再喝。")
        self.assertEqual(say("昨天我喝完了咖啡。"),"昨天我喝完了咖啡。")
        self.clock+=60
        feed("eat-can-coffee","好的，你开始喝罐装咖啡，09:02 喝完。")
        self.assertNotEqual(say("我喝完了咖啡。"),"我喝完了咖啡。")
        self.assertEqual(say("我正在喝咖啡。"),"我正在喝咖啡。")
        self.clock+=360
        ledger.meal_signals(self.plugin.context,e,[dict(kind="done",text="喝罐装咖啡结束了",t=int(self.clock*1000))],self.clock)
        self.assertEqual(say("我喝完了咖啡。"),"我喝完了咖啡。")


if __name__=="__main__":main(argv=["evening"])
