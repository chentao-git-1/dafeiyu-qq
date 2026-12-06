"""Read the fish's own meal events and reconcile recent first-person completion claims."""
import re


LABELS = {"meal_started": "开始吃", "meal_interrupted": "没吃完", "meal_finished": "吃完了"}
ITEM = r"([\w·]{1,28})"
START = re.compile(r"^好的[，,。]\s*你(?:又)?(?:开始|一边[^，。]{1,18}一边)吃" + ITEM + r"(?:[，,。]|$)")
STOP = re.compile(r"吃" + ITEM + r"[，,]\s*没吃完[。！!]?")
DONE = re.compile(r"吃" + ITEM + r"(?:结束了|完成了|吃完了|[：:][^。\n]{0,30}吃完了[^\n]*)[。！!]?")
SENTENCE = re.compile(r"[^。！？!?；;\n]+[。！？!?；;\n]*")
NONFACT = re.compile(r"如果|要是|假如|等我|昨天|上次|举例|假设|(?:你|他|她|别人|朋友)(?:说|问|讲)|[“”「」『』\"？?]|(?:吃完|吃好)(?:了)?(?:再|以后|之后|就去|的话)")


def outcome(text):
    for status, pattern in (("meal_interrupted", STOP), ("meal_finished", DONE)):
        match = pattern.fullmatch(text)
        if match:
            return status, match[1]
    return None


def correct_item(text, row, *, latest):
    hour = int(row.when[11:13])
    meal = "早饭|早餐" if hour < 11 else "午饭|午餐" if hour < 16 else "晚饭|晚餐"
    names = re.escape(row.item) + ("|饭|" + meal if latest else "")
    item = "(?:这份|这碗|那份|那碗|一碗)?(?:" + names + ")"
    claim = re.compile(r"(?:^|(?<=[，,]))\s*(?:我|刚刚?|才|已经|刚才|这会儿)*"
                       r"(?:吃(?:完|好)了?" + item + "了?|(?:把)?" + item + r"吃(?:完|好)了?)"
                       r"(?=$|[啦呢，,。！!；;\n]|还去|还把|然后|顺便)")
    correction = ("刚才那份" + row.item + "没吃完" if row.action == "meal_interrupted"
                  else "我刚才开始吃" + row.item + "了")
    def correct(sentence):
        spoken = sentence[0]
        if NONFACT.search(spoken):
            return spoken
        return claim.sub(lambda m: correction + ("，" if spoken[m.end():].startswith(("还去", "还把", "然后", "顺便")) else ""), spoken)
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
