"""Keep a small, dated excerpt of a genuine FishWorld observation for the same chat."""
from datetime import datetime, timedelta, timezone
from dafeiyu.dialogue.free_expression import fact
import hashlib
import re


SHANGHAI = timezone(timedelta(hours=8))
WORLD_TIME = re.compile(r"(\d{2}-\d{2})\s+\S+\s+(\d{2}:\d{2})")
TRANSFER = re.compile(r"^\d{2}:\d{2}\s+(?:买了|购入|卖了|收到物品|获得|拿到|捡到|获赠|赠送|领取)")
CURRENT_DETAIL = re.compile(r"(?:穿|戴)(?:着|的|了|的是)?(?:什么|啥|哪件|哪套|哪一|哪条)|"
                            r"(?:自行车|单车|车子).{0,5}(?:在哪|停哪|停在什么地方)")
BODY_QUESTION = re.compile(
    r"(?:^|你|听澜|大肥鱼)[，, ]*(?:现在|这会儿|今天|还|觉得|感觉|肚子)*"
    r"(?:(?P<feeling>[饿累困冷热])不(?P=feeling)|[饿累困冷热](?:了)?[吗么嘛]|是不是(?:有点|很)?[饿累困冷热]|"
    r"身体(?:怎么样|怎样|咋样|还?好[吗么]|舒服吗)|体感(?:如何|怎么样)|精力(?:如何|怎么样)|"
    r"有没有(?:哪里)?不舒服|(?:生病|不舒服|淋湿)(?:了)?吗)")
BELLY = re.compile(r"(?:肚子|肠胃|胃)(?:还|又|有点|是不是|不是|有没有|现在|好像|一点|没|不)*"
                   r"(?:舒服|难受|疼|痛|闹|没事|好点|好些|好了|怎么样|咋样)")
OTHER_BODY = re.compile(r"(?:我|[他她]|爸爸|别人)(?:的|自己|现在|这会儿|有点|是不是|还|也|觉得|感觉)*(?:肚子|肠胃|胃|身体|[饿累困冷热])")
VISIT_QUERY = re.compile(r"[?？]|什么|啥|怎么|怎样|多少|哪|谁|几次|有没|了吗|了没|是吗|真的|说清楚|记错")
DAY_QUERY = re.compile(r"(?:今天|今早|刚才|刚刚|上午|下午|中午).{0,12}(?:买|做|去)|"
                       r"(?:买|做|去)(?:了|过|的)?(?:什么|啥|哪)")


def asks_body_status(text):
    if not isinstance(text, str) or any(w in text for w in ("昨天", "那天", "上次", "之前", "明天", "要是", "如果")):
        return False
    for clause in re.split(r"[，,。！？!?；;\n]", re.sub(r'“[^”]*”|「[^」]*」|"[^"]*"', "", text)):
        if OTHER_BODY.search(clause) or re.search(r"他问|她问|转述|小说|台词", clause):
            continue
        if BODY_QUESTION.search(clause) or (BELLY.search(clause) and re.search(
                r"吗|么|嘛|呢|不疼|不痛|好点|好些|是不是|有没有|怎么样|咋样|检查", clause)):
            return True
    return False


def personal_fields(raw):
    lines = (raw or "").splitlines()
    if not lines or not WORLD_TIME.fullmatch(lines[0].partition(" · ")[0].strip()):
        return {}
    fields = {}
    for line in lines[1:32]:
        if not line or line.startswith((">", "·")) or line.endswith(("：", ":")):
            break
        key, sep, value = line.partition("：")
        if sep and key in ("你在", "在做", "同时", "穿着", "自行车", "电动车", "身体", "配饰", "佩戴"):
            fields.setdefault(key, value.strip()[:900])
    return fields if fields.get("你在") else {}


def body_wording(question, draft, overview):
    """Only the fish's own current body field can answer a disputed symptom."""
    body = personal_fields(overview).get("身体")
    if not body:
        return fact("身体状态","无当前观察",mode="未核实")
    if BELLY.search(question) and not OTHER_BODY.search(question):
        symptoms = [part.strip() for part in body.split("·") if BELLY.search(part)]
        if symptoms:
            return fact("身体状态","、".join(symptoms),*symptoms,mode="已确认")
        return fact("身体状态",body.replace(" · ","、")+"，肚子是否舒服未核实",mode="未核实")
    return draft


def asks_current_detail(text):
    return (isinstance(text, str) and not any(word in text for word in ("昨天", "那天", "上次", "之前", "明天", "打算"))
            and not re.search(r"我(?:现在|今天)?(?:该|要|应该)?[穿戴]", text) and bool(CURRENT_DETAIL.search(text)))


