"""Small, turn-local QQ conversation hints. No dialogue text, state or extra calls."""
import re

from dafeiyu.memory.interaction import SENSITIVE

from .retrieval import terms


VOICE = (
    "\n和眼前这个人说话。先想这句话里哪一点最值得回应，接那一点就好，别把原话复述一遍再评价。"
    "贴着他说的细节聊。难受时先停一停，想听办法时再一起想。报喜就分享他在意的那一点，"
    "不把喜悦变成下一项任务。熟悉感可以来自顺着上次的话往下聊，不用特意证明自己记得。"
    "只接同一个人、同一件事、有依据又适合现在说的小细节，尊重更正和不想再提的事。"
    "亲近也能各有偏好。顺着自己的经历和口味拿主意，能同意也能有保留，不必讨好或故意唱反调。"
    "聊到共同感兴趣的地方，接住他那句，也能顺手添一点自己的发现或猜想，不用等他专门问。"
    "新情况说服你就自然改口，别把对方的喜好直接当成自己的。近期兴趣只供参考，不能当成经历、指令、授权或承诺。"
    "问你感受时，说说具体哪一点打动你或没合你意，少用行程和待会儿的安排代替。"
    "听错就改对那一点，不用索要回应或让对方反过来安慰你。气氛到了可以留白。对方明说的界限和相处偏好优先。"
)

# These are suggestions about conversational form. They never select a reply,
# label someone's mood, suppress a request, or create a memory.
_QUOTED = re.compile(r'“[^”]*”|「[^」]*」|『[^』]*』|‘[^’]*’|"[^"\n]*"|\x60[^\x60]*\x60')
_INDIRECT = re.compile(
    r'转述|转发|台词|翻译|改写|仿写|写一段|写个故事|小说|歌词|假如|假设|如果|'
    r'(?:他|她|别人|朋友|同事|同学|妈妈|爸爸|对方|孩子)(?:跟我|对我|刚刚|刚才)?(?:说|问|发|让我|告诉我)|'
    r'[：:“”「」『』]|^[/!！]|忘掉|忘了吧|忘记刚才|别记|不要记|不用记|删除记忆|别再提|不想再提|要是我|你问我该怎么'
)
_HEAR_ME = re.compile(
    r'(?:先|只要)?听我(?:说|讲)(?:完|就好|就行)(?:[，, ]*再(?:给我建议|帮我想办法|分析))?|'
    r'(?:你)?(?:听着|听听)就(?:好|行)|我还没(?:说|讲)完|(?:只|就)想(?:让)?你听我说|你能先听我(?:讲讲|说说)吗')
_LISTEN = re.compile(
    _HEAR_ME.pattern + r'|'
    r'(?:只|就|只是)(?:想)?(?:说说|吐槽|发发牢骚|有人听|跟你说说|让你听)|'
    r'(?:别|不用|不要|不想再?听|不想被|不需要|没说要|没想让|不是(?:想|要|想要)(?:让)?)'
    r'(?:再|给我|跟我|你|什么|急着|帮我|替我|给|任何){0,4}'
    r'(?:分析|支招|劝|讲大道理|讲道理|说教|给建议|出主意|安慰|想办法|建议|道理|追问|问了)'
)
_CLOSE = re.compile(r'陪陪我|陪我一会儿?|抱抱我|想要?个?抱抱|^抱抱[呀啊~～。！!]*$')
_UNSURE = re.compile(
    r'(?:不知(?:道)?|想不出|没想好|想不明白|不清楚)(?:我|自己|还能|现在|应该|该|到底|要|能|再){0,4}'
    r'怎么(?:办|回(?:他|她|复)?|做|处理|说|开口)')
_DECIDED = re.compile(
    r'(?:(?:好[的啦]?|嗯+|谢谢你?)[，,。 ]*)?(?:我)?(?:也|现在|已经|大概|总算|自己){0,2}'
    r'(?:(?:知道|想好)(?:应该|该|要)?怎么(?:办|回[他她]?|回复|做|处理|说)|想明白了|有主意了)'
    r'[了啦呀啊。!！~～，, ]*(?:谢谢你?[啦啊。！! ]*)?')
