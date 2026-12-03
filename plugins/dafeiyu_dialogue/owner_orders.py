"""Bound private instructions that can supersede an in-flight FishWorld action."""
import re
from dataclasses import dataclass, field

from .world_observation import binding_scope


MARK = "dafeiyu_owner_action_order"
WAIT = re.compile(r"(?:你)?(?:先)?(?:等等(?:我)?|等一下|等一等|等会儿?|别动|别走(?:了)?|别出发(?:了)?|停一下|停下来|停下|暂停(?:行程)?)")
STOP_MEAL = re.compile(r"(?:你)?(?:先)?(?:别|不要|不用|停止|暂停)(?:再|继续)?(?:吃(?:饭|东西)?|进食|用餐)(?:下去)?(?:了)?")
TRAVEL_AGAIN = re.compile(r"^(?:那(?:就)?|好[，,]?|你|现在|就|可以|请|赶紧|先|骑车|步行|坐车)*(?:继续(?:走|出发|赶路)|接着走|走(?:吧|啦|了|起|$)|出发|去(?!过|年|哪)|回(?:家|去|来)|改去)")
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


def clean(text):
    return text.strip().rstrip("。！!～~ ").strip()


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
        if WAIT.fullmatch(words):
            kind = "travel"
        elif STOP_MEAL.fullmatch(words):
            kind = "meal"
        if kind:
            control.stopped[kind] = control.sequence
            control.holding.add(kind)
        elif not re.search(r"[？?「」“”]|(?:如果|以前|要是|能不能|要不要|你说|等会|去不了|去不成|去吗|去世|了没|了吗|了么|走过)", words):
            resume = len(control.holding) == 1 and re.fullmatch(r"(?:好(?:了)?[，,]?)?(?:你)?(?:继续|接着)(?:吧|啦|呀)?",words)
            for name, pattern in (("travel", TRAVEL_AGAIN), ("meal", MEAL_AGAIN)):
                if name in control.holding and (resume or pattern.match(words)):
                    control.stopped[name] = control.sequence
                    control.holding.discard(name)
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


def cancelled_draft(turn, draft):
    mark = turn.get("order")
    if not mark:
        return None
    control, seq, _ = mark
    for kind, pattern in (("travel", r"出发|改道|改去|路上停|先走|赶路|这就去|正在去"),
                          ("meal", r"开吃|吃上|点餐|放下.{0,8}(?:汉堡|筷子)|不吃了|正吃|在吃")):
        if seq < control.stopped.get(kind, -1) and (kind in turn.get("attempted", ()) or re.search(pattern, draft or "")):
            return "刚收到你说先等等，先不改道了。" if kind == "travel" else "听到了，我先不再点吃的。"
    return None


STOP_CLAIM = {
    "meal": re.compile(r"没(?:再)?吃|已经不吃|停止(?:进食|用餐)|(?:吃|这顿).{0,5}停(?:了|下)|"
                      r"(?:放下|放回|搁在).{0,5}(?:汉堡|筷子|叉子|碗)|(?:剩|那).{0,2}半个.{0,6}(?:汉堡|留|搁|放)|"
                      r"(?:汉堡|筷子|叉子).{0,6}(?:放|搁)"),
    "travel": re.compile(r"(?:在|到).{0,8}(?:路上|路边|原地).{0,5}(?:停|等你)|停(?:下来了|在原地)|行程.{0,3}取消"),
}


def active(kind, view):
    if kind == "travel":
        return "路上" in view.place
    return any(re.search(r"吃|用餐|进食", label) for label in view.running)


def stop_answer(kind, view, confirmed=False):
    if confirmed:
        return "这趟行程已经停了。" if kind == "travel" else "这顿已经停了，我不再点了。"
    if kind == "travel":
        if view and "路上" in view.place:
            return "嗯，我先不改道。鱼世界还显示我在" + view.place.rstrip("。") + "。"
        return "嗯，我先不出发了。" if view else "我先不改道，路上有没有停下来还没查到。"
    if view and active(kind,view):
        return "好，我不再点了。鱼世界还显示这顿在吃，没收到停下来的回执。"
    return "好，我不再点吃的了。"
