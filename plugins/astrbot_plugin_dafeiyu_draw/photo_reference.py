"""Select the private face reference only for an image depicting Tinglan."""
import hashlib
import re
from pathlib import Path

from dafeiyu.life.peer_looks import GARMENT
from dafeiyu.media.drawing import framing
from dafeiyu.media.drawing.canvas import LANDSCAPE, PORTRAIT, SQUARE, _preferences, output_size
from dafeiyu.media.drawing.drawing import DrawingError
from dafeiyu.media.drawing.intent import latest_brief


FACE_SHEET = "tinglan-face.jpg"
FILM_STYLE = (
    "画一幅原创二维手绘动画电影剧照。用纤细有轻重的线条和柔和笔触，画出焦点处的材质、透光和细小反光。"
    "以本次地点、时间、天气和现场光源为准。明亮处保留颜色，暗部有层次，轮廓光只落在迎光边缘。"
    "日景让天光和环境反光自然过渡；夜景有暖灯时用琥珀色局部光衬靛蓝暗部。"
    "前景引导视线，中景突出这一刻的动作或景物，远处手绘环境用空气透视拉开距离。"
    "只画本次内容，按指定机位、裁切、画风和人物数量取景。不要附加字幕、标志或边框。"
)
FILM_IDENTITY = (
    "参考图上排是同一部动画的画风样张，只借鉴线条、发丝透光和环境层次。"
    "下方是陈听澜本人的形象设定，五官、发型和发色以下方为准。"
    "她只出现于要求她出镜的镜头，合影中其他人物各有自己的外貌。"
    "不要照搬参考的手势、衣着、道具、地点或版式。"
)
FILM_SCENERY = "参考图仅示范手绘笔触与光色层次，重新设计本次场景，不沿用参考中的地点、物品或版式。"
SHOT_REQUEST = re.compile(r"自拍|合影|合照|头像|正脸|正面|侧脸|侧面|背影|对镜|不露脸|特写|近[照景]|远景|"
                          r"中景|全景|半身|全身|俯[视拍]|仰[视拍]|平[视拍]|广角|机位|角度|构图|斜前方|随拍|镜头")
GENERIC_CAMERA = re.compile(r"(?:镜头)?(?:从)?(?:斜前方|侧前方|正前方|侧面|侧后方偏斜)?(?:自然|日常)?随拍|"
                            r"(?:构图)?半身(?:构图|为主|偏多)?")
VERTICAL = re.compile(r"自拍|对镜|全身|从头到脚|人物特写|脸部特写|竖屏壁纸|手机壁纸|单人肖像")
OTHER_STYLE = re.compile(r"水彩(?:画|风)|水墨(?:画|风)|油画风|像素风|铅笔素描|真人写真|写实摄影|"
                         r"黏土风|粘土风|三维渲染|3D(?:渲染|风格)|黑白漫画", re.I)
CHARACTER = ("陈听澜是蓝紫色长发的女孩，微卷发丝细而有层次，轻薄的碎刘海，浅灰蓝偏紫的眼睛，"
             "柔和的脸颊和小巧的下颌。合影中这些特征只属于听澜。")
BODY_POSE = ("先按人物正在做的事安排身体的重心和支点，再画衣服。手指与物件相接处要有合理的抓握和遮挡。肩到肘、肘到腕的走向连贯，"
             "袖口跟着前臂，手腕和手掌自然衔接。两侧肩膀各接一条手臂，按照动作安排每只手的去向；被餐具或车把挡住的手按实际遮挡。")
PASSENGER_SEAT = ("普通椅面托住髋和大腿，静坐时小腿从座椅前沿自然垂下、脚底着地；"
                  "若人物正在做别的动作或指定了姿势，按那一刻实际的支点来画。")
FACE_REQUEST = re.compile(r"(?:脸部|面部|五官|脸型|人脸|长相)(?:的)?参考(?:图|照)?|"
                          r"(?:按|用|照着|沿用|对照)[^，。！？\n]{0,12}(?:参考图|参考照)(?:里|中|上)?的?(?:脸|五官|长相)")
OMIT_REFERENCE = re.compile(r"(?:不用|不要用?|别用|无需|不必用)(?:我给的|这张|那张|任何)?参考(?:图|照)")
SELFIE_REQUEST = re.compile(r"自拍|对镜(?:拍|照)|\bselfie\b", re.I)
SELFIE_ACTION = re.compile(r"(?:(?:陈)?听澜|她)?(?:[侧側]身|伸手|单手|另?一只手|另?一手|一只手|一手)*"
                           r"(?:[举舉抬拿握](?:着|著|起|高)?(?:自己的)?手[机機])(?:朝向自己|对着自己|微微斜着|轻轻)?自拍(?:照)?")
