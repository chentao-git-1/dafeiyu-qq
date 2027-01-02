"""Evidence for choosing a shift and answering its numbered incidents."""
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from hashlib import sha256
import re
import sqlite3
from dafeiyu.storage import connect as _connect_db

import logging
logger = logging.getLogger(__name__)
from dafeiyu.world.current_activity import FOOTER, HEADER, clock_at
from dafeiyu.world.observation import SHANGHAI, personal_fields


OPTION = re.compile(r"task-[1-9]\d*")
OFFER_HEADING = re.compile(r"^班上有活(?:[：:（(，,]|$)")
EMPTY_OFFER = re.compile(r"^班上有活[：:]\s*(?:无|暂无|没有)[。.]?$")
OFFER_DUE = re.compile(r"^班上有活[（(](\d\d:\d\d)\s*前处理")
PROGRESS = re.compile(r"^(?:在做|同时)：(.+?)（(\d\d:\d\d) 下班[；;，,]\s*处理了\s*(\d+)\s*件活[，,]\s*没顾上\s*(\d+)\s*件")


def meal_anchor(row):
    anchor = (row or {}).get("after") or {}
    if (row and row.get("source")=="私聊已说出口" and row.get("target")=={"tool":"world_do","id":"work"}
            and anchor.get("place") and anchor.get("label","").startswith("吃")):
        return anchor


def started(raw):
    return re.match(r"^好的[，。]\s*你在[^。，]{1,35}上了一班[（(]",raw)


def job_offer(raw):
    offers = [line for line in raw.splitlines() if line.startswith("打零工（world_do 填 work 上一班）：")]
    return offers[0] if len(offers)==1 else ""


def remaining(raw):
    quota = re.search(r"今天还能上\s*(\d{1,4})\s*班",job_offer(raw))
    return int(quota[1]) if quota else None


def shift_minutes(raw):
    # The ordinary FishWorld shift spans an hour. Use a posted duration when available.
    duration = re.search(r"(?:每班|一班)\s*(\d{1,4})\s*分钟",job_offer(raw))
    return int(duration[1]) if duration and int(duration[1]) else 60


def can_start(raw, view, place):
    if view.place != place or view.running:
        return False
    for line in raw.splitlines():
        if line.startswith("身体：") and re.search(r"很累|困了|很困|筋疲力尽|不舒服|生病",line):
            return False
    offer = job_offer(raw)
    capacity = re.search(r"同一时间招\s*(\d+)\s*个，现在\s*(\d+)\s*个在上班",offer)
    return bool(capacity and int(capacity[1])>int(capacity[2]) and remaining(raw))


def recheck(row, raw, view, now, signals=()):
    """Already validated snapshot. Neither a vacancy nor an elapsed timer is an ACK."""
    place = row["after"]["place"]
    if view.place != place:
        return ""
    fields = personal_fields(raw)
    for key in ("在做","同时"):
        for activity in fields.get(key,"").split("、"):
            match = re.match(r"^在"+re.escape(place)+r"打零工（(\d\d:\d\d) 下班[；;，,）]",activity.strip())
            if match and (end:=clock_at(match[1],now)) and end.timestamp()>now:
                return "running"
    attempted = row.get("attempted_at")
    if type(attempted) not in (int,float) or not row["at"]<=attempted<=now:
        return ""
    start = datetime.fromtimestamp(attempted,SHANGHAI)
    for item in signals:
        if (not isinstance(item,dict) or item.get("kind")!="done" or type(item.get("t")) is not int
                or not attempted<item["t"]/1000<=now):
            continue
        text = str(item.get("text",""))
        end = datetime.fromtimestamp(item["t"]/1000,SHANGHAI)
        if (re.match(r"^下班了：在"+re.escape(place)+rf"打零工（{start:%H:%M}[–—-]{end:%H:%M}）",text)
                and not re.search("中断|取消|未完成",text)):
            return "done"
    header = HEADER.match(raw)
    stamp = clock_at(header[2],now) if header else None
    if (stamp and attempted < stamp.timestamp() <= now and stamp.date()==start.date()
            and not view.running and row.get("remaining") and remaining(raw)==row["remaining"]):
        return "idle"
    return ""


