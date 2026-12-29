"""Ground time-sensitive private follow-ups in the owner's current FishWorld state."""
from datetime import datetime
import logging
import re

from dafeiyu.world import live_progress, verified_context
from dafeiyu.initiative import activity_progress
from dafeiyu.world.observation import SHANGHAI


# Past recollections and conditional plans are still valid conversation topics.
_ARRIVAL = re.compile(
    r"^(?:我|人|这会儿|现在|已(?:经)?|刚|终于|总算|可算|顺利)*"
    r"(?:(?:走|赶|回|来)?到达?|抵达)了?(?P<place>[\w·（）-]{0,24}?)[啦呀啊哦呢了咯喽]*[。！!～~…]*$"
)
_AT = re.compile(r"^(?:我|人|这会儿|现在|已经|还|就)+在(.{1,20}?(?:街|站|村|码头|酒店|馆|店|学校|公园|广场|餐厅))[啦了呢。！!～~]*$")
_LODGING = re.compile(r"退(?:好|完|过|了)?房|把房退|问.{0,10}(?:民宿|住宿|房价|房间)|(?:民宿|住宿|房间).{0,8}(?:问|订|打听)")
_DONE = re.compile(r"(?:吃|喝)(?:完|好了|饱了)|洗(?:了把脸|过脸|完脸|好脸)")
_RUNNING = re.compile(r"(?:正在|还在|这会儿在|我在|我正)(吃|喝|洗脸)|我正?(吃|喝)着")
_CURRENT = re.compile(r"(?:我|现在|这会儿|已经|刚|正|还)(?:正?在(?!想|意|乎|听你)|往|去|走到|出发|出门|回到|刚到)|在.{1,18}的路上")
_SKIP = re.compile(r"^(?:你|她|他|别人|等|如果|要是|假如|昨天|上次)|还没|没(?:有)?吃完|(?:吃完|洗完|到了)(?:再|就|后|以后|的时候|的话)")


def claims(body):
    """Only classify a draft. Never use generated text as evidence."""
    for sentence in live_progress.parts(live_progress.QUOTATION.sub("…", body)):
        for part in re.split(r"[，,]", sentence):
            part = part.strip().removeprefix("爸爸").strip()
            if (not part or _SKIP.search(part) or live_progress.PAST.search(part)
                    or part.endswith(("?", "？"))):
                continue
            if _LODGING.search(part):
                yield "lodging", part
            elif live_progress.factual(part):
                if (arrival := _ARRIVAL.fullmatch(part)) and not re.search(r"到(?:时|底|处|时候)|(?:再|之后|就|的话)", part):
                    yield "arrival", arrival["place"]
                elif place := _AT.fullmatch(part):
                    yield "arrival", place[1]
                elif done := _DONE.search(part):
                    yield ("wash" if done[0].startswith("洗") else "meal"), part
                elif running := _RUNNING.search(part):
                    yield "running", running[1] or running[2]
                elif _CURRENT.search(part) or live_progress.claims_progress(part):
                    yield "current", part


def local_time(at):
    return datetime.fromtimestamp(at, SHANGHAI).isoformat(timespec="seconds")


