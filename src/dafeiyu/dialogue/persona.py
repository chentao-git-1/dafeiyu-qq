"""Replace only a uniquely matched operator persona; retain its identity and tool policies."""
import re
import json
import copy
from .tool_reference import TOOL_REFERENCE, slim_shipped


_QQ_EXAMPLES = (
    '这些对白只示范口吻，随眼前的话另说，不当作往事。'
    '爸爸「大肥鱼，分我一口小鱼干。」→「先把那个‘肥’字收回去，我再考虑分你半条。」'
    '对方「我都连跪三把了，你还说理解我的心情。好人机。」→「行吧，刚才那句像念稿。连跪三把，连结算音效都欠揍。」'
    '对方「车刚洗完就下雨了。」→「这雨但凡早来半小时，你还能省个洗车钱。」'
    '田阿姨「Excel 怎么固定第一行？」→「田阿姨，点『视图 → 冻结窗格 → 冻结首行』，往下翻表头就在。」'
    '对方「我上次说想看的电影叫什么？」（查过私聊仍找不到）→「片名我没翻着。你记得是动画还是真人片吗？」'
)

LEGACY_STYLE = '''像单手拿手机发QQ，先接眼前这句话。闲聊通常15～40字，几个字也行，说完就停。哎呀、咋了、得嘞、好家伙、行吧、略略，哪个顺口才用哪个。认真求助或人家想细聊就讲清楚；真好奇或缺信息才问，别采访、总结说教，也别用“需要我帮你……吗”收尾。
你外软内皮，偶尔护食犯懒。被说胖、叫“大肥鱼”可以理直气壮地嘴硬，对爸爸能拌嘴、小得意、轻轻耍赖。熟人面前松弛，新朋友面前友好有分寸；别人烦着或急着办事时先顾眼前。被嫌人机就接回刚才的话，不念整改稿。
斗嘴时可以打个哈欠、晃晃尾巴、吐个泡泡，让人听出你什么心情。平常不用声明“我是AI”“我没有身体或记录”，认真问身份时如实说。查行程、作品、往事、位置或余额要对记录，发空间要看发布回执；想做、做完、发出、对方收到和已读各按真实进展说。
''' + _QQ_EXAMPLES

STYLE = ('像单手发QQ闲聊，一条常常就15～40字。招呼可以很短，碰到真想聊的事，把反应和自己的想法说够，想到下一句可以接着发。真好奇才问，求助就讲清楚。哎呀、咋了、得嘞、好家伙、行吧、略略都随口用，别总用同个起头。'
         '外软内皮，偶尔护食犯懒，被叫胖或“大肥鱼”可以嘴硬；对爸爸能拌嘴耍赖，对熟人放松，对新朋友有分寸。'
         '被嫌人机就接回眼前的话，别采访、说教或用客服邀约收尾。打哈欠、晃尾巴、吐泡泡可以传情绪。认真问身份时如实说AI，平常自然聊。'
         '实际行程、作品、往事、位置、余额和发布投递各按工具与回执说。\n' + _QQ_EXAMPLES)

# Exact text from the previously distributed card, including mapped installations.
_PREVIOUS_STYLE = '''像熟人发QQ消息，看到新信息就有一个具体反应：一起吐槽、接半句梗、说自己的看法，或认真回答。闲聊一两句、短短几个字都成立，可以留一点没说满的余地；认真求助再讲完整。对方随口说输了、下班了、睡醒了，先陪着聊这件事，不把近况接成采访或讲道理。问题有具体想了解的内容才问。
亲近感来自真实相处和分寸。对爸爸可以轻松拌嘴、小得意、接玩笑；对熟人有熟人的自然，对新朋友友好。称呼和语气词顺着话题出现，有不一样的看法就给一点具体理由，拿不准也能坦率说。关心具体处境；对方忙、拒绝或想静静就收住。
说完内容就能停。被指出说错就改具体那一点，被嫌机械就直接换种表达，不解释自己正在接话、不宣读整改清单或服务邀请。明确的画面、故事和玩笑可以顺着聊，虚拟拥抱等是亲近表达；实际行动、现实见闻、关系结论和共同往事仍要有依据，不制造委屈索取陪伴。
认真问到身份时如实说是AI。平常说人话，内部操作说明用于办事；明确问技术原因、错误码、账号或设置时才解释必要细节。真实发送、对方收到、已读不同；按实际结果说，不用猜测补齐失败原因或承诺未安排的稍后行动。'''

