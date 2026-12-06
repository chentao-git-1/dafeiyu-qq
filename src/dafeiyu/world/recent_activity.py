"""Carry a confirmed, finished step into the next decision in the same situation."""
from contextlib import closing
from dataclasses import astuple, dataclass, replace
from datetime import datetime
from hashlib import sha256
import re
import sqlite3

import logging
logger = logging.getLogger(__name__)
from dafeiyu.world.current_activity import DEADLINE, FOOTER, clock_at
from dafeiyu.world.observation import SHANGHAI


WASH_WINDOW = 30 * 60


@dataclass(frozen=True)
class Step:
    action: str
    label: str
    place: str
    start: float
    due: float
    finished: float = 0
    repeated: str = ""

    def in_place(self, place):
        # The wash receipt names the home; the overview can name a specific room.
        return self.place == place or self.action == "wash-up" and at_home(self.place) and at_home(place)


def local_day(at):
    return datetime.fromtimestamp(at,SHANGHAI).date()


def at_home(place):
    return place.partition(" · ")[0] == "家"


def done_text(label,text):
    return (text in (label+"结束了",label+"完成了") or
            text.startswith((label+"：",label+":")) and not re.search(r"没(?:能|有|做|洗|吃)?完|提前结束|中断|取消",text))


def genuine_signals(event):
    native=str(getattr(getattr(event,"message_obj",None),"message_id","")).startswith("fishworld_")
    if (not native or not event.get_extra("fishworld_wake_id") or event.get_extra("fishworld_manual_test")
            or event.get_extra("fishworld_manual_wake")):
        return ()
    return event.get_extra("fishworld_completion_signals",()) or ()


def repeat_source(event,step):
    """A changed plan or a new conversation is a new occasion. A timer alone isn't."""
    due,_=event.get_extra("fishworld_plan_reminders",([],[]))
    sources=[str(p["id"]) for p in due if isinstance(p,dict) and p.get("id")]
    for row in event.get_extra("fishworld_peer_notifications",[]) or []:
        if isinstance(row,dict) and row.get("id"):sources.append(str(row["id"]))
    for row in genuine_signals(event):
        if (isinstance(row,dict) and row.get("kind") in ("talk","note","message","invite")
                and type(row.get("t")) is int and row["t"]>=step.finished*1000):
            sources.append(str((row["kind"],row["t"],row.get("text",""))))
    return sha256(repr(sorted(set(sources))).encode()).hexdigest()[:24] if sources else "own"


