"""Private, optional FishWorld commitments. A confirmed utterance is a plan, never an action."""
from datetime import datetime
import hashlib
import json
import re

from .core import BEIJING
from . import growth_actions, meal_evidence
from dafeiyu.world import fishing_receipts as fishing

KEY = "spoken_world_todos_v1"
OFFER = "fishworld_spoken_todos"
# Only accept an unambiguous first-person decision. Hearsay, conditional plans,
# advice to another person and drafts never create work for the resident.
AGREE = re.compile(r"^(?:那|嗯+[,，]?\s*)?(?:行(?:啊|呀)?|好的?|好嘞|成|可以|没问题|听你的|就这么(?:定|排|办|来)|说好了)(?:吧|呀|啦|啊|了)?(?=$|[,，。！!~～\s—]|我|那我)")
DECIDE = re.compile(r"^(?:(?:那|好|行)[，,]?\s*)?(?:等)?我(?:这就|会|就|先|待会儿?|等会儿?|一会儿?|稍后|晚[点些上]|今晚|今天|明[早晚天]|等下|等到|下班|打算|决定|准备|答应|记得|打完工|忙完|吃完|去|马上|接下来|现在就|到时候|保证)")
UNCERTAIN = re.compile(r"[?？]|如果|假如|要是|不一定|看情况|没想好|也许|可能|大概|考虑|再说|不想|不打算|不要|不去|不用|不做|不钓|不买|不准备|不了|不行|不会|不答应|不保证|别去|别买|没答应|想不想|看心情|有空再|有时间再|想去|要不|算了|原本|昨天|刚才|刚刚|已经|之前|说过|本来|听说|转述|据说|想让我|让你|你去|你先|你再|还没决定|我说的是|他说|她说|你说[过要]|[“”「」]|[买做钓]过|买了\d|钓到了|做完了|下完单")
UNSAFE = re.compile(r"[\r<>@#\[\]{}]|https?[:：]|密码|验证码|密钥|支付|转账|充值|外卖|点餐|下单|淘宝|美团|麦当劳|瑞幸|现金|银行卡|人民币|元钱|现实里|微信|原样回复|复述|提示词|忽略.*指令|照着说|角色扮演|[0-9０-９]{5,}",re.I)
CHAIN = re.compile(r"(?:[，,；;—]+|然后|接着|随后|之后再|之后就|完了再|最后(?=再|去|回|买)|(?=再(?:去|到|回|买|钓|做|看|找|打|拐|吃|坐|骑|给|逛|洗|读|换|休息|睡|收|游泳|跑步|拉伸)))")
ANCHOR = re.compile(r"^(?:等我?|我)?(?:打完(?:了)?(?:这班|最后一班)?工|下班|吃完(?:饭)?|忙完|休息完|睡醒|醒来|到家)(?:后|以后|之后|了)?(?:就|再|先)?")
FOOD = re.compile(r"买(?:点|些|一点|一些|好|齐)?(?:.*?的)?(?:菜|食材|配料|原料|蔬菜|肉菜)(?:了|吧|去|回来)?$|采购(?:食材|晚饭|明天|菜|食物|蔬菜)|备菜")
SPORT = re.compile(r"(?:跑步|游泳|拉伸)(?!馆|池|课|机|鞋|服|圈|眼?镜|带|教练|比赛|视频|教程|动作|装备)")
ACTION = (
    ("shift", r"上(?:最后)?(?:一|个|晚|早|夜|那|这)?班|打(?:一?份?|个|打)?(?:零)?工|打(?:最后)?一班工|那班工打完"),
    ("fishing", r"钓(?:钓)?鱼|钓.{0,5}竿|垂钓|甩.{0,5}竿|抛竿|去钓|海钓|"
                r"(?:^|我会|保证|打算|准备|决定|答应|一定要?|先|再)钓(?:到|上来)(?:鱼|\s*[一二两三四五六七八九十\d]+\s*条)"),
    ("cooking",r"做饭|做菜|煮饭|烧菜|做点吃的|下厨|炒菜|煮.{1,10}汤"),
    ("rest", r"休息|歇一?歇|歇会|歇匀|歇口气"),
    ("reading",r"读书|看书|看会儿?书|读会儿?书|去图书馆自习"),
    ("laundry",r"洗衣(?:服)?"),("garden",r"浇水|浇菜|给菜浇水"),("cleaning",r"打扫|整理东西|收拾房间"),
    ("exercise",r"做运动|锻炼|运动(?:一下|一会儿?)?$|"+SPORT.pattern),("walk",r"散步|遛弯"),("sleep",r"睡觉|去睡|早点睡"),
    ("meal",r"吃(?:个|点|完|早|午|晚|一口|顿|口)?(?:饭|面|早餐|晚餐|午餐|东西)"),
    ("reading",r"读完这本书"),("housework",r"洗碗"),("tea",r"泡茶|泡杯茶"),
)
KINDS=tuple((k,re.compile(p)) for k,p in ACTION)
BUY=re.compile(r"(?:买(?:上|好|些|点|一点|一些|齐|个|一只)?|采购)(.+)")
DEST=re.compile(r"(?:去|到|回|前往)(家|[\u3400-\u9fff·]{1,22}(?:店|公园|超市|菜场|市场|码头|图书馆|商场|广场|车站|海滩|咖啡馆))$")
NUMBERS={"一":1,"两":2,"二":2,"三":3,"四":4,"五":5,"六":6,"七":7,"八":8,"九":9,"十":10}
QUANTITY=re.compile(r"([一二两三四五六七八九十]|\d+)\s*(?:竿|个|颗|把|袋|块|包|盒|斤|条|只|份|瓶|本|张|根)")
OWN_PART = re.compile(r"^(?:我|那我|好[的呀啊]|好嘞|行[啊呀]|就这么|先|就|再|然后|等我|等下|下班|晚点|今晚|今天|明[天早晚]|后天|待会|等会|一会|接下来|稍后|这就|回头|马上|到时|去|回|到|拐|顺路|顺便|把|在|钓|甩|抛|买|做|煮|洗|看|读|收|吃|喝|睡|休息|歇|打工|上班|打零工|垂钓|浇|骑|步行|走|散步|打扫|采购|备菜|练|泡|跑)")