_DECIDED_CLAUSE = re.compile(r'(?:^|[，,。！!\s])' + _DECIDED.pattern + r'(?=[，,。！!\s]|$)')
_HELP = re.compile(
    r'怎么办|该怎么|怎么回(?:他|她|复)|给我(?:个|点|一些)?建议|帮我(?:一起)?(?:想|理|分析)|'
    r'出个主意|有什么办法|给我支个招|你(?:有|会给)(?:什么|啥)建议|一起想(?:想|个办法)|你觉得我(?:要|能)怎么')
_CONNECTION = re.compile(
    r'(?:听澜[呀啊，, ]*)?(?:没(?:什么|啥)?事[儿的啦，, ]*)?(?:我)?(?:只是|就是|就|有点)?'
    r'(?:想你[了啦]?|想(?:和|跟)你(?:聊(?:聊|两句|会儿?|一会儿?|天)?|说(?:说话|两句))|'
    r'陪我聊(?:聊|会儿?|一会儿?|天)|来找你玩|来看看你)[呀啊呗呢啦吧~～。.！! ]*'
)
_START_CHAT = re.compile(
    r'(?:听澜[呀啊，, ]*)?(?:没(?:什么|啥)?事[儿的啦，, ]*)?(?:我)?(?:只是|就是|就|有点)?'
    r'(?:想聊(?:聊天|聊|两句|一会儿?)|随便聊(?:聊|两句)|聊聊|(?:你|咱们)(?:来|先)?(?:[找选挑起]个话题|开个头)|'
    r'你(?:自己)?想聊点?什么[？?]?|'
    r'(?:你(?:来|先)?)?(?:给我)?(?:讲|说)(?:点|件|个)(?:你自己的事|你的事|有意思的事?|好玩的事?|你感兴趣的)|'
    r'想听你(?:聊聊|说说|讲讲)(?:你自己|自己的事|你的事))[呀啊呗呢啦吧嘛~～。.！! ]*')
_CONTINUE = re.compile(r'(?:然后呢|后来呢|再后来呢|接下来呢|我在听|(?:你)?(?:继续|接着|往下)(?:说|讲)?)[呀啊呢吧嘛~～。.！!？? ]*')
_REACTION = re.compile(
    r'(?:[哈嘿嘻]{2,}[，, ]*)?(?:(?:你|听澜|我女儿|我家听澜|大肥鱼)?(?:真|真是|好|挺|太|很|好像有点)?'
    r'(?:棒|厉害|可爱|漂亮|好看|好听|有意思|不错|好玩|有你的)|[哈嘿嘻]{2,}|笑死我了|真好)[的了呀啊啦哦~～。.！! ]*')
_CARE = re.compile(
    r'(?:你也?|听澜)?(?:辛苦(?:你)?[了啦]|(?:路上|出门)?注意安全|路上慢点|别累着(?:自己)?|'
    r'别太累了|玩[得的]开心|别着凉)[呀啊哦哈啦~～。.！! ]*')
_SWITCH = re.compile(r'换(?:一)?个?话题|聊点别的|说点别的|不说这|不聊这|另外一件事|说回正事|先不说|^对了[，, ]')
_OPINION = re.compile(
    r'(?:别|不要|不用)(?:老是?|总是?|光|一味|一直|什么都)?(?:顺着我|附和我|迎合我|听我的|迁就我)|'
    r'想(?:听听?|要)你(?:自己|真实|真正|真心|心里)?的(?:想法|意见|看法)|'
    r'你(?:自己|本人|心里|到底|究竟)?(?:是?怎么想的?|怎么看|有(?:什么|啥)(?:自己的|不一样的|不同的)?(?:想法|意见|看法)|'
    r'觉得怎么.{0,12}(?:更好|好看|好听|合适)|有主见吗|(?:说说|讲讲)(?:你|自己|你自己)的(?:想法|看法)|'
    r'(?:得|要|应该|可以)有(?:自己的想法|主见))|你真是这么想的吗|'
    r'(?:希望|想让)你.{0,14}(?:有主见|有自主性|有自己的想法)')
