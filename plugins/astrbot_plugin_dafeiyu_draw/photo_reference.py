"""Select the private face reference only for an image depicting Tinglan."""
import hashlib
import re
from pathlib import Path

from dafeiyu.media.drawing import framing
from dafeiyu.media.drawing.drawing import DrawingError


FACE_SHEET = "tinglan-face.jpg"
CHARACTER = ("陈听澜是蓝紫色长发的女孩，微卷发丝细而有层次，轻薄的碎刘海，浅灰蓝偏紫的眼睛，"
             "柔和的脸颊和小巧的下颌。合影中这些特征只属于听澜。")
BODY_POSE = ("先按人物正在做的事安排身体的重心和支点，再画衣服。肩到肘、肘到腕的走向连贯，"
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
    ("wink", re.compile(r"眨眼|单眼眨|俏皮眨|wink", re.I)),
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
    "人物在画面右侧，关注的对象在画面左侧；从能看见她朝画面左边望过去的位置取景。",
    "人物在画面左侧，关注的对象在画面右侧；从能看见她朝画面右边望过去的位置取景。",
    "从她关注的对象附近朝她取景，让物件在前景、人物在纵深处，脸接近正面，目光落向那个对象。",
    "从斜前方中景取景，让周围环境占一半以上画面，人物在现场光线里自然融入场景。",
    "镜头略靠近桌面或柜台高度平拍，近景带出她手头的物件与自然神情，背景留出空间纵深。",
)
# A request to see the fish identifies the subject, even if the planner copies
# the whole request into requested_pose. It specifies no camera direction.
GESTURE = re.compile(r"举(?:起|着|高)?[左右]手|比(?:个|一个)?(?:耶|心)|回头|侧身|托(?:着)?腮|挥(?:挥|手)|"
                     r"看(?:向|着|一眼)(?:窗外|镜头)|低头|抬头|从.{0,5}(?:侧面|上方|下方)(?:拍|取景)")
PHOTO_ONLY = re.compile(r"(?:(?:我想|想|让我|给我|我|请|再|也|就|来|能不能)\s*)*"
                        r"(?:看(?:看|一下|一眼)(?:你|听澜)?(?:那边|现在的样子|的样子|在干嘛|在做什么)?|"
                        r"(?:发|拍|来)(?:一)?张(?:你的|听澜的)?(?:照片|图|生活照))"
                        r"[吧呀啊哦呢嘛呗啦哈~～\s]*")


def choose_view(previous: str, scene: str) -> str:
    choices = [view for view in VIEWS if view not in previous] or list(VIEWS)
    seed = hashlib.blake2s((scene + previous[:80]).encode("utf-8")).digest()
    return choices[int.from_bytes(seed[:4], "big") % len(choices)]


def free_view(scene: str, request: str, pose: str) -> bool:
    if requested_direction(request, pose) or re.search(r"自拍|合影|头像|正脸|正面|侧脸|背影|对镜|不露脸", request):
        return False
    current = scene.rpartition("\n本轮完整画面描述：")[-1]
    if current != scene and not re.search(r"再拍|再来一张|换.{0,3}(?:角度|机位)", request):
        return False
    return not (re.search(r"[左右][边侧方]|[朝向往][左右]|画面[偏靠]?[左右]", request)
                or re.search(r"画面[的偏靠]?[左右]|从(?:她|人物)?[左右]侧(?:拍|取景)|合影|背影|正面照", current))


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
            all(PHOTO_ONLY.fullmatch(words) or words in {"没事", "没事儿", "嗯", "好呀"} for words in parts)):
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
    has_verified_outfit = "听澜的实际穿着是" in description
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


def select_view_reference(face_sheet: Path, description: str, request: str = "") -> Path | None:
    """Pick a close-up view reference only when expression/angle explicitly matches."""
    views_dir = face_sheet.parent / "views"
    if not views_dir.is_dir():
        return None
    combined = f"{request}\n{current_frame(description)}"
    if FULL_BODY_CUE.search(combined) or GROUP_SHOT_CUE.search(combined):
        return None
    for name, pattern in VIEW_PATTERNS:
        if pattern.search(combined):
            candidate = views_dir / f"{name}.jpg"
            if candidate.is_file():
                return candidate
    return None