def commitments(place, now, state, plans, meetings, feasts):
    """Use the appointment opening and only the journey attached to that plan."""
    slots = [(due,0 if site==place else None) for due,site in meetings if due>=now-600]
    slots.extend((due,None) for due in feasts)
    slots.extend((due,None) for due in (state.get("heartbeat") or {}).get("p0",{}).values() if due is not None)
    for plan in plans:
        if plan.get("event") is not None or plan["until"]<=now:
            continue
        # 'due' may be a randomly selected reminder well inside the window.
        start = plan["opened"]
        memo = (state.get("dinner_preparation") or {}).get(plan["id"],{})
        travel = None
        if memo.get("opened")==start and memo.get("created")==plan["created"]:
            travel = memo.get("travel")
        slots.append((start,travel))
    return sorted(slots,key=lambda pair:pair[0])


def conflict(raw, place, now, state, plans, meetings, feasts):
    """Only defer the automatic start. Never edit the fish's plans or choose a ride."""
    end = now+60*shift_minutes(raw)
    def clock(at):
        return datetime.fromtimestamp(at,SHANGHAI).strftime("%m-%d %H:%M")
    # Without a verified journey use the same preparation window as meeting reminders.
    # It is a reason to ask the fish to check, not a claim about actual travel time.
    for due,travel in commitments(place,now,state,plans,meetings,feasts):
        if end >= due:
            return f"现在开班预计到 {clock(end)}，已有 {clock(due)} 的安排。"
        if travel is None and end+45*60>=due:
            return f"预计下班到 {clock(due)} 的安排之间只剩 {int((due-end)//60)} 分钟，路程还没核实。"
        if type(travel) is int and end+travel*60>=due:
            return f"预计下班再加原估的 {travel} 分钟路程，可能赶不上 {clock(due)} 的安排。"
    return ""


_CLOCK = r"(?:[01]\d|2[0-3]):[0-5]\d"
_SPAN = rf"({_CLOCK})[–—\-~至]({_CLOCK})"
_PAY = re.compile(r"^下班了：在([^，。#<>\n]{1,40}?)打零工（"+_SPAN+
                  r"），处理了\s*\d+\s*件活、没顾上\s*\d+\s*件，拿到\s*(\d{1,8})\s*贝工钱"
                  r"(?:（[^（）\n]{1,60}）)?(?:，另外拿了\s*(\d{1,8})\s*贝小费)?"
                  r"(?:，(?:现在有|还剩)\s*\d+\s*贝)?[。.]?$")
_STAMP = re.compile(rf"(?:(今天|昨天|前天|大前天|(?:\d{{4}}-)?\d{{2}}-\d{{2}})\s+)?({_CLOCK})\s+(下班了：在.+)")