PHONE_HOLD_CLAUSE = re.compile(
    r"(?:(?:陈)?听澜|她)?(?:另?一只手|另?一手|一只手|一手|单手)(?:正?在?)?"
    r"(?:[举舉抬拿握](?:着|著|起|高)?(?:自己的)?手[机機])(?:(?:微微|轻轻|稍稍)?(?:斜着|举着|对着自己|朝向自己)?(?:拍|自拍(?:照)?))?"
)
INLINE_SELFIE_SUFFIX = re.compile(
    r"(?:[侧側]身|伸手|单手)?[举舉抬拿握](?:着|著|起|高)?(?:自己的)?手[机機](?:朝向自己|对着自己|微微斜着)?自拍(?:照)?"
)
BOILERPLATE_PALETTE = re.compile(r"蓝白配色(?:、|的)?|、蓝白配色")
FULL_BODY_CUE = re.compile(r"全身|从头到脚|腿和脚|鞋底|短靴|站姿全身|全身照|双腿|鲸尾|尾巴")
GROUP_SHOT_CUE = re.compile(r"合影|合照|双人|两人|两位|一起走|并肩|同框")
VIEW_PATTERNS = (
    ("wink", re.compile(r"眨(?:个|一下)?眼|单眼眨|俏皮眨|wink", re.I)),
    ("profile", re.compile(r"侧脸|侧颜|侧影|侧过脸")),
    ("smile", re.compile(r"微笑|眉眼弯弯|笑着看|对着镜头笑|笑意|灿烂.{0,3}笑|歪头.{0,4}笑|松快笑")),
    ("front", re.compile(r"正脸|正面照|证件照|正对着镜头|头像")),
)
SEATED_WINDOW = re.compile(r"坐(?:在|于)?[^，,。；;！？!?\n]{0,24}(?:车窗|靠窗的?座[位椅])|"
                           r"(?:车窗边|靠窗的?座[位椅])(?:上|旁)?坐着")
WINDOW_REST = re.compile(r"另(?:一只|一)?手(?:轻轻|随意)?(?:扶着?|搭在|搁在|撑在)(?:车)?窗(?:边|沿|框)(?:上)?")
WINDOW_ACTION = re.compile(r"(?<!随)手(?!机)|手腕|手臂|肘|(?:扶|搭|撑|推|拉|开|关|趴|摸|搁)[^，,。；;！？!?\n]{0,8}窗|"
                           r"窗(?:边|沿|框)[^，,。；;！？!?\n]{0,8}(?:手|腕|肘|胳膊)")
SPECIAL_SEAT = re.compile(r"抱膝|盘腿|跷腿|翘腿|蜷腿|抬腿|抬脚")
CLOSE_CROP = re.compile(r"特写|近景|近照|半身|只拍.{0,5}脸|衣着(?:细节)?留在[^。\n]{0,12}外")
PHONE_IN_FRAME = re.compile(r"镜子|镜面|对镜|自拍的(?:样子|过程|人)|正在自拍|举着手机的样子")
OWN_BACK = re.compile(r"(?:陈?听澜|我自己)(?:本人)?(?:的|全身)?(?:背影|背对(?:着)?(?:镜头|相机)|背向(?:镜头|相机))")
OWN_REFLECTION = re.compile(r"(?:镜中|镜面上|镜子里)(?:清楚地?)?(?:映出|能看到|能看见|照出)"
                            r"(?:陈?听澜|我自己)(?:本人)?的?(?:正脸|侧脸|脸|五官)")
SCENE_ONLY = re.compile(r"只拍(?:风景|空镜|背影)")
OFF_CAMERA = re.compile(r"不露脸|不露出脸|只(?:拍|有|见)背影|纯风景|空镜头|听澜(?:本人)?不(?:出|入)镜|"
                        r"画面(?:中|里)?(?:无人|没有人物)|(?:不拍|不要|不需要)(?:自拍|人像|人物)")
ON_CAMERA = re.compile(r"^(?:一张|随手|日常|对镜)?(?:自拍|自画像)|"
                       r"(?:听澜|我自己|我)(?:的|今天的|刚拍的)?(?:自拍|自画像)|"
                       r"(?:听澜|我自己)(?:的)?(?:脸|正面|侧颜|侧脸|近照|头像|肖像|半身|全身)|"
                       r"(?:听澜|蓝(?:紫)?色?长发的?(?:女孩|少女))[^。！？\n]{0,28}(?:出镜|入镜|站在|坐在|回头|看向镜头|合影)|"
                       r"(?:拍|画|看)(?:一张|张)?(?:听澜|我自己)(?:的样子|本人)|"
                       r"\b(?:portrait|selfie|profile) of (?:Chen )?Tinglan\b", re.I)

