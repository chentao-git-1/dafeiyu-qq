"""Small keyword catalog and persisted per-conversation recent image selection."""
from contextlib import closing
from pathlib import Path
from dataclasses import replace
import hashlib
import json
import logging
import random
import re
import sqlite3
import time

from dafeiyu.initiative import stickers
from dafeiyu.runtime.outbound import BOT

LOG = logging.getLogger(__name__)

ALIASES={
 '摸头':['摸摸头','摸头','乖','安慰','辛苦了'], '加油':['加油','鼓励','能做到','努力'],
 '爱心':['喜欢','爱你','想你','爱心','亲近'], '礼物':['礼物','送你','惊喜'],
 '自我安慰':['安慰','难过','委屈'], '害羞':['害羞','脸红','不好意思','夸我'],
 '睡觉':['晚安','睡觉','休息','睡吧','好梦'], '小睡':['困了','午安','小睡','打盹'],
 '疲倦':['累了','疲倦','困了'], '庆祝':['庆祝','成功','恭喜','完成了','太棒了'],
 '点赞':['点赞','真棒','厉害','好棒','赞同'], '点头':['好呀','好的','同意','可以','明白'],
 '笑':['开心','好笑','哈哈','笑了'], '期待':['期待','等你','盼着'],
 '干杯':['干杯','庆祝','碰杯'], '喝':['喝水','饮料','口渴','喝点'],
 '吃':['吃饭','好吃','零食','吃点'], '西瓜':['西瓜','吃瓜','围观'],
 '蛋糕':['蛋糕','生日','甜点'], '馋':['馋','饿了','开饭'],
 '冒泡':['冒泡','来了','在呢','出来啦'], '打招呼':['你好','早安','见面','回来啦'],
 '到达':['到啦','来了','回来啦'], '思考':['思考','想想','研究','考虑'],
 '问号':['不懂','疑惑','什么意思','问号'], '哭':['难过','委屈','哭了','伤心'],
 '唱歌':['唱歌','听歌','音乐'], '吉他':['吉他','音乐','弹琴'],
 '打字':['打字','工作','写东西'], '记录':['记下来','记录','笔记'],
 '红包':['红包','过年','恭喜发财'], '刷卡':['付款','买单','花钱'],
 '紧张':['紧张','担心'], '害怕':['害怕','吓到'],
}

def tags_for_name(filename):
    title=Path(filename).stem.split('_',1)[-1]
    tags={title}
    for key,values in ALIASES.items():
        if key in title:tags.update(values); tags.add(key)
    return sorted(tags)

class KeywordMemePicker:
    def __init__(self,root):
        self.root=Path(root)
        self.root.mkdir(parents=True,exist_ok=True)
        self.db=self.root/'keyword_usage.db'
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute('CREATE TABLE IF NOT EXISTS recent_images (conversation TEXT,path TEXT,last_used REAL,PRIMARY KEY(conversation,path))')
        self.db.chmod(0o600)

    @staticmethod
    def _score(tags,response,query):
        score=0
        for tag in tags:
            if len(tag)<2:continue
            if re.search(r'(?:不要|不用|别|不想|不需要).{0,3}'+re.escape(tag),query):
                score-=100
            if tag in response:score+=6
            if tag in query:score+=2
        return score

    def choose(self,event,emotion,files,*,catalog=None):
        files=[Path(path) for path in files if Path(path).is_file()]
        if not files:raise ValueError('No available meme')
        query=str(getattr(event,'message_str','') or '')[-700:]
        response=str(event.get_extra('dafeiyu_meme_response','') or '')[-700:]
        conversation=str(event.unified_msg_origin)
        if catalog is None:
            catalog_path=self.root/'keyword_catalog.json'
            try:catalog=json.loads(catalog_path.read_text(encoding='utf-8')).get('images',{})
            except (OSError,ValueError):catalog={}
        def tags(path):
            relative='/'.join(path.parts[-3:])
            return catalog.get(relative,{}).get('tags') or tags_for_name(path.name)
        scored={str(path):self._score(tags(path),response,query) for path in files}
        best=max(scored.values())
        pool=[path for path in files if scored[str(path)]==best]
        now=time.time()
        with closing(sqlite3.connect(self.db,timeout=2)) as connection, connection:
            recent=dict(connection.execute('SELECT path,last_used FROM recent_images WHERE conversation=? ORDER BY last_used DESC LIMIT 5',(conversation,)).fetchall())
            fresh=[path for path in pool if str(path) not in recent]
            if fresh:chosen=random.choice(fresh)
            else:chosen=min(pool,key=lambda path:recent.get(str(path),0))
            connection.execute('INSERT OR REPLACE INTO recent_images(conversation,path,last_used) VALUES (?,?,?)',(conversation,str(chosen),now))
            connection.execute('DELETE FROM recent_images WHERE rowid NOT IN (SELECT rowid FROM recent_images ORDER BY last_used DESC LIMIT 2048)')
        return str(chosen)