class ShiftEarnings:
    """Keep only verified settlement facts in the existing scoped action database."""
    def __init__(self):
        self.shifts = {}
        self.path = self.day = None
        self.scope = ""
        self.cutoff = 0
        self.changed = set()

    def bind(self, path, binding, epoch, cutoff):
        self.path, self.scope, self.epoch = path, signature(binding), epoch
        self.cutoff = cutoff

    def sync(self, now):
        # Keep today and the previous 30 local dates, like the existing shop receipts.
        today = datetime.fromtimestamp(now,SHANGHAI).replace(hour=0,minute=0,second=0,microsecond=0)
        if self.day==today and not self.changed:
            return
        since = max((today-timedelta(days=30)).timestamp(),int(self.cutoff)+1)
        self.shifts = {k:v for k,v in self.shifts.items() if since<=k[1]<=now}
        self.changed.intersection_update(self.shifts)
        if self.path is None or not self.changed and not self.path.is_file():
            self.day = today
            self.changed.clear()
            return
        try:
            self.path.parent.mkdir(parents=True,exist_ok=True)
            with closing(_connect_db(self.path,timeout=.1)) as db, db:
                if not self.changed and not db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='shift_samples'").fetchone():
                    self.day = today
                    return
                db.execute("CREATE TABLE IF NOT EXISTS shift_samples(scope TEXT, epoch INTEGER, site TEXT, "
                           "ended INTEGER, minutes INTEGER, wage INTEGER, tip INTEGER, "
                           "PRIMARY KEY(scope,epoch,site,ended,minutes))")
                db.execute("DELETE FROM shift_samples WHERE scope=? AND (epoch<? OR ended<?)",
                           (self.scope,self.epoch,since))
                # One batch per native result. A conflicting copy leaves a durable exclusion.
                db.executemany("INSERT INTO shift_samples VALUES(?,?,?,?,?,?,?) "
                               "ON CONFLICT(scope,epoch,site,ended,minutes) DO UPDATE SET wage=NULL,tip=NULL "
                               "WHERE wage IS NOT excluded.wage OR tip IS NOT excluded.tip",
                               ((self.scope,self.epoch,*key,*(self.shifts[key] or (None,None))) for key in self.changed))
                rows = db.execute("SELECT site,ended,minutes,wage,tip FROM shift_samples "
                                  "WHERE scope=? AND epoch=? AND ended BETWEEN ? AND ?",
                                  (self.scope,self.epoch,since,now)).fetchall()
            self.shifts = {(site,end,minutes):(wage,tip) if type(wage) is int and type(tip) is int
                           and 0<=wage<10**8 and 0<=tip<10**8 else None
                           for site,end,minutes,wage,tip in rows
                           if type(end) is int and end%60==0 and type(minutes) is int and 0<minutes<1440}
            self.day = today
            self.changed.clear()
        except (OSError,sqlite3.Error) as error:
            logger.info("Shift samples unavailable (%s)",type(error).__name__)

    def record(self, text, at):
        match = _PAY.fullmatch(text)
        if (not match or match[3]!=at.strftime("%H:%M") or match[2]==match[3]
                or re.search(r"未到账|未发放|失败|取消|中断",text)):
            return
        # Use the settlement day even when the shift began on the preceding date.
        end = int(at.replace(second=0,microsecond=0).timestamp())
        start = int(match[2][:2])*60+int(match[2][3:])
        key = (signature(self.scope,match[1]),end,(at.hour*60+at.minute-start)%1440)
        money = (int(match[4]),int(match[5] or 0))
        if key not in self.shifts or self.shifts[key] not in (None,money):
            self.shifts[key] = None if key in self.shifts else money
            self.changed.add(key)

    def signals(self, rows, now):
        for row in rows:
            if (isinstance(row,dict) and row.get("kind")=="done" and type(row.get("t")) is int
                    and isinstance(row.get("text"),str) and 0<=now-row["t"]/1000<=86400):
                self.record(row["text"],datetime.fromtimestamp(row["t"]/1000,SHANGHAI))
        self.sync(now)

    def history(self, args, raw, now):
        if set(args)-{"date","query","limit","before"} or not raw or "下班了：在" not in raw:
            return False
        today = datetime.fromtimestamp(now,SHANGHAI).date()
        # Relative labels belong to the world response, which can arrive after midnight.
        # A stale clock across the date boundary cannot date a relative row.
        footer = FOOTER.fullmatch(raw.rstrip().rsplit("\n",1)[-1])
        issued = clock_at(footer[1],now) if footer else None
        if issued and issued.date()!=today:
            today = issued.date() if -5<=now-issued.timestamp()<=95 else None
        days = {word:today-timedelta(days=i) for i,word in enumerate(("今天","昨天","前天","大前天"))} if today else {}
        requested = args.get("date")
        try:
            day_filter = (days.get(requested) or date.fromisoformat(requested)) if requested else None
        except (ValueError,TypeError):
            return False
        matched = False
        for line in raw.splitlines():
            stamp = _STAMP.fullmatch(line)
            if not stamp:
                continue
            try:
                label = stamp[1]
                if label and re.fullmatch(r"\d\d-\d\d",label):
                    # A month/day is only unambiguous with the requested calendar day.
                    if not day_filter or day_filter.strftime("%m-%d")!=label:
                        continue
                    day = day_filter
                else:
                    day = (days.get(label) or date.fromisoformat(label)) if label else day_filter
                if not day or day_filter and day!=day_filter:
                    continue
            except (ValueError,TypeError):
                continue
            end = datetime.fromisoformat(day.isoformat()+"T"+stamp[2]).replace(tzinfo=SHANGHAI)
            if end.timestamp()<=now:
                self.record(stamp[3],end)
                matched = True
        self.sync(now)
        return matched

    def timeline(self, raw, now):
        # Called only after the native overview passed the freshness check.
        header = HEADER.match(raw)
        issued = clock_at(header[2],now) if header else None
        until = min(now,issued.timestamp()) if issued else now
        section = raw.partition("\n上次看过之后：\n")[2]
        for line in section.splitlines():
            if not re.match(r"^\d\d:\d\d\s+",line):
                break
            if (stamp:=_STAMP.fullmatch(line)) and (at:=clock_at(stamp[2],until)) and at.timestamp()<=until:
                self.record(stamp[3],at)
        self.sync(now)

    def samples(self, shop):
        # Two hours of work are not comparable with a half-hour shift at the same shop.
        groups = {}
        site = signature(self.scope,shop)
        for (name,_,minutes),money in self.shifts.items():
            if site!=name or money is None:
                continue
            groups.setdefault(minutes,[]).append(sum(money))
        return groups


