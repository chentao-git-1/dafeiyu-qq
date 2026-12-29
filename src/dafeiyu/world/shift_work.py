"""A numbered work choice answers one FishWorld incident. The numbers are reused."""
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import re
import sqlite3

import logging
logger = logging.getLogger(__name__)
from dafeiyu.world.current_activity import FOOTER, clock_at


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


def can_start(raw, view, place):
    if view.place != place or view.running:
        return False
    for line in raw.splitlines():
        if line.startswith("身体：") and re.search(r"很累|困了|很困|筋疲力尽|不舒服|生病",line):
            return False
    offer = next((line for line in raw.splitlines() if line.startswith("打零工（world_do 填 work 上一班）：")), "")
    capacity = re.search(r"同一时间招\s*(\d+)\s*个，现在\s*(\d+)\s*个在上班",offer)
    quota = re.search(r"今天还能上\s*(\d+)\s*班",offer)
    return bool(capacity and int(capacity[1])>int(capacity[2]) and quota and int(quota[1])>0)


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
        self.last=None
        if path.is_file():
            try:
                with closing(sqlite3.connect(path,timeout=1)) as db:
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
            with closing(sqlite3.connect(self.path,timeout=1)) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS shift_answers(scope TEXT PRIMARY KEY,notice TEXT,offer TEXT,shift TEXT,step INTEGER)")
                db.execute("INSERT OR REPLACE INTO shift_answers VALUES(?,?,?,?,?)",(self.scope,*self.last))
        except (OSError,sqlite3.Error) as error:
            logger.warning("Shift receipt could not be saved (%s)",type(error).__name__)