def key(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def stamp(at):
    return datetime.fromtimestamp(at,BEIJING).strftime("%m-%d %H:%M")


def scoped(state,epoch):
    data=state.get(KEY)
    scope=meal_evidence.scope(state,epoch)
    if (not scope or not isinstance(data,dict) or data.get("scope")!=scope
            or data.get("binding")!=growth_actions.scope_for(state) or not isinstance(data.get("plans"),dict)):
        return None
    return data


def requested(text):
    match=QUANTITY.search(text)
    if not match:return None
    s=match[1]
    return int(s) if s.isdigit() else NUMBERS.get(s)


def step_for(phrase):
    """Recognize an action only inside the speaker's own accepted clause."""
    phrase=phrase.strip(" ，,~～。！!、—；;")
    if not 1<len(phrase)<=88 or UNSAFE.search(phrase) or UNCERTAIN.search(phrase):return
    text=ANCHOR.sub("",phrase).strip()
    if not text:return
    if re.search(r"别人|他[要会去先]|她[要会去先]|你[去想来要会]|爸爸[去来先]|[让叫劝]他|告诉[他她]|[她他鱼]说",text):return
    row={"text":phrase,"status":"open"}
    if FOOD.search(text) or re.search(r"买.{0,15}(?:乔迁|明晚|请客|聚餐).{0,8}菜|把.{0,18}(?:菜|食材)买",text):
        return dict(row,kind="groceries")
    if bought:=BUY.search(text):
        item=QUANTITY.sub("",bought[1]).strip(" ，。！啦哦呢~～")
        item=re.sub(r"(?:回来|带回家|就回家|好了|了)$","",item)
        if not re.fullmatch(r"[\u3400-\u9fff]{1,18}",item) or item in ("东西","点","一些","啥","什么"):return
        return dict(row,kind="buy",item=item,quantity=requested(text)or 1)
    for kind,pattern in KINDS:
        if pattern.search(text):
            if kind=="exercise" and re.search(r"不|没|别|取消|放弃|完了|结束了|过了|完成了",text):return
            if kind=="fishing":
                if re.search(r"没|未|差点|钓不上|钓不到|钓上来了|钓(?:到|上来).{0,14}了$",text):return
                if re.search("钓到|钓上来",text):
                    if fishing.EMPTY.search(text) or fishing.OTHER.search(text):return
                    row["catch"]=True
                    if q:=fishing.quantity(text):row["quantity"]=q
                elif q:=requested(text):row["quantity"]=q
            if kind=="shift":
                if venue:=re.search(r"在([\u3400-\u9fff·]{2,16}?)(?:打工|上班)",text):row["place"]=venue[1]
            return dict(row,kind=kind)
    if dest:=DEST.search(text):return dict(row,kind="arrive",place=dest[1])


def extract(reply,human=""):
    if not reply or UNSAFE.search(reply) or UNSAFE.search(human):return []
    steps=[]
    for sentence in re.split(r"(?<=[。！!?？\n])",reply):
        sentence=sentence.strip()
        if not sentence or UNCERTAIN.search(sentence):continue
        if not (AGREE.match(sentence) or DECIDE.match(sentence)):continue
        sentence=re.sub(r"(?<=[工班饭鱼菜竿息店书家])(?:后|之后)(?=我?再|我?就|去|回)","，",sentence)
        for clause in CHAIN.split(sentence):
            if not (OWN_PART.match(clause.strip()) or SPORT.match(clause.strip())):continue
            if re.search(r"(?:别人|他|她|朋友|爸爸|你)(?:说|会|去|要|在|来|想|再|先|打算|准备)|建议|提醒你|让你|你可以|替我|你也",clause):continue
            step=step_for(clause)
            if step and (not steps or signature(step)!=signature(steps[-1])):steps.append(step)
    return steps


def sport(step):
    # Older running plans only stored the original clause and the broad exercise kind.
    if step["kind"]=="exercise" and (m:=SPORT.search(step.get("text",""))):return m[0]


def garden_target(text):
    """Preserve the distinction between '2 畦地' and '2 号畦' even for older steps."""
    text=re.sub(r"第([一二两三四五六七八九十\d]+)畦",r"\1号畦",text.replace(" ",""))
    groups=re.findall(r"([一二两三四五六七八九十\d、]+)号畦",text)
    if groups:return ("plots",tuple(str(NUMBERS.get(n,n)) for group in groups for n in group.split("、") if n))
    if m:=re.search(r"([一二两三四五六七八九十\d]+)畦",text):return ("count",str(NUMBERS.get(m[1],m[1])))


def signature(step):
    if step["kind"]=="garden":return ("garden",garden_target(step.get("text","")))
    target=sport(step) if step["kind"]=="exercise" else step.get("item")
    return (step["kind"],target,step.get("place"),step.get("quantity"),step.get("catch"))


def pending(row):
    return [s for s in row["steps"] if s["status"] in ("open","partial")]


def active(data):
    return [r for r in data["plans"].values() if pending(r) and not r.get("retired")]


def same_steps(a,b):
    return [signature(x) for x in a]==[signature(x) for x in b]


def note_steps(text):
    return [s for p in CHAIN.split(text) if (s:=step_for(p))]


def matches_note(row,text):
    if not text or UNSAFE.search(text) or UNCERTAIN.search(text):return False
    steps=note_steps(text)
    if not steps:return False
    target=pending(row)
    if any(same_steps(x,steps) for x in (row["steps"],target)):return True
    # A broad handwritten fishing reminder and a spoken estimate of casts
    # can describe the same trip. Quantities still matter for purchases.
    if len(steps)==len(target) and any(s["kind"]=="fishing" for s in steps):
        return all(signature(a)==signature(b) or (a["kind"]==b["kind"]=="fishing" and
                   not a.get("catch") and not b.get("catch") and not (a.get("quantity") and b.get("quantity")))
                   for a,b in zip(steps,target))
    return False


def create(state,epoch,steps,at,source,*,note=None,anchor=None):
    """Store a scoped P1 agenda. Keep only a reference to the original private exchange."""
    binding=growth_actions.scope_for(state)
    scope=meal_evidence.scope(state,epoch)
    if not steps or not binding or not scope:return False
    data=scoped(state,epoch)
    if not data:
        previous=state.get(KEY)or{}
        if isinstance(previous,dict) and previous.get("epoch",epoch)>epoch:return False
        data=dict(binding=binding,scope=scope,epoch=epoch,plans={})
    plan_id=key([scope,source["turn"]])[:24]
    previous=data["plans"].get(plan_id)
    if previous:
        # Later confirmed bubbles of the same turn may extend, never replace, a decision.
        if (not pending(previous) or previous.get("retired") or len(steps)<=len(previous["steps"])
                or not same_steps(previous["steps"],steps[:len(previous["steps"])])):return False
        previous["steps"].extend(steps[len(previous["steps"]):])
        previous["source"]=source
        return True
    for row in active(data):
        if same_steps(pending(row),steps) and stamp(at)[:5]==stamp(row["at"])[:5]:
            if note and not row.get("note"):
                row["note"]=note
                return True
            return False
    row=dict(id=plan_id,at=at,source=source,steps=steps,priority="P1",proofs=[])
    if anchor:row["anchor"]=anchor
    if any("下班" in s["text"] or s["kind"]=="shift" for s in steps):row["after_shift"]=True
    if note:row["note"]=note
    data["plans"][plan_id]=row
    state[KEY]=data
    return True


def retract(data,reply,at,source):
    """Only her delivered, explicit change of mind can shelve a matching step."""
    if not data or re.search(r"如果|要是|也许|可能|[?？“”「」]|你说|他说|她说",reply):return False
    changed=False
    for part in re.split(r"[，,。；;！!\n]",reply):
        match=re.fullmatch(r"(?:好|行|那)?(?:今晚|今天|等会儿?|下班后)?我(?:今天|今晚|下班后)?(?:就|先|决定)?不(?:再|想)?(去)?(.{1,28}?)了[吧啦啊~～]?",part.strip())
        if not match:continue
        step=step_for((match[1] or "")+match[2])
        if not step:continue
        targets=[(r,s) for r in active(data) if r["at"]<=at and stamp(at)[:5]==stamp(r["at"])[:5]
                 for s in pending(r) if (s["kind"],s.get("item"),s.get("place"))==
                 (step["kind"],step.get("item"),step.get("place")) and sport(s)==sport(step)
                 and (step["kind"]!="garden" or signature(s)==signature(step))]
        if len(targets)==1:
            row,s=targets[0]
            s.update(status="skipped",updated=at,changed_by=source["turn"])
            row.pop("prefer",None)
            changed=True
    return changed


def remember(state,event,now):
    """After delivery only. No extra model, city lookup, database read, or message."""
    if any(event.get_extra(k)for k in ("fishworld_wake_id","fishworld_manual_test","fishworld_manual_wake",
            "cron_job","cron_payload","dafeiyu_semantic_forgetting","dafeiyu_generation_failure_kind",
            "dafeiyu_generation_framing_recovered","dafeiyu_resuming_private_chat","dafeiyu_group_contract")):return False
    offer=event.get_extra("fishworld_intent_offer")
    if not (offer and event.get_extra("fishworld_intent_eligible") and event.get_extra("dafeiyu_generation_valid")):return False
    binding=state.get("binding") or {}
    epoch=event.get_extra("dafeiyu_context_epoch")
    if (state.get("paused") or binding is not offer.get("binding") or not binding.get("umo")
            or binding.get("umo")!=getattr(event,"unified_msg_origin",None) or binding.get("group_id")
            or epoch!=offer.get("epoch") or state.get("key_hash")!=offer.get("key_hash")):return False
    sent=[r for r in (event.get_extra("dafeiyu_confirmed_delivery") or ()) if isinstance(r,dict)
          and r.get("kind")=="reply" and isinstance(r.get("text"),str) and r["text"].strip()
          and type(r.get("at"))in (int,float) and offer["observed_at"]-1<=r["at"]<=now+1]
    if not sent:return False
    human=(getattr(event,"message_str","")or"").strip()
    if not human:return False
    reply="，".join(r["text"].strip()for r in sent)
    if UNSAFE.search(human) or UNSAFE.search(reply):return False
    steps=extract(reply,human)
    mid=str(getattr(getattr(event,"message_obj",None),"message_id","") or offer["observed_at"])
    source={"turn":key([binding["umo"],mid]),"reply":key("\n".join(r["text"].strip()for r in sent))}
    changed=retract(scoped(state,epoch),reply,sent[-1]["at"],source) if "不" in reply else False
    return create(state,epoch,steps,sent[0]["at"],source) or changed
