"""An optional, authored QQ attachment, prepared off the private reply path."""
import asyncio
import contextvars
import io
import logging
import math
from pathlib import Path
import re
import time

from dafeiyu.initiative.stickers import TRANSPORT
from dafeiyu.life.personal import OWNER, ORIGIN, clean, key, local
from dafeiyu.runtime.share_receipts import rejected

LOG=logging.getLogger(__name__)
PAPER=Path(__file__).resolve().parent/"paper"
COLORS={"sea":("#d9eeef","#528fa4","#243f58","#fb9368"),
        "moon":("#253450","#819ab8","#243d58","#f0b45a"),
        "flower":("#f6e2dc","#bd6882","#443049","#e37854")}


def valid(gift):
    if not isinstance(gift,dict) or set(gift)-{"kind","title","body","motif"}:return
    kind=gift.get("kind")
    if kind not in ("letter","postcard","sketch"):return
    title,body=clean(gift.get("title"),22),clean(gift.get("body"),108)
    if not title or not body or re.search(r"收货|下单|付款|支付|转账|银行卡|外卖订单|发红包|绑定|已替你|验证码|QQ号|口令",title+body):return
    motif=gift.get("motif")
    return dict(kind=kind,title=title,body=body,motif=motif if motif in ("moon","flower","sea")else"sea")


