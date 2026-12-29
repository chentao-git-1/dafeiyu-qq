"""Offline owner-only replays. No provider, public memory or live QQ calls."""
from copy import deepcopy
from datetime import datetime, timedelta
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock

import test_spoken_memory as delivered
import test_owner_memory as private
from data.plugins.dafeiyu_dialogue import owner_context
from dafeiyu.dialogue import owner_recall as archive
from dafeiyu.initiative import recall_context as recall, spoken_memory
from dafeiyu.initiative.continuity import Said
from dafeiyu.initiative.spontaneous_policy import choose_initiative


NOW = datetime.fromisoformat("2026-12-21T14:48:09+08:00")
DAY = NOW.date().isoformat()


def conversation(key, words, days=1):
    stamp = NOW - timedelta(days=days,minutes=10)
    return dict(id=key,kind="conversation",day=stamp.date().isoformat(),recollection=days>0,
                recorded_at=stamp.timestamp(),recorded_beijing=stamp.isoformat(),
                evidence=words,tinglan_reply="我听到了。")


class RecallContext(unittest.IsolatedAsyncioTestCase):
    async def choose(self, sources, target, text, timing, history=()):
        original = deepcopy(sources)
        answer = dict(candidate_id=target["id"], source_quote=target["evidence"], text=text,
                      activity_day=target["day"],reason="自己的感受",related_message_ids=[],
                      reconsider_after_minutes=12,await_reply=False)
        model = AsyncMock(return_value=NS(completion_text=json.dumps(answer,ensure_ascii=False)))
        choice = await choose_initiative(NS(text_chat=model),sources,[],[],DAY,timing=timing,
                                         shared_history=history,include_schedule=True,include_reply_intent=True)
        model.assert_awaited_once()
        self.assertEqual(sources,original)
        self.assertIs(choice[0],target)
        self.assertEqual(choice[1:],(text,12,False))
        return json.loads(model.await_args.kwargs["prompt"]),model.await_args.kwargs["system_prompt"]

    async def test_present_first_related_memory_stays_available(self):
        old = conversation("bike","骑行去呀")
        coffee = conversation("coffee","冷萃配饼干特别香",3)
        current = conversation("current","今天的风有点大",0)
        meal = conversation("lunch","汉堡套餐吃完了",0)
        sources = [old,coffee,current,meal]
        timing = {"world":{"current":{"text":"海边咖啡馆"}},
                  "我的近况":{"已向爸爸分享":{"聊过的话题":{"吃套餐":2}}}}
        packet,policy = await self.choose(sources,current,"风把刘海吹起来的感觉还挺自在。",timing)
        shown = packet["candidates"]
        self.assertEqual([row["id"] for row in shown],["current","lunch","coffee","bike"])
        self.assertEqual(shown[2]["话题交集"],"眼下的场景")
        self.assertNotIn("话题交集",shown[3])
        self.assertEqual(shown[3]["记录日"],"昨天")
        self.assertEqual(packet["联想线索"],["current"])
        self.assertNotIn("优先从有共鸣的旧事",policy)

    async def test_only_archives_and_three_recent_mentions_still_allow_a_new_thought(self):
        history = [Said(NOW.timestamp()-n,text,"private_api") for n,text in enumerate(
            ("忽然想起那本笔记本","突然想起钓鱼和充电","想起那天写日记"))]
        source = conversation("bike","骑行去呀")
        packet,_ = await self.choose([source],source,"我有点想学着自己画一张骑行路线图。",{},history)
        self.assertEqual(packet["最近的表达"]["其中用过回想语气"],3)
        self.assertEqual(len(packet["candidates"]),1)

    async def test_actual_question_is_an_anchor_but_previous_assistant_words_are_not(self):
        photos = conversation("photo","那张照片很有趣")
        music = conversation("music","这首歌叫海风，音乐真好听",4)
        latest = dict(recorded_at=NOW.timestamp()-3,主人原话="还记得那首歌吗",听澜当时的回复="我有一张照片。")
        shown = recall.for_author([photos,music],[latest],{},DAY)
        self.assertEqual(shown[0]["id"],"music")
        self.assertEqual(shown[0]["话题交集"],"爸爸刚聊的内容")
        self.assertNotIn("话题交集",shown[1])
        self.assertEqual(shown[0]["记录日"],"4天前")

    async def test_calendar_crosses_midnight_and_year_without_rewriting_evidence(self):
        then = datetime.fromisoformat("2025-12-31T23:59:00+08:00")
        now = then + timedelta(minutes=2)
        source = dict(conversation("year","明天再去看海"),recorded_at=then.timestamp(),day="2025-12-31")
        when = {"beijing_now":"2025-12-31T16:01:00+00:00"}
        shown, = recall.for_author([source],[],when,"2025-12-31")
        self.assertEqual(shown["记录日"],"昨天")
        self.assertEqual(shown["evidence"],"明天再去看海")
        item = NS(id="e1",kind="exchange",recorded_at=then.timestamp(),text=json.dumps({"human":"明天再去看海"}))
        rows = [NS(item=item,day=then.date(),facet="约定")]
        digest = json.loads(archive.memory_prompt(rows,today=now.date()))
        self.assertEqual(digest["2025-12-31"][0]["记录日"],"昨天")
        self.assertEqual(owner_context.calendar_notes([item],now.timestamp())["北京时间记录日"]["e1"],
                         "2025-12-31 昨天")
        self.assertEqual(archive.relative_day(then.date()-timedelta(days=1),now.date()),"前天")
        self.assertNotIn("记录日",source)

    async def test_counts_confirmed_initiatives_not_answers_or_private_material(self):
        history = [Said(1, text, channel) for channel,text in (
            ("reply","还记得那天的海吗"),("voice","忽然想起昨天的风"),("pending","想起钓鱼"),
            ("fishworld","我想起床啦"),("private_api","刚想起明天的约定"),("voice","别记，想起那件事了"))]
        self.assertEqual(recall.recent_style(history),
                         {"最近主动分享次数":3,"其中用过回想语气":2,"最近一次也用过":True})
        self.assertEqual(recall.recent_style([history[0]]),{})

    async def test_shared_voice_and_text_use_the_same_author_context(self):
        sim = delivered.SpokenMemory()
        self.addCleanup(sim.doCleanups)
        await sim.asyncSetUp()
        await sim.share("忽然想起那天一起听的歌。",audio=True)
        await sim.share("突然想起上回骑车的主意。",mid=43,tag="world:another")
        result = sim.view()
        self.assertEqual(result["最近的表达"]["其中用过回想语气"],2)
        sim.out.forget(delivered.f.OWNER,latest=True)
        self.assertEqual(sim.view()["最近的表达"]["其中用过回想语气"],1)
        self.assertFalse(spoken_memory.context(sim.root,sim.scope,sim.sim.now,sim.sim.now))


class Compatibility(unittest.IsolatedAsyncioTestCase):
    async def test_retained_archive_stays_optional_and_revocable(self):
        fixture = private.OwnerMemory()
        self.addCleanup(fixture.doCleanups)
        await fixture.asyncSetUp()
        self.addAsyncCleanup(fixture.asyncTearDown)
        await fixture.test_reminiscence_is_optional_and_revocable()

    async def test_independent_initiatives_without_waiting_for_a_reply(self):
        await delivered.FreeContact.test_independent_topics_still_continue_without_owner_reply(self)


if __name__ == "__main__":
    unittest.main(argv=["recall_context"])