_SITE = re.compile(r"^·\s*([\w·（）() -]{1,48}?)\s+([a-z0-9][a-z0-9-]{0,48})（(.+)$")
_WAGE = re.compile(r"(?<![\d.])(\d{1,6})\s*贝一班(?:（"+_SPAN+r"）)?")
_LENGTH = re.compile(r"(?:每班|一班)\s*([1-9]\d{0,2})\s*分钟")
_RIDE = re.compile(r"(?:^|[） ，,。；;、])(?:乘|坐)?(步行|骑车|骑自行车|骑电动车|电动车|公交|地铁|打车)"
                   r"\s*(\d{1,3})\s*分钟(?:[，, ]*(?:车费\s*)?(?:(\d{1,5})\s*贝|(免费)))?")


@dataclass(frozen=True)
class Job:
    shop: str
    code: str
    price: int | None
    minutes: int | None
    hours: tuple
    routes: tuple
    unavailable: str = ""


def job(shop, code, text, here, *, vacancy=None):
    wages = list(_WAGE.finditer(text))
    if len(wages)>1:
        return None
    wage = wages[0] if wages else None
    if code and not (re.search(r"(?:^|[· ，,；;）])打零工\s*$",text[:wage.start()]) if wage
                     else re.search(r"(?:^|[· ，,；;）])打零工(?:[· ，,；;）]|$)",text)):
        return None
    length = _LENGTH.search(text)
    hours = (wage[2],wage[3]) if wage and wage[2] else ()
    routes = (("在店",0,0),) if here else tuple(
        (m[1],int(m[2]),int(m[3]) if m[3] else 0 if m[4] else None) for m in _RIDE.finditer(text))
    status = ""
    if here:
        if remaining(text)==0:
            status = "今天可上班次数已用完"
        elif vacancy and vacancy[0]<=vacancy[1]:
            status = "当前满员，开班时间待核实"
    return Job(shop,code,int(wage[1]) if wage else None,int(length[1]) if length else None,hours,routes,status)