def picture(gift,at):
    from PIL import Image,ImageDraw,ImageFont
    note=valid(gift)
    if not note:raise ValueError("incomplete note")
    kind=note["kind"]
    background,mid,ink,accent=COLORS[note["motif"]]
    paper="#fffaf0"
    W,H=1080,1420 if kind=="letter" else 1300
    im=Image.new("RGB",(W,H),paper)
    draw=ImageDraw.Draw(im)
    handwriting=str(PAPER/"MaShanZheng-Regular.ttf")
    def script(size):return ImageFont.truetype(handwriting,size)
    def curve(points,fill,width):
        draw.line(points,fill=fill,width=width,joint="curve")
    band=270 if kind=="letter" else 348
    draw.rectangle((0,0,W,band),fill=background)
    if note["motif"]=="flower":
        for n in range(8):
            x=90+132*n
            y=band*.43+int(44*math.sin(n*4))
            r=37+9*(n%3)
            curve([(x+int(17*math.sin(t/55)),y+t) for t in range(int(band-y)+1)],"#527d72",5)
            draw.ellipse((x-42,y+73,x,y+113),fill="#649382")
            for j in range(6):
                a=j*math.pi/3+n
                u=x+.59*r*math.cos(a);v=y+.59*r*math.sin(a)
                draw.ellipse((u-r*.45,v-r*.45,u+r*.45,v+r*.45),fill=mid if n%2 else paper)
            draw.ellipse((x-13,y-13,x+13,y+13),fill=accent)
    else:
        draw.ellipse((690,36,869,215),fill=accent)
        if note["motif"]=="moon":
            draw.ellipse((652,14,820,169),fill=background)
            for i in range(26):
                x=40+((i*347)%984);y=25+((i*113)%115)
                if not 630<x<900:draw.ellipse((x,y,x+5,y+5),fill=paper)
        for n,col in enumerate((mid,ink,mid)):
            offset=band-113+44*n
            points=[(x,offset+18*math.sin(x/94+n*2))for x in range(-4,W+6,4)]
            draw.polygon([*points,(W,band),(0,band)],fill=col)
        for j in range(3):
            x=160+j*98;y=74+(j%2)*32
            curve([(x-24,y-10),(x,y+4),(x+24,y-10)],paper if note["motif"]=="moon"else ink,5)
        # An origami letter-boat on the water.
        y=band-87
        draw.polygon([(352,y),(522,y),(486,y+36),(392,y+36)],fill=paper)
        draw.polygon([(386,y-4),(447,y-84),(447,y-4)],fill=paper)
        draw.polygon([(453,y-63),(509,y-4),(453,y-4)],fill=accent)
    if kind=="sketch":
        # A folded paper fish with its own tiny ink trail, drawn on the margin.
        for n in range(3):
            x,y=128+n*38,H-225-n*15
            draw.ellipse((x-7,y-7,x+7,y+7),outline=mid,width=3)
        draw.polygon([(239,H-246),(312,H-205),(239,H-166)],fill=accent)
        draw.polygon([(274,H-205),(353,H-258),(430,H-205),(353,H-153)],fill=mid)
        draw.polygon([(274,H-205),(353,H-258),(353,H-205)],fill=ink)
        draw.ellipse((385,H-221,397,H-209),fill=paper)
    elif kind=="postcard":
        draw.rounded_rectangle((95,H-267,232,H-170),radius=7,outline=mid,width=4)
        curve([(96,H-261),(163,H-202),(230,H-261)],mid,4)
        draw.ellipse((198,H-220,261,H-157),outline=accent,width=4)
    draw.text((74,band+47),note["title"],font=script(min(65,922//max(1,len(note["title"])))),fill=ink)
    draw.line((75,band+148,W-75,band+148),fill=mid,width=2)
    y=band+195
    size=43 if kind=="letter"else 40
    font=script(size)
    line=""
    lines=[]
    for c in note["body"]:
        if line and draw.textlength(line+c,font=font)>913:
            lines.append(line)
            line=""
        line+=c
    if line:lines.append(line)
    for i,line in enumerate(lines):
        draw.text((83+(i%3)*3,y),line,font=font,fill=ink)
        if kind=="letter":draw.line((80,y+64,W-80,y+64),fill="#ddded4",width=2)
        y+=85
    draw.text((W-313,H-233),"陈听澜",fill=ink,font=script(56))
    draw.text((80,H-130),local(at).strftime("%Y . %m . %d"),fill=mid,font=script(31))
    draw.rounded_rectangle((W-135,H-218,W-73,H-157),radius=9,fill=accent)
    draw.text((W-127,H-213),"澜",fill=paper,font=script(46))
    draw.line((77,H-63,W-77,H-63),fill=mid,width=2)
    blob=io.BytesIO()
    im.save(blob,format="PNG",compress_level=4)
    return blob.getvalue()


def offer(plugin,book,ctx):
    note=valid(ctx.get("gift"))
    if not note:return False
    stamp=time.time()
    epoch=ctx.get("epoch")
    ref="card-"+key(ctx["source"])
    async def send():
        from astrbot.api.event import MessageChain
        from astrbot.core.message.components import Image
        status={"target":OWNER,"mid":None}
        if epoch is None or not await asyncio.to_thread(book.reserve_card,ref,stamp,epoch):return
        outcome="not_sent"
        try:
            blob=await asyncio.to_thread(picture,note,stamp)
            if (not book.ready or plugin.current_dialogue() is not plugin
                    or epoch!=await asyncio.to_thread(book.epoch)):return
            origin=plugin.context.get_config(ORIGIN)["platform_settings"]
            if ORIGIN not in {str(x)for x in origin.get("id_whitelist",[])}:return
            mark=TRANSPORT.set(status)
            outcome="unconfirmed"
            try:
                result=await asyncio.wait_for(plugin.context.send_message(ORIGIN,MessageChain(chain=[Image.fromBytes(blob)])),25)
                if rejected(result):outcome="not_sent"
            finally:TRANSPORT.reset(mark)
        except Exception as error:
            LOG.warning("[keepsake] error=%s",type(error).__name__)
        finally:
            if status.get("mid"):outcome="delivered"
            elif status.get("rejected"):outcome="not_sent"
            await asyncio.to_thread(book.card_receipt,ref,ctx["source"],stamp,epoch,outcome,note)
            LOG.info("[keepsake] outcome=%s",outcome)
    task=asyncio.create_task(send(),context=contextvars.Context())
    plugin.personal_tasks.add(task)
    task.add_done_callback(plugin.personal_tasks.discard)
    return True
