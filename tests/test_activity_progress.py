"""Owner-only activity replay, with synthetic IDs, native receipts and fake QQ."""
import json
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock

import test_independent_topics as independent
import test_semantic_dialogue as f
from data.plugins.dafeiyu_dialogue import world_activity
from data.plugins.dafeiyu_companion.initiative_progress import ConversationProgress, local_time
from dafeiyu.initiative import activity_progress as activity, continuity as speech
from dafeiyu.initiative.spontaneous_policy import choose_initiative
from dafeiyu.world.recent_activity import Step


class ActivityProgress(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = time.time()

    def said(self, *texts):
        return [speech.Said(self.now-i, text, "fishworld" if i % 2 else "reply")
                for i, text in enumerate(texts)]

    def test_diary_stage_page_and_prediction(self):
        history = self.said("本子翻开第 3 页了，正一句句写\n21:47 写完")
        self.assertEqual(speech.guidance(history)["reported_activities"], {"日记":"进行中"})
        self.assertEqual(speech.fresh_text("刚把本子翻到今天这页，正一句句写呢，21:47就能写完。我想起你说的笑话了。", history),
                         "我想起你说的笑话了。")
        self.assertEqual(speech.fresh_text("日记正写着，预计21:51写完。", history), "预计21:51写完。")
        self.assertEqual(speech.fresh_text("日记写完了。", history), "日记写完了。")
        history = self.said("日记写完了，第 3 页", history[0].text)
        self.assertEqual(speech.fresh_text("日记本翻到第3页了，正一句句写，估计21:47正好收笔。写的时候老走神。", history),
                         "写的时候老走神。")
        self.assertEqual(speech.fresh_text("本子第三页刚写完，今天这一页填得满满的。", history), "")
        for text in ("日记本翻到第4页了，正一句句写。", "昨天日记写完了。", "日记写完了吗？",
                     "我想起那句「好呀，日记写完了，再讲故事」。"):
            self.assertEqual(speech.fresh_text(text, history), text)
        self.assertEqual(speech.fresh_text("日记写完了。", history, direct=True), "日记写完了。")

    def test_receipts_override_drafts_and_allow_new_activity(self):
        now = self.now
        binding = NS(state=object(), binding=object(), key_hash="synthetic")
        fish = NS(reply_wait_mood_binding=lambda origin:binding, watch_key_matches=lambda:True)
        step = Step("bath", "洗澡", "家", now-300, now-30, now-20)
        memory = NS(identity=((f.ORIGIN,binding.key_hash),0), revision=1, lock=NS(locked=lambda:False),
                    recent_activity=NS(step=step,finished=lambda stamp:step))
        controller = NS(world_action_memory=memory)
        engine = NS(clock=lambda:now,active=lambda key:fish,semantic_controller=lambda:controller)
        progress = ConversationProgress(engine,controller,f.ORIGIN,now-600)
        self.assertEqual(speech.fresh_text("洗澡还没洗完，水汽糊了玻璃。", [], live=progress.activities()), "水汽糊了玻璃。")
        progress.view = dict(time=local_time(now), activities=[dict(name="洗澡", since=local_time(now-4), until=local_time(now+30))])
        live = progress.activities()
        self.assertEqual(speech.fresh_text("洗完了，换上家居服。", [], live=live), "换上家居服。")
        earlier = [speech.Said(now-15, "我正在洗澡。", "fishworld")]
        self.assertEqual(speech.fresh_text("我正在洗澡。", earlier, live=live), "我正在洗澡。")
        memory.revision += 1
        self.assertEqual(progress.activities(), {})
        memory.recent_activity = NS(step=Step("write", "写日记", "家", now-150, now-5),finished=lambda stamp:None)
        self.assertEqual(activity.observations(memory,now), {})

    def test_meals_and_shop_keep_the_new_detail(self):
        history = self.said("面吃完了，锅还在水池里。", "面刚盛出来，热汤一喝，白天那点凉总算缓过来了。")
        new = "镜子里照见自己头发乱糟糟的，忍不住笑了一下。"
        self.assertEqual(speech.fresh_text("面盛出来了，热汤喝下去整个人都暖了。"+new, history), new)
        self.assertEqual(speech.fresh_text("面吃完啦，汤也见了底。", history), "汤也见了底。")
        for text in ("又煮了一碗面。", "碗洗完了。", "我正在洗脸。", "你吃面了吗？"):
            self.assertEqual(speech.fresh_text(text, history), text)
        shop = self.said("车靠墙停那儿了，明早九点再来", "卷帘门锁着。")
        self.assertEqual(speech.fresh_text("卷帘门果然锁着。车靠墙搁那儿吧，明早再来。刚看见一张修车纸条。",shop),
                         "刚看见一张修车纸条。")
        self.assertTrue(speech.fresh_text("明早十点再去车行。",shop))
        self.assertEqual(speech.fresh_text("热饮喝完了，路上好冷。",self.said("热饮喝完啦。")),"路上好冷。")

    async def test_fresh_candidates_are_offered_first_without_overriding_a_valid_choice(self):
        history = self.said("日记写完了。", "日记本翻到第三页了。")
        primary, other = "日记里那朵云画歪了，像一颗豆子。", "窗边的月亮像个橘子。"
        choices = [dict(id=k,kind="life",day="2026-12-20",note=v) for k,v in (("1",primary),("2",other))]
        def offer(key,body):
            return dict(candidate_id=key,text=body,source_quote=body[:4],activity_day=choices[0]["day"],
                        reason="心情",related_message_ids=[],await_reply=False)
        answer = dict(offer("1",primary),alternate=offer("2",other))
        model = AsyncMock()
        for valid in (True,False):
            if not valid:
                answer["alternate"]["source_quote"] = "无效的引文"
            model.return_value = NS(completion_text=json.dumps(answer))
            _, body = await choose_initiative(NS(text_chat=model),choices,[],[],"2026-12-20",shared_history=history)
            self.assertEqual(body,primary)
            self.assertEqual(json.loads(model.await_args.kwargs["prompt"])["candidates"][0]["id"],"2")
        # An unsupported future promise is different from a merely familiar subject.
        answer["text"]="晚点给你拍张照。"
        answer["alternate"]=offer("2",other)
        model.return_value=NS(completion_text=json.dumps(answer))
        selected,body=await choose_initiative(NS(text_chat=model),choices,[],[],"2026-12-20",shared_history=history)
        self.assertEqual((selected["id"],body),("2",other))
        self.assertEqual(model.await_count,3)

    def test_world_rotation_keeps_real_progress_and_quiet(self):
        e = f.event("自主活动")
        e.set_extra("fishworld_wake_id","a"*32)
        e.set_extra(world_activity.FLOW,{"auto":True})
        history = self.said("日记正写着。","本子翻到第三页。")
        idea = "我忽然觉得浅蓝色配白色很好看。"
        def choose(body,mode="chat",allow=False):
            raw = dict(reply=body,focus=["social"],expression="neutral",learning={},claims=[],
                       fishworld=dict(share=mode,alternate=idea))
            if allow:
                raw["fishworld"]["if_covered"]="alternate"
            draft = world_activity.parse_scoped(e,json.dumps(raw,ensure_ascii=False))
            return world_activity.choose_alternate(e,draft,history,self.now).reply
        self.assertEqual(choose("日记本上有个小墨点。"),"日记本上有个小墨点。")
        self.assertEqual(choose("日记本上有个小墨点。",allow=True),idea)
        self.assertEqual(choose("日记写完了。","progress",allow=True),"日记写完了。")
        self.assertTrue(world_activity.is_internal_reply(choose("","quiet")))
        e.send.assert_not_awaited()

    async def test_concurrent_progress_preserves_next_share_without_waiting(self):
        await independent.IndependentTopics.asyncSetUp(self)
        root = self.chat.store.path.parents[2]
        async with speech.dispatch(root,"面吃完了。"):
            async with speech.dispatch(root,"面刚盛出来。窗边有只小雀。",as_text=True) as result:
                self.assertEqual(result,"面刚盛出来。窗边有只小雀。")
            async with speech.dispatch(root,"今天想到个笑话。",as_text=True) as result:
                self.assertEqual(result,"今天想到个笑话。")
        async with speech.dispatch(root,"正在准备。",interim=True):
            async with speech.dispatch(root,"正在准备。",interim=True) as allowed:
                self.assertFalse(allowed)
        await independent.IndependentTopics.test_upgrade_with_pending_conversation_and_no_timed_share(self)


if __name__ == "__main__":
    unittest.main()