LENS_GREETING = re.compile(
    r"(?:(?:陈)?听澜|她)?(?:微微|轻轻|稍稍)?"
    r"(?:(?:歪|偏|侧|转|回|抬)(?:着|过|起)?头|侧(?:着|过)?脸|抬眼|抬眸)?"
    r"(?:(?P<expression>眼睛弯弯|眼睛半睁着带睡意|(?:表情|神情)[\u4e00-\u9fff]{1,8}?)地?)?"
    r"(?:看[向着]?|望[向着]?|对着?|冲着?|朝[着向]?)(?:手机|相机)?镜头"
    r"(?:微微一笑|微笑|一笑|笑(?:着|了|起来|一下)?)?"
)
SHOT_CLAUSE = re.compile(r"([^，,。；;！？!?\n]+)([，,。；;！？!?]?)")
VIEWS = (
    "环境远景，听澜在一侧三分线上，脸和动作仍清楚可辨。用现场景物的走向把视线带向她。",
    "侧面中景，让她与关注的对象分居画面两侧，沿视线留白，保留两者间的空间。",
    "贴近她关注的物件取景，让物件虚落在前景边缘，焦点在后方她的眼神和表情。",
    "从略高于她视线的位置俯拍，用动作形成对角线，交代双手和周围空间的关系。",
    "情绪近景，脸在画面一侧，焦点落在眼睛和被光勾亮的碎发上，背景化为有层次的色块。",
)
# A request to see the fish identifies the subject, even if the planner copies
# the whole request into requested_pose. It specifies no camera direction.
GESTURE = re.compile(r"举(?:起|着|高)?[左右]手|比(?:个|一个)?(?:耶|心)|回头|侧身|托(?:着)?腮|挥(?:挥|手)|"
                     r"看(?:向|着|一眼)(?:窗外|镜头)|低头|抬头|从.{0,5}(?:侧面|上方|下方)(?:拍|取景)")
PHOTO_ONLY = re.compile(r"(?:(?:我想|想|让我|给我|我|请|再|也|就|来|能不能)\s*)*"
                        r"(?:看(?:看|一下|一眼)(?:你|听澜)?(?:那边|现在的样子|的样子|在干嘛|在做什么)?|"
                        r"(?:发|拍|来)(?:一)?张(?:你的|听澜的)?(?:照片|图|生活照))"
                        r"[吧呀啊哦呢嘛呗啦哈~～\s]*")
OPEN_ANGLE = re.compile(r"(?:再?换(?:一?[个种下])?|另(?:一?[个种])?|不同的?)(?:角度|机位|视角|构图)")
SAME_SHOT = re.compile(r"原样复刻|照(?:着)?上一张|其[他余]不变|(?:沿用|保持|保留|同一)(?:原来[的]?|上一张的?|原图的?)?(?:背景|场景|地点|构图)")
CAMERA_ONLY = re.compile(r"(?:陈?听澜|我自己|你)(?:本人)?(?:只负责拍|负责拍摄|掌镜|在镜头[后外]|不[出入]镜)")
SELF_IN_FRAME = re.compile(
    r"(?:陈?听澜|我自己|你)(?:本人)?(?:也|一起|同时)?(?:和|与|跟|出镜|入镜|同框|[坐站躺睡蜷靠倚]|穿着|的?背影|的?倒影|"
    r"在(?:画面|镜头前|镜中|镜子里|[他她]?身[边旁]|一旁|旁边|左边|右边))"
    r"|(?:和|与|跟)(?:陈?听澜|我自己|你)(?!的?家)|你们(?:俩|两人)|自拍"
    r"|(?:陈?听澜|我自己|你)(?:自己|本人)?的?(?:单人照|独照)|只[拍画](?:陈?听澜|你)(?:自己|本人)?$"
    r"|(?:镜中|镜子里|镜面上|倒影里|画面[中里])(?:也|还|清楚地?)?(?:有|映出|出现|能看到|能看见|照出)?(?:陈?听澜|我自己|你)")
_SITTER = r"([\w·/-]{1,12}?(?:#\d{1,12})?)"
_SOLO = re.compile(
    rf"(?:(?:陈?听澜|你)?(?:给|为|帮|替){_SITTER}拍(?:一?张|个)?(?:单人照|独照|单人肖像|肖像)"
    rf"|(?:[拍画](?:一?张)?)?{_SITTER}的?(?:单人照|独照|单人肖像|单人中景))(?:吧|呀)?$"
    rf"|{_SITTER}(?:一个人|独自)(?!的)")
# Stop before the wearing action, but not in “只拍小湾试穿的衣服” (an object).
_ONLY = re.compile(rf"(?:只|单独|单)[拍画]{_SITTER}"
                   r"(?=的|今天|现在|此刻|一个人|独自|站在|坐在|穿着|穿的|(?P<try_on>[试借]穿)(?!过?的)|$)")
_PERSON = re.compile(r"(?:(?:鱼友|同伴|朋友|居民)[\w·/-]{1,12}|[小阿老][\u3400-\u9fff])(?:吧|呀)?")
_SINGLE_FRAME = re.compile(r"^\s*单人(?:中景|近景|远景|特写|镜头|构图|入镜|出镜|$)")
_SOLE_ACTOR = re.compile(rf"{_SITTER}(?=在|正|坐|站|躺|睡|蜷|靠|走|看|读|穿)")
_NOT_SITTER = re.compile(r"听澜|自己|[你我]|^[他她它]|^在|自拍|背影|侧脸|正脸|正面|全身|半身|特写|近景|远景|"
                         r"衣服|穿搭|手[部上里套]|腿|脚|一张|照片|风景|空镜|不要|别|不用|取消|避免")
