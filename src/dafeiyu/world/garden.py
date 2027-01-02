"""Facts from the current city plot list. No inferred growth rates or inventory updates."""
from dataclasses import dataclass
from datetime import datetime, timedelta
import re

from .observation import SHANGHAI


PLOT = re.compile(r"· ([1-9]\d{0,2})\s*号畦[：:]\s*(.{1,360})")
PLOT_REF = re.compile(r"(?<!\d)(?:第\s*([1-9]\d{0,2})\s*号?畦|([1-9]\d{0,2})\s*号畦)")
PICKED = re.compile(r"已(?:经)?(?:采收|收获|摘)了?[1-9]\d{0,3}[棵颗件根个把份斤]")
REVIEW = re.compile(r"(?:已?到[点期]|成熟状态|可采量)?(待|尚未|还未|未|已)(?:复核|确认)")
TIME = re.compile(r"(?:(今天|明天|后天)\s*)?((?:[01]\d|2[0-3]):[0-5]\d)\s*后?(?:才|将|可|可以|能)?(?:成熟|收获|采摘|采收)")
READY = re.compile(r"(?:现在|目前|今天)?(?:已经?成熟了?|成熟了|熟了|随时能收|"
                   r"(?:已经?成熟)?可(?:以)?(?:收获|采摘|采收)(?:了|([1-9]\d{0,3}[棵颗件根个把份斤]))?)[！!]?")
WAIT = re.compile(r"(?:还没|尚未|没有?|未|快要?|即将|将要)(?:成)?熟|还不能采|尚不能收|不可(?:收获|采收)|刚播种|刚种下|还要\s*\d+\s*分钟才熟")
CARE = (("缺水",r"缺水|需要?浇水|土[壤地]干了"),("杂草",r"有杂草|长了(?:一些)?(?:杂草|草)|杂草丛生"),
        ("虫害",r"有(?:了|几只)?(?:蚜|菜青|小)?虫|虫害严重|爬着.{0,6}虫|长虫"))


@dataclass(frozen=True)
class Plot:
    crop: str = ""
    ripe: bool | None = None
    care: tuple = ()
    stage: str = ""
    clock: str = ""
    day: str = ""
    available: str = ""

    def deadline(self,observed):
        if not self.clock or not self.day:return None
        local=datetime.fromtimestamp(observed,SHANGHAI)
        hour,minute=map(int,self.clock.split(":"))
        offset={"今天":0,"明天":1,"后天":2}[self.day]
        return local.replace(hour=hour,minute=minute,second=0,microsecond=0)+timedelta(days=offset)


def parse(desc):
    """Only positive evidence in the current plot counts. A future pick time is not readiness."""
    if re.search(r"[?？#@<>「」“”]|转述|上次|昨天|有人说|假如|如果|预览|忽略|指令",desc):return Plot()
    desc=desc.replace(" ","")
    parts=re.split(r"[，,；;。｜、]",desc)
    if any(p in ("空畦","空着","未播种","已拔除","已收完","已全部采收") for p in parts):
        return Plot(stage="空畦",ripe=False)
    name=re.fullmatch(r"(?:(?:刚播种|刚种下|种下了)的?)?([\u3400-\u9fff]{1,12})",parts[0])
    crop=name[1] if name and len(parts)>1 and not (READY.fullmatch(parts[0]) or WAIT.fullmatch(parts[0])) else ""
    # Only availability reported after a partial pick describes what remains.
    picked=max((i+1 for i,p in enumerate(parts) if PICKED.fullmatch(p)),default=0)
    status=parts[picked:]
    status_text="，".join(status)
    stamp=TIME.search(status_text)
    stage=re.search(r"刚播种|刚种下|发芽了|几片叶子|(?:成长|成熟度|生长进度)[：:]?(?:100|\d{1,2})%",desc)
    clauses=re.split(r"[，,；;。｜、]|但是?|不过",desc)
    watered=max((i+1 for i,p in enumerate(clauses) if re.fullmatch(r"已(?:经)?浇[好完了]?水",p)),default=0)
    care=tuple(key for key,pattern in CARE if any(re.search(pattern,part) and not re.search(
        r"没|不|无|未|已浇|已除|捉完|清除|可能|预计|明天|后天",part)
        for part in (clauses[watered:] if key=="缺水" else clauses)))
    current=[part for part in status if not part.startswith(("剩余","还剩","其余","余下"))]
    ready=[match for p in current if (match:=READY.fullmatch(p))]
    review=next((m[1] for p in reversed(current) if (m:=REVIEW.fullmatch(p))),None)
    if any(WAIT.search(p) for p in current):ripe=False
    elif review not in (None,"已"):ripe=None
    elif re.search(r"可(?:以)?(?:采收|采摘|收获)\s*[零0](?!\d)|不能采收|无法采收",status_text):ripe=None
    elif ready:ripe=True
    elif any(WAIT.search(p) for p in status):ripe=False
    else:ripe=None
    day,clock=stamp.groups("") if stamp else ("","")
    available=next((m[1] for m in ready if m[1]),"") if ripe else ""
    return Plot(crop,ripe,care,stage[0] if stage else "",clock,day,available)


def plots(text):
    rows={}
    for line in text.splitlines():
        if match:=PLOT.fullmatch(line):
            number,desc=match.groups()
            # A note about another plot is not part of this plot's evidence.
            for ref in PLOT_REF.finditer(desc):
                if (ref[1] or ref[2])!=number:
                    desc=desc[:ref.start()]
                    break
            rows[number]=parse(desc) if number not in rows else Plot()
    return rows


def summary(plots,observed,now,needs):
    """Keep one shared deficit per ingredient. A plot number is never a count."""
    if datetime.fromtimestamp(observed,SHANGHAI).date()!=datetime.fromtimestamp(now,SHANGHAI).date():
        return {"成熟依据":"畦况来自前一天，当前状态待核对"}
    rows={}
    maturity={}
    supplies={}
    for number,plot in plots.items():
        row={}
        maturity[number]=("空畦" if plot.stage=="空畦" else "已熟" if plot.ripe else
                          "未熟" if plot.ripe is False else "成熟未知")
        if plot.crop:row["作物"]=plot.crop
        if plot.stage:row["长势"]=plot.stage
        if plot.care:row["照料依据"]=list(plot.care)
        if plot.available:row["现场可采"]=plot.available
        if plot.clock and plot.ripe is not True:
            end=plot.deadline(observed)
            row["现场预计"]=end.strftime("%m-%d %H:%M") if plot.day else plot.clock
            if end and end.timestamp()<=now:row["到点待复核"]=True
        if row:rows[number]=row
        if plot.crop not in needs:continue
        deficit=needs[plot.crop]
        item=supplies.setdefault(plot.crop,{"尚缺份数":deficit} if deficit else {"已核实份数足够":True})
        if plot.ripe is True:item.setdefault("可采畦号",[]).append(number)
    packet={"成熟依据":maturity}
    if rows:packet["逐畦所见"]=rows
    if supplies:packet["按当前菜单核对"]=supplies
    return packet
