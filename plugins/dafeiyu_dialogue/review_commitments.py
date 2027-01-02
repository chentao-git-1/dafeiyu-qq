"""Private, transient cross-checks for an already claimed relationship review."""
import asyncio
import re
import sqlite3
import sys

from dafeiyu.dialogue.growth_archive import OWNER_SCOPE, days


FIELD='同轮口头约定（仅核对进度，不作成长依据）'
DONE='有完成回执'
# Only explicit retrospective assertions. An intention, question or uncertainty
# is not a completion claim. These checks never inspect an outgoing reply.
FULFILLED=re.compile(r'(?:^|[，。；,;！!\n])\s*(?:我)?(?:这次|那次)?'
    r'(?:(?:已经?|确实|终于|按时|如期)(?:兑现|履行|完成)了?(?:这次|那次|原先的|之前的|当时的)?(?:约定|承诺|诺言)'
    r'|(?:承诺|约定|诺言)已经?(?:兑现|履行|完成)了?|(?:已经?|如期)履约了?)(?=[。！!，,；;\n]|$)')


def _sources(learning,episodes):
    # Match by the originating turn, never by a name, date, topic or quoted text.
    with learning.db() as db:
        db.execute('BEGIN')
        epoch=db.execute('SELECT epoch FROM context_privacy_clock WHERE id=1').fetchone()[0]
        marks=','.join('?' for _ in episodes)
        rows=db.execute('SELECT id,mid FROM learning_sources WHERE owner=? AND origin=? AND revoked=0 '
                        f'AND id IN ({marks})',(days.OWNER,days.ORIGIN,*episodes))
        return epoch,dict(rows)


def _progress(step,plan,now,verified):
    status=step.get('status')
    if status=='open':return '未见完成回执'
    at=step.get('updated')
    if type(at) not in (int,float) or not plan['at']<=at<=now+5:return '结果未核实'
    if status=='skipped':return '已放下'
    if (status not in ('done','partial') or not verified or
            type(step.get('count')) is not int or step['count']<=0):
        return '结果未核实'
    if step.get('enough'):return '部分完成后自行收尾'
    if status=='partial' or step['count']<step.get('quantity',1):return '部分有回执'
    return DONE


def _steps(plan,now):
    proofs=plan.get('proofs')
    required=sum(s.get('status') in ('partial','done') for s in plan['steps'])
    verified=(isinstance(proofs,list) and all(isinstance(p,str) and re.fullmatch('[0-9a-f]{64}',p) for p in proofs)
              and len(set(proofs))>=required)
    return [_progress(step,plan,now,verified) for step in plan['steps']]


async def check(plugin,scope,packet):
    """Only derived step states leave the binding. Never copy a plan or grant it an evidence ID."""
    if (scope['scope']!=OWNER_SCOPE or scope['owner']!=days.OWNER or scope['origin']!=days.ORIGIN
            or not plugin.feature('learning_v2')):return {}
    rows={r['episode']:r for r in packet['experiences'] if r['episode'].startswith('source:')}
    if not rows:return {}
    entry=plugin.context.get_registered_star('astrbot_plugin_fishworld')
    fish=getattr(entry,'star_cls',None) if getattr(entry,'activated',False) else None
    # Use the active plugin's scoped reader; never initialise a second FishWorld.
    api=getattr(sys.modules.get(type(fish).__module__),'commitments',None)
    if not api:return {}
    try:
        epoch,sources=await asyncio.to_thread(_sources,plugin.learning_store(),rows)
        bound=fish.reply_wait_mood_binding(scope['origin'])
        if not bound or bound.state.get('paused') or not fish.watch_key_matches():return {}
        data=api.scoped(bound.state,epoch)
        if not data or data.get('epoch')!=epoch:return {}
        now=plugin.growth_store().clock()
        result={}
        for key,mid in sources.items():
            if not mid or mid.startswith('fishworld_'):continue
            turn=api.key([scope['origin'],mid])
            plan=data['plans'].get(api.key([data['scope'],turn])[:24])
            if not plan or plan.get('retired') or not rows[key]['at']-1<=plan['at']<=now+5:continue
            source=plan.get('source',{})
            if source.get('turn')!=turn or not re.fullmatch('[0-9a-f]{64}',source.get('reply','')):continue
            if plan.get('steps'):
                result[rows[key]['id']]=_steps(plan,now)
        return result
    except (AttributeError,KeyError,TypeError,ValueError,RuntimeError,sqlite3.Error,OSError):
        return {}


async def verify(plugin,scope,packet,proposal):
    progress=packet[FIELD]
    current=await check(plugin,scope,packet)
    def contradicted(ids,fields):
        relevant=[progress[k] for k in ids if k in progress]
        return (relevant and not any(all(s==DONE for s in steps) for steps in relevant)
                and any(isinstance(v,str) and FULFILLED.search(v) for v in fields))
    ids=proposal['evidence_ids'] or packet['new_evidence_ids']
    if progress!=current or contradicted(ids,[proposal['reason']]):return False
    note=proposal.get('reflection')
    if note and contradicted(note['evidence_ids'],note.values()):
        # Discard only an unsupported aside, not a separately grounded decision.
        proposal.pop('reflection')
    return True