def place_record(result):
    entries = result.splitlines()
    # Arrival prose describes the scene and its people, not the visitor's actions.
    observed = [line.partition("。")[0] if re.match(r"^\d{2}:\d{2}\s+到达：", line) else line
                for line in entries if not re.match(r"^\d{2}:\d{2}\s+在.{1,40}，看到了 ", line)]
    return {
        "result": "\n".join(observed),
        "本次地点检索里直接登记的物品交易或领取": [line for line in entries if TRANSFER.match(line)],
        "范围": "未列出某物只说明此次检索没有相应依据，不能断定没有带过它。",
    }


def current_field(result, field):
    lines = result.splitlines()
    if not lines or not WORLD_TIME.fullmatch(lines[0].partition(" · ")[0].strip()):
        return result
    matches = [line for line in lines[1:] if line.startswith(field + "：")]
    return "\n".join([lines[0].partition(" · ")[0], matches[0]]) if len(matches) == 1 else result


def visit_actions(text, place, arrival):
    """Keep own actions after this exact recorded arrival and before leaving."""
    active = False
    out = []
    for line in text.splitlines():
        stamp, sep, item = line.strip().partition(" ")
        if not sep or not re.fullmatch(r"\d{2}:\d{2}", stamp):
            continue
        item = item.strip()
        if item.startswith("到达："):
            if active:
                break
            active = stamp == arrival and item[3:].partition("。")[0] == place
        elif active:
            if item.startswith(("出发：", "改主意了，", "回到家", "拐进")):
                break
            if (item.startswith(("开始：", "完成：", "结束：", "买了", "购入", "交易取消：", "订单取消：",
                                 "购买失败：", "未成交：", "获得", "收到物品", "卖了"))
                    and len(item) <= 130):
                out.append(stamp + "  " + item)
    return out


def binding_scope(context, event):
    if not event.is_private_chat():
        return None
    meta = context.get_registered_star("astrbot_plugin_fishworld")
    fish = getattr(meta, "star_cls", None) if getattr(meta, "activated", False) else None
    if not fish or not fish.config.get("enabled", True):
        return None
    state = getattr(getattr(fish, "store", None), "data", None) or {}
    binding = state.get("binding") or {}
    if (not state.get("key_hash") or binding.get("group_id")
            or binding.get("umo") != event.unified_msg_origin
            or binding.get("sender_id") != str(event.get_sender_id())):
        return None
    return binding["umo"], state["key_hash"]


class WorldObservation:
    def __init__(self):
        self.scope = self.day = self.clock = self.row = None

    def remember(self, scope, text, now):
        if not scope or not isinstance(text, str) or not text:
            return
        lines = text.splitlines()
        stamp = lines[0].partition(" · ")[0].strip()
        clock = WORLD_TIME.fullmatch(stamp)
        day = datetime.fromtimestamp(now, SHANGHAI).date()
        if not clock or clock[1] != day.strftime("%m-%d"):
            return
        if self.scope == scope and self.day == day and clock[2] < self.clock:
            return
        facts = []
        for line in lines[1:]:
            label, sep, value = line.strip().partition("：")
            if sep and label in ("穿着", "自行车") and 0 < len(value) <= 180:
                facts.append(label + sep + value)
            elif sep and label == "今天到现在":
                parts = [part.strip() for part in value.split("；")]
                facts.extend(part for part in parts if part.startswith(("到过", "做过", "买过")) and len(part) <= 280)
        if facts:
            result = "\n".join([stamp, *facts])
            signature = hashlib.sha256(result.encode()).hexdigest()[:20]
            self.scope, self.day, self.clock = scope, day, clock[2]
            self.row = dict(id="world_seen:" + signature, tool="world_now", result=result, current_turn=False)

    def for_history(self, scope, now, existing):
        if not self.row or scope != self.scope or datetime.fromtimestamp(now, SHANGHAI).date() != self.day:
            return None
        stamp = self.row["result"].splitlines()[0]
        if any(row.get("tool") == "world_now" and row.get("result", "").startswith(stamp) for row in existing):
            return None
        return self.row.copy()

    def mentioned_place(self, scope, human, now):
        row = self.for_history(scope, now, [])
        if not row or not isinstance(human, str) or not VISIT_QUERY.search(human):
            return None
        for line in row["result"].splitlines():
            if line.startswith("到过 "):
                names = (item.strip() for item in line[3:].split("、"))
                return max((name for name in names if 2 <= len(name) <= 20 and name in human),
                           key=len, default=None)
        return None