_OLD_PHOTO = re.compile(r"墙上|相框|相册|照片里|挂着|挂在|(?:拿着|捧着|翻看|展示).*(?:独照|单人照|肖像)")
_NOT_SOLO = re.compile(r"(?:不要|不想|别|不用|不必|避免|取消|不是|不再|不(?![出入]镜|露脸))"
                       r"(?:只[拍画]|单独[拍画]|[^，。；！？\n]{0,20}(?:独照|单人照|掌镜))")
RESTYLED = re.compile(r"假发|染发|染成|换发色|改发色|改变发色|换发型|变装|扮演|变身|想象|梦里|回忆|复刻|原图造型")
CHANGE_EXPRESSION = re.compile(r"(?:换(?:一?[个种])?|另一?[个种])(?:表情|神态)")
EXPRESSIONS = (
    ("wink", re.compile(r"俏皮地?眨(?:个|一下)?眼|眨(?:个|一下)?眼|wink", re.I)),
    ("smile", re.compile(r"微笑|轻笑|笑一下|笑一笑|笑起来|笑容|笑(?=了?$)")),
)
DECLINE_EXPRESSION = re.compile(r"(?:别|不要|不想|不用|不必|避免|收起|不)(?:再|一直|继续|总是)?(?:对着镜头|看镜头)?$")


def keep_previous_scene(request):
    return specifically_requested(request, SAME_SHOT)


def shot_subject(description):
    """The automatic wardrobe header describes the camera owner even if she is off screen."""
    brief = current_frame(description)
    if brief.startswith("陈听澜此刻的生活照。"):
        return brief.partition("动作与场景：")[2]
    return brief


def requested_group_frame(draft, request):
    """A direct group request overrides a stale stand-alone solo direction, not a framed photo."""
    if not specifically_requested(request, GROUP_SHOT_CUE):
        return draft

    def align(match):
        clause = match[1].strip()
        solo = _SOLO.fullmatch(clause)
        if not solo or _OLD_PHOTO.search(clause) or _NOT_SOLO.search(clause):
            return match[0]
        sitter = solo[1] or solo[2]
        if not sitter or _NOT_SITTER.search(sitter):
            return match[0]
        return sitter + "参与合影" + match[2]

    return SHOT_CLAUSE.sub(align, draft)


def photographer_only(description, request=""):
    """A named sitter can be the sole subject. A hidden face alone is insufficient."""
    sources = (shot_subject(description), request or "")
    if any(_NOT_SOLO.search(text) or specifically_requested(text, SELF_IN_FRAME) for text in sources):
        return False
    if any(specifically_requested(text, CAMERA_ONLY) for text in sources):
        return True
    if any(specifically_requested(text, GROUP_SHOT_CUE) for text in sources):
        return False
    single = any(specifically_requested(text, _SINGLE_FRAME) for text in sources)
    for text in sources:
        for clause, _ in SHOT_CLAUSE.findall(text):
            if _OLD_PHOTO.search(clause):
                continue
            clause = clause.strip().removeprefix("请")
            match = (single and _SOLE_ACTOR.match(clause)) or _SOLO.match(clause)
            if match:
                sitter = next(value for value in match.groups() if value)
                if not _NOT_SITTER.search(sitter):
                    return True
            # “只拍” also introduces objects. Require a tag, a personal address or
            # evidence of a sitter in the brief before dropping the owner's look.
            if only := _ONLY.match(clause):
                name = only[1]
                if _NOT_SITTER.search(name) or ("#" not in name and GARMENT.search(name)):
                    continue
                if ("#" in name or _PERSON.fullmatch(name)
                        or re.search(re.escape(name) + r"(?:#\d|本人|一个人|正穿|坐|站|睡|蜷|入镜|出镜)", sources[0])
                        or (only["try_on"] and re.search(re.escape(name) + r"(?:穿着|穿上|[试借]穿)", sources[0]))):
                    return True
    return False


def usual_identity(request, subject):
    """Use the same character notes as the renderer, unless the scene calls for a different look."""
    return not (RESTYLED.search(request + "\n" + subject) or specifically_requested(request, OTHER_STYLE))


def expression_choices(request):
    """Only explicit directions about the two available expression references."""
    choices = {}
    for clause, _ in SHOT_CLAUSE.findall(request):
        for name, pattern in EXPRESSIONS:
            for match in pattern.finditer(clause):
                rejected = bool(DECLINE_EXPRESSION.search(clause[:match.start()]))
                if rejected or match[0] != "笑":
                    choices[name] = not rejected
    return choices


def proposed_expressions(description):
    brief = current_frame(description)
    if GROUP_SHOT_CUE.search(brief) or photographer_only(brief):
        return ()
    return tuple(name for name, selected in expression_choices(brief).items() if selected)


def expression_frame(description, request, previous=()):
    """Drop a conflicting stock expression, not the action or another person's expression."""
    prior, marker, current = description.rpartition("\n本轮完整画面描述：")
    if GROUP_SHOT_CUE.search(current) or GROUP_SHOT_CUE.search(request):
        return description
    choices = expression_choices(request)
    vary = specifically_requested(request, CHANGE_EXPRESSION)
    for name, pattern in EXPRESSIONS:
        if choices.get(name) is False or (vary and name not in choices and name in previous):
            stock = re.compile(r"(?:(?:陈)?听澜|她)?(?:正|在|轻轻|对着镜头|看向镜头|向镜头)?(?:"
                               + pattern.pattern + r")", pattern.flags)
            current = SHOT_CLAUSE.sub(lambda m: "" if stock.fullmatch(m[1].strip()) else m[0], current)
    return prior + marker + current if current.strip() else description