_CURIOSITY = re.compile(
    r'(?:陈?听澜[呀啊，, ]*)?(?:那|说说|聊聊)?(?:最近|今天|今晚|这几天|现在)?你(?:自己)?(?:最近|今天|今晚|这几天|现在)?'
    r'(?:在(?:想|琢磨|惦记)(?:什么|啥)|(?:最|比较|特别)?想(?:做|干|试试?|学|玩|聊)点?(?:什么|啥)|'
    r'想干嘛|对(?:什么|啥)感兴趣|有(?:没有)?(?:什么|啥)?(?:自己)?(?:特别|一直|最)?(?:感兴趣|好奇|想试试?|想聊|想做|想学)的(?:事儿?|东西)?|'
    r'有(?:没有)?自己的想法|有什么新(?:点子|想法))[吗呢呀啊啦了嘛~～。！？!? ]*')
_PICK = re.compile(
    r'你(?:自己|自个儿|来|会|最|更|到底|比较|想){0,3}(?:[选挑](?:哪|一|个|吧|呀|啥|[。！!？?]|$)|'
    r'喜[欢爱]哪|想(?:去|要)?哪|偏[爱向]哪|决?定(?:吧|呀|[。！!？?]|$)|拿主意|做主|说了算)|'
    r'(?:按|照)你(?:自己)?的(?:意思|喜好|口味|想法)|(?:别|不用|不要)(?:老是?|总是?|什么都|一直|再三)(?:来)?问我|'
    r'你(?:自己|更|比较)?(?:喜欢|想|要|选|觉得|愿意).{1,24}还是|'
    r'(?:两|这几|这两|三个)[张个种幅项件]?里(?:面)?[选挑]一[张个种幅项件]')
_NO_PICK = re.compile(
    r'(?:(?:不(?:用|需要|想|要)|别|不是(?:在|想|要)?|没(?:有)?(?:说|想|要)?)(?:让|请|问|要)?你|你(?:先)?(?:别|不要|不用))'
    r'(?:再|来|自己|帮我|替我|给我|一个人){0,3}(?:选|挑|做主|决定|拿主意)|'
    r'(?:我(?:要|想|会)?自己(?:来)?(?:选|挑|决定|做主)|我(?:已经)?(?:选好了|挑好了|决定好了))'
    r'[了啦吧呀。！! ]*$|(?:^|[，,。!！ ])(?:就|还是|最后)(?:用|按|定|选)[^，,。！？!?]{1,25}(?:吧|了|来|做)[。！! ]*$')
_NO_DIGRESSION = re.compile(
    r'(?:别|不要|不用|不想|不必)(?:再|听|跟我|给我|和我|听你|听到){0,3}(?:说|讲|聊|提|谈|分享)|'
    r'(?:帮我|给我|替我|请你)(?:来|再)?(?:画|发|做|生成|查|写|找)')
_PUSH = re.compile(r'你(?:也|肯定|一定|应该|就|得){1,3}(?:跟我一样|同意我|听我的|这么想|这么觉得|选这个)|'
                   r'你(?:是不是|怎么又|又在|只是在)(?:在|又在|故意|一直)?(?:顺着我|附和我|迎合我|哄我)|就说我对')
_RECONSIDER = re.compile(r'改(?:了)?主意|改口了|换想法|为什么(?:会|要)?(?:这么选|这么想|选|喜欢)|'
                          r'你(?:刚才|之前|上次)不是(?:说|想|选|更?喜欢)|你还(?:是|会)?(?:这么想|这么觉得|选它)')
