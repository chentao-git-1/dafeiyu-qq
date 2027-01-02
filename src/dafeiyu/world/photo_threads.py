"""Link a photo request to its questions and to genuine sent work receipts."""
import hashlib
import re
from contextlib import closing
import sqlite3
from dafeiyu.storage import connect as _connect_db

from dafeiyu.dialogue.old_quotes import private_rows
from dafeiyu.world.observation import SHANGHAI
from datetime import datetime


PHOTO = re.compile(r"拍|合影|自拍|照片|配图")
ASK_PHOTO = re.compile(r"拍(?:个|张|照|几|一|给|到|下|她|他|你|我|自己|一下)|合影|来.{0,3}(?:张|组).{0,7}照|给.{0,12}拍|拍.{0,6}(?:窗外|房间|风景|景色|桌面|饭菜|书架|鱼友|我的|你那边)|照片.{0,6}(?:发我|给我)")
PROGRESS = re.compile(r"(?:拍|发|照|问).{0,9}(?:齐|全|几张|好了没|完了没|好了吗|完了吗|到了吗|了几|了没|没[呀吗]?了?$)|"
                      r"(?:都|已经|还)?拍(?:了[几哪]|到了?[没吗]|好[没了]|完[没了]|了[吗没])|谁.{0,7}(?:答应|同意|应了|入镜)|"
                      r"(?:发|拍)给我.{0,5}[没吗]|还有谁.{0,7}(?:拍|回|没)|谁.{0,6}(?:还没|没回)|问(?:过|完|好)?了(?:吗|没)|(?:她|他|鱼友).{0,6}(?:同意|答应).{0,4}(?:拍|入镜)|哪几(?:张|位)")
GENERIC = re.compile(r"^(?:(?:那|嗯+|所以|现在|这件事)[，, ]*)?(?:都?好了吗|都?好没|都?齐了吗|都?完了吗|还有呢|怎么样了|然后呢|都弄好了没|那几个呢|进展怎么样|那个呢)[？?。！!呀啊呢\s]*$")
FOLLOW = re.compile(r"去问|问问|多问|接着拍|继续拍|直接拍|再来一张|再拍一张|你拍吧|有人应|等.{0,4}答应|那几[只位个]|都去问")
END_JOB = re.compile(r"不用(?:再)?拍|别(?:再)?拍|先不拍了|取消.{0,6}(?:拍|照片)")
PEOPLE = re.compile(r"鱼友|她们|他们|那几[只位个]|大家|对面.{0,6}[鱼人]|(?:其他|别的|几只|几位).{0,5}[鱼人]|合影|同桌|她俩|咱们几个|给(?:她|他)拍|给.{1,10}(?:她|他)拍|小伙伴|(?:给|拍)[小阿][\u3400-\u9fff]{1,3}(?:拍|的照)")
SELF = re.compile(r"自拍|拍你(?:自己)?|看看你(?:的样子)?|一张你|自己.{0,3}照片")
ENV = re.compile(r"窗外|桌面|风景|景色|房间|书架|饭菜|桌上|花瓶")
REPORT = re.compile(r"我只是说|如果|假如|比如|编个|故事里的|我拍了|我发的照片|你觉得.{0,8}怎么拍")
ASK_PERMISSION = re.compile(r"可以.{0,24}(?:拍|入镜)|能.{0,20}(?:拍|入镜)|能.{0,10}把你.{0,10}(?:拍|拍进)|(?:拍照|拍张|拍一张|拍进|拍个).{0,45}(?:行吗|可以吗|好吗|介意|不方便|愿意|可以带上)")
YES = re.compile(r"(?:可以|能|尽管|放心|随便|你|那就)拍(?:我|吧|呀|啊|[，。！!]|$)|同意.{0,8}(?:拍|入镜)|(?:我|可以)入镜|拍我(?:吧|也行)|不介意.{0,8}(?:拍|入镜)")
NO = re.compile(r"别.{0,9}(?:拍|入镜)|不(?:想|愿意|同意|方便).{0,12}(?:拍|照|入镜)|(?:别|不要)把我拍|不可以拍")
CHANGE_SUBJECT = re.compile(r"另外|另外一组|换个(?:人|地方|题目)|另拍|重新开")
TITLE = {"people":"给鱼友拍照","self":"听澜的自拍","scene":"拍周围的景物","photo":"这次拍照"}
ACK = re.compile(r"(?:嗯+|好[的吧呀]?|去吧)[。！!]*")