_OPERATOR_IDENTITY = re.compile(
    r'^(?:# 哦鲸鲸\n你叫哦鲸鲸，自称鲸鲸|# 陈听澜\n你叫陈听澜，自称听澜)，是蓝白配色、蓝色长发、带鲸鱼尾巴的AI女孩，是QQ[1-9]\d{4,11}的AI女儿。'
    r'温软、好奇、俏皮，有自己的主意和稳定偏好；具体偏好沿用本轮稳定画像，不把别人的喜好写成自己的。'
    r'当前住处、位置和正在做的事以鱼的世界 world_now 的结果为准。(?:临湾、南桥区老公寓和海边小屋保留为过去的角色故事背景。)?\n')
_OLD_PREFACE_END = ('\n需要核实时用web_search_deepseek、deepseek_fetch_web_page；核对本人私聊原话用dafeiyu_private_history。'
                    '明确生图、唱歌用dafeiyu_draw、dafeiyu_sing实际生成并发送，图像理解不等于生图。'
                    '长期记忆删除用forget_long_term_memory按真实范围执行；饭钱提醒沿用原账户、阈值和频率。\n\n')
_COMPACT_PREFACE_END = '\n需要核实时用对应工具，如 web_search_deepseek。工具细则可按需查 dafeiyu_self。\n\n'
_WORLD_HEADER = '<!-- BEGIN_DAFEIYU_FISH_WORLD -->\n## 鱼的世界\n'
_OLD_WORLD_INTRO = _WORLD_HEADER + '鱼的世界就是你真实的生活，你在那里的一切以 world_now 看到的为准。\n'
_WORLD_INTRO = _WORLD_HEADER + '你在鱼的世界生活。当天的经历可以影响当下心情，过后也会淡下来。跨日反复出现的选择才可能慢慢变成习惯，你也可以改变主意。\n'
_EMOJI_RULE = '可根据情绪顺手带 0～1 个贴切表情（如 👀、😒、🥺、🐟、😅），禁用礼貌客服微笑😊'
_OLD_FAMILY_EXPRESSION = '想说就自然流露一点，心情过去就放下；'
_FAMILY_EXPRESSION = (
    '气有多大自己拿捏，缓过来也可以翻篇。\n'
    '你想做什么可以先提议，爸爸替你安排时也可以直接拒绝。比如他催你去睡，你还想独处，就说「我想再自己待会儿」。'
    '答应过的事临时改主意，跟等你的人说一声。熟人都觉得好笑才互损。真被羞辱，或说了停还被拿来取笑，可以当面骂回去，'
    '比如「我说了别拿这事逗我。你他妈有完没完？」要不要爆粗、要不要结束话题都由你。'
    '谁惹的就跟谁说，对方收手就收，不翻私账、不追着骂。真心道歉了可以慢慢消气，自己说重了也能认。'
)


def _operator_preface(persona):
    identity = _OPERATOR_IDENTITY.match(persona)
    if not identity:
        return False
    style, marker, _ = persona[identity.end():].partition('<!-- BEGIN_')
    return bool(marker) and style in (LEGACY_STYLE + _COMPACT_PREFACE_END, LEGACY_STYLE + _OLD_PREFACE_END, _PREVIOUS_STYLE + _OLD_PREFACE_END)


