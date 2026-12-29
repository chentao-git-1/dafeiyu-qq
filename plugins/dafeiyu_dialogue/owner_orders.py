"""Bound private instructions that can supersede an in-flight FishWorld action."""
import re
from dafeiyu.dialogue.free_expression import fact
import time
from dataclasses import dataclass, field

from .world_observation import binding_scope


MARK = "dafeiyu_owner_action_order"
WAIT = re.compile(r"(?:你)?(?:先)?(?:等等(?:我)?|等一下|等一等|等会儿?|别动|别走(?:了)?|别出发(?:了)?|停一下|停下来|停下|暂停(?:行程)?)")
STOP_TRIP = re.compile(r"(?:那(?:就)?|你|还是|先|直接|现在)*(?:(?:别|不要|不用|不)(?:再)?(?:打车|叫车|坐出租车|出发|去)|取消(?:打车|叫车|这趟(?:车|行程)|行程|车程))(?:了|吧)?")
TRIP_IN_PROGRESS = re.compile(r"路上(?:[（(，,。]|$)|准备出发|等(?:候)?(?:出租车|公交车?|地铁|车)(?:中|[），,。]|$)")
DROP = re.compile(r"(?:那(?:就)?|先|直接|还是)*取消(?:了|吧)?")
TRAVEL_MODES = {"走路": "walk", "步行": "walk", "骑车": "bike", "骑自行车": "bike", "骑电动车": "ebike",
                "坐公交": "bus", "坐地铁": "subway", "打车": "taxi", "叫车": "taxi", "坐出租车": "taxi"}
MODE_ORDER = re.compile(r"^(?:那就|现在|重新|还是|可以|直接|改为|改成|改|请|你|先)*(" + "|".join(TRAVEL_MODES) + r")(?=去|回|到|出发|走|吧|了|$)")
MODE_DISCUSSION = re.compile(r"[？?「」“”]|吗|的话|的时候|如何|怎么样|会不会|能不能|是不是|要不要|好像|可能|也太")
STOP_MEAL = re.compile(r"(?:你)?(?:先)?(?:别|不要|不用|停止|暂停)(?:再|继续)?(?:吃(?:饭|东西)?|进食|用餐)(?:下去)?(?:了)?")
TRAVEL_AGAIN = re.compile(r"^(?:那(?:就)?|好[，,]?|你|现在|就|可以|请|赶紧|先|骑车|步行|坐车)*(?:继续(?:走|出发|赶路)|接着走|走(?:吧|啦|了|起|$)|出发|去(?!过|年|哪|把|帮|扔|查|看看|问|收拾)|回(?:家|去|来)|改去)")
MEAL_AGAIN = re.compile(r"^(?:那就|你|现在|可以|请|先)*(?:继续吃|开吃|吃(?:一|点|吧|饭|完)|去吃|再吃)")
FULL = {"吃撑了", "撑了", "太撑了", "很饱", "吃得很撑"}
CANCEL_CODE = re.compile(r"(?:(?:stop|cancel|end|pause)(?:-(?:trip|travel|journey|route|meal|eat|eating|dining|activity))?|(?:trip|travel|journey|route|meal|eat|eating|dining|activity)-(?:stop|cancel|end|pause))")
CANCEL_LABELS = {
    "meal": {"停止进食", "结束用餐", "停止用餐", "停止吃饭", "取消用餐"},
    "travel": {"停止行程", "取消行程", "暂停行程", "中止行程", "结束行程", "停止赶路"},
}


@dataclass
class Control:
    scope: tuple
    sequence: int = 0
    stopped: dict = field(default_factory=dict)
    holding: set = field(default_factory=set)
    received: dict = field(default_factory=dict)
    replacement: str = ""
    cancelled_trip_at: float | None = None
    changed_purchase_at: int = 0


def clean(text):
    return text.strip().rstrip("。！!～~ ").strip()


FUTURE_PLAN = re.compile(r"明[天早晚日晨]|后天|下(?:周|个?星期|个月|回|次)|届时|到时候|改天")
NOTICE = re.compile(r"(?:会|等|到时|有人|那边|店里|系统).{0,14}(?:通知|来信|发(?:信息|消息|短信)|提醒|联系你)")


