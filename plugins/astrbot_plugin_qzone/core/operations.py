"""Read visible friend spaces, skip empty/private spaces, and claim SNS writes once."""
import asyncio
from contextlib import closing
import importlib
import sqlite3
from dafeiyu.storage import connect as _connect_db
import time
from astrbot.api import logger

_ops=importlib.import_module(('data.plugins.' if __package__.startswith('data.plugins.') else '')+'dafeiyu_runtime.ops')
MESSAGES={**_ops.MESSAGES,
    'QZONE_READ':'QQ空间连续几轮读取失败，后台会继续检查，可在管理面板查看状态。',
    'QZONE_GENERATION':'QQ空间自动文案生成失败，尚未提交动态或评论。'}
NOTICE_COOLDOWN=21600


def result(category,status,**details):
    details.setdefault('consecutive_failures',0)
    _ops.result(category,status,**details)


async def problem(client,category,code,owner='7000000001',**details):
    """Keep transient background failures out of chat and deduplicate across tasks."""
    assert code in MESSAGES
    state=_ops.load_state(); now=time.time()
    previous=state.get(category,{})
    failures=previous.get('consecutive_failures',0)+1 if previous.get('error_code')==code else 1
    notices=state.setdefault('qzone_notices',{})
    # Preserve cooldowns from the old per-task state, including after a success
    # cleared error_code. Normal checks must not re-arm the same owner notice.
    for name in ('qzone_interactions','qzone_replies','qzone_publish'):
        row=state.get(name,{})
        last=row.get('last_notice',0)
        old_code=row.get('last_notice_code') or row.get('error_code') or 'QZONE_READ'
        if last:notices[old_code]=max(notices.get(old_code,0),last)
    notify=(client is not None and code!='QZONE_GENERATION'
        and (code!='QZONE_READ' or failures>=3)
        and now-notices.get(code,0)>=NOTICE_COOLDOWN)
    state[category]={**previous,**details,'status':'error','error_code':code,
        'checked_at':int(now),'consecutive_failures':failures}
    if notify:
        notices[code]=now
        state[category].update(last_notice=now,last_notice_code=code)
    _ops.save_state(state)
    if notify:
        try:
            await client.send_private_msg(user_id=int(owner),message=[{'type':'text','data':{'text':MESSAGES[code]}}])
        except Exception as error:
            logger.warning('Qzone failure notice was not delivered: %s',type(error).__name__)

def classify(error):
    message=str(error).lower()
    if any(word in message for word in ('登录','cookie','skey','expired')):return 'QZONE_LOGIN'
    if any(word in message for word in ('无权限','私密','forbidden','不可见')):return 'private'
    if any(word in message for word in ('暂无可见','查询结果为空','没有动态')):return 'empty'
    return 'QZONE_READ'

def claim(config,post,action):
    with closing(_connect_db(config.db_path, timeout=5)) as connection, connection:
        connection.execute('''CREATE TABLE IF NOT EXISTS social_actions (
            uin INTEGER,tid TEXT,action TEXT,status TEXT,updated_at INTEGER,
            PRIMARY KEY(uin,tid,action))''')
        # Only a failed *generation* can be reclaimed on the next fresh feed
        # read. A choice to skip and every attempted write remain terminal.
        if action == 'decision':
            connection.execute('BEGIN IMMEDIATE')
            prior=connection.execute('SELECT action,status FROM social_actions WHERE uin=? AND tid=?',
                                     (post.uin, post.tid)).fetchall()
            if prior:
                if prior != [('decision','generation_failed')]:
                    return False
                created=getattr(post,'create_time',None)
                now=int(time.time())
                if type(created) not in (float,int) or not now-86400<=created<=now:
                    return False
                claimed=connection.execute("""UPDATE social_actions SET status='choosing',updated_at=?
                    WHERE uin=? AND tid=? AND action='decision' AND status='generation_failed'""",
                    (now,post.uin,post.tid))
                if claimed.rowcount:logger.info('[space-generation] interaction=retry_before_write')
                return claimed.rowcount==1
        state = 'choosing' if action == 'decision' else 'started'
        cursor=connection.execute("INSERT OR IGNORE INTO social_actions VALUES (?,?,?,?,?)",
            (post.uin,post.tid,action,state,int(time.time())))
        return cursor.rowcount==1