def framing_line(presentation, size, visible, view, scene):
    """Compose a short intent from the selected shot, never from untrusted prose."""
    if size not in (PORTRAIT, LANDSCAPE, SQUARE):
        return ""
    if presentation == "artwork":
        canvas = {SQUARE: "方画幅", LANDSCAPE: "横构图", PORTRAIT: "竖构图"}[size]
        return "我先按" + canvas + "排一下画面"
    if presentation != "story_photo":
        return ""
    if scene.get("accessory_focus"):
        return "我把镜头凑近点，细节看得清些"
    if scene.get("scene_only"):
        return "我把镜头转过去，给你看我这边"
    if view in VIEWS:
        intent = ("把周围也拍进去", "从侧面拍，给旁边留点空",
                  "借一点前景，让焦点落在眼睛上", "把镜头举高一点", "靠近一点拍眼睛")[VIEWS.index(view)]
        return "这张我想" + intent
    axis = {SQUARE: "方框", LANDSCAPE: "横着", PORTRAIT: "竖着"}[size]
    if axis == "方框":
        return "我试试把这张裁成方的"
    return "这张我" + axis + ("拍，找个合适的角度" if visible else "取景，把眼前这幕装进去")


def framing_options(presentation, size, visible, view, scene):
    """Other details of this actual shot, without interpolating tool arguments."""
    first = framing_line(presentation, size, visible, view, scene)
    if not first:
        return ()
    canvas = {
        PORTRAIT: ("这张我想竖着来", "上下多留一点位置"),
        LANDSCAPE: ("我想把画面横过来", "两边的空间也留着"),
        SQUARE: ("我用方画幅试试", "这张四边留得匀一点"),
    }[size]
    if presentation == "artwork":
        detail = ("我先定一下画里的明暗", "先把大致的轮廓勾出来")
    elif scene.get("accessory_focus"):
        detail = ("我先对准那件小饰品", "细节那儿我想留得清楚一点")
    elif scene.get("scene_only"):
        detail = ("这次留给眼前的景色", "我往画面外面让一让")
    elif view in VIEWS:
        detail = (
            ("我想往旁边站一点", "这张想让你多看看周围"),
            ("侧脸这边留点空", "我想把视线那头也带进去"),
            ("我想让前面稍微虚一点", "眼神那儿留得清楚些"),
            ("我试试从上面往下拍", "想把手上的动作也带进去"),
            ("这次想凑近点", "我想让背景虚一点"),
        )[VIEWS.index(view)]
    elif visible:
        detail = ("我先找个露脸的角度", "我想把表情留清楚些")
    else:
        detail = ("我来挪一挪镜头", "我先找一下画面的重点")
    return (first, detail[0], canvas[0], detail[1], canvas[1])


def choose_view(previous: str, scene: str) -> str:
    # Keep the face, hands and any verified detail that the frame check needs to see.
    if re.search(r"衣着细节留在画面外|脸部特写", scene):
        return VIEWS[4]
    if re.search(r"全身|从头到脚|在街上|走在|骑着|沿着|跑向|路过", scene):
        pool = VIEWS[:2]
    elif re.search(r"翻书|看书|读书|下棋|餐桌|手里|手上|手腕|捧着|端着|拿着|抱着", scene):
        pool = VIEWS[1:4]
    elif re.search(r"困倦|睡意|发呆|眼眶|轻笑|闭眼|托腮", scene):
        pool = (VIEWS[4], VIEWS[1], VIEWS[2])
    else:
        pool = VIEWS
    choices = [view for view in pool if view not in previous] or [
        view for view in pool if view not in previous.split("\n", 1)[0]
    ] or list(pool)
    seed = hashlib.blake2s((scene + previous[:80]).encode("utf-8")).digest()
    return choices[int.from_bytes(seed[:4], "big") % len(choices)]


def free_view(scene: str, request: str, pose: str) -> bool:
    if requested_direction(request, pose) or SHOT_REQUEST.search(OPEN_ANGLE.sub("", request)) or keep_previous_scene(request):
        return False
    current = current_frame(scene)
    if current != scene and not (re.search(r"再拍|再来一张", request) or OPEN_ANGLE.search(request)):
        return False
    # A generic camera greeting removed from the actual shot cannot dictate its framing.
    current = re.sub(r"(?:真实感|日常|随手)自拍|(?:側|侧)身举着手机自拍", "", current)
    return not (re.search(r"[左右][边侧方]|[朝向往][左右]|画面[偏靠]?[左右]", request)
                or re.search(r"画面[的偏靠]?[左右]|从(?:她|人物)?[左右]侧(?:拍|取景)|合影|合照|背影|正面照|"
                             r"俯拍|仰拍|特写|全景|远景|近景|中景|自拍|全身照|从头到脚", current))