def search_jobs(raw, origin, now):
    """Each original world_find block has its own native clock and departure point."""
    rows = []
    for line in raw.splitlines():
        if line.startswith("【检索词 "):
            rows.clear()
        elif footer:=FOOTER.fullmatch(line):
            at = clock_at(footer[1],now)
            if (at and -5<=now-at.timestamp()<=95
                    and footer[2].partition(" · ")[0]=="在"+origin):
                yield from rows
            rows.clear()
        elif "打零工" in line and (site:=_SITE.fullmatch(line)):
            offer = job(site[1],site[2],site[3],site[1]==origin)
            if offer:
                rows.append(offer)


def route_note(offer, route, duration, slots, now):
    mode, minutes, fare = route
    arrival = datetime.fromtimestamp(now+60*(minutes or 0),SHANGHAI)
    finish = arrival+timedelta(minutes=duration)
    parts = ["已在店内" if mode=="在店" else f"{mode}{minutes}分" if minutes is not None else "路程未知"]
    if fare is None:
        parts.append("去程费用未知")
    else:
        parts.append(f"去程{fare}贝")
        if offer.price is not None:
            parts.append(f"报价扣去程{offer.price-fare}贝")
    if minutes is not None:
        if offer.hours:
            start,close = offer.hours
            clock = arrival.strftime("%H:%M")
            if (start<close and not start<=clock<close) or (start>close and close<=clock<start):
                return "，".join([*parts,f"预计{clock}到店不在招工时段"])
        if fare is not None and offer.price is not None:
            parts.append(f"按报价扣去程折合{(offer.price-fare)*60/(duration+minutes):.1f}贝/小时")
        parts.append(f"共{minutes+duration}分，预计{finish:%m-%d %H:%M}下班")
    else:
        parts.append("到店和下班时间未知")
    for due, travel in slots:
        when = datetime.fromtimestamp(due,SHANGHAI).strftime("%m-%d %H:%M")
        if finish.timestamp()>=due:
            parts.append(f"与{when}安排冲突")
            break
        if travel and finish.timestamp()+travel*60>=due:
            parts.append(f"再留{travel}分路程可能赶不上{when}安排")
            break
    else:
        if slots:
            due,travel = slots[0]
            when = datetime.fromtimestamp(due,SHANGHAI).strftime("%m-%d %H:%M")
            if minutes is None:
                parts.append(f"能否赶上{when}安排待核实")
            else:
                margin = round((due-finish.timestamp())/60)
                onward = "赴约路程未知" if travel is None else f"赴约预计{travel}分" if travel else "同地"
                parts.append(f"距{when}安排约{margin}分，{onward}")
    return "，".join(parts)


def compare(offers, earnings, now, schedule):
    """Keep alternatives in the world's order. Never extrapolate pay or assume a free ride."""
    earnings.sync(now)
    notes = []
    for offer in offers:
        slots = commitments(offer.shop,now,*schedule)
        pay = f"现报{offer.price}贝/班" if offer.price is not None else "报价未知"
        groups = earnings.samples(offer.shop)
        duration = offer.minutes or (next(iter(groups)) if len(groups)==1 else 60)
        if offer.minutes:
            span = f"每班{duration}分"
        elif len(groups)==1:
            span = f"按同店历史每班{duration}分估算"
        else:
            span = "按每班60分估算"
        if offer.hours:
            span += "，招工"+"–".join(offer.hours)
        sample = "、".join(f"{length}分同店已见{len(paid)}班实收合计{sum(paid)}贝，均{sum(paid)/len(paid):.2f}".rstrip("0").rstrip(".")
                          +"贝/班（含小费）" for length,paid in sorted(groups.items())) or "实收未知"
        paths = [offer.unavailable] if offer.unavailable else [
            route_note(offer,route,duration,slots,now) for route in offer.routes or (("",None,None),)]
        notes.append("，".join((offer.shop,pay,span,sample))+"。"+"。".join(paths))
    if notes:
        return "选工试算（按现在出发、到店即开，未计返程。近31天已见实收仅供参考，现报不代表到账）\n"+"\n".join(notes)
    return ""


def signature(*parts):
    return sha256(repr(parts).encode()).hexdigest()