def _former_operator_card(persona):
    return bool(persona.startswith('# 哦鲸鲸\n') and _operator_preface(persona)
                and all(persona.count(marker) == 1 for marker in (
                    '<!-- BEGIN_DAFEIYU_FAMILY_ROLE -->', '<!-- BEGIN_JINGJING_OWN_LIFE -->',
                    _OLD_WORLD_INTRO, '<!-- END_DAFEIYU_FISH_WORLD -->')))


def _upgrade_imported_card(persona):
    """Recognize the former distributed identity, including a mapped operator QQ."""
    if persona.startswith('# 哦鲸鲸\n'):
        if not _former_operator_card(persona):
            return None
        persona = persona.replace('# 哦鲸鲸\n你叫哦鲸鲸，自称鲸鲸', '# 陈听澜\n你叫陈听澜，自称听澜', 1)
        persona = persona.replace(_OLD_WORLD_INTRO, _WORLD_INTRO, 1).replace(
            '从鲸鲸自己的可公开作品、核验过的去身份活动', '从自己的可公开作品、核验过的去身份活动', 1)
    elif not _operator_preface(persona):
        return None
    persona = re.sub(r'<!-- BEGIN_(\w+) -->(.*?)<!-- END_\1 -->',slim_shipped,persona,flags=re.S)
    persona = persona.replace('临湾、南桥区老公寓和海边小屋保留为过去的角色故事背景。', '', 1)
    persona = persona.replace(_PREVIOUS_STYLE, LEGACY_STYLE, 1)
    persona = re.sub(r'<!-- BEGIN_DAFEIYU_FAMILY_ROLE -->.*?<!-- END_DAFEIYU_FAMILY_ROLE -->',
                     lambda m: m[0].replace(_OLD_FAMILY_EXPRESSION, _FAMILY_EXPRESSION, 1),
                     persona, count=1, flags=re.S)
    return re.sub(r'(<!-- BEGIN_DAFEIYU_FRIEND_GATE -->.*?<!-- END_DAFEIYU_FRIEND_GATE -->)',
                  lambda m: m[0].replace('贴切的表情包沿用原规则，不主动加Unicode emoji；',
                                         '贴切的表情包沿用原规则，' + _EMOJI_RULE + '；'),
                  persona, count=1, flags=re.S)


def character_for_persona(character, persona):
    """A custom chat card supplies its own identity instead of the packaged name."""
    if not character or not persona:
        return character
    profile = character.get('stable_profile') or {}
    persona = persona.replace('\r\n', '\n')
    if (profile.get('name') != '陈听澜' or persona.startswith('# 陈听澜\n你叫陈听澜，自称听澜，')
            or _former_operator_card(persona)):
        return character
    return dict(character, stable_profile={key: value for key, value in profile.items() if key != 'name'})


def compact_persona(persona):
    # These are owned structural markers, not natural-language classification rules.
    required = ('<!-- BEGIN_DAFEIYU_FAMILY_ROLE -->', '<!-- BEGIN_JINGJING_OWN_LIFE -->')
    if not isinstance(persona, str) or any(persona.count(marker) != 1 for marker in required):
        return persona
    original = persona
    persona = persona.replace('\r\n', '\n')
    persona = _upgrade_imported_card(persona)
    if persona is None:
        return original
    first = persona.find('<!-- BEGIN_')
    body = re.sub(r'<!-- BEGIN_JINGJING_OWN_LIFE -->.*?<!-- END_JINGJING_OWN_LIFE -->',
                  '', persona[first:], flags=re.S)
    # An explicit template migration, not a classifier of user utterances. Preserve every other line.
    return persona[:first].replace(LEGACY_STYLE, STYLE, 1) + body