def unscripted_scene(scene: str) -> str:
    """Remove only stock, standalone camera clauses from an unconstrained shot."""
    prior, marker, current = scene.rpartition("\n本轮完整画面描述：")
    def keep(match):
        if GENERIC_CAMERA.fullmatch(match[1].strip()):
            return ""
        return re.sub(r"^(?:构图)?半身(?:构图)?带(?:出)?(?=.)", "画面中可见", match[0])
    cleaned = SHOT_CLAUSE.sub(keep, current).rstrip("，, ")
    return prior + marker + (cleaned or current)


def canvas_for(request: str, scene: str, presentation: str, *, collage=False, shows_face=False) -> str:
    """Film frames default to landscape. Keep explicit settings and existing art sizes."""
    base = output_size(request, scene, collage=collage, shows_face=shows_face)
    if presentation != "story_photo":
        return base
    orientation, detail, pair = _preferences(request)
    if orientation:
        return orientation
    if detail is False or collage or base == LANDSCAPE or pair:
        return base
    if specifically_requested(request, re.compile("头像|证件照")):
        return SQUARE
    if specifically_requested(request, VERTICAL) or (
        shows_face and not VERTICAL.search(request) and specifically_requested(current_frame(scene), VERTICAL)
    ):
        return PORTRAIT
    return LANDSCAPE


def film_sheet(reference: Path) -> Path | None:
    # Each sheet pairs a film strip with the exact approved identity/view below it.
    # A later identity replacement must take effect even before sheets are rebuilt.
    root = reference.parent.parent if reference.parent.name == "views" else reference.parent
    sheet = root / "film" / reference.name
    try:
        if sheet.is_file() and sheet.stat().st_mtime_ns >= reference.stat().st_mtime_ns:
            return sheet
    except OSError:
        pass
    return None


def specifically_requested(request: str, pattern: re.Pattern) -> bool:
    selected = False
    for clause, _ in SHOT_CLAUSE.findall(request):
        match = pattern.search(clause)
        if match:
            negated = r"不必|不要|不用|不需|无需|无须|别|不想|避免|取消"
            selected = (not re.search(negated, clause[:match.start()])
                        and not clause[:match.start()].endswith("不")
                        and not re.match(negated + r"|算了", clause[match.end():].lstrip()))
    return selected


def requested_direction(request: str, quote: str) -> str:
    quote = quote.strip() if isinstance(quote, str) else ""
    parts = [words.strip() for words, _ in SHOT_CLAUSE.findall(quote)]
    if (len(quote) > 160 or quote not in request or
            all(PHOTO_ONLY.fullmatch(words) or OPEN_ANGLE.fullmatch(words) or words in {"没事", "没事儿", "嗯", "好呀"} for words in parts)):
        quote = ""
    for words, _ in SHOT_CLAUSE.findall(request):
        words = words.strip()
        # Keep the user's negation when the planner quoted only part of a direction.
        if quote and quote in words and len(words) <= 160:
            return words
        if not quote and len(words) <= 40 and (LENS_GREETING.search(words) or GESTURE.search(words)):
            return words
    return quote


def candid_scene(description: str, request: str, selfie: bool) -> str:
    """Remove stand-alone camera greetings added by the planner, preserving the actual scene."""
    prior, marker, current = description.rpartition("\n本轮完整画面描述：")
    has_verified_outfit = "听澜的实际穿着是" in current
    remove_phone = not PHONE_IN_FRAME.search(request) and (
        any(
            SELFIE_ACTION.fullmatch(words.strip())
            or (not selfie and PHONE_HOLD_CLAUSE.fullmatch(words.strip()))
            or (not selfie and INLINE_SELFIE_SUFFIX.search(words))
            for words, _ in SHOT_CLAUSE.findall(current)
        )
    )
    posing = any(LENS_GREETING.fullmatch(words.strip()) for words, _ in SHOT_CLAUSE.findall(current))
    casual_seated = (not marker and not selfie and SEATED_WINDOW.search(current)
                     and not specifically_requested(request, WINDOW_ACTION)
                     and not SPECIAL_SEAT.search(current + request))
    last_was_phone = False

    def keep_scene(match):
        nonlocal last_was_phone
        original, punctuation = match.groups()
        clause = original.strip()
        follows_phone = last_was_phone
        is_phone_clause = bool(
            remove_phone and (
                SELFIE_ACTION.fullmatch(clause)
                or (not selfie and PHONE_HOLD_CLAUSE.fullmatch(clause))
            )
        )
        last_was_phone = is_phone_clause
        if is_phone_clause:
            return ""
        # The second hand was staged for the discarded selfie. Keep purposeful
        # actions such as opening the window, holding a book or steadying a bag.
        if follows_phone and casual_seated and WINDOW_REST.fullmatch(clause):
            rest = "她安稳地坐在座面上，空闲的手顺着前臂松松放在大腿上"
            if not CLOSE_CROP.search(current + request):
                rest += ("。从过道取能交代完整坐姿的中远景，取景下沿在鞋底以下。"
                         "双肘、两个袖口、两只手掌和手指完整入画；座垫前沿在膝后，小腿自然垂下，鞋底落在车厢地面")
            return rest + punctuation
        if posing and re.fullmatch(r"(?:一只手|一手|单手)?(?:托|撑)(?:着|住)?(?:脸|腮|下巴)", clause) and not re.search(r"托腮|托脸|撑脸|下巴", request):
            return ""
        if not selfie and clause in {"自拍", "真实感自拍", "日常自拍", "随手自拍"}:
            return "日常随拍" + punctuation
        if not selfie and not marker and re.search(r"(?:中|时|里)的自拍(?:照)?$", clause):
            return re.sub(r"自拍(?:照)?$", "随拍", clause) + punctuation
        if remove_phone and clause.startswith("另一只手"):
            clause = clause.removeprefix("另")
            return clause + punctuation
        if remove_phone and not selfie and INLINE_SELFIE_SUFFIX.search(clause):
            cleaned = INLINE_SELFIE_SUFFIX.sub("", clause).strip("，, ")
            if has_verified_outfit:
                cleaned = BOILERPLATE_PALETTE.sub("", cleaned).strip("，,、 ")
            return (cleaned + punctuation) if cleaned else ""
        if has_verified_outfit and BOILERPLATE_PALETTE.search(clause):
            cleaned = BOILERPLATE_PALETTE.sub("", clause).strip("，,、 ")
            return (cleaned + punctuation) if cleaned else ""
        greeting = LENS_GREETING.fullmatch(clause)
        if greeting:
            expression = greeting["expression"]
            return expression + punctuation if expression else ""
        return match[0]

    return prior + marker + SHOT_CLAUSE.sub(keep_scene, current).rstrip("，, ")


