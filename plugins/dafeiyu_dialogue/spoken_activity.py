"""Recognize everyday descriptions of a verified activity, without supplying dialogue."""
import re


# Match a whole spoken predicate. A mention of resting cannot certify a
# purchase, a new location, or a finished job in the same clause.
REST = r"(?:休息|歇(?:歇(?:脚)?|着|脚|口气|一?会儿?)|缓(?:口气|一?会儿?)|偷(?:个|会儿?)懒|放(?:空|会儿?空)|发(?:个|会儿?)?呆|闲着)"
PREDICATES = (
    (re.compile(r"休息|歇息|歇脚|发呆|放空"), re.compile(REST)),
    (re.compile(r"冲澡|冲个澡|洗澡|淋浴"), re.compile(r"(?:去)?(?:冲|洗)(?:个|着|会儿)?(?:澡|凉)")),
    (re.compile(r"读《|阅读|看书"), re.compile(r"(?:看|读|翻)(?:着|了会儿|会儿|几页|两页)?(?:书|这本书)")),
    (re.compile(r"洗碗"), re.compile(r"(?:刷|洗)(?:着|一会儿)?(?:碗|碗筷)")),
    (re.compile(r"打零工|上班|值班|当班"), re.compile(r"打(?:着)?零?工|(?:上|值|当)(?:着)?班|干(?:着)?活(?:儿)?")),
)
PREFIX = re.compile(r"^(?:我|这会儿|现在|还在|正在|正|就|先|还|在|偷偷|窝着|忙着)*")
ENDING = re.compile(r"[呢呀啊啦嘛哇哦呗～~…\s]+$")
ASIDE = re.compile(r"^(?:(?:我|也|还|就|真|只|有点儿?|都|先|可|怪|好|太|挺|稍微)*"
                   r"(?:想(?!起|到)|懒得|不想|舍不得|喜欢|有意思|得意|开心|无聊|累[啊呀了死]|困[啊呀了死])"
                   r"|等我|让我|你(?:呢|呀|嘛))")
INTERJECTION = re.compile(r"[哎诶欸嗷哈嘿嘻哼嗯唉呀哟呦～~…\s]+")
UNCERTAIN = re.compile(r"(?:我|这会儿|眼下|现在|也|还|真|一时|有点儿?)*(?:说不准|说不好|不太清楚|没看清|不确定)[呀呢啊啦～~…]*[，,。！？!?\s]*")
DETAIL = re.compile(r"《|\d|刚刚?|已经|其实在|余额|付款|付了|买了|到了|到家了|(?:我|正|还)在")
# Once the activity is grounded, free-standing reactions need no lexical
# match. Keep checking clauses that introduce another concrete self-report.
REPORT = re.compile(r"^(?:我|人|其实|现在|这会儿|又|还|才|已经|刚刚?)*(?:在|正|买|付|卖|到|回到|去|从|出发|坐|骑|上车|下车|订|发了|吃|喝|读|看|跑|洗|做|煮|玩|拍|送|办|收工)")
CLAUSE = re.compile(r"[^，,。！？!?；;\n]+[，,。！？!?；;\n]*")


def predicate(clause, place):
    words = clause.strip().rstrip("，,。！？!?；;").strip()
    words = words.removeprefix("我")
    if place:
        words = words.removeprefix("在" + place)
    return ENDING.sub("", PREFIX.sub("", words))


def matches(clause, activities, place):
    """None is an unfamiliar expression, False is a recognizable different activity."""
    words = predicate(clause, place)
    if not activities and re.fullmatch(REST, words):
        return True
    for receipt, spoken in PREDICATES:
        if spoken.fullmatch(words):
            return any(receipt.search(name) for name in activities)
    return None


def just_place(clause, place, home):
    name = r"家(?:里(?:头)?)?" if home or place == "家" else re.escape(place)
    return re.fullmatch(r"(?:我|人|还|这会儿|就|正)*(?:窝|待|蹲|宅)?(?:在)?" + name
                        + r"(?:待着|窝着|这边|这儿)?", predicate(clause, ""))


def aside(clause):
    words = clause.strip().rstrip("，,。！？!?；;")
    return (clause.rstrip().endswith(("？", "?")) and words.startswith("你")
            or bool(INTERJECTION.fullmatch(words))
            or bool(ASIDE.match(words) and not DETAIL.search(words)))
