"""Sample actual private QQ exchanges without exporting identifiers or timestamps."""
import csv
import re
from pathlib import Path

from .experience import read_db

FIELDS=('对话者','收到的话','听澜的回复','自然度','相关性','是否像人机','是否打扰')
ACCOUNT=re.compile(r'(?<!\d)[1-9]\d{4,11}(?!\d)')


def label_index(index):
    letters=''
    while True:
        index, pos=divmod(index,26)
        letters=chr(65+pos)+letters
        if index==0:return letters
        index-=1


def export_sample(data, file, count, owner, known, rng):
    if count<=0:
        raise ValueError('抽样轮数必须大于零')
    db_path=Path(data)/'plugin_data/dafeiyu_natural_chat/interaction.db'
    with read_db(db_path) as db:
        columns={r['name'] for r in db.execute('PRAGMA table_info(exchanges)')}
        if not columns:
            raise ValueError('缺少对话片段表')
        confirmed=['e.confirmed=1'] if 'confirmed' in columns else []
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='replies' AND type='table'").fetchone():
            confirmed.append('EXISTS (SELECT 1 FROM replies r WHERE r.qq=e.qq AND r.origin=e.origin '
                             'AND r.message_id=e.message_id AND r.body=e.reply)')
        if not confirmed:
            raise ValueError('没有可校验送达的记录')
        sql=("SELECT e.qq,e.human,e.reply FROM exchanges e WHERE e.origin='dafeiyu-qq:FriendMessage:'||e.qq "
             "AND ("+' OR '.join(confirmed)+")")
        # Reservoir sampling bounds memory without copying the plaintext archive.
        sample=[]
        for n,row in enumerate(db.execute(sql),1):
            if n<=count:sample.append(tuple(row))
            else:
                slot=rng.randrange(n)
                if slot<count:sample[slot]=tuple(row)
    rng.shuffle(sample)
    aliases={str(owner):'爸爸'}
    def alias(qq):
        if qq not in aliases:
            prefix='熟人' if qq in known else '新朋友'
            aliases[qq]=prefix+label_index(len(aliases)-1)
        return aliases[qq]
    def cell(text):
        text=ACCOUNT.sub(lambda m:alias(m[0]),text)
        return "'"+text if text.lstrip().startswith(('=','+','-','@')) or text.startswith(('\t','\r','\n')) else text
    writer=csv.writer(file)
    writer.writerow(FIELDS)
    for qq,human,reply in sample:
        writer.writerow([alias(str(qq)),cell(human),cell(reply),'','','',''])
    return len(sample)