def quoted_plan(event):
    """Read the subject of a reply, never interpret quoted text as a command."""
    if not callable(getattr(event, "get_messages", None)):
        return False
    from astrbot.core.message.components import Plain, Reply
    for part in event.get_messages() or ():
        if isinstance(part, Reply):
            text = "".join(v.text for v in (part.chain or ()) if isinstance(v, Plain))
            if FUTURE_PLAN.search(text or getattr(part, "message_str", "") or ""):
                return True
    return False


def trip_instruction(words, holding, event=None):
    clauses = [s.strip() for s in re.split(r"[，,。；;！!\n]+", words) if s.strip()]
    if not clauses:
        return False, ""
    first = clauses[0]
    stop = bool(STOP_TRIP.fullmatch(first) or DROP.fullmatch(first) and
                (holding or any(STOP_TRIP.fullmatch(s) for s in clauses[1:])))
    # A bare “不用去” may refer to tomorrow's appointment. Explicit
    # immediate overrides (先别走 / 现在不用去 / 取消行程) retain precedence.
    if (stop and re.fullmatch(r"(?:那就|你)?(?:不用|不必|别|不要)去(?:了|吧)?", first)
            and not any(STOP_TRIP.fullmatch(s) or WAIT.fullmatch(s) for s in clauses[1:])
            and not any(MODE_ORDER.match(s) for s in clauses[1:])
            and (quoted_plan(event) or NOTICE.search("，".join(clauses[1:])))):
        return False, ""
    mode = next((TRAVEL_MODES[m[1]] for s in (clauses[1:] if stop else clauses[:1])
                 if not MODE_DISCUSSION.search(s) and (m := MODE_ORDER.match(s))), "")
    return stop, mode


def capture(plugin, event, words=None):
    existing = event.get_extra(MARK)
    if existing:
        return existing
    if not callable(getattr(event, "is_private_chat", None)) or not callable(getattr(plugin.context, "get_registered_star", None)):
        return None
    scope = binding_scope(plugin.context, event)
    if not scope:
        return None
    control = getattr(plugin, "owner_action_control", None)
    if control is None or control.scope != scope:
        control = plugin.owner_action_control = Control(scope)
    synthetic = (event.get_extra("fishworld_wake_id") or event.get_extra("cron_job") or
                 event.get_extra("cron_payload") or event.get_extra("fishworld_manual_test") or
                 event.get_extra("dafeiyu_semantic_forgetting") or
                 str(getattr(getattr(event, "message_obj", None), "message_id", "")).startswith("fishworld_"))
    kind = ""
    if not synthetic:
        mid = str(getattr(getattr(event,"message_obj",None),"message_id","") or "")
        if mid and mid in control.received:
            seq, kind = control.received[mid]
            mark = (control, seq, kind)
            event.set_extra(MARK, mark)
            return mark
        if words is None and callable(getattr(event, "get_messages", None)):
            from astrbot.api.message_components import Plain
            words = "".join(part.text for part in event.get_messages() or () if isinstance(part, Plain))
        words = clean(words if isinstance(words, str) else getattr(event, "message_str", "") or "")
        control.sequence += 1
        if (not MODE_DISCUSSION.search(words) and re.match(
                r"^(?:那就|你|先|还是|现在)*(?:(?:别|不用|不要|不)(?:再)?买|取消(?:购买|这笔)|改买|换成买)", words)):
            control.changed_purchase_at = control.sequence
        stop_trip, mode = trip_instruction(words, "travel" in control.holding, event)
        pause_travel = WAIT.fullmatch(words)
        if stop_trip and mode:
            # Supersede earlier calls even if they finish resolving a destination later.
            control.stopped["travel"] = control.sequence
            control.holding.discard("travel")
            control.replacement = mode
            control.cancelled_trip_at = None
        elif pause_travel or stop_trip:
            kind = "travel"
            control.replacement = ""
            control.cancelled_trip_at = time.time() if stop_trip and not pause_travel else None
        elif STOP_MEAL.fullmatch(words):
            kind = "meal"
        if kind:
            control.stopped[kind] = control.sequence
            control.holding.add(kind)
        elif not stop_trip and not MODE_DISCUSSION.search(words) and not re.search(
                r"如果|以前|要是|你说|等会|去不了|去不成|去世|了没|了么|走过", words):
            resume = len(control.holding) == 1 and re.fullmatch(r"(?:好(?:了)?[，,]?)?(?:你)?(?:继续|接着)(?:吧|啦|呀)?",words)
            for name, pattern in (("travel", TRAVEL_AGAIN), ("meal", MEAL_AGAIN)):
                if (name in control.holding or name == "travel" and control.replacement) and (
                        resume or pattern.match(words) or name == "travel" and mode):
                    control.stopped[name] = control.sequence
                    control.holding.discard(name)
                    if name == "travel":
                        control.replacement = mode
                        control.cancelled_trip_at = None
        if mid:
            control.received[mid] = (control.sequence, kind)
            if len(control.received) > 64:
                del control.received[next(iter(control.received))]
    mark = (control, control.sequence, kind)
    event.set_extra(MARK, mark)
    return mark


