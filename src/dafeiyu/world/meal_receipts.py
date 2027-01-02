"""Read the fish's own meal events and reconcile recent first-person completion claims."""
import re


LABELS = {"meal_started": "开始吃", "meal_interrupted": "没吃完", "meal_finished": "吃完了"}
# Check before projecting a dish name: the kitchen, goals and daily growth
# ledger cannot recover a contradictory suffix once the receipt is reduced.
DISPUTED_COOK = re.compile(
    r"[：:，,。；;（(！!]\s*(?:但(?:是)?|其实|实际(?:上)?|本次|结果)?\s*"
    r"(?:预计|计划|假如|如果|尚未|还没|未(?:能)?完成|没[能有]?(?:完成|做完|做好|做成)|"
    r"(?:操作)?失败|已?(?:取消|回滚|中断)|只完成了?一部分)"
)
ITEM = r"([\w·]{1,28})"
START = re.compile(r"^好的[，,。]\s*你(?:又)?(?:开始|一边[^，。]{1,18}一边)吃" + ITEM + r"(?:[，,。]|$)")
STOP = re.compile(r"吃" + ITEM + r"[，,：:]\s*没吃完[。！!]?")
DONE = re.compile(r"吃" + ITEM + r"(?:结束了|完成了|吃完了)[。！!]?")
DETAIL = re.compile(r"吃" + ITEM + r"[：:][ \t]*([\w·]{0,30})吃完了(?:[，,。！!][^\n]*)?")
UNCERTAIN = re.compile(r"差(?:一)?点|险些|几乎|快要|还没|没能|并未|提前|(?:没|未|快|就|才)$")
SENTENCE = re.compile(r"[^。！？!?；;\n]+[。！？!?；;\n]*")
NONFACT = re.compile(r"如果|要是|假如|等我|昨天|上次|举例|假设|(?:你|他|她|别人|朋友)(?:说|问|讲)|[“”「」『』\"？?]|(?:吃完|吃好)(?:了)?[，,]?(?:再|以后|之后|就去|的话)")
FOLLOWUP = re.compile(r"[，,]\s*你(?:们)?(?:今天|现在|那边|[早午晚][饭餐])?"
                      r"(?:呢|(?:也|都|还|已经)?(?:吃|喝|饿|在|想|要|打算|准备)[^，,？?]*)[？?]+$")


def outcome(text):
    if match := STOP.fullmatch(text):
        return "meal_interrupted", match[1]
    if (match := DONE.fullmatch(text)) and not UNCERTAIN.search(match[1]):
        return "meal_finished", match[1]
    if match := DETAIL.fullmatch(text):
        # The subject can omit the serving size, as in 吃一碗面：面吃完了.
        dish = re.sub(r"^一[个份碗盘杯]", "", match[1])
        subject = re.sub(r"(?:已经|终于|都)$", "", match[2])
        if subject in ("", "你", dish, match[1], "你把" + dish, "你把" + match[1]):
            return "meal_finished", match[1]
    return None


def correct_item(text, row, *, latest):
    hour = int(row.when[11:13])
    meal = "早饭|早餐" if hour < 11 else "午饭|午餐" if hour < 16 else "晚饭|晚餐"
    names = re.escape(row.item) + ("|饭|" + meal if latest else "")
    item = "(?:这份|这碗|那份|那碗|一碗)?(?:" + names + ")"
    unnamed = r"|(?P<unnamed>吃(?:完|好)了?)" if latest else ""
    claim = re.compile(r"(?:^|(?<=[，,]))\s*(?:我|刚|才|已经|这会儿)*"
                       r"(?:吃(?:完|好)了?" + item + "了?|(?:把)?" + item + r"吃(?:完|好)了?" + unnamed + ")"
                       r"(?=$|[啦呢，,。！!；;\n]|还去|还把|然后|顺便)")
    correction = ("刚才那份" + row.item + "没吃完" if row.action == "meal_interrupted"
                  else "我刚才开始吃" + row.item + "了")

    def replace(match):
        if match.lastgroup == "unnamed":
            # A dropped subject after a comma can still refer to someone else.
            if match.start() and "我" not in match[0]:
                return match[0]
            if not re.search(r"刚|已经|了$", match[0]) and not match.string.startswith("啦", match.end()):
                return match[0]
        join = match.string[match.end():].startswith(("还去", "还把", "然后", "顺便"))
        return correction + ("，" if join else "")

    def correct(sentence):
        spoken = sentence[0]
        question = FOLLOWUP.search(spoken)
        statement = spoken[:question.start()] if question else spoken
        if NONFACT.search(statement):
            return spoken
        return claim.sub(replace, statement) + spoken[len(statement):]
    return SENTENCE.sub(correct, text)


def wording(text, rows):
    # Only the newest meal can stand for an unnamed breakfast, lunch or dinner.
    seen = set()
    for row in sorted(rows, key=lambda row: row.observed, reverse=True):
        if row.item in seen:
            continue
        if row.action != "meal_finished":
            text = correct_item(text, row, latest=not seen)
        seen.add(row.item)
    return text