def select_view_reference(face_sheet: Path, description: str, request: str = "", view: str = "") -> Path | None:
    """Pick a close-up view reference only when expression/angle explicitly matches."""
    views_dir = face_sheet.parent / "views"
    if not views_dir.is_dir():
        return None
    brief = current_frame(description)
    if any(specifically_requested(text, pattern) for text in (request, brief)
           for pattern in (FULL_BODY_CUE, GROUP_SHOT_CUE)):
        return None
    # A directed angle beats an incidental expression. A rejected pose cannot come back from the draft.
    directed = []
    inferred = []
    expressions = expression_choices(request)
    for name, pattern in VIEW_PATTERNS:
        if name in expressions:
            if expressions[name]:
                directed.append(name)
            continue
        if pattern.search(request):
            if specifically_requested(request, pattern):
                directed.append(name)
        elif specifically_requested(brief, pattern):
            inferred.append(name)
    if view == VIEWS[1] and not inferred and not re.search(r"侧脸|侧颜|侧面|正脸|正面", request):
        inferred.insert(0, "profile")
    for name in directed or inferred:
        candidate = views_dir / f"{name}.jpg"
        if candidate.is_file():
            return candidate
    return None


def current_frame(description: str) -> str:
    brief = latest_brief(description).partition("以这些听澜自己的作品为灵感：")[0]
    _, marker, current = brief.rpartition("\n爸爸指定的画面要求：")
    return current if marker and current.strip() else brief


def face_in_frame(description: str, shows_face: bool | None, portrait: bool, request: str, *, private_photo=False) -> bool:
    if private_photo and shows_face is not False:
        brief = current_frame(description)
        if photographer_only(brief, request):
            return False
        if specifically_requested(request, SCENE_ONLY) or re.search(r"(?:别拍|不要拍)(?:你|听澜)的脸", request):
            return False
        if specifically_requested(brief, OWN_REFLECTION):
            return True
        if specifically_requested(brief, OWN_BACK):
            return False
        if re.search(r"听澜(?:本人)?(?:不[出入]镜|在镜头外)|只拍(?:听澜的)?背影|画面(?:里|中)?无人|纯风景|空镜头", brief):
            return False
    if type(shows_face) is bool:
        return shows_face
    brief = current_frame(description)
    if OFF_CAMERA.search(brief):
        return False
    if specifically_requested(brief, OWN_BACK):
        return specifically_requested(brief, OWN_REFLECTION)
    return portrait or specifically_requested(request, FACE_REQUEST) or bool(ON_CAMERA.search(brief))