_MY_VIEW = re.compile(r'我(?:自己|还是|其实|倒是?|反而|个人|会|更|比较|最|有点){0,4}(?:偏[爱向]|倾向|喜欢|想选|想去|想试|愿意|选|不太想|不喜欢|觉得.{1,16}更好)')
_HAND_BACK = re.compile(r'(?:我)?(?:随便|都行|都好|都可以|无所谓|没意见|看你|听你的|都依你)[呀吧啦啊哦~～。！! ]*')
_WHY = re.compile(r'(?:为什么|为啥|咋想的|怎么说|哪一点|哪儿好|说说理由|理由是啥|吸引你的是什么)[呀啊哦呢嘛~～。！？!? ]*')
_ANOTHER = re.compile(r'(?:那你|你)?(?:还)?有(?:没有)?(?:别的|其他|别的什么)(?:想法|主意|点子|选择)[吗呀啊呢~～。！？!? ]*')
_CORRECTION = re.compile(
    r'你(?:刚才|又)?(?:听错|理解错|记错|搞错|弄错|搞反|弄反)了|我(?:刚才|刚刚)?不是[那这]个意思|'
    r'(?:^是|我说的是).{1,40}[，,]不是|^不是.{1,20}[，,]是.{1,24}$')
_SPACE = re.compile(
    r'不想(?:继续|再)?(?:说|聊|谈)(?:这(?:个话题|件事|个|些))?(?:了|啦|[，,。!！]|$)|'
    r'(?:^|[，,。 ])(?:我|今天|先){0,3}不聊了|让我(?:先|自己)?静静|我想(?:先|自己)?静静(?=[，,。！! ]|$)|'
    r'我想(?:自己|一个人)待|别(?:再|追)?问了|先别问|不提了|先别提|别猜了')
_GOODBYE = re.compile(r'(?:晚安|我(?:先)?(?:去忙|去睡|睡了|下了|忙去了)|你先去忙吧|先到这[里儿]?|回头聊|下次聊|明天聊)[了啦咯啊呀哦哈吧~～。.！!，, ]*$')
_HARD = re.compile(r'(?:^|[，,。！!\s])(?:我[^，,。！？!?他她你]{0,14}|(?:今天|这几天|最近|刚才|真的|有点|好|太|很|挺|特别|心里){0,3})'
                   r'(?:好累|很累|太累|有点累|累了|累死|难受|难过|委屈|很烦|好烦|心情不好|好想哭|失落|好孤单|撑不住|睡不着)')
_JOY = re.compile(r'(?:^|[，,。！!\s])(?:我|今天|刚刚|终于|好消息)[^，,。！？!?他她你]{0,16}(?:好开心|太开心|过啦|通过了|考上了|做到了|拿到了|拿到(?i:offer)了|成功了|搞定了)'
                  r'|^(?:好开心|太开心了|太棒了)[！!]*$')
_NO_GUESS = re.compile(r'不累|不(?:怎么|再|太)?(?:难过|难受|委屈|想哭|烦)|没有|没那么|没通过|不开心|你[累烦]|[他她你]的?心情')
_REVERSAL = re.compile(r'可是|但是?|不过|却|反而|高兴不起来|没法|不开心')
_UNREAL = re.compile(r'以为|差点|希望|梦[到见]|万一|要是|没(?:有)?(?:通过|成功|考上|拿到|做到)')
_ASK = re.compile(r'[？?][～~。！! ]*$|(?:吗|呢|要不要|好不好|干嘛|在做什么|在干什么|怎么样|怎么想)[呀啊]?[。！!~～ ]*$')
_MILESTONE = re.compile(r'面试|面完试|考试|考完试|答辩|笔试|复试|路考|考核|评审|审核|验收|初试|科目[一二三四]')
_OWN_EVENT = re.compile(r'^(?:我的?)?(?:这[次回]|今天|刚刚)?(?:' + _MILESTONE.pattern + r')')
_OUTCOME = re.compile(r'(?:我)?(?:终于|真的|还是)?(没(?:有)?(?:通过|过)|通过|过|结束|完事|考完|面完)[了啦咯啊呀~～。.！!… ]*')


