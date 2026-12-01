"""Recognize direct invitations to reply and explicit requests for space in QQ text."""
import re

from dafeiyu.memory.image_chat import RHETORICAL
from dafeiyu.memory.interaction import QUOTED


REPORTED = re.compile(r"(?:他|她|别人|朋友|同事)(?:刚才|刚|还)?(?:说|问)|我(?:刚才|刚)?问(?:过)?(?:他|她|朋友)|(?:转述|转发|举例|比如|例句|台词|翻译)[：:\s]")
HELP = re.compile(r"^[/／]|(?:输入|发送|使用)\s*[/／]|(?:命令|指令)(?:帮助|说明|列表|用法)|^(?:用法|使用说明|帮助菜单)[：:]")
RELEASE = re.compile(
    r"不着?急|(?:不用|不必|无需|别)\s*(?:特意|急着|马上|立刻|专门|给我)?(?:回|答复)|"
    r"(?:有空|方便时|忙完|晚点|改天|明天)再(?:跟我|和我|来|给我)?(?:说|聊|回)|"
    r"(?:^|[，。！？!?\s])(?:晚安|好梦|早点睡|睡个好觉)[呀啦哦～~。！!\s]*$"
)
RHETORICAL_QUESTION = re.compile(r"难道|岂(?:不|能)|何必|何尝|谁(?:不|还会|能想到)|谁知道呢|怎么可能|还用(?:问|说)|这不(?:是|就)|不是.{1,20}吗")
INDIRECT_QUESTION = re.compile(r"^(?:我|听澜)(?:已经|早就|还不|也不)?(?:知道|记得|明白|记下了)|(?:都可以|都行|由你决定)[呀啊哦]?$")
QUESTION = re.compile(
    r"[？?]|(?:吗|了没|好不好|行不行|要不要|想不想)[啊呀呢嘛～~]*$|"
    r"(?:要不要|想不想|愿不愿意|能不能|有没有|可不可以|方不方便)|^(?:你|爸爸)(?:觉得)?呢[呀啊～~]*$|"
    r"(?:你|爸爸).{0,12}(?:怎么看|怎么想|怎么样|哪[个种天里款边家张]|什么|几[点时]|啥)|"
    r"^(?:我们|咱们|今天|明天|今晚|明晚|周末|大概)*(?:几[点时]|在哪[里儿]?|去哪里|去哪儿|想吃什么|过得怎么样)"
)
ASK = re.compile(
    r"^(?:请你?|麻烦你|记得)?(?:告诉我|跟我说(?:说|一声)|给我(?:一?个)?(?:答复|回应|回复|准话)|回我(?:一下|一声|一句|消息|$)|回复我|等你(?:的)?(?:答复|回复|消息))|"
    r"(?:到了|选好|想好|决定好)(?:了)?(?:给我|跟我)?说一声|"
    r"(?:一起(?:去|来|看|吃|散步|逛|玩).{0,18}[吧呀]|你来选[吧呀]?)$"
)
SPACE = re.compile(
    r"^(?:请你?|麻烦你|你|能不能|可不可以)?(?:今天|现在)?(?:先|暂时|以后)?(?:别|不要|不用)(?:再|一直|老)?"
    r"(?:催(?:我(?!朋友|同事)|了|啦|$)|打扰(?:我|了|$)|联系我|找我|追问|提醒我|提这[件个]事|给我发消息)|"
    r"^(?:请你?|帮我|麻烦你|你)?(?:把.{1,24}(?:忘掉|忘了|忘记)|(?:忘掉|忘了|忘记)(?:这|那|刚才|刚刚|我说|吧|它))|"
    r"^(?:我(?:这边)?|(?:这会儿|现在|这两天|最近)我)?(?:现在|这会儿?|这两天|今天|最近)?(?:正在|还在|在|要|想|得)?(?:先|有点|比较|很|正)?"
    r"(?:忙(?:着.{0,24}|不过来)?|开会|上课|去睡觉?|睡觉|睡了|去?休息|静一静|静静|一个人待会儿?)"
    r"(?:一?会儿?|一下|一阵子|[呢啦了呀啊哦吧～~])*$|"
    r"^(?:让我(?:自己)?(?:静静|静一静|歇会|休息)|(?:我)?(?:先|暂时|现在|今天)?(?:不方便聊|不想聊|不聊了|没空(?:聊|回|$)|不想被催|(?:晚点|改天|回头)再?聊))|^晚安[啦呀哦～~]*$"
)
NEGATED_SPACE = re.compile(r"(?:不是|并非|没(?:有)?)(?:说|让|叫|要|在)?(?:你)?(?:别|不要|忘|忙|休息)|忙完了|休息好了")


def _own_words(text):
    if not isinstance(text, str):
        return ""
    body = QUOTED.sub(" ", text)
    return re.sub(r"‘[^’]*’|'[^'\n]*'|(?m:^\s*>[^\n]*)", " ", body).strip()


def expects_reply(text):
    """Prefer a missed invitation over interpreting an ordinary remark as a promise to reply."""
    body = _own_words(text)
    if not body or HELP.search(body) or RELEASE.search(body):
        return False
    for sentence in re.findall(r"[^。！？!?；;\n]+[！？!?]*", body):
        if REPORTED.search(sentence) or RHETORICAL.search(sentence) or RHETORICAL_QUESTION.search(sentence):
            continue
        for clause in re.split(r"[，,]", sentence):
            clause = clause.strip()
            if (not INDIRECT_QUESTION.search(clause) and re.search(r"\w", clause)
                    and (QUESTION.search(clause) or ASK.search(clause))):
                return True
    return False


def owner_needs_space(text):
    """Recognize the owner's own stated boundary rather than words attributed to someone else."""
    for sentence in re.findall(r"[^。！？!?；;\n]+[？?]?", _own_words(text)):
        if REPORTED.search(sentence) or sentence.lstrip().startswith(("如果", "假如", "要是", "假设")):
            continue
        for clause in re.split(r"[，,]", sentence):
            clause = clause.strip()
            if (clause.endswith(("吗", "吗？", "吗?", "？", "?")) and not
                    clause.startswith(("能不能别", "能不能不要", "可不可以别", "可不可以不要"))):
                continue
            if SPACE.match(clause) and not NEGATED_SPACE.search(clause):
                return True
    return False