def progress(lines, now):
    for line in lines:
        match=PROGRESS.match(line)
        if match and (end:=clock_at(match[2],now)):
            return signature(match[1],end.isoformat()), int(match[3])+int(match[4])
    return "", -1


@dataclass(frozen=True)
class WorkView:
    shift: str
    step: int
    offer: str
    due: float = 0
    choices: frozenset = frozenset()

    @classmethod
    def from_now(cls, raw, now):
        lines=raw.splitlines()
        shift,step=progress(lines[:12],now)
        for i,line in enumerate(lines):
            if not OFFER_HEADING.match(line) or EMPTY_OFFER.fullmatch(line):
                continue
            # Prefer the world's own shift and progress counter. The displayed
            # alternatives and their numbering can be identical for successive jobs.
            block=[line]
            for detail in lines[i+1:]:
                if not detail.strip() or (not detail.startswith((" ","· ")) and "task-" not in detail):
                    break
                block.append(detail)
            choices=frozenset(re.findall(r"\btask-[1-9]\d*\b","\n".join(block)))
            if shift or choices:
                due=OFFER_DUE.match(line)
                end=clock_at(due[1],now) if due else None
                return cls(shift,step,signature(shift,step) if shift else signature(*block),
                           end.timestamp() if end else 0,choices)
        return cls(shift,step,"")

    def still_open(self, current, action, now):
        """Only a second reading of this exact, unexpired menu can allow redelivery."""
        return bool(self.shift and self.offer and self.offer==current.offer and
                    self.due==current.due and now<self.due and action in self.choices
                    and self.choices==current.choices)


def notification(event):
    if event.get_extra("fishworld_wake_id"):
        return next((r["id"] for r in reversed(event.get_extra("fishworld_mood_events",[]) or [])
                     if isinstance(r,dict) and r.get("kind")=="work" and isinstance(r.get("id"),str)),"")
    return ""


class ShiftWork:
    def __init__(self, path, scope):
        self.path,self.scope=path,scope
        self.earnings=ShiftEarnings()
        self.last=None
        if path.is_file():
            try:
                with closing(_connect_db(path,timeout=1)) as db:
                    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='shift_answers'").fetchone():
                        self.last=db.execute("SELECT notice,offer,shift,step FROM shift_answers WHERE scope=?",(scope,)).fetchone()
            except sqlite3.Error as error:
                logger.info("Shift receipt unavailable (%s)",type(error).__name__)

    def answered(self, turn, notice, view, *, fresh=True):
        if self.last is None:
            return False
        previous,offer,shift,step=self.last
        if view and view.offer:
            if shift and view.shift==shift and 0 <= view.step < step:
                return True
            if view.offer == offer and (view.shift or not (notice and previous and notice!=previous)):
                return True
            if fresh and (offer or (shift and view.shift)):
                return False
        if notice and previous and notice!=previous:
            return False
        return bool(turn.get("answered_work") is self.last or (notice and notice==previous)
                    or (fresh and view and shift and view.shift==shift and not view.offer and not notice))

    def confirm(self, turn, notice, view, text, now):
        lines=text.strip().splitlines()
        if not lines or not lines[0].startswith(("好的，","好的。")):
            return
        footer=FOOTER.fullmatch(lines[-1])
        shift,step=progress(footer[2].split(" · "),now) if footer else ("",-1)
        self.last=(notice,view.offer if view else "",shift,step)
        turn["answered_work"]=self.last
        if not any(self.last[:3]):
            return
        try:
            self.path.parent.mkdir(parents=True,exist_ok=True)
            with closing(_connect_db(self.path,timeout=1)) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS shift_answers(scope TEXT PRIMARY KEY,notice TEXT,offer TEXT,shift TEXT,step INTEGER)")
                db.execute("INSERT OR REPLACE INTO shift_answers VALUES(?,?,?,?,?)",(self.scope,*self.last))
        except (OSError,sqlite3.Error) as error:
            logger.warning("Shift receipt could not be saved (%s)",type(error).__name__)