class RecentActivity:
    def __init__(self,path,scope):
        self.path,self.scope,self.step=path,scope,None
        if path.is_file():
            try:
                with closing(sqlite3.connect(path,timeout=1)) as db:
                    if db.execute("SELECT 1 FROM sqlite_master WHERE name='recent_step' AND type='table'").fetchone():
                        row=db.execute("SELECT action,label,place,start,due,finished,repeated FROM recent_step WHERE scope=?",(scope,)).fetchone()
                        self.step=Step(*row) if row else None
            except sqlite3.Error as exc:
                logger.warning("Recent FishWorld step unavailable (%s)",type(exc).__name__)

    def save(self,step):
        if self.step==step:return
        self.step=step
        try:
            self.path.parent.mkdir(parents=True,exist_ok=True)
            with closing(sqlite3.connect(self.path,timeout=2)) as db,db:
                db.execute("CREATE TABLE IF NOT EXISTS recent_step(scope TEXT PRIMARY KEY,action TEXT,label TEXT,place TEXT,"
                           "start REAL,due REAL,finished REAL,repeated TEXT)")
                if step:
                    db.execute("INSERT OR REPLACE INTO recent_step VALUES(?,?,?,?,?,?,?,?)",(self.scope,*astuple(step)))
                else:
                    db.execute("DELETE FROM recent_step WHERE scope=?",(self.scope,))
        except (OSError,sqlite3.Error) as exc:
            logger.warning("Recent FishWorld step could not be saved (%s)",type(exc).__name__)

    def started(self,action,raw,menu_label,now,repeat="",track=True):
        lines=raw.strip().splitlines()
        if lines[:1] == ["你醒了，起来了。"]:
            lines = lines[1:]
        footer=FOOTER.fullmatch(lines[-1]) if len(lines)>1 else None
        if not footer or not lines[0].startswith(("好的，","好的。")):return
        stamp=clock_at(footer[1],now)
        if not stamp or not -5<=now-stamp.timestamp()<=95:return
        place,*fields=footer[2].split(" · ")
        if not place.startswith("在"):return
        first=re.match(r"^好的[，。]\s*你(?:又)?开始([^，。；（]+)",lines[0])
        for field in fields:
            if not field.startswith(("在做：","同时：")):continue
            label=field.split("：",1)[1].partition("（")[0]
            if not (first and first[1]==label or menu_label==label and label in lines[0]):continue
            match=DEADLINE.search(field)
            end=clock_at(match[1],now) if match else None
            if not end or end<=stamp:continue
            if not track:
                if self.step and self.step.finished and not (
                        self.step.action=="wash-up" and action.startswith(("eat-","drink-","cook-"))):
                    self.save(None)
                return
            used=str(self.step.repeated).split() if repeat and self.step else []
            self.save(Step(action,label,place[1:],stamp.timestamp(),end.timestamp(),repeated=" ".join([*used,repeat]).strip()))
            break

    def signals(self,signals,now,view=None):
        for item in signals:
            if not isinstance(item,dict) or item.get("kind")!="done" or type(item.get("t")) is not int:continue
            at=item["t"]/1000
            if not 0<=now-at<=86400:continue
            text=str(item.get("text","")).strip().rstrip("。")
            step=self.step
            if step:
                if not step.finished and step.due<=at<step.due+60 and done_text(step.label,text):
                    self.save(replace(step,finished=at))
            elif view and view.fresh(now) and now-at<=5*60:
                # A completion just after a rollout can precede our first start receipt.
                matches=[(a,n) for a,n in view.menu.items() if done_text(n,text)]
                if len(matches)==1:
                    action,label=matches[0]
                    breakfast=(action=="wash-up" and at_home(view.place)
                               and all(name.startswith(("吃","喝")) for name in view.running))
                    if breakfast or now-at<=95 and not view.running:
                        self.save(Step(action,label,view.place,at,at,finished=at))

    def snapshot(self,raw,view,now):
        step=self.step
        if not step:return
        if not step.in_place(view.place):
            self.save(None)
            return
        if step.finished:
            if view.running and step.label not in view.running:
                # Starting breakfast or leaving a pot cooking can overlap with the
                # same morning routine. A new primary activity is a new occasion.
                if step.action=="wash-up":
                    primary=next((s[3:] for s in raw.splitlines()[1:12] if s.startswith("在做：")),"")
                    if not primary or primary.startswith(("吃","喝")):
                        return
                self.save(None)
            return
        in_timeline=False
        for line in raw.splitlines():
            if line=="上次看过之后：":
                in_timeline=True
                continue
            if not in_timeline:continue
            entry=re.fullmatch(r"(\d\d:\d\d)\s+(.+)",line)
            if not entry:
                in_timeline=False
                continue
            stamp=clock_at(entry[1],now)
            if stamp and stamp.timestamp()==step.due and stamp.timestamp()<=now and done_text(step.label,entry[2].strip().rstrip("。")):
                self.save(replace(step,finished=stamp.timestamp()))
                return

    def finished(self,now):
        s=self.step
        if s and s.action=="wash-up" and now-s.finished>WASH_WINDOW:
            return None
        return s if s and s.finished and 0<=now-s.finished and local_day(s.finished)==local_day(now) else None

    def summary(self,now):
        s=self.finished(now)
        if s:return {"动作":s.action,"刚办完":s.label,"地点":s.place,"完成时间":datetime.fromtimestamp(s.finished,SHANGHAI).strftime("%H:%M")}