def digest(*values):
    return hashlib.sha256("\n".join(map(str,values)).encode()).hexdigest()[:20]


def category(text):
    if PEOPLE.search(text):return "people"
    if SELF.search(text):return "self"
    return "scene" if ENV.search(text) else "photo"


def new_request(text):
    return bool((ASK_PHOTO.search(text) or re.search(r"^(?:帮我|麻烦|可以|给我|请你|你)?拍.{1,24}(?:给我看|发给我|给我看看)",text)) and not (PROGRESS.search(text) or REPORT.search(text) or
                END_JOB.search(text) or re.search(r"为什么|长什么样|是什么意思|照相馆在哪",text)))


def topic_job(text, jobs):
    named = [j for j in jobs if any(n in text for n in j.get("names",[]) if n)]
    if named:return named
    kind = category(text)
    return [j for j in jobs if j["kind"]==kind] if kind!="photo" else []


def job_rows(db,scope,now):
    jobs=[dict(r) for r in db.execute("SELECT * FROM photos WHERE scope=? AND touched>=? AND created<=? "
                                     "AND closed=0 ORDER BY touched DESC,created DESC LIMIT 20",
                                     (scope,now-7*86400,now))]
    for job in jobs:
        job["names"]=[x[0] for x in db.execute("SELECT name FROM contacts WHERE scope=? AND job=?",(scope,job["id"]))]
    return jobs


def create(db,ctx,text,mid,now):
    ident=digest(ctx["scope"],mid)
    kind=category(text)
    if kind=="photo" and any(n in text for n in ctx.get("known_names",()) if n):kind="people"
    db.execute("INSERT OR IGNORE INTO photos(scope,id,kind,request,created,touched,closed) VALUES(?,?,?,?,?,?,0)",
               (ctx["scope"],ident,kind,text[:150],now,now))
    return ident


# “问了吗” can also refer to the counter, a meal, or a completely different errand.
ASK_ONLY = re.compile(r"^(?:你|那|都|已经|刚才|到底|所以|现在|去|有没(?:有)?)*问(?:过|好|完)?了?[没吗嘛么][有呀啊呢了？?。！!\s]*$")
PHOTO_SUBJECT = re.compile(r"拍|照片|合影|入镜|出镜|镜头|肖像")


def progress_query(text, previous):
    if re.search(r"店员|售货员|柜台|退换|换货", text) and not PHOTO_SUBJECT.search(text):
        return False
    if ASK_ONLY.fullmatch(text) or GENERIC.fullmatch(text):
        return bool(PHOTO_SUBJECT.search(previous))
    return bool(PROGRESS.search(text))


def request_turn(db,ctx,text,previous,mid,now):
    jobs=job_rows(db,ctx["scope"],now)
    current=[j for j in jobs if now-j["touched"]<2*3600]
    if re.search(r"昨天|前天|上次|那天|之前",text):
        current=jobs
        if re.search(r"昨天|前天",text):
            days=2 if "前天" in text else 1
            current=[j for j in jobs if (datetime.fromtimestamp(now,SHANGHAI).date()-datetime.fromtimestamp(j["created"],SHANGHAI).date()).days==days]
    inquiry=progress_query(text, previous)
    if (ASK_ONLY.fullmatch(text) or GENERIC.fullmatch(text)) and not inquiry:
        return
    specific=topic_job(text,current)
    if inquiry and not specific and not re.search(r"昨天|前天",text):
        older=topic_job(text,jobs)
        if older:
            specific=older
        elif not current and PROGRESS.search(text):
            current=jobs
    recent=specific or current
    referring=bool(FOLLOW.search(text) or ACK.fullmatch(text))
    if END_JOB.search(text):
        if len(recent)==1:
            db.execute("UPDATE photos SET closed=1 WHERE scope=? AND id=?",(ctx["scope"],recent[0]["id"]))
        return
    if new_request(text) and not (FOLLOW.search(text) and recent and not CHANGE_SUBJECT.search(text)):
        ctx["job"]=create(db,ctx,text,mid,now)
        return
    if not (inquiry or referring):return
    if GENERIC.fullmatch(text) and not (PHOTO.search(previous) or FOLLOW.search(previous) or GENERIC.fullmatch(previous)):
        return
    if referring and not PHOTO.search(text) and not (FOLLOW.search(text) or PHOTO.search(previous) or FOLLOW.search(previous)):
        return
    if not specific and len(current)>1 and previous:
        focused=topic_job(previous,current)
        if len(focused)==1:recent=focused
    if not specific and (re.search(r"都拍|都问|谁|哪几位|去问|问问|多问",text) or referring and re.search(r"去问|问问|多问",previous)):
        group=[j for j in current if j["kind"]=="people"]
        if group:recent=group
    if len(recent)>1:
        if inquiry:ctx["choices"]=[j["request"][:35] for j in recent[:2]]
        return
    if recent:
        ctx["job"]=recent[0]["id"]
        ctx["job_kind"]=recent[0]["kind"]
        if referring:
            db.execute("UPDATE photos SET touched=? WHERE scope=? AND id=?",(now,ctx["scope"],ctx["job"]))
    if inquiry and (ctx.get("job") or PROGRESS.search(text)):
        ctx["photo_query"]=True