class ConversationProgress:
    """One evaluation only. Neither the binding nor the watch key enters the model packet."""
    def __init__(self, engine, controller, origin, cutoff):
        self.engine, self.controller, self.origin = engine, controller, origin
        self.cutoff = cutoff
        self.fish = engine.active("astrbot_plugin_fishworld")
        self.binding = self._binding()
        self.memory = getattr(controller, "world_action_memory", None)
        self.revision = getattr(self.memory, "revision", None)
        self.step = getattr(self.memory, "last_world_step", None)
        self.view = None
        self.draft_view = None

    def _binding(self):
        read = getattr(self.fish, "reply_wait_mood_binding", None)
        matches = getattr(self.fish, "watch_key_matches", None)
        if callable(read) and callable(matches) and matches():
            return read(self.origin)
        return None

    def current(self):
        bound = self._binding()
        if not bound or not self.binding:
            return False
        mem = getattr(self.controller, "world_action_memory", None)
        return (self.engine.active("astrbot_plugin_fishworld") is self.fish
                and self.engine.semantic_controller() is self.controller
                and self.binding.state is bound.state and self.binding.binding is bound.binding
                and self.binding.key_hash == bound.key_hash and self.memory is mem
                and (mem is None or (mem.identity[0] == (self.origin, bound.key_hash)
                     and mem.revision == self.revision and getattr(mem, "last_world_step", None) == self.step
                     and not mem.lock.locked())))

    async def read(self, *, draft=False):
        if not self.current():
            return None
        from data.plugins.dafeiyu_dialogue.route_receipts import read_route
        raw = await read_route(self.fish, self.current, details=True, wallet=draft)
        if (not raw or not raw.get("text") or raw.get("kind") not in ("place", "home", "trip")
                or not live_progress.fresh(raw, self.engine.clock())):
            return None
        # Drop crew, outfit, peer names, location IDs and other unrelated fields.
        view = {key: raw[key] for key in ("time", "text", "kind", "to_name", "arrive", "home")}
        view["activities"] = [{k: a[k] for k in ("name", "since", "until")} for a in raw["activities"]]
        if draft:
            self.draft_view = dict(view, money=raw.get("money"))
        return view

    async def experience(self, subject, *, question_at=None):
        """Supply life context only when the model is deciding what it wants to say."""
        from dafeiyu.memory.owner_days import ORIGIN
        try:
            if self.origin != ORIGIN or not self.current():
                return {}
            from data.plugins.dafeiyu_dialogue.lived_experience import for_draft
            return await for_draft(self.engine.context, self.fish, self.memory, self.current,
                                   self.engine.clock, self.cutoff, subject, view=self.draft_view,
                                   question_at=question_at, root=getattr(self.controller,"root",None))
        except Exception as error:
            logging.getLogger(__name__).info("[owner-experience] initiative unavailable (%s)", type(error).__name__)
            return {}

    def completed(self, kind, now):
        if not self.memory:
            return None
        activity = self.memory.recent_meal if kind == "meal" else self.memory.recent_activity
        step = activity.finished(now)
        if (not step or step.finished < self.cutoff or now - step.finished > 1800
                or self.step and self.step[0] > step.finished):
            return None
        if kind == "wash" and step.action != "wash-up":
            return None
        return step

    def activities(self):
        if not self.current():
            return {}
        return activity_progress.observations(self.memory, self.engine.clock(), view=self.view, cutoff=self.cutoff)

    def packet(self):
        now = self.engine.clock()
        result = {"beijing_now": local_time(now), "current": None}
        if not self.current():
            return result
        if live_progress.fresh(self.view, now):
            result["current"] = self.view
        ledger = getattr(self.controller, "world_receipts", None)
        identity = getattr(self.memory, "identity", None)
        if ledger and identity and ledger.scope == (*identity[0], identity[1]):
            facts = ledger.evidence.packet(ledger.expenses, now, cutoff=self.cutoff, view=self.view)
        else:
            facts = verified_context.Evidence().packet((), now, cutoff=self.cutoff, view=self.view)
        if facts:
            result["verified"] = facts
        if self.step and self.cutoff <= self.step[0] <= now and now - self.step[0] <= 3600:
            result["last_action"] = {"at": local_time(self.step[0]), "kind": self.step[1]}
        result["completed"] = [{"action": s.label, "at": local_time(s.finished)}
                               for k in ("meal", "wash") if (s := self.completed(k, now))]
        if active := self.activities():
            result["verified_activities"] = activity_progress.labels(active)
        return result

    def supports(self, source, body, reported, recent):
        now = self.engine.clock()
        view = self.view
        if not self.current() or not live_progress.fresh(view, now):
            return False
        recorded = source.get("recorded_at")
        if not recorded or any(row["recorded_at"] > recorded for row in recent):
            return False
        if live_progress.conflicts(body, view):
            return False
        changed = self.step and self.step[0] > recorded
        for kind, value in reported:
            if kind == "arrival":
                if view["kind"] == "trip" or (value and value not in view["text"]):
                    return False
            elif kind in ("meal", "wash"):
                receipt = self.completed(kind, now)
                if not receipt or receipt.finished <= recorded or view["kind"] == "trip":
                    return False
                if kind == "meal":
                    if any(a["name"].startswith(("吃", "喝")) for a in view["activities"]):
                        return False
                    if not matches_meal(value, receipt.label):
                        return False
            elif kind == "lodging":
                if changed or (self.step and self.step[1] == "room_full" and now - self.step[0] <= 3600):
                    return False
                if "退" in value and not re.search(r"酒店|宾馆|客栈|民宿|旅馆", view["text"]):
                    return False
            elif kind == "running":
                if not any(a["name"].startswith(value) for a in view["activities"]):
                    return False
            elif changed:
                return False
        return True

    async def unchanged(self):
        """Do not publish a draft reviewed against a different place, trip or activity."""
        latest = await self.read()
        if not latest or not self.view or any(latest[k] != v for k, v in self.view.items() if k != "time"):
            return False
        self.view = latest
        return True


def matches_meal(clause, label):
    """A receipt for one dish cannot establish that another one was finished."""
    parts = re.split(r"(?:吃|喝)(?:完|好了|饱了)", clause, maxsplit=1)
    if len(parts) != 2:
        return False
    subject = re.sub(r"^(?:我|把|刚才?|终于|已经|这|那|最后|一碗|半碗|一份|一杯)+", "", parts[0])
    subject = subject.rstrip("也都刚") or parts[1].lstrip("了")
    subject = subject.rstrip("了啦呢啊呀。！!～~…")
    return not subject or subject in ("饭", "早饭", "午饭", "晚饭") or subject in label