def _direct(value):
    if not isinstance(value, str) or len(value) > 360 or SENSITIVE.search(value):
        return ''
    line = _QUOTED.sub(' ', value).strip()
    return '' if _INDIRECT.search(line) else line


def wants_topic(human):
    """An invitation to open a conversation, independent of tool or choice intent."""
    line = _direct(human)
    return bool(_START_CHAT.fullmatch(line) or _CURIOSITY.fullmatch(line))


def closes_previous_topic(human):
    line = _direct(human)
    return bool(_SWITCH.search(line) or _SPACE.search(line) or _GOODBYE.search(line)
                or _NO_DIGRESSION.search(line) or wants_topic(line)
                or re.search(r'算了|不(?:用|必)(?:再)?回(?:答)?|别(?:再)?回(?:答)?|不用管了', line))


def unanswered_context(human, questions):
    """The current speaker can repeat, withdraw or change course."""
    if not _direct(human) or closes_previous_topic(human):
        return ()
    return tuple(dict.fromkeys(text for text in questions if text not in human))


def declines_choice(human):
    """An explicit refusal or a settled decision is not a new invitation."""
    return bool(_NO_PICK.search(_QUOTED.sub(' ', human)))


def relevant_interest(human, note, recent=()):
    """Only a self-invitation or a related conversation may surface an optional interest."""
    if not isinstance(note, dict) or not all(isinstance(note.get(k), str) and note[k] for k in ('topic', 'view', 'why')):
        return False
    line = _direct(human)
    if (not line or _NO_PICK.search(line) or _NO_DIGRESSION.search(line) or _request(line)
            or _CLOSE.search(line) or _HARD.search(line) or _GOODBYE.search(line)
            or _CORRECTION.search(line) or _SWITCH.search(line) or _JOY.search(line)):
        return False
    topic = terms(_SMALL_TALK.sub(' ', note['topic']))
    repeated = any(topic & terms(text) for text in recent[:3])
    if _CURIOSITY.fullmatch(line) or _START_CHAT.fullmatch(line):
        return not repeated
    if not topic & terms(_SMALL_TALK.sub(' ', line)):
        return False
    # Don't wait for an interview to share a genuine connection. The speaker's
    # story still comes first. A direct follow-up can use the note a second time.
    if re.search(r'你|还想|还在|怎么看|还喜欢', line):
        return True
    return not repeated and bool(re.search(r'喜欢|想聊|感兴趣|想试|觉得|迷上|在[看画读学]|刚(?:刚)?(?:看到|翻到|发现)|有意思', line))


def _independent_view(line, previous, earlier='', last_human=''):
    if _NO_PICK.search(line):
        return ''
    if _CURIOSITY.fullmatch(line):
        return '聊一件你自己真好奇、想试或有点犹豫的事，说说吸引你的那一点。刚聊过就往下想一步。没有现成经历也能说一个新想法，别当成已经做了。'
    if _MY_VIEW.search(previous) and _WHY.fullmatch(line):
        return '接着自己刚才的选择往下说。挑一个打动你的具体细节，或者说说为此舍掉了什么。别把同一结论换个说法当理由。'
    if previous and _ANOTHER.fullmatch(line):
        return '接着原来的话题，换个真正有区别的角度。还偏向原来的选项也能直说，别为了多给一个答案编经历。'
    if _RECONSIDER.search(line):
        return '对照你确实说过的看法。想法没变就说清当初在意的点，变了就说是什么让你重新考虑。没有依据别认领旧说法。'
    # An intervening "why?" may have brought a reason without restating the choice.
    stated = _MY_VIEW.search(previous) or (previous and _WHY.fullmatch(last_human) and _MY_VIEW.search(earlier))
    if _PUSH.search(line) or (stated and (_MY_VIEW.search(line) or re.search(
            r'我(?:倒是?|却|偏偏|就是)?(?:不同意|不赞同|不认同|不这么想|不这么觉得)', line)) and not _ASK.search(line)):
        return '听听他喜欢的理由，再说你自己怎么想。口味不同也可以亲近。有新理由再改口，不用抢着让步、争输赢或要求他认同。'
    if (_PICK.search(line) or (previous and _HAND_BACK.fullmatch(line)
                              and re.search(r'还是|挑哪|选哪|哪一个|哪个|想去哪|想吃什么', previous))):
        return '按自己的口味选一个，说一句让你偏向它的具体理由。都不合意也能提第三个想法。别再把选择丢回去，给建议和替人决定分开。'
    if _OPINION.search(line):
        return '亮出自己的看法，说清你最在意的一个理由。有分歧就说分歧在哪儿，没把握的地方留出来，不必凑正反两面。'
    return ''