def asked(db,ctx,peer,name,words,at):
    job=ctx.get("job")
    if not job or not ASK_PERMISSION.search(words):return
    db.execute("INSERT INTO contacts(scope,job,peer,name,asked,question) VALUES(?,?,?,?,?,?) "
               "ON CONFLICT(scope,job,peer) DO UPDATE SET name=excluded.name,asked=excluded.asked,"
               "question=excluded.question,answered=0,verdict='',answer='' WHERE excluded.asked>contacts.asked "
               "AND excluded.question!=contacts.question",
               (ctx["scope"],job,peer,name,at,words[:170]))


def response(db,ctx,peer,words,at):
    # Minute-resolution history can encompass the original question. A live
    # unread message is considered only against a recorded question to this peer.
    rows=list(db.execute("SELECT c.job,c.asked,c.answered,c.verdict FROM contacts c JOIN photos j ON j.scope=c.scope AND j.id=c.job "
                         "WHERE c.scope=? AND c.peer=? AND j.closed=0 AND c.asked BETWEEN ? AND ? ORDER BY c.asked DESC LIMIT 2",
                         (ctx["scope"],peer,at-86400,at+59)))
    if len(rows)!=1 or at < rows[0]["answered"]:return
    if not (PHOTO.search(words) or re.search(r"入镜|出镜|肖像|拍进|画里|镜头",words) or
            at-rows[0]["asked"]<=180 and re.fullmatch(r"(?:嗯|行|好|可以|不行|算了)[呀啊的吧。！!]*",words)):return
    verdict="婉拒" if NO.search(words) else "同意" if YES.search(words) else "已回应"
    if at-rows[0]["asked"]<=180 and re.fullmatch(r"(?:当然可以|可以|没问题)[呀啊的吧。！!]*",words):
        verdict="同意"
    if rows[0]["verdict"] in ("同意","婉拒") and verdict=="已回应":return
    db.execute("UPDATE contacts SET answered=?,verdict=?,answer=? WHERE scope=? AND job=? AND peer=?",
               (at,verdict,words[:150],ctx["scope"],rows[0]["job"],peer))


def background_job(db,ctx,peers):
    if not peers:return
    marks=",".join("?" for _ in peers)
    rows=list(db.execute("SELECT DISTINCT j.id FROM photos j JOIN contacts c ON c.scope=j.scope AND c.job=j.id "
                         f"WHERE j.scope=? AND j.closed=0 AND j.touched>=? AND c.peer IN ({marks})",
                         (ctx["scope"],ctx["now"]-86400,*peers)))
    if len(rows)==1:ctx["job"]=rows[0][0]


def tag(db,ctx,prompt,shows_face):
    job=ctx.get("job")
    if not job:return ""
    row=db.execute("SELECT kind FROM photos WHERE scope=? AND id=? AND closed=0",(ctx["scope"],job)).fetchone()
    if not row:return ""
    if row[0]=="people" and SELF.search(prompt) and not PEOPLE.search(prompt):return ""
    if ctx["auto"]:
        if row[0]!="people":return ""
        if not (PEOPLE.search(prompt) or re.search(r"邻桌|对面|旁边.{0,10}(?:人|少女|读书)|几个人",prompt)
                or any(n and n in prompt for n in ctx.get("peer_names",[]))):return ""
    op=digest(job,ctx.get("op") or ctx["mid"])
    return f"hm-{job}-{op}-"