class TinglanStickers:
    """QQ favourites and native faces, chosen only by the speaking model."""

    def __init__(self, context, root):
        import asyncio
        from dafeiyu.initiative.stickers import MENU, PACK
        self.context = context
        self.root = Path(root)
        self.pack = self.root/'packs'/PACK
        self.tasks = set()
        self.lock = asyncio.Lock()
        self.closed = False
        self.by_title = {}
        self.groups = {}
        self.source = {}
        self.favorites = {}
        self.refresh_task = None
        self.catalog = json.loads((self.root/'keyword_catalog.json').read_text(encoding='utf8'))['images']
        for key, info in self.catalog.items():
            folder, mood, filename = key.split('/')
            if (folder!='memes' or not re.fullmatch('[a-z_]+',mood)
                    or not re.fullmatch(r'tinglan_\d{3}\.png',filename)):
                raise ValueError('Invalid reaction asset')
            asset = self.pack/key
            if not asset.is_file() or asset.resolve()!=asset or asset.stat().st_size>1024*1024:
                raise ValueError('Missing local reaction')
            name=info['title']
            self.by_title[name]=asset
            self.groups.setdefault(mood,[]).append(asset)
            raw=asset.read_bytes()
            # QQ identifies personal favourites by the original file MD5.
            # Keep a SHA-256 pin for local replacements as well.
            self.source[hashlib.md5(raw,usedforsecurity=False).hexdigest()]=(name,hashlib.sha256(raw).hexdigest())
        if (set(self.by_title)!=set(MENU.split('、')) or len(self.by_title)!=len(self.catalog)
                or len(self.source)!=len(self.catalog)):
            raise ValueError('Reaction menu mismatch')
        self.ledger=self.root/'chibi_receipts.db'
        self.last={}
        # Only one small row per recipient. No message body, QQ number, image
        # bytes, chat history or device read state belongs in this store.
        try:
            with closing(sqlite3.connect(self.ledger,timeout=1)) as db, db:
                db.execute('CREATE TABLE IF NOT EXISTS last_image (peer TEXT PRIMARY KEY,'
                           'title TEXT, sha TEXT, state TEXT, at REAL)')
                self.ledger.chmod(0o600)
                for peer,title,sha,state,at in db.execute('SELECT peer,title,sha,state,at FROM last_image'):
                    if (title and title.removeprefix("动态_") not in self.by_title) or state not in ('pending','delivered','not_sent','unconfirmed'):
                        continue
                    # Never replay a job interrupted by a restart.
                    if state=='pending':state='unconfirmed'
                    self.last[peer]=stickers.Receipt(peer,title,sha,state,at)
        except (OSError,sqlite3.Error) as error:
            LOG.warning('[chibi] ledger=unavailable kind=%s',type(error).__name__)

    def index_favorites(self, links):
        """Never persist a QQ URL or treat the list position as a sticker ID."""
        from urllib.parse import urlsplit
        if not isinstance(links,list):
            raise ValueError('Unexpected QQ collection')
        matched={}
        for link in links:
            if not isinstance(link,str):
                continue
            parsed=urlsplit(link)
            if parsed.hostname not in ('p.qpic.cn','p.qlogo.cn','gxh.vip.qq.com'):
                continue
            for key in re.findall(r'(?<![0-9a-f])[0-9a-f]{32}(?![0-9a-f])',parsed.path.lower()):
                if key in self.source:
                    title,sha=self.source[key]
                    matched[title]=sha
        self.favorites=matched
        return len(matched)

    def warm(self):
        import asyncio
        if self.closed or (self.refresh_task and not self.refresh_task.done()):
            return
        self.refresh_task=asyncio.create_task(self._refresh())
        self.tasks.add(self.refresh_task)
        self.refresh_task.add_done_callback(self.tasks.discard)

    def _collection_bot(self):
        by_id=getattr(self.context,'get_platform_inst',None)
        platform=by_id('dafeiyu-qq') if callable(by_id) else self.context.get_platform('aiocqhttp')
        if platform is None:return None
        meta=platform.meta()
        if meta.id=='dafeiyu-qq' and getattr(meta,'name','aiocqhttp')=='aiocqhttp':
            return platform.bot

    @staticmethod
    def _collection_channel(bot):
        # Reverse OneBot routes self_id through this registry. Adapters without
        # it retain their normal call_action path.
        clients=getattr(bot,'_wsr_api_clients',None)
        return clients.get(BOT) if isinstance(clients,dict) else bot

    async def _index_delay(self,waiting,delay):
        import asyncio
        if waiting is None or not all(callable(getattr(waiting,k,None)) for k in ('subscribe','unsubscribe')):
            await asyncio.sleep(delay)
            return
        ready=asyncio.Event()
        async def connected(event):
            if str(event.get('self_id',''))==BOT and self._collection_channel(waiting) is not None:
                ready.set()
        name='meta_event.lifecycle.connect'
        waiting.subscribe(name,connected)
        try:
            if self._collection_channel(waiting) is None:
                await asyncio.wait_for(ready.wait(),delay)
        except asyncio.TimeoutError:
            pass  # A missed lifecycle event still gets the scheduled check.
        finally:
            waiting.unsubscribe(name,connected)

    async def _refresh(self):
        import asyncio
        from astrbot.api import logger
        # Loaded before QQ is connected on a cold start. Never await this
        # exchange on any conversation or initiative path.
        waiting=None
        for delay in (0, 2, 5, 12, 30):
            try:
                await self._index_delay(waiting,delay)
                waiting=None
                if self.closed:return
                bot=self._collection_bot()
                if bot is None:continue
                channel=self._collection_channel(bot)
                if channel is None:
                    waiting=bot
                    continue
                urls=await asyncio.wait_for(bot.call_action('fetch_custom_face',self_id=BOT,count=1024),12)
                if self.closed:return
                if self._collection_bot() is not bot or self._collection_channel(bot) is not channel:continue
                matched=self.index_favorites(urls)
                logger.info('[qq-reactions] favorites=%d/%d native=%d',matched,len(self.source),len(stickers.FACES))
                if matched==len(self.source):return
            except Exception as error:
                logger.warning('[qq-reactions] index=%s',type(error).__name__)
        if waiting is not None:
            logger.warning('[qq-reactions] index=qq_not_ready')

    def latest(self, origin):
        return self.last.get(stickers.peer_key(origin))

    def _save(self, row):
        try:
            with closing(sqlite3.connect(self.ledger,timeout=.5)) as db, db:
                db.execute('INSERT INTO last_image(peer,title,sha,state,at) VALUES(?,?,?,?,?) '
                           'ON CONFLICT(peer) DO UPDATE SET title=excluded.title,sha=excluded.sha,'
                           'state=excluded.state,at=excluded.at WHERE excluded.at>=last_image.at',
                           (row.peer,row.title,row.sha,row.state,row.at))
        except sqlite3.Error as error:
            LOG.warning('[chibi] ledger=memory_only kind=%s',type(error).__name__)

    async def _remember(self, row):
        import asyncio
        if self.last[row.peer].at==row.at:
            self.last[row.peer]=row
        await asyncio.to_thread(self._save,row)

    def offer(self, origin, selected, body, channel, *, query='', previous=None):
        import asyncio, contextvars
        from dafeiyu.runtime.outbound import PREFIX
        from astrbot.api import logger
        uid=origin.removeprefix(PREFIX)
        if (self.closed or not selected or not body or not stickers.allowed_request(query)
                or not re.fullmatch(r'[1-9]\d{4,11}',uid) or origin != PREFIX+uid):
            return False
        peer=stickers.peer_key(origin)
        if previous and previous.peer!=peer:return False
        word=stickers.choice(selected)
        dynamic=word.startswith('动态_')
        word=word.removeprefix('动态_')
        mode='motion' if dynamic else 'chosen'
        expected=''
        if word=='重发':
            # Pin to the receipt this turn actually saw. Never resolve against
            # another conversation or a later initiative that raced this reply.
            current=self.latest(origin)
            if (channel!='private' or not previous or not previous.sha or not previous.title
                    or previous.state=='pending' or not stickers.replay_request(query)
                    or (current and current!=previous and current.sha==previous.sha)):
                logger.info('[chibi] lane=%s outcome=no_replay_target',channel)
                return False
            word,expected,mode=previous.title,previous.sha,'replay'
            dynamic=word.startswith("动态_")
            word=word.removeprefix("动态_")
        if word not in self.by_title:
            logger.info('[chibi] lane=%s outcome=unknown_choice',channel)
            return False
        title="动态_"+word if dynamic else word
        current=self.latest(origin)
        if current and current.state=='pending' and title and title==current.title:
            logger.info('[chibi] lane=%s outcome=already_sending',channel)
            return False
        attempt=stickers.Receipt(peer,title,expected,'pending',time.time())
        self.last[peer]=attempt
        # Do not propagate another turn's capture/agent/QQ context into a
        # separate image message, and never hold the private text queue.
        task=asyncio.create_task(self._deliver(uid, origin, word, channel, attempt, mode, dynamic),
                                 context=contextvars.Context())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return True

    def _original(self, word):
        from dafeiyu.initiative.stickers import PACK
        # Recheck the user's current mode at delivery, including a newly
        # disabled pack. Deleted or replaced assets cannot turn into a retry.
        registry=json.loads((self.root/'registry.json').read_text(encoding='utf8'))
        if not any(p['id']==PACK and p.get('enabled') for p in registry['installed_packs']):
            return
        rules=json.loads((self.root/'selection_rules.json').read_text(encoding='utf8'))
        if not any(r.get('scope')=='default' and r.get('pack_id')==PACK for r in rules['rules']):
            return
        selected=self.by_title.get(word)
        if not selected or selected.resolve()!=selected or selected.stat().st_size>1024*1024:
            return
        blob=selected.read_bytes()
        sha=hashlib.sha256(blob).hexdigest()
        if not blob.startswith(b'\x89PNG\r\n\x1a\n') or self.favorites.get(word)!=sha:return
        return word,sha,blob

    @staticmethod
    def _enabled(db, uid):
        return db.allow_meme(uid,db.profile(uid)['memes'])

    def _prepare(self, db, uid, word):
        if not self._enabled(db,uid):return
        return self._original(word)

    def _compose(self, parts, body, allowed):
        """Copy only the authorised text segments, leaving reply IDs and photos intact."""
        import base64
        output=[]
        faces=[]
        sticker=None
        def plain(value):
            if value:output.append(dict(type='text',data={'text':value}))
        for part in parts:
            data=part.get('data') if isinstance(part,dict) else None
            if not isinstance(data,dict) or part.get('type')!='text' or not isinstance(data.get('text'),str):
                output.append(part)
                continue
            text=data['text']
            stop=0
            for tag in stickers.MARK.finditer(text):
                plain(text[stop:tag.start()])
                stop=tag.end()
                if not allowed or tag[0] not in body:continue
                checked=stickers.MARK.fullmatch(stickers.canonical_mark(tag[1],tag[2]))
                if checked is None:continue
                key=checked[2]
                if checked[1]=='QQ':
                    if key in stickers.FACES:
                        face_id=stickers.FACES[key]
                        faces.append(face_id)
                        output.append(dict(type='face',data={'id':face_id}))
                    continue
                if sticker or key.removeprefix('动态_') not in self.by_title:continue
                name=key.removeprefix('动态_')
                original=self._original(name)
                if not original:continue
                _,sha,blob=original
                if key.startswith('动态_'):
                    from .chibi_motion import motion
                    blob=motion(name,blob)
                    sha=hashlib.sha256(blob).hexdigest()
                sticker=(key,sha)
                output.append(dict(type='image',data={'file':'base64://'+base64.b64encode(blob).decode('ascii'),
                                                     'sub_type':1,'summary':'[动画表情]'}))
            plain(text[stop:])
        return output,faces,sticker

    async def dispatch(self, send, action, params, origin, uid, body, lane, query):
        """Render at the transport boundary, inside the existing QQ send and receipt."""
        import asyncio
        from astrbot.api import logger
        from dafeiyu.runtime.outbound import message_id
        from dafeiyu.runtime.share_receipts import rejected
        parts=params.get('message')
        if not isinstance(parts,list) or not any(isinstance(p,dict) and p.get('type')=='text' and
                stickers.MARK.search(str((p.get('data') or {}).get('text',''))) for p in parts):
            return await send(action,**params)
        social=self.context.get_registered_star('dafeiyu_social')
        def render():
            allowed=(not self.closed and stickers.allowed_request(query) and social and social.activated
                     and self._enabled(social.star_cls.db,uid))
            return self._compose(parts,body,allowed)
        try:
            message,faces,image=await asyncio.to_thread(render)
        except Exception as error:
            logger.warning('[qq-reactions] render=%s',type(error).__name__)
            message,faces,image=self._compose(parts,body,False)
        if not faces and not image:
            logger.info('[qq-reactions] lane=%s resolution=%s',lane,'unavailable' if stickers.allowed_request(query) else 'not_requested')
        if not any(isinstance(p,dict) and (p.get('type') in ('image','record','face','video') or
                p.get('type')=='text' and str(p.get('data',{}).get('text','')).strip()) for p in message):
            logger.warning('[qq-reactions] lane=%s outcome=no_valid_component',lane)
            raise ValueError('No visible QQ reaction')
        row=None
        if image:
            peer=stickers.peer_key(origin)
            row=stickers.Receipt(peer,*image,'pending',time.time())
            self.last[peer]=row
        outcome='unconfirmed'
        try:
            result=await send(action,**dict(params,message=message))
            if message_id(result):outcome='delivered'
            elif rejected(result):outcome='not_sent'
            return result
        except Exception as error:
            if rejected(error):outcome='not_sent'
            raise
        finally:
            if row:
                await self._remember(replace(row,state=outcome))
            logger.info('[qq-reactions] lane=%s outcome=%s native=%d favorite=%d',lane,outcome,len(faces),int(bool(image)))

    async def _deliver(self,uid,origin,word,channel,attempt,mode,dynamic=False):
        import asyncio
        from astrbot.api import logger
        from astrbot.api.event import MessageChain
        from astrbot.core.message.components import Image
        from dafeiyu.initiative.stickers import TRANSPORT
        from dafeiyu.runtime.share_receipts import rejected
        started=time.monotonic()
        status={'target':uid,'mid':None,'qq_sticker':True}
        outcome='not_sent'
        try:
            async with self.lock:
                social=self.context.get_registered_star('dafeiyu_social')
                if self.closed or not social or not social.activated:
                    return
                prepared=await asyncio.to_thread(self._prepare,social.star_cls.db,uid,word)
                if not prepared and word not in self.favorites:self.warm()
                if self.closed or not prepared:
                    return
                title,sha,blob=prepared
                if dynamic:
                    from .chibi_motion import motion
                    try:
                        blob=await asyncio.to_thread(motion,title,blob)
                        title="动态_"+title
                        sha=hashlib.sha256(blob).hexdigest()
                    except Exception as exc:
                        logger.warning("[chibi] motion=%s",type(exc).__name__)
                        if attempt.sha:return
                        mode="still_fallback"
                if attempt.sha and sha!=attempt.sha:
                    logger.warning('[chibi] lane=%s reason=original_changed',channel)
                    return
                attempt=replace(attempt,title=title,sha=sha)
                await self._remember(attempt)
                if self.closed:return
                token=TRANSPORT.set(status)
                outcome='unconfirmed'
                try:
                    result=await asyncio.wait_for(self.context.send_message(origin,MessageChain(chain=[Image.fromBytes(blob)])),20)
                    if rejected(result):outcome='not_sent'
                finally:
                    TRANSPORT.reset(token)
        except Exception as error:
            if rejected(error):outcome='not_sent'
            logger.warning('[chibi] lane=%s kind=%s',channel,type(error).__name__)
        finally:
            # A generic True means the adapter was found. Only a real QQ
            # message id in this image's isolated transport confirms dispatch.
            if status['mid']:outcome='delivered'
            elif status.get('rejected'):outcome='not_sent'
            await self._remember(replace(attempt,state=outcome))
            logger.info('[chibi] lane=%s outcome=%s mode=%s asset=%s image_ms=%d',channel,outcome,mode,
                        self.by_title[attempt.title.removeprefix('动态_')].stem if attempt.title else 'none',
                        round((time.monotonic()-started)*1000))

    async def close(self):
        import asyncio
        self.closed=True
        jobs=tuple(self.tasks)
        for job in jobs:job.cancel()
        if jobs:await asyncio.gather(*jobs,return_exceptions=True)