def current_frame(description: str) -> str:
    brief = description.partition("以这些听澜自己的作品为灵感：")[0]
    for marker in ("\n爸爸指定的画面要求：", "\n本轮完整画面描述："):
        _, found, current = brief.rpartition(marker)
        if found and current.strip():
            brief = current
    return brief


def face_in_frame(description: str, shows_face: bool | None, portrait: bool, request: str, *, private_photo=False) -> bool:
    if private_photo and shows_face is not False:
        brief = current_frame(description)
        if specifically_requested(request, SCENE_ONLY) or re.search(r"(?:别拍|不要拍)(?:你|听澜)的脸", request):
            return False
        if specifically_requested(brief, OWN_BACK):
            return specifically_requested(brief, OWN_REFLECTION)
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
               use_character_reference: bool = False, use_view_references: bool = False) -> tuple[str, Path | None]:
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
        return description, None
    style = ""
    if presentation == "story_photo":
        style = ("画一幅清透细腻的二维动画插画，按本次提供的地点、时间与动作取景，用现场光线表现这一刻。"
                 "每个镜头从已描述的动作或景物里选一个视觉重点。沿用指定的角度和裁切；"
                 "画面里有接触动作时，画清相接处的遮挡、受力或贴合。"
                 "挑一处看得见的材质，用它在现场光线下的明暗表现质感，周围景物保持简洁。")
        if shows_face:
            style += BODY_POSE
            current = description.rpartition("\n本轮完整画面描述：")[-1]
            if SEATED_WINDOW.search(current) and not SPECIAL_SEAT.search(current + source):
                style += PASSENGER_SEAT
    if shows_face:
        if match_face or prefer_reference or (presentation == "artwork" and not use_character_reference and reference_choice is None):
            view_ref = select_view_reference(face_sheet, description, source) if use_view_references else None
            reference = view_ref or (face_sheet if face_sheet.is_file() else None)
            if reference is None and use_character_reference and framing.STORY_REFERENCE and framing.STORY_REFERENCE.is_file():
                reference = framing.STORY_REFERENCE
            if reference:
                if view_ref is not None:
                    identity = ("借参考图辨认陈听澜，沿用她的脸型、眉眼、鼻唇、发色与碎刘海。"
                                "只借参考图确认五官与发型，不要照搬参考图的背景或姿势。"
                                "合影中只有听澜使用这组五官。让本次画面决定姿势、视线、表情、服装、光照、背景与构图。")
                else:
                    identity = ("借参考图辨认陈听澜，沿用她的脸型、眉眼、鼻唇和头发。"
                                "如果参考图有正、侧、背三视图，那是同一个人。全身入镜时按设定保留双腿和腰后的鲸尾。"
                                "合影中只有听澜使用这组五官。"
                                "只在听澜露脸的画面使用这些特征。其他人物保留各自的外貌，空镜与背影按场景要求。"
                                "让本次画面决定姿势、视线、表情、服装、光照、背景与构图。")
                return style + identity + "\n本次画面要求：" + description, reference
            if match_face:
                raise DrawingError("这次指定的听澜脸部参考图暂时不可用。", stage="preparing")
        if presentation == "story_photo":
            return (style + CHARACTER + "由此刻的注意对象和相机位置决定头部转向、视线和面部透视。"
                    "\n本次画面要求：" + description), None
        return description, None
    if specifically_requested(current_frame(description), OWN_BACK):
        return (style + "听澜背向镜头，保留蓝紫色长卷发。只画取景内能看到的部分；拍到腰腿时，"
                "她有普通双腿，腰后伸出一条蓝白鲸尾。衣着按此刻场景。\n本次画面要求：" + description), None
    return (style + "把镜头对准描述中的景物、物件或其他人物。拍摄者在镜头后，"
            "描述点明的手或背影可以自然入画。\n本次画面要求：" + description), None
