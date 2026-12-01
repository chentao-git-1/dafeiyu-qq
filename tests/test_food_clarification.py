"""Replay the two QQ replies and strictly distinguish a stored dish from a new put."""
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS

import test_fishworld_followthrough as native
from data.plugins.dafeiyu_dialogue import world_receipts as food
from data.plugins.dafeiyu_dialogue.world_observation import SHANGHAI


OLD='我还没确认这份吃的有没有放进冰箱。'


class FoodClarification(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.app,self.fish,self.world=native.app(Path(tmp.name))
        self.ledger=food.ledger_for(self.app)
        self.ctx=self.app.context
        self.put=NS(name='world_do',mcp_server_name='fish-world')
        self.view=NS(name='world_now',mcp_server_name='fish-world')
        self.args={'id':'fridge-dish-17265'}
        self.at=datetime(2026,11,26,11,33,28,tzinfo=SHANGHAI).timestamp()

    def say(self,human,reply,seconds=0):
        return self.ledger.wording(self.ctx,native.Event(human),reply,human,self.at+seconds)

    def stored(self):
        e=native.Event('收好菜')
        self.ledger.pending(self.ctx,e,self.put,self.args,self.at-1)
        self.ledger.observe(self.ctx,e,self.put,self.args,'好的，你把清炒青菜放进了冰箱。冰箱放了 11 格，最多 25 格。',False,self.at)

    def test_two_real_conversations_keep_the_answer_and_omit_unproved_asides(self):
        for aside in (OLD,'那盘菜已经放进冰箱了。'):
            with self.subTest(aside=aside):
                out=self.say('在家干嘛呢？','刚炒完一盘青菜，'+aside+'\n我歇会儿。')
                self.assertEqual(out,'刚炒完一盘青菜。\n我歇会儿。')
        q='哦哦，你收什么菜啊？'
        text='说岔了，不是收菜，是收拾买回来的东西。\n'+OLD+'\n没什么要收的。\n吃完就慢慢走回去。'
        self.assertEqual(self.say(q,text),'说岔了，不是收菜，是收拾买回来的东西。\n吃完就慢慢走回去。')
        quote='我那句原话是“'+OLD+'”'
        self.assertEqual(self.say('你为什么老说这句话？',quote),quote)
        self.assertEqual(self.say('照念这句',OLD),OLD)

    def test_already_in_the_fridge_is_a_location_and_not_a_repeat_success(self):
        e=native.Event('清炒青菜在冰箱里吗？')
        self.ledger.pending(self.ctx,e,self.put,self.args,self.at)
        self.ledger.observe(self.ctx,e,self.put,self.args,'[E_RULE] 清炒青菜已经在冰箱里了',True,self.at+1)
        self.assertEqual(self.say(e.message_str,OLD,2),'清炒青菜在冰箱里。')
        self.assertEqual(self.say(e.message_str,'我刚把清炒青菜又放进冰箱了。',2),'清炒青菜在冰箱里。')
        self.assertFalse(self.ledger.current_acks(self.ctx,e,self.at+2))
        self.assertFalse(self.ledger.completed)
        self.fish.store.data['key_hash']='new-fish'
        self.assertNotIn('在冰箱里。',self.say(e.message_str,OLD,2))

    def test_other_errors_and_other_tools_cannot_establish_a_location(self):
        e=native.Event('清炒青菜在冰箱吗？')
        for tool,args,text in [
            (self.put,self.args,'[E_RULE] 容量不足，不能放进冰箱'),
            (self.put,{'id':'sleep'},'[E_RULE] 清炒青菜已经在冰箱里了'),
            (NS(name='world_do',mcp_server_name='other'),self.args,'[E_RULE] 清炒青菜已经在冰箱里了')]:
            self.ledger.observe(self.ctx,e,tool,args,text,True,self.at)
        out=self.say(e.message_str,'清炒青菜在冰箱里。',10)
        self.assertIn('清炒青菜',out)
        self.assertNotIn('在冰箱里。',out)
        self.assertNotIn(OLD,out)

    def test_earlier_today_is_not_current_stock_or_another_completed_action(self):
        self.stored()
        e=native.Event('收什么菜啊？')
        self.ledger.pending(self.ctx,e,self.put,self.args,self.at+300)
        self.ledger.observe(self.ctx,e,self.put,self.args,'[E_RULE] 清炒青菜已经在冰箱里了',True,self.at+301)
        later=43*60
        past='我上午把那盘清炒青菜放进了冰箱。'
        self.assertEqual(self.say(e.message_str,past,later),past)
        self.assertIn('清炒青菜',[r['item'] for r in self.ledger.facts(self.ctx,e,self.at+later)])
        self.assertNotEqual(self.say('清炒青菜现在还在冰箱吗？','清炒青菜现在还在冰箱里。',later),'清炒青菜现在还在冰箱里。')
        self.assertNotIn('又放',self.say(e.message_str,'我刚把清炒青菜又放进冰箱了。',later))
        self.assertFalse(self.ledger.facts(self.ctx,e,self.at+24*3600))

    def test_native_snapshot_separates_groceries_and_cooked_dishes(self):
        e=native.Event('冰箱里有什么？')
        display='冰箱（港声牌中冰箱，放了 11 格，最多 25 格）：番茄 tomato 2 个、青菜 greens 1 把、清炒青菜 dish-17265。world_do 填 fridge- 放进冰箱'
        self.ledger.observe(self.ctx,e,self.view,{},display,False,self.at)
        self.assertTrue(self.ledger._supports('stored','两个番茄','',self.at+1))
        self.assertFalse(self.ledger._supports('stored','三个番茄','',self.at+1))
        self.assertFalse(self.ledger._supports('store','清炒青菜','我刚放',self.at+1))
        self.assertEqual(self.say('那盘清炒青菜在冰箱里吗？','那盘清炒青菜还在冰箱里。',2),'那盘清炒青菜还在冰箱里。')
        self.ledger.observe(self.ctx,e,self.view,{},'冰箱（放了 1 格）：青菜 greens 1 把。',False,self.at+3)
        self.assertFalse(self.ledger._supports('stored','清炒青菜','',self.at+4))
        self.assertTrue(self.ledger._supports('stored','青菜','',self.at+4))

    def test_only_today_confirmed_for_this_binding_survives_reload(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'food_actions.db'
            self.ledger=food.WorldReceipts(path)
            self.stored()
            self.ledger=food.WorldReceipts(path)
            human='你收什么菜啊？'
            self.assertEqual(self.say(human,'上午我把那盘清炒青菜放进冰箱了。',43*60),
                             '上午我把那盘清炒青菜放进冰箱了。')
            self.assertFalse(self.ledger._supports('stored','清炒青菜','',self.at+43*60))
            e=native.Event(human);e.set_extra('dafeiyu_context_epoch',2)
            self.assertEqual(self.ledger.facts(self.ctx,e,self.at+43*60),[])
            self.ledger.observe(self.ctx,e,self.put,{'id':'fridge-egg'},'好的，你把 1 个鸡蛋放进了冰箱。',False,self.at+43*60)
            self.assertFalse(food.WorldReceipts(path).facts(self.ctx,native.Event(human),self.at+43*60))
            self.assertEqual([row['item'] for row in food.WorldReceipts(path).facts(self.ctx,e,self.at+43*60)],['1 个鸡蛋'])

    async def test_direct_storage_question_reads_once_but_clarification_does_not(self):
        req=NS(func_tool=native.toolset(self.world),system_prompt='contract')
        self.world.now=lambda:'11-26 周四 12:16 · 晴 18°C\n你在：家\n\n冰箱（放了 1 格）：清炒青菜 dish-17265。'
        clarification=native.Event('哦哦，你收什么菜啊？')
        await self.app.prefetch_world_now(clarification,req)
        self.assertFalse(self.world.log)
        direct=native.Event('清炒青菜现在在冰箱里吗？')
        await self.app.prefetch_world_now(direct,req);await self.app.prefetch_world_now(direct,req)
        self.assertEqual([name for name,args in self.world.log],['world_now'])
        self.assertIn('清炒青菜 dish-17265',req.system_prompt)
        self.assertFalse(clarification.sent or direct.sent)

if __name__=='__main__':unittest.main(argv=[__file__])