def finish(config,post,action,status):
    with closing(_connect_db(config.db_path, timeout=5)) as connection, connection:
        connection.execute('UPDATE social_actions SET status=?,updated_at=? WHERE uin=? AND tid=? AND action=?',
            (status,int(time.time()),post.uin,post.tid,action))

async def run_interactions(config,service,sender):
    client=config.client
    if client is None:
        await problem(None,'qzone_interactions','QZONE_READ');return
    try:
        friends=await asyncio.wait_for(client.get_friend_list(),20)
        if isinstance(friends,dict):friends=friends.get('friends') or friends.get('data') or []
        own=await service.session.get_uin()
    except Exception as error:
        code=classify(error)
        await problem(client,'qzone_interactions',code if code.startswith('QZONE_') else 'QZONE_READ');return
    candidates={}; checked=0; private=0; failures=[]
    for friend in friends[:30]:
        uid=str(friend.get('user_id') or friend.get('uin') or '')
        if not uid.isdigit() or uid==str(own):continue
        checked+=1
        try:
            posts=await service.query_feeds(target_id=uid,pos=0,num=5,no_self=True,no_commented=True)
            for post in posts:
                if post.tid and str(post.uin)==uid and post.create_time>=int(time.time())-86400:
                    candidates[(post.uin,post.tid)]=post
        except Exception as error:
            code=classify(error)
            if code=='private':private+=1
            elif code!='empty':failures.append(code)
    posts=sorted(candidates.values(),key=lambda post:post.create_time,reverse=True)[:3]
    counts = await react_to_posts(config, service, posts)
    details = dict(friends_checked=checked, private_spaces_skipped=private,
                   fresh_posts=len(candidates), **counts)
    if counts['generation_failures']:
        failures.append('QZONE_GENERATION')
    if counts['write_failures']:
        failures.append('QZONE_WRITE')
    if failures:
        code = next(k for k in ('QZONE_LOGIN', 'QZONE_WRITE', 'QZONE_READ', 'QZONE_GENERATION')
                    if k in failures)
        await problem(client, 'qzone_interactions', code, **details)
        result('qzone_interaction_details', 'partial_failure', **details)
    else:
        result('qzone_interactions', 'completed' if posts else 'no_updates', error_code=None, **details)
        result('qzone_interaction_details', 'completed' if posts else 'no_updates', error_code=None, **details)
    return details


async def react_to_posts(config, service, posts):
    """Scheduled and optional chat-triggered visits share the same durable choices."""
    counts = {'commented': 0, 'liked': 0, 'skipped': 0, 'already_considered': 0,
              'generation_failures': 0, 'write_failures': 0}
    reacted = set()
    for post in posts:
        if not post.tid or not post.uin:
            continue
        if not await asyncio.to_thread(claim, config, post, 'decision'):
            counts['already_considered'] += 1
            continue
        try:
            choice = await asyncio.wait_for(
                service.llm.choose_reaction(post, allow_like=bool(config.trigger.like_when_comment),
                                            recently_reacted=post.uin in reacted),
                timeout=40)
        except asyncio.CancelledError:
            await asyncio.to_thread(finish, config, post, 'decision', 'interrupted')
            raise
        except Exception:
            await asyncio.to_thread(finish, config, post, 'decision', 'generation_failed')
            counts['generation_failures'] += 1
            continue
        await asyncio.to_thread(finish, config, post, 'decision', choice.action)
        if choice.action == 'skip':
            counts['skipped'] += 1
            continue
        for action in ('comment', 'like'):
            if choice.action not in (action, 'both'):
                continue
            if action == 'like' and not config.trigger.like_when_comment:
                continue
            if not await asyncio.to_thread(claim, config, post, action):
                break
            try:
                if action == 'comment':
                    await service.send_comment(post, choice.comment)
                    counts['commented'] += 1
                else:
                    await service.like_posts(post)
                    counts['liked'] += 1
            except asyncio.CancelledError:
                await asyncio.to_thread(finish, config, post, action, 'unknown')
                raise
            except Exception:
                await asyncio.to_thread(finish, config, post, action, 'unknown')
                counts['write_failures'] += 1
                break
            await asyncio.to_thread(finish, config, post, action, 'succeeded')
            reacted.add(post.uin)
    return counts