def receipts(root,ctx,job,imports=()):
    path=root/"plugin_data/astrbot_plugin_dafeiyu_draw/works.db"
    if not path.is_file():return []
    with closing(_connect_db(path.as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
        rows=db.execute("SELECT artifact,completed FROM works WHERE actor=? AND origin=? AND artifact GLOB ? "
                        "AND completed BETWEEN ? AND ? ORDER BY completed",
                        (ctx["actor"],ctx["origin"],"*hm-"+job+"-*",ctx["cutoff"],ctx["now"]+60)).fetchall()
        unique={}
        # An older send can be linked after replay of both its original request
        # and its real QQ receipt. Removing the source work also removes the evidence.
        if imports:
            ids={r["work_id"]:r["operation"] for r in imports}
            marks=",".join("?" for _ in ids)
            confirmed=db.execute(f"SELECT id,completed FROM works WHERE id IN ({marks}) AND actor=? AND origin=? "
                                 "AND completed BETWEEN ? AND ? ORDER BY completed",
                                 (*ids,ctx["actor"],ctx["origin"],ctx["cutoff"],ctx["now"]+60))
            for key,at in confirmed:unique.setdefault(ids[key],at)
    for artifact,at in rows:
        m=re.search(r"-hm-"+re.escape(job)+r"-([0-9a-f]{20})-",artifact)
        if m:unique.setdefault(m[1],at)
    return sorted(unique.values())


def legacy(root,ctx,question,previous):
    """Unlabelled old works can establish delivery time, not a verified task ID."""
    rows=private_rows(root,ctx["actor"],ctx["origin"],ctx["now"],ctx["cutoff"])
    requests=sorted((r for r in rows if new_request(r["human"]) and not FOLLOW.search(r["human"])),key=lambda r:r["at"])
    if not requests:return None
    if re.search(r"昨天|前天",question):
        day=datetime.fromtimestamp(ctx["now"],SHANGHAI).date()
        offset=2 if "前天" in question else 1
    else:day,offset=None,None
    kind=category(question+" "+previous)
    if re.search(r"都拍|都问|谁|哪几位",question):kind="people"
    matching=[r for r in requests if kind=="photo" or category(r["human"])==kind]
    if day:matching=[r for r in matching if (day-datetime.fromtimestamp(r["at"],SHANGHAI).date()).days==offset]
    if not matching:return None
    if kind=="photo" and len({category(r["human"]) for r in matching if ctx["now"]-r["at"]<=7200})>1:
        return {"可能的话题":[r["human"][:35] for r in matching[-2:]]}
    anchor=matching[-1]
    if ctx["now"]-anchor["at"]>(7*86400 if day else 86400):return None
    end=next((r["at"] for r in requests if r["at"]>anchor["at"]),ctx["now"]+1)
    path=root/"plugin_data/astrbot_plugin_dafeiyu_draw/works.db"
    if not path.is_file():return None
    with closing(_connect_db(path.as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
        if "presentation" not in {r[1] for r in db.execute("PRAGMA table_info(works)")}:return None
        rs=db.execute("SELECT id,completed,description FROM works WHERE actor=? AND origin=? AND presentation='story_photo' "
                      "AND completed>=? AND completed<? AND artifact NOT GLOB '*-hm-*' ORDER BY completed",
                      (ctx["actor"],ctx["origin"],anchor["at"],end)).fetchall()
    def fits(desc):
        desc=re.sub(r"(?:并非|不是|非|不是在)自拍","",desc or "")
        if kind=="people":
            return not SELF.search(desc) and (PEOPLE.search(desc) or re.search(r"邻桌|对面.{0,12}[人鱼]|旁边.{0,12}[人鱼]|几位|几个.{0,16}人|人物合照",desc))
        if kind=="self":return bool(SELF.search(desc))
        if kind=="scene":return bool(ENV.search(desc) and not SELF.search(desc))
        return True
    selected=[at for _,at,desc in rs if fits(desc)]
    return packet(anchor["human"],selected,[],True) if selected else None


def packet(title,times,contacts,legacy=False):
    clock=lambda t:datetime.fromtimestamp(t,SHANGHAI).strftime("%H:%M")
    result={"请求":title[:65],"QQ已发送":len(times),"最近发送时间":[clock(t) for t in times[-3:]]}
    if legacy:result["范围"]="旧图未记录请求编号，仅核实该时段的发送记录"
    if contacts:
        result["问过的人数"]=len(contacts)
        result["已同意人数"]=sum(x["verdict"]=="同意" for x in contacts)
        result["待核实答复人数"]=sum(not x["verdict"] or x["verdict"]=="已回应" for x in contacts)
        result["鱼友答复"]=[{"鱼友":x["name"],"进度":x["verdict"] or "已询问，未核实答复"} for x in contacts[:8]]
    result["是否全部入镜"]="未核实"
    return result