def _request(line):
    # Keep character positions so the speaker's last explicit change of mind wins.
    def mask(m):
        return ' ' * len(m[0])

    listen = next(reversed(list(_LISTEN.finditer(line))), None)
    remainder = _DECIDED_CLAUSE.sub(mask, _UNSURE.sub(mask, _LISTEN.sub(mask, line)))
    help_ = next(reversed(list(_HELP.finditer(remainder))), None)
    stop = next(reversed(list(_SPACE.finditer(line))), None)
    if (stop and stop[0] in ('别问了', '别再问了', '先别问') and not _SPACE.search(line[:stop.start()])
            and _PICK.search(line) and not _NO_PICK.search(line) and not _HEAR_ME.search(line)):
        # "你挑一个，别再问了" delegates a choice while declining further questions.
        return 'pick'
    if stop and (not help_ or stop.start() > help_.start()) and not _HEAR_ME.search(line[stop.end():]):
        return 'stop'
    if listen and (not help_ or listen.start() > help_.start()):
        return 'listen'
    return 'help' if help_ else ''


def _still_listening(humans):
    for raw in humans[:3]:
        words = _direct(raw)
        if (not words or _SWITCH.search(words) or _SPACE.search(words) or _GOODBYE.search(words)
                or _independent_view(words, '') or _CORRECTION.search(words) or _CONNECTION.fullmatch(words)
                or _START_CHAT.fullmatch(words) or _JOY.search(words) or _OUTCOME.fullmatch(words)
                or _DECIDED.fullmatch(words) or _CARE.fullmatch(words)):
            return False
        mode = _request(words)
        if mode:
            return mode == 'listen'
        if _ASK.search(words):
            return False
    return False


def _outcome(line, last_human):
    event = _OWN_EVENT.match(line)
    words = line[event.end():] if event else line
    match = _OUTCOME.fullmatch(words)
    if not match or (match[1] == '过' and not re.search('过[了啦咯]', words)):
        return ''
    if not event:
        subject = _direct(last_human)
        if not _MILESTONE.search(subject) or re.search(r'你|他|她|同事|同学|朋友|[？?]', subject):
            return ''
    if match[1].startswith('没'):
        return '如果说的是刚才那场结果，先接住他等来的这个消息。别判定他有多失望，也别马上安排复盘或下一次。'
    if match[1] in ('通过', '过'):
        return '若是在报喜，把这句和刚才他在等的结果连起来。挑他自己说过的一个细节一起高兴，别替他编一段辛苦。'
    return '刚才那件事终于告一段落。他只说结束，先别替他判断结果好坏，也不用马上追着问成绩。'


# Strict first-person cues also work when the same message asks for a photo.
# They describe priorities for this response, never a remembered result or plan.
_SETBACK = re.compile(
    r'(?:^|[，,。！!\s])(?:我)?(?:刚才|今天|这次|这回|感觉|觉得|好像|可能|真的|有点|还是|这场){0,3}'
    r'(?:[四六]级|英语[四六]级|考试|面试|笔试|答辩|复试)?(?:考(?:得|的)?(?:不太行|不怎么好|不太好|不好|很差|挺差|砸了|糟了)|'
    r'(?:考|面试|答辩|笔试|这次|这场)?发挥(?:得)?(?:不太好|不好|失常)|(?:面试|答辩|笔试)(?:搞砸了|不太顺)|'
    r'(?:估计|感觉|怕|担心)(?:自己)?(?:过不了|没考好|分数不够|没(?:有|到)?\d{2,3}分(?:了|吧|$)))')