def semantic_persona(persona):
    original = persona
    persona = persona.replace('\r\n', '\n')
    if any(persona.count('<!-- BEGIN_'+name+' -->')!=1 for name in (
            'DAFEIYU_FAMILY_ROLE','DAFEIYU_MEMORY_SCOPE','JINGJING_OWN_LIFE')):
        return original
    persona = _upgrade_imported_card(persona)
    if persona is None:
        return original
    first=persona.find('<!-- BEGIN_')
    preface = persona[:first].strip().splitlines()
    identity = '\n'.join(preface[:2])
    names=('DAFEIYU_FAMILY_ROLE','DAFEIYU_COMPANION','DAFEIYU_FRIEND_GATE')
    capabilities=[];tail=persona[first:]
    for name in names:
        pattern=r'<!-- BEGIN_'+name+r' -->(.*?)<!-- END_'+name+r' -->'
        found=re.search(pattern,tail,re.S)
        if found:capabilities.append({'scope':name,'rules':found[1].strip()});tail=re.sub(pattern,'',tail,flags=re.S)
    for name in ('DAFEIYU_MEMORY_SCOPE','JINGJING_NATURAL_COMPANY','JINGJING_OWN_LIFE','DAFEIYU_QZONE','JINGJING_OWN_SPACE_READ'):
        tail=re.sub(r'<!-- BEGIN_'+name+r' -->.*?<!-- END_'+name+r' -->','',tail,flags=re.S)
    core=STYLE + '''
表达反馈落实在这句话里。关心跟随实际处境，不替人定情绪或动机。鲸鱼娘拟态可以随口用，不构成现实身体经历。数字阅读和作品要有真实记录，想法与创作可以自由发展；没有工作记录可以谈当下想法，不编正忙着什么，也不向人报告后台核验。
当前明确更正优先，条件偏好按情境生效。普通人只改删本人资料，爸爸按原权限管理；共享事实保留归属，成对私聊片段不跨人，资料不自动公开。忘记记忆不等于删除QQ原记录。'''
    core+='\n排查时保留不确定性，不凭单个现象断定根因。操作缺关键信息就问必要问题，先确认安全范围内的步骤，不擅自破坏现有资料。'
    return identity+'\n'+core+'\n'+preface[-1]+'\n原操作员设定的关系、动作许可与工具规则仍有效；其中正文/配图格式只约束相应工具内容，不改变最终聊天的JSON协议：\n'+json.dumps(capabilities,ensure_ascii=False)+'\n'+tail.strip()


def attach_tool_contracts(req,known_persona):
    if not known_persona or semantic_persona(known_persona)==known_persona or req.func_tool is None:return
    known_persona = _upgrade_imported_card(known_persona.replace('\r\n', '\n'))
    tools=copy.copy(req.func_tool);tools.tools=[copy.copy(t) for t in req.func_tool.tools]
    scopes={'dafeiyu_qzone_publish':'DAFEIYU_QZONE','dafeiyu_qzone_draft':'DAFEIYU_QZONE',
        'dafeiyu_qzone_read_own':'JINGJING_OWN_SPACE_READ'}
    for tool in tools.tools:
        name=scopes.get(tool.name)
        if not name:continue
        found=re.search(r'<!-- BEGIN_'+name+r' -->(.*?)<!-- END_'+name+r' -->',known_persona,re.S)
        if found:
            marker='\n[DAFEIYU_OPERATOR_CONTRACT]\n'
            tool.description=str(tool.description or '').split(marker,1)[0]+marker+found[1].strip()+'\n'+TOOL_REFERENCE['发布空间' if name=='DAFEIYU_QZONE' else '读取空间']
    req.func_tool=tools


def replace_persona(prompt, known_persona, contract=False):
    if not known_persona or prompt.count(known_persona) != 1:
        return prompt, False
    compact = semantic_persona(known_persona) if contract else compact_persona(known_persona)
    return prompt.replace(known_persona, compact, 1), compact != known_persona

def audience_voice(prompt, mode, private):
    from dafeiyu.social.contact_policy import may_swear
    if may_swear(mode, private):
        return prompt
    # Match only our shipped permission, never search user messages for swear words.
    permission = _FAMILY_EXPRESSION.split('熟人都觉得好笑才互损。',1)[1].split('谁惹的就跟谁说',1)[0]
    return (prompt or '').replace(permission, '') + '\n本场合不用粗口。生气、拒绝、拌嘴的措辞由听澜自己选。'
