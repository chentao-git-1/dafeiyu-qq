"""Opt-in reaction animation. Preserve the original asset; draw a new loop in memory."""
import io
import math
from PIL import Image, ImageDraw

PREFIX="动态_"


def spark(d,x,y,r,color):
    points=[]
    for i in range(8):
        angle=i*math.pi/4
        size=r if i%2==0 else r*.3
        points.append((round(x+math.sin(angle)*size),round(y-math.cos(angle)*size)))
    d.polygon(points,fill=color)


def heart(d,x,y,r):
    pts=[]
    for j in range(40):
        a=math.pi*j/20
        pts.append((x+r*math.sin(a)**3,y-r*(13*math.cos(a)-5*math.cos(2*a)-2*math.cos(3*a)-math.cos(4*a))/16))
    d.polygon(pts,"#fc7189")
    d.ellipse((x-r*.5,y-r*.45,x-r*.28,y-r*.22),fill="#ffdfdf")


def motion(title,raw):
    # Title and the original gallery determine the complete animation so an
    # explicit resend can still verify its exact bytes after a server restart.
    src=Image.open(io.BytesIO(raw)).convert("RGBA")
    src.thumbnail((213,213),Image.Resampling.LANCZOS)
    w=240
    love=title in ("比心","抱抱","抱小鲸","手指心","捧心","抱鲸入怀","送花","张手抱","害羞")
    sleepy=title in ("晚安","睡觉","睡着","哈欠","犯困","趴枕头","躲被窝","趴桌")
    water=title in ("等鱼","晒鱼","空钩","水花","扑水","大鱼","打伞","大哭","眼泪汪汪")
    frames=[]
    n=14
    for i in range(n):
        phase=i/n
        t=2*math.pi*phase
        stage=Image.new("RGBA",(w,w),(255,255,255,0))
        leap=(1-math.cos(t))*.5 if sleepy else max(0,math.sin(t))**2
        y=round(17-leap*(4 if sleepy else 11))
        stage.alpha_composite(src,((w-src.width)//2,y+(209-src.height)//2))
        d=ImageDraw.Draw(stage)
        for j in range(6):
            p=(phase+j*.29)%1
            a=p*2*math.pi
            x=21+10*math.sin(a+j)+6*(j%3) if j%2 else 212+10*math.cos(a+j)
            py=198-161*p
            r=max(1,round((7+j%4)*math.sin(p*math.pi)))
            if love:
                heart(d,x,py,r)
            elif water:
                d.ellipse((x-r,py-r,x+r,py+r),fill="#b9eaf9",outline="#389ed2",width=2)
                d.ellipse((x-r*.6,py-r*.7,x-r*.02,py-r*.14),fill="white")
            elif sleepy and j%2:
                d.line([(x-r,py-r),(x+r,py-r),(x-r,py+r),(x+r,py+r)],fill="#778cc4",width=3,joint="curve")
            else:
                spark(d,x,py,r,("#ffd45e","#fa9864","#6ed3e0","#77adf3")[j%4])
        # Keep one dedicated transparent palette entry; disposal avoids ghosting.
        pal=stage.convert("RGB").quantize(191,method=Image.Quantize.FASTOCTREE,dither=Image.Dither.NONE)
        pal.paste(255,mask=stage.getchannel("A").point(lambda alpha:255 if alpha<100 else 0))
        pal.info["transparency"]=255
        frames.append(pal)
    out=io.BytesIO()
    frames[0].save(out,format="GIF",save_all=True,append_images=frames[1:],loop=0,duration=90,
                   disposal=2,optimize=False,transparency=255)
    return out.getvalue()