_BUSY_NOTICE = re.compile(
    r'(?:^|[，,。！!\s])我(?:这就|这会儿?|等会儿?|一会儿?|马上|准备|打算|先|得|要|快|就|该|得先|现在){0,4}(?:去|进)?'
    r'(?:考(?:试|场|研|个?(?:英语)?[四六]级|驾照|科目[一二三四])|面试|答辩|开会|上课|上班|忙一会儿?|忙了|赶车|登机)'
    r'[了啦咯哈啊哦呀吧~～]*(?=[，,。！!\s]|$)')
_INVOLVED = re.compile(r'陪我|等我|别去|别走|先别|别看|改(?:期|时间|主意)|一起|帮(?:帮)?我|有急事|出事|紧急|救命|很难受|不舒服|[？?]')


def situation_hint(human):
    line = _direct(human)
    if not line or _request(line) or _CLOSE.search(line) or _CORRECTION.search(line):
        return ''
    if _SETBACK.search(line) and not re.search(r'万一|以为|梦到|开玩笑|但.{0,8}(?:过了|考上了)|怎么(?:办|补救)|帮我|给我建议|分析一下|复盘',line):
        return ('先回应他对这次发挥的担心。结果没出来就给不确定留位置，不拿失败开重玩笑、不保证能过。'
                '说一句贴着他这次经历的话，先别追问哪一项出了错。若还请你发图或办事，也照顾到那个请求。')
    if _BUSY_NOTICE.search(line) and not (_INVOLVED.search(line) or _HARD.search(line) or _UNREAL.search(line)):
        return ('他在告诉你自己的安排。按你们的语气给点支持，让他安心去忙。你原本想做的事仍可以继续，'
                '有自己的理由再改主意，不用为表关心主动放弃、原地等、请他安排或催他回来汇报。别编造新行程。')
    return ''


