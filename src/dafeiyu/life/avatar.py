"""An optional, explicit journal portrait. No chat send, timer or image ranking."""
import hashlib
import json
import re
import struct

from dafeiyu.initiative import stickers
from dafeiyu.world.photo_threads import digest

TITLES=tuple(stickers.MENU.split('、'))
SLOTS={name:i for i,name in enumerate(TITLES,1)}
INITIAL=TITLES[86]
ASSET=re.compile(r'memes/[a-z_]+/tinglan_([0-9]{3})\.png')
SCHEMA="""
CREATE TABLE IF NOT EXISTS room_avatars(
  source TEXT PRIMARY KEY, scope TEXT NOT NULL, at REAL NOT NULL,
  title TEXT NOT NULL, slot INTEGER NOT NULL CHECK(slot BETWEEN 1 AND 96), sha TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS room_avatar_latest ON room_avatars(scope,at DESC);
CREATE TRIGGER IF NOT EXISTS forget_room_avatar AFTER DELETE ON decisions
 BEGIN DELETE FROM room_avatars WHERE source=OLD.source; END;
"""
POLICY=(
    "\n手记头像由你自己决定。结合此刻的心情、鱼世界的穿搭天气和亲历的事，"
    "想换时才在最终 JSON 的 life 对象填 avatar，值用Q版收藏里的准确图名，全部96张都可选。"
    "想留着就省略，不必定时换或解释。安静时也能换，与发不发表情、说不说话各自独立，不改QQ头像。"
)

def title(value):
    if not isinstance(value,str):return ''
    name=value.strip()
    return name if name in SLOTS else ''


def catalog(folder):
    """Validate the stable menu against the installed collection once, off the reply path."""
    root=folder/'meme_manager'
    source=root/'keyword_catalog.json'
    pack=root/'packs'/stickers.PACK
    if not source.is_file() or source.resolve()!=source or pack.resolve()!=pack:return {}
    entries=json.loads(source.read_bytes())['images']
    if not isinstance(entries,dict) or len(entries)!=96 or len(SLOTS)!=96:return {}
    result={}
    for key,row in entries.items():
        match=ASSET.fullmatch(key)
        name=title(row.get('title')) if isinstance(row,dict)else ''
        if not match or not name or SLOTS[name]!=int(match[1]) or name in result:return {}
        result[name]=pack/key
    return result


def selected(db,world,owner,origin,epoch):
    link=world.get('binding')or{}
    if (epoch is None or not world.get('key_hash') or link.get('group_id')
            or link.get('umo')!=origin or str(link.get('sender_id'))!=owner):return {}
    scope=digest(origin,world['key_hash'],owner,epoch)
    row=db.execute("SELECT title,slot,at FROM room_avatars WHERE scope=? ORDER BY at DESC,source DESC LIMIT 1",
                   (scope,)).fetchone()
    if not row or SLOTS.get(row[0])!=row[1]:return {'scope':scope}
    return dict(scope=scope,title=row[0],at=row[2])


def record(db,assets,scope,source,at,value):
    """Store a confirmed choice with the originating turn. Older late deliveries cannot roll it back."""
    name=title(value)
    if not name or not scope or not at>scope[1] or name not in assets:return False
    current=db.execute("SELECT at,title FROM room_avatars WHERE scope=? ORDER BY at DESC,source DESC LIMIT 1",
                       (scope[0],)).fetchone()
    if current and (at<=current[0] or current[1]==name):return False
    path=assets[name]
    if path.resolve()!=path or not path.is_file() or path.stat().st_size>1024*1024:return False
    data=path.read_bytes()
    if (not data.startswith(b'\x89PNG\r\n\x1a\n') or data[12:16]!=b'IHDR' or len(data)<33
            or struct.unpack('>II',data[16:24])!=(320,320)):return False
    mark=hashlib.sha256(data).hexdigest()
    added=db.execute("INSERT OR IGNORE INTO room_avatars(source,scope,at,title,slot,sha) VALUES(?,?,?,?,?,?)",
                     (source,scope[0],at,name,SLOTS[name],mark)).rowcount
    return bool(added)
