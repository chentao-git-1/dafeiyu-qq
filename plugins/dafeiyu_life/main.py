import asyncio
import contextlib
import datetime as dt
import json
import re
from pathlib import Path

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import MessageChain, filter
from astrbot.api.message_components import Image
from astrbot.api.star import Context, Star, register
from astrbot.api.web import json_response
from astrbot.core.utils.astrbot_path import get_astrbot_data_path

from .life import TZ, LifeEngine, LifeStore
from dafeiyu.life.topic_context import relevant as relevant_life, world_profile
from dafeiyu.life.store import failure_code


@register("dafeiyu_life", "Local", "自主探索兴趣、规划并推进数字活动", "0.7.3")
class JingjingLife(Star):
    def __init__(self, context: Context, config: AstrBotConfig | None = None):
        super().__init__(context)
        settings=config if config is not None else {}
        enabled=bool(settings.get('nightly_agenda',False))
        self.store = LifeStore(
            Path(get_astrbot_data_path()) / "plugin_data/dafeiyu_life",model_schedule=enabled
        )
        self.engine = LifeEngine(self.store, context,agenda_enabled=enabled,
            agenda_hours=(settings.get('planning_hour',23),settings.get('execution_start_hour',9),settings.get('execution_end_hour',21)),
            owner_wishes=settings.get('life_direction',''))
        self.task = None
        context.register_web_api(
            "/dafeiyu_life/status", self.status, ["GET"], "听澜日常运行状态"
        )
        context.register_web_api(
            "/dafeiyu_life/bootstrap",
            self.bootstrap,
            ["POST"],
            "首次建立听澜自己的手帐",
        )
        context.register_web_api('/dafeiyu_life/opportunity', self.opportunity, ['POST'], '在原有日常额度内评估一次自主活动')

    async def initialize(self):
        if self.engine.agenda_enabled:self.engine.agenda_store().recover()
        self.task = asyncio.create_task(self.loop())

    async def terminate(self):
        if self.task:
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.task

    async def loop(self):
        await asyncio.sleep(30)
        while True:
            try:
                await self.engine.consider_direction()
            except asyncio.CancelledError:
                raise
            except Exception as error:
                logger.warning('[听澜自己的打算] 本次未更新：%s',type(error).__name__)
            try:
                await self.engine.advance()
            except asyncio.CancelledError:
                raise
            except Exception as error:
                logger.warning("[听澜日常] 本次未完成：%s", failure_code(error))
            await asyncio.sleep(60 if self.engine.agenda_enabled else 300)

    def actor(self, event):
        metadata = self.context.get_registered_star("dafeiyu_natural_chat")
        natural = (
            getattr(metadata, "star_cls", None)
            if metadata and metadata.activated
            else None
        )
        if natural is None:
            raise ValueError("聊天身份校验暂不可用。")
        return natural.actor(event)

    def public_context(self):
        return self.store.public_context()

    def recent_public_works(self, work_id=None):
        return self.store.recent_public_works(work_id)

    def public_context_for_day(self, now=None):
        return self.store.public_context_for_day(now)

    def public_image_for_day(self, now=None):
        return self.store.public_image_for_day(now)

    async def bootstrap(self):
        if self.store.count():
            return json_response({"advanced": False, "status": "already_initialized"})
        return json_response(await self.engine.advance(bootstrap=True))

    async def opportunity(self):
        return json_response(await self.engine.advance(opportunity=True))

    async def status(self):
        agenda=self.engine.agenda_status()
        plan = self.store.activity_state() if self.engine.agenda_enabled else self.store.schedule()
        latest = self.public_context()
        world = world_profile()
        return json_response(
            {
                "version": "0.7.4",
                "story_photography": True,
                "available_activity_kinds": self.engine.agenda_kinds() if self.engine.agenda_enabled else ['reading','writing','drawing'],
                "discovery_selection_in_activity_call": self.engine.agenda_enabled,
                "agenda_uses_completed_dependencies": self.engine.agenda_enabled,
                "owner_life_direction_configured": bool(self.engine.owner_wishes),
                "agenda": agenda,
                "self_chosen_interests": True,
                "new_interest_requires_prior_source": False,
                "model_managed_project_pause": True,
                "creation_uses_selected_context": True,
                "reading_source_scope": "public_https_web",
                "reading_response_complete_before_parse": True,
                "reading_failures_preserved": True,
                "step_feedback_scope": "current_intention_version",
                "planning_knows_daily_execution": True,
                "enabled": self.store.enabled(),
                "completed_activities": self.store.count(),
                "today_status": plan["status"],
                "next_run_beijing": next((dt.datetime.fromtimestamp(i['run_at'],TZ).isoformat() for day in (agenda.get('today',{}),agenda.get('tomorrow',{}))
                    for i in day.get('items',[]) if i['status']=='pending'),None) if self.engine.agenda_enabled else dt.datetime.fromtimestamp(plan['run_at'],TZ).isoformat(),
                "project": latest["project"] if latest else "好奇手帐·第1册",
                "project_stage": latest["stage"] if latest else 0,
                "daily_window": agenda.get('execution_window') if self.engine.agenda_enabled else "自选打算按自己的时间；无打算时09:00–21:00 Asia/Shanghai",
                "max_automatic_activities_per_day": None if self.engine.agenda_enabled else 1,
                "virtual_world": world['place'],
                "fictional_world_version": world.get('version',1),
                "private_chat_input": False,
                "extra_qq_sends": False,
                "extra_qzone_posts": False,
                "drawing_every_activities": None if self.engine.agenda_enabled else 7,
                "self_direction": self.engine.direction_store().status(),
                "self_direction_thinks_without_activity": not self.engine.agenda_enabled,
                "activity_timing": "nightly_plan" if self.engine.agenda_enabled else "self_selected_when_intention",
                "self_selected_time_can_override_legacy_window": not self.engine.agenda_enabled,
                "step_completion_requires_semantic_check": not self.engine.agenda_enabled,
                "fiction_is_optional": True,
                "activity_requires_journal_format": False,
            }
        )

    @filter.on_llm_request(priority=400)
    async def life_context(self, event, req):
        if event.get_extra('dafeiyu_dialogue_v2', False):
            return
        try:
            self.actor(event)
        except ValueError:
            return
        base = re.sub(
            r"\n<!-- BEGIN_JINGJING_LIFE -->.*?<!-- END_JINGJING_LIFE -->",
            "",
            req.system_prompt or "",
            flags=re.S,
        )
        req.system_prompt = base
        event.set_extra('jingjing_own_life_context', False)
        snapshot = event.get_extra('jingjing_original_input', None)
        text = snapshot['text'] if isinstance(snapshot, dict) and isinstance(snapshot.get('text'), str) else event.message_str or ''
        if not relevant_life(text, getattr(req, 'contexts', None) or []):
            return
        record = self.public_context()
        event.set_extra('jingjing_own_life_context', {'world': world_profile(), 'completed_record': record})
        payload = {'自己已完成的数字活动': record, '临湾小屋的旧故事': world_profile()}
        if not record:
            payload['活动记录状态'] = '本轮没有可核验的近期已完成活动，不宣称新作品已完成；旧作品可用jingjing_life查询。'
        req.system_prompt = base + "\n<!-- BEGIN_JINGJING_LIFE -->\n"
        req.system_prompt += (
            "你可以聊自己读过的东西、写过的文字或画过的作品。鱼世界现在的地点和活动看 world_now，以前的经历查 world_history。"
            "下面是实际完成并有文件的作品与明确属于故事的小屋片段。日期按记录来，不把旧记录说成今天。"
            "note是已完成的数字活动或原创作品，thought是自己的想法，story是角色故事；小芽只存在于故事里。"
            "这些记录是可用的背景，不是每轮的汇报任务。问近况时挑一个贴题的小发现，说说为什么在意，不按日期、页数、下一步逐项报进度。"
            "没有新记录时接着一个真实聊过的念头即可，不把旧活动说成今天刚做，也不编造正在忙的新活动。"
            "其他话题不生硬转回手帐、小芽和小屋；同一发现已经聊过就不反复介绍，只有话题需要才接着展开。"
            "可以有独立兴趣和小计划，认真帮助眼前的人，正常回复聊天，不假装忙碌而故意晾人。"
            "真实联系人不凭空出现在小屋故事里，别把这些自己的事写到人的长期记忆里。"
            "虚构小屋日常用“在我的小屋故事里”“我想象的小屋”等自然标明，同一话题已说明是故事就自然续讲；不能声称真实出门、吃饭、种花。"
            "真实阅读只根据记录内容回答，不把旧科普当最新消息；问来源可给source.url，不编造未读文章。"
            "看往日作品可调用jingjing_life，不凭空宣称新作品已经生成。\n"
        )
        req.system_prompt += (
            json.dumps(payload, ensure_ascii=False) + "\n<!-- END_JINGJING_LIFE -->"
        )

    @filter.llm_tool(name="jingjing_life")
    async def life_tool(self, event, action: str = "status", query: str = "") -> str:
        """查询或自主推进自己的数字兴趣项目；不必等用户逐项指定要做什么。

        agenda只读今天和明天的行程，区分计划、已执行、失败和过期，不触发重新规划。
        夜间行程启用时，23点规划次日09–21点的阅读、写作或允许的绘画，条数由你自行安排。
        develop只检查当前到点的已保存安排，不额外增加活动、提醒或发送消息。旧模式仍按原有每日额度。
        当天阅读失败时可有一次基于失败信息的选择，只能改做原创文字或停下，不重复检索或生图。
        只在爸爸私聊可主动评估，适合确有想推进的兴趣时使用，不在问候和每轮聊天中反复调用。
        作品资料不含联系人私聊，query只用于recall，不把当前对方的话写进公开日常。
        只有工具确认完成才说做过，未执行就只谈自己的想法。展示已有插画仍需用户明确要求。

        Args:
            action(string): agenda今天及明天的安排，develop检查到点活动，status最近作品，recall查旧作品，show_work按用户明确要求发已有插画
            query(string): recall的主题或日期关键词，不提供文件路径；没有关键词返回最近五项
        """
        try:
            uid=self.actor(event)
            if action=='agenda':return json.dumps(self.engine.agenda_status(),ensure_ascii=False)
            if action=='develop':
                if uid!='7000000001' or not event.is_private_chat():return '这个会话只读取已有日常。'
                result=await self.engine.advance(opportunity=True)
                if result.get('advanced'):result['completed_work']=self.public_context()
                return json.dumps(result,ensure_ascii=False)
            records = self.store.verified_records(60)
            if action == "show_work":
                if not re.search(r"看|发|展示|给我|作品|插画", event.message_str or ""):
                    return "对方没有要求展示图片，先正常聊。"
                for row in records:
                    if row["kind"] == "drawing":
                        path = self.store.root / row["artifact"]
                        import hashlib

                        if (
                            path.parent != self.store.root / "works"
                            or not path.is_file()
                            or hashlib.sha256(path.read_bytes()).hexdigest()
                            != row["sha256"]
                        ):
                            continue
                        await event.send(
                            MessageChain(chain=[Image.fromFileSystem(str(path))])
                        )
                        return "已发送{}实际保存的插画。".format(row["day"])
                return "还没有完成并保存的插画，目前可以聊已完成的阅读或文字手帐。"
            if action not in ("status", "recall"):
                return "action应为status、recall或show_work。"
            if query:
                records = [
                    r
                    for r in records
                    if str(query)[:60]
                    in json.dumps(
                        {k: r[k] for k in ("day", "note", "story", "project")},
                        ensure_ascii=False,
                    )
                ]
            return (
                json.dumps(
                    [
                        {
                            k: r[k]
                            for k in (
                                "day",
                                "kind",
                                "note",
                                "thought",
                                "story",
                                "project",
                                "stage",
                                "source",
                            )
                        }
                        for r in records[:1 if action=='status' else 5]
                    ],
                    ensure_ascii=False,
                )
                if records
                else "暂时没有匹配的已完成活动，不编造过去。"
            )
        except ValueError as error:
            return str(error)

    @filter.command("听澜日常", alias={"鲸鲸日常"})
    async def daily_command(self, event):
        try:
            self.actor(event)
        except ValueError:
            return
        record = self.public_context()
        yield event.plain_result(
            (
                record["project"]
                + "，第"
                + str(record["stage"])
                + "页。\n"
                + record["note"]
                + "\n"
                + record["story"]
            )
            if record
            else "自己的手帐还在准备，完成后再告诉你。"
        )

    @filter.command("日常暂停")
    async def pause(self, event):
        try:
            uid = self.actor(event)
        except ValueError:
            return
        if uid != "7000000001" or not event.is_private_chat():
            return
        self.store.set_enabled(False)
        yield event.plain_result("好，自己的日常先暂停，聊天照常。")

    @filter.command("日常恢复")
    async def resume(self, event):
        try:
            uid = self.actor(event)
        except ValueError:
            return
        if uid != "7000000001" or not event.is_private_chat():
            return
        self.store.set_enabled(True)
        yield event.plain_result("自己的手帐继续慢慢做，已经完成的页还留着。")