def is_meal(action, menu=None):
    if not isinstance(action, str):
        return False
    if menu:
        if action in menu.meal_actions:
            return True
        labels = [label for label, codes in menu.names.items() if action in codes]
        if labels and (action == "combo" or CANCEL_CODE.fullmatch(action)):
            return any("套餐" in label for label in labels)
    return action == "combo" or action.startswith("eat-")


def blocked(mark, kind):
    if not mark or not kind:
        return False
    control, seq, _ = mark
    return seq < control.stopped.get(kind, -1) or kind in control.holding


def finish_cancelled_trip(event, turn, view, now):
    """A later bound heartbeat at a place can plan a new trip. Keep earlier turns invalid."""
    snapshot = event.get_extra("fishworld_heartbeat_snapshot")
    mark = turn.get("order")
    if not turn["auto"] or not mark or not snapshot or not view.place or active("travel", view):
        return
    control, seq, _ = mark
    at = snapshot.get("at")
    if (control.cancelled_trip_at is None or seq != control.sequence or "travel" not in control.holding
            or snapshot.get("scope") != control.scope or snapshot.get("wake_id") != event.get_extra("fishworld_wake_id")
            or not isinstance(at, (float, int)) or not control.cancelled_trip_at < at <= now):
        return
    control.sequence += 1
    control.stopped["travel"] = control.sequence
    control.holding.remove("travel")
    control.cancelled_trip_at = None
    turn["order"] = (control, control.sequence, "")
    event.set_extra(MARK, turn["order"])


def cancelled_draft(turn, draft):
    mark = turn.get("order")
    if not mark:
        return None
    control, seq, _ = mark
    for kind, pattern in (("travel", r"出发|改道|改去|路上停|先走|赶路|这就去|正在去|叫车|打车|掉头"),
                          ("meal", r"开吃|吃上|点餐|放下.{0,8}(?:汉堡|筷子)|不吃了|正吃|在吃")):
        if seq < control.stopped.get(kind, -1) and (kind in turn.get("attempted", ()) or re.search(pattern, draft or "")):
            return fact("收到叫停","暂不改道" if kind=="travel" else "不再点餐",mode="未完成")
    return None


STOP_CLAIM = {
    "meal": re.compile(r"没(?:再)?吃|已经不吃|停止(?:进食|用餐)|(?:吃|这顿).{0,5}停(?:了|下)|"
                      r"(?:放下|放回|搁在).{0,5}(?:汉堡|筷子|叉子|碗)|(?:剩|那).{0,2}半个.{0,6}(?:汉堡|留|搁|放)|"
                      r"(?:汉堡|筷子|叉子).{0,6}(?:放|搁)"),
    "travel": re.compile(r"(?:在|到).{0,8}(?:路上|路边|原地).{0,5}(?:停|等你)|停(?:下来了|在原地)|"
                         r"(?:行程|那趟车|打车单|叫的车).{0,5}(?:取消|退掉)|(?:取消|退掉)了?(?:那趟车|打车单|行程)"),
}


def active(kind, view):
    if kind == "travel":
        return bool(TRIP_IN_PROGRESS.search(view.place))
    return any(re.search(r"吃|用餐|进食", label) for label in view.running)


def stop_answer(kind, view, confirmed=False):
    if confirmed:
        return fact("叫停结果","行程已停止" if kind=="travel" else "已停止进食，不再点餐","停",mode="已确认")
    if kind == "travel":
        if view and active(kind, view):
            where=view.place.removeprefix("在").rstrip("。")
            return fact("行程","暂不改道，仍在"+where,where,mode="未完成")
        return (fact("出行","暂不出发",mode="未完成") if view else
                fact("行程","未改道，途中停止情况未知",mode="未核实"))
    if view and active(kind,view):
        return fact("停止点餐","不再点餐，仍在吃，停止进食未确认",mode="部分")
    return fact("停止点餐","不再点吃的",mode="未完成")