def photo_input(description: str, presentation: str, face_sheet: Path, *,
               shows_face: bool | None = None, portrait: bool = False, chat_request: str | None = None,
               requested_pose: str = "", reference_request: str = "",
               use_character_reference: bool = False, use_view_references: bool = False,
               collage: bool = False, selected_reference: bytes | None = None, view: str = "") -> tuple[str, Path | bytes | None]:
    """Attach an identity image only to a picture that includes Tinglan's face."""
    framing.image_facts(presentation)
    source = chat_request if chat_request is not None else reference_request
    shows_face = face_in_frame(description, shows_face, portrait, source)
    reference_choice = None
    for clause, _ in SHOT_CLAUSE.findall(source):
        if FACE_REQUEST.search(clause):
            reference_choice = specifically_requested(clause, FACE_REQUEST)
        elif OMIT_REFERENCE.search(clause):
            reference_choice = False
    match_face = reference_choice is True
    prefer_reference = use_character_reference and reference_choice is not False
    custom_style = specifically_requested(source, OTHER_STYLE)

    if presentation == "story_photo" and shows_face and chat_request is not None:
        pose = requested_direction(chat_request, requested_pose)
        selfie = specifically_requested(chat_request, SELFIE_REQUEST)
        description = candid_scene(description, chat_request, selfie)
        if selfie and not PHONE_IN_FRAME.search(chat_request):
            description += "\n从她自己手机的前置摄像头取景，拍摄用的手机在取景框外。"
        if pose:
            direction = "依照对方指定的拍法：" + pose
        else:
            direction = (
                "抓住她正在做这件事的瞬间。取一个能看清动作和对象的角度，"
                "她在看、拿或听什么，眼睛便落向那个人或物，头颈与肩顺势，表情来自当时的感受。"
                "续改时保留对方指定沿用的细节；另拍一张可以取另一个瞬间。"
            )
        description += "\n本张取景：" + direction

    if presentation == "artwork" and not shows_face:
        return description, selected_reference
    style = ""
    scenery = None
    if presentation == "story_photo":
        style = ("严格采用本次指定的画风。" if custom_style else FILM_STYLE)
        style += ("按本次日记给定的分格和主次安排各镜头。" if collage else
                  "只呈现一个连续场景，单镜头铺满整张画幅，不分格、不拼图。")
        if shows_face:
            if not custom_style:
                style += "发丝分束，碎发轻透，眼神清晰自然，面部保留手绘明暗。"
            style += BODY_POSE
            current = description.rpartition("\n本轮完整画面描述：")[-1]
            if SEATED_WINDOW.search(current) and not SPECIAL_SEAT.search(current + source):
                style += PASSENGER_SEAT
        elif selected_reference is None and reference_choice is not False and not custom_style:
            guide = face_sheet.parent / "film" / "scenery.jpg"
            if guide.is_file():
                scenery = guide
                style += FILM_SCENERY
    if selected_reference is not None:
        if presentation == "artwork":
            return description, selected_reference
        return (style + "本次指定的参考图按要求用于对应人物或景物。各人保留自己的特征，"
                "未指定沿用的衣饰、地点与动作按本次画面。\n本次画面要求：" + description), selected_reference
    if shows_face:
        if match_face or prefer_reference or (presentation == "artwork" and not use_character_reference and reference_choice is None):
            view_ref = select_view_reference(face_sheet, description, source, view) if use_view_references else None
            reference = view_ref or (face_sheet if face_sheet.is_file() else None)
            if reference is None and use_character_reference and framing.STORY_REFERENCE and framing.STORY_REFERENCE.is_file():
                reference = framing.STORY_REFERENCE
            if reference:
                guide = film_sheet(reference) if presentation == "story_photo" and not custom_style else None
                if guide is not None:
                    reference = guide
                    identity = FILM_IDENTITY
                    if view_ref is None:
                        identity += "下方多视图是同一人。全身入镜时保留双腿和腰后的蓝白鲸尾。"
                elif view_ref is not None:
                    identity = ("借参考图辨认陈听澜，沿用她的脸型、眉眼、鼻唇、发色与碎刘海。"
                                "只借参考图确认五官与发型，不要照搬参考图的背景或姿势。"
                                "合影中只有听澜使用这组五官。让本次画面决定姿势、视线、表情、服装、光照、背景与构图。")
                else:
                    identity = ("借参考图辨认陈听澜，沿用她的脸型、眉眼、鼻唇和头发。"
                                "如果参考图有正、侧、背三视图，那是同一个人。全身入镜时按设定保留双腿和腰后的鲸尾。"
                                "合影中只有听澜使用这组五官。"
                                "只在听澜露脸的画面使用这些特征。其他人物保留各自的外貌，空镜与背影按场景要求。"
                                "让本次画面决定姿势、视线、表情、服装、光照、背景与构图。")
                if "衣着细节留在画面外" in current_frame(description):
                    # No wardrobe evidence. Do not invite a wide shot or copy clothing from the guide.
                    identity = re.sub(r"全身入镜时[^。]*。", "", identity)
                    identity += "只取面部与发丝的细节，取景下沿避开衣领。"
                return style + identity + "\n本次画面要求：" + description, reference
            if match_face:
                raise DrawingError("这次指定的听澜脸部参考图暂时不可用。", stage="preparing")
        if presentation == "story_photo":
            return (style + CHARACTER + "由此刻的注意对象和相机位置决定头部转向、视线和面部透视。"
                    "\n本次画面要求：" + description), None
        return description, None
    if specifically_requested(current_frame(description), OWN_BACK):
        return (style + "听澜背向镜头，保留蓝紫色长卷发。只画取景内能看到的部分；拍到腰腿时，"
                "她有普通双腿，腰后伸出一条蓝白鲸尾。衣着按此刻场景。\n本次画面要求：" + description), scenery
    return (style + "把镜头对准描述中的景物、物件或其他人物。拍摄者在镜头后，"
            "描述点明的手或背影可以自然入画。\n本次画面要求：" + description), scenery