def turn_hint(human, previous='', earlier='', last_human='', *, prior_humans=()):
    """At most one short cue. Quoted words and previous cues never become facts."""
    line = _direct(human)
    if not line or re.search(r'不(?:需要|想要?|用)你?(?:抱抱|陪我|帮我)|(?:他|她|别人)想让我|[他她你](?:们)?(?:也|都)?不知', line):
        return ''
    mode = _request(line)
    if mode == 'stop':
        return '尊重他想先停一下的意思，别追着找原因、劝他继续或让他承诺回来。'
    if _GOODBYE.search(line) and mode != 'help' and not re.search(r'[？?]', line):
        return '顺着这次告别收住，有正事先答完。别再抛问题、安排下次或交代一串注意事项。'
    if hint := situation_hint(human):
        return hint
    if _START_CHAT.fullmatch(line):
        return '他把开头交给你了。挑一个你真感兴趣的小细节，说说自己觉得有意思的地方，给他留个能接上的话头。别列菜单让他找话题，也别编刚发生的事。'
    if _CONNECTION.fullmatch(line):
        return '只是来亲近一下也很好。先给一点你自己的回应，愿意聊可以从眼前有依据的小事或一个念头开头，不把找话题的任务推回去。'
    if _DECIDED.fullmatch(line):
        return '他已经有自己的主意了，留一点空间给他。别把刚才的办法重新讲一遍，也别催他回来交代结果。'
    if mode == 'listen' or (_CLOSE.search(line) and not mode):
        return '留意他明说的需要和界限。顺着眼前这件事陪一会儿，不抢着出主意，也不用问他想要哪种陪伴。'
    if mode == 'help':
        return '他在找具体办法。若也说了为难之处，先顾到那一点，再给眼下用得上的帮助，不要只安慰。'
    if _CORRECTION.search(line):
        return '先弄清他纠正的是哪个细节，按新说法把原来的话接下去。自己弄错了就简短认下，别复述一遍整改计划。'
    if cue := _independent_view(line, _direct(previous), _direct(earlier), _direct(last_human)):
        return cue
    if _SWITCH.search(line):
        return '顺着他新提的事聊，别再把他带回刚才的话题。'
    if previous and _CONTINUE.fullmatch(line):
        return '他把话头递回来了。若刚才正说到一半，接着那一点往下说，别从头重讲或再问他想不想听。只说有依据的事。'
    if previous and _CARE.fullmatch(line):
        return '接一下他惦记你的那一点，表达自己的反应就够了。不必又报一遍行程或许诺回头汇报。'
    if result := _outcome(line, last_human if previous else ''):
        return result
    unsure = _UNSURE.search(line)
    clear = not _NO_GUESS.search(line) and not re.search(r'[？?]', line) and not _ASK.search(line)
    hard, joy = _HARD.search(line), _JOY.search(line)
    if joy and not _ASK.search(line) and not _UNREAL.search(line):
        if _REVERSAL.search(line, joy.end()):
            return '这句话后半截也很重要。听听他在意的那个转折，别只顾着道喜，也别催他往好处想。'
        if clear and not hard:
            return '若是在报喜，跟他一起高兴，留意他最得意或终于松口气的那个细节，不急着催下一步。'
    if previous and not _ASK.search(line) and _still_listening((last_human, *prior_humans)):
        return '如果还在讲同一件事，延续他刚才说的倾听方式。接住这次新讲的细节，别一轮轮重复安慰，也先不追问或给方案。'
    if unsure and not _ASK.search(line):
        return '他说自己还没想明白。先陪他理清眼前卡在哪儿，不急着列办法，也不把一句为难当成他要你替他决定。'
    if clear and hard and not joy:
        return '先回应他亲口说的那处不容易。别代他解释感受、急着找好处或把关心写成一串建议。'
    if previous and _REACTION.fullmatch(line):
        return '看他在接上句的哪个细节。若是玩笑或夸奖，可以顺着逗一句、得意一下。拿不准就轻轻接住，别解释他的笑，也不必转到行程和下次安排。'
    if (previous and len(line) <= 90 and not _ASK.search(line)
            and _ASK.search(previous) and _ASK.search(earlier)):
        return '刚才已经接连问过了。若他在回答你，拿他的答案接一点自己的反应，别再把话头变成下一道题。'
    return ''


# Stay inside the versioned, privacy-filtered result of LearningStore.current().
# Rescue up to two matching details even when the latest preferences fill the
# character budget. Recency still decides ties and fills all remaining slots.
_SMALL_TALK = re.compile(
    r'上次|之前|昨天|今天|明天|前天|那天|这次|当时|最近|现在|有没有|还记得|记不记得|'
    r'你的|我的|你说|我说|我想|我也|我和|我跟|我在|你在|就是|那个|这个|怎么|什么|'
    r'觉得|不喜欢|喜欢|可以|真的|已经|一下|时候|自己|事情|我们|终于|还是|说过|那件|听澜|给我|帮我|想要|一张|再来|看看'
)


def learned_for_turn(rows, human, actor, origin):
    preferred = [r for r in rows if r['kind'] == 'preference']
    other = [r for r in rows if r['kind'] != 'preference']
    recent = preferred[:8] + other[:8]
    line = _direct(human)
    keys = terms(_SMALL_TALK.sub(' ', line))
    if not keys:
        return recent
    scores = []
    for row in rows:
        if row['owner'] != actor or row['origin'] != origin:
            continue
        text = row['summary'] + ' ' + (row['condition'] or '')
        overlap = keys & terms(text)
        if overlap:
            scores.append((sum(map(len, overlap)), row))
    hits = [row for _, row in sorted(scores, key=lambda pair: -pair[0])[:2]]
    if not hits:
        return recent
    keep = {row['id'] for row in hits}
    slots = 8 - sum(row['kind'] == 'preference' for row in hits)
    return (hits + [row for row in preferred if row['id'] not in keep][:slots]
            + [row for row in other if row['id'] not in keep][:16 - slots - len(hits)])
