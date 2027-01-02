"""Best-effort numeric telemetry. Never retain prompts, responses or credentials."""
import asyncio
import bisect
import contextlib
import contextvars
import hashlib
import json
import math
import os
import re
import time
import uuid
from collections import deque
from pathlib import Path

KEY = 'dafeiyu_turn_diagnostics'
CURRENT = contextvars.ContextVar('dafeiyu_diagnostic_turn', default=None)
PHASES = {'preparation', 'merge_wait', 'follow_up_wait', 'session_wait', 'first_response',
          'history', 'memory', 'schedule', 'agent', 'model', 'tools', 'vision', 'tts',
          'bubble_gap', 'send', 'first_reply', 'history_bind', 'catalog', 'index',
          'status_read', 'status_wait', 'first_model', 'next_model', 'model_primary', 'model_backup',
          'http_headers', 'review', 'grounding', 'expression', 'first_interim', 'picture_handoff'}
METRICS = {'recall_candidates', 'recall_selected', 'recall_time_filter', 'recall_synonym_matches', 'schedule_selected', 'schedule_unavailable',
           'prompt_characters', 'context_messages', 'context_characters', 'extra_characters'}
CALLS = {'agent_runs', 'reported_agent_runs', 'vision', 'tts', 'tools', 'tts_characters',
         'model', 'bubble_accelerated', 'status_reused', 'status_joined', 'status_prefetched',
         'http_requests', 'new_connections', 'preview_hits', 'expression_skipped', 'picture_jobs',
         'expression_calls', 'early_words', 'duplicate_blocks'}
OUTCOMES = {'reply', 'partial', 'timeout', 'delivery_failed', 'notice', 'no_reply', 'cancelled'}
CONTENT_STATES={'untracked','accepted','recovered','unavailable'}
GENERATION_STAGES={'format','source','learning','privacy','review','context'}
TIMING_VERSION='0.4.19'
# Independent fallback switches for this deployment. They do not gate user actions.
_DISABLED = frozenset(k.strip() for k in os.getenv('DAFEIYU_REPLY_DISABLED', '').split(','))


def reply_enabled(item):
    return str(item) not in _DISABLED


BOUNDS_MS=(1,10,50,100,300,500,1000,2000,3000,5000,8000,10000,15000,20000,30000,60000,120_000)
DAILY_COUNTERS={'turns','replies','timeouts','delivery_failed','partial','cancelled','model_calls','accelerated'}


def _day(at):
    return int((at+8*3600)//86400)


def _valid_daily(rows, today):
    """Only accept numeric aggregates for seven complete Beijing days plus today."""
    if not isinstance(rows,dict):
        return {}
    daily={}
    for key,record in rows.items():
        match=re.fullmatch(r'(\d{1,6})/(?:private|group|world|other)/\d{1,3}\.\d{1,3}\.\d{1,3}',key)
        if not match or not today-7 <= int(match[1]) <= today or not isinstance(record,dict):
            continue
        clean={}
        for k,v in record.items():
            if k in DAILY_COUNTERS and number(v):
                clean[k]=v
            if ((k in PHASES or k=='total') and isinstance(v,list) and len(v)==len(BOUNDS_MS)+3
                    and all(number(n) for n in v)):
                clean[k]=v[:]
        if clean:daily[key]=clean
    return daily


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and 0 <= value < 10**12


def usage_values(usage):
    data = usage if isinstance(usage, dict) else getattr(usage, '__dict__', {})
    keys = ('input_other', 'input_cached', 'output')
    if not isinstance(data, dict) or not all(number(data.get(k)) for k in keys):
        return None
    values = {k: int(data[k]) for k in keys}
    # AgentStats starts at all zero even when a provider never reports usage.
    return values if any(values.values()) else None


def active(event=None):
    try:
        turn = event.get_extra(KEY, None) if event is not None else CURRENT.get()
        return turn if isinstance(turn, Turn) and not turn.closed else None
    except Exception:
        return None


@contextlib.contextmanager
def phase(name, event=None, characters=None):
    turn = active(event)
    started = time.monotonic()
    if turn and name in ('vision', 'tts', 'model'):
        turn.calls[name] = turn.calls.get(name, 0) + 1
        if name == 'tts' and number(characters):
            turn.calls['tts_characters'] = turn.calls.get('tts_characters', 0) + int(characters)
    try:
        yield
    except BaseException:
        if turn and not turn.closed and name in PHASES:
            turn.failures[name] = turn.failures.get(name, 0) + 1
        raise
    finally:
        if turn and not turn.closed and name in PHASES:
            elapsed = max(0, time.monotonic() - started) * 1000
            turn.phases[name] = turn.phases.get(name, 0) + elapsed
            if name == 'model':
                record_ms('first_model' if turn.calls['model'] == 1 else 'next_model', elapsed, event)


def increment(name, event=None, amount=1):
    turn = active(event)
    if turn and name in CALLS and number(amount) and amount and reply_enabled(12):
        turn.calls[name] = turn.calls.get(name, 0) + amount


def record_ms(name, ms, event=None, *, first=False):
    turn = active(event)
    if turn and name in PHASES and number(ms) and reply_enabled(12):
        if first:
            turn.phases.setdefault(name, ms)
        else:
            turn.phases[name] = turn.phases.get(name, 0) + ms


def report_usage(usage, source='vision', event=None):
    try:
        turn = active(event)
        values = usage_values(usage)
        if turn and source in ('main', 'vision') and values:
            prior = turn.usage.get(source) or dict.fromkeys(values, 0)
            turn.usage[source] = {k: prior[k] + v for k, v in values.items()}
    except Exception:
        pass


def metric(name, value, event=None):
    turn = active(event)
    if turn and name in METRICS and number(value):
        turn.metrics[name] = value


def request_metrics(request, event):
    """Count text only; do not serialize binary media, tools, secrets or prompts."""
    def characters(value):
        if isinstance(value, str):return len(value)
        if isinstance(value, list):return sum(len(p.get('text', '')) for p in value if isinstance(p, dict) and isinstance(p.get('text'), str))
        return 0
    contexts = getattr(request, 'contexts', []) or []
    metric('prompt_characters', characters(getattr(request, 'system_prompt', '')), event)
    metric('context_messages', len(contexts), event)
    metric('context_characters', sum(characters(m.get('content')) for m in contexts if isinstance(m, dict)), event)
    metric('extra_characters', sum(characters(p.get('text', '') if isinstance(p, dict) else getattr(p, 'text', ''))
          for p in (getattr(request, 'extra_user_content_parts', []) or [])), event)


class Turn:
    def __init__(self, event):
        self.started = time.monotonic()
        self.at = time.time()
        self.closed = False
        self.trace_id = uuid.uuid4().hex
        self.scope = 'group' if event.get_group_id() else 'private'
        self.session = hashlib.sha256(str(event.unified_msg_origin).encode()).hexdigest()[:16]
        mid = str(getattr(getattr(event, 'message_obj', None), 'message_id', ''))
        self.message_id = mid if re.fullmatch(r'-?\d{1,24}', mid) else ''
        self.lane = ('world' if event.get_extra('fishworld_wake_id',None) else
                     self.scope if self.message_id else 'other')
        self.phases, self.calls, self.failures, self.metrics = {}, {}, {}, {}
        self.usage = {'main': None, 'vision': None}
        self.agent_started = None
        self.tool_started = []
        self.restore_trace = lambda: None

    def attach_trace(self, event):
        trace = getattr(event, 'trace', None)
        original = getattr(trace, 'record', None)
        if not callable(original):
            return

        def record(action, **fields):
            # Preserve the core recorder's inputs, output and exception behavior.
            try:
                if not self.closed:
                    self.observe(action, fields)
            except Exception:
                pass
            return original(action, **fields)

        try:
            trace.record = record
            def restore():
                if getattr(trace, 'record', None) is record:
                    trace.record = original
            self.restore_trace = restore
        except Exception:
            pass

    def observe(self, action, fields):
        now = time.monotonic()
        if action == 'astr_agent_prepare':
            self.phases.setdefault('preparation', max(0, now - self.started) * 1000)
            self.agent_started = now
            self.calls['agent_runs'] = self.calls.get('agent_runs', 0) + 1
        elif action == 'astr_agent_complete':
            if self.agent_started is not None:
                self.phases['agent'] = self.phases.get('agent', 0) + max(0, now - self.agent_started) * 1000
                self.agent_started = None
            stats = fields.get('stats')
            values = usage_values(stats.get('token_usage')) if isinstance(stats, dict) else None
            if values:
                prior = self.usage['main'] or dict.fromkeys(values, 0)
                self.usage['main'] = {k: prior[k] + v for k, v in values.items()}
                self.calls['reported_agent_runs'] = self.calls.get('reported_agent_runs', 0) + 1

    def tool_begin(self):
        self.tool_started.append(time.monotonic())
        self.calls['tools'] = self.calls.get('tools', 0) + 1

    def tool_end(self):
        if self.tool_started:
            elapsed = time.monotonic() - self.tool_started.pop(0)
            self.phases['tools'] = self.phases.get('tools', 0) + max(0, elapsed) * 1000

    def finish(self, event, cancelled=False):
        self.restore_trace()
        state = event.get_extra('dafeiyu_reply_delivery', {}) or {}
        receipts = event.get_extra('dafeiyu_confirmed_delivery', []) or []
        now = time.monotonic()
        if self.agent_started is not None:
            self.phases['agent'] = self.phases.get('agent', 0) + max(0, now - self.agent_started) * 1000
        self.closed = True
        if not (state.get('reply_expected') or receipts or self.calls):
            return None
        outcome = ('cancelled' if cancelled else 'timeout' if state.get('expired') else
                   'partial' if state.get('delivery_failed') and state.get('final_sends') else
                   'delivery_failed' if state.get('delivery_failed') else
                   'reply' if any(r.get('kind') == 'reply' for r in receipts) else 'notice' if receipts else 'no_reply')
        failure=event.get_extra('dafeiyu_generation_failure_kind',None)
        attempts=1 if event.get_extra('dafeiyu_recovery_attempts',0) else 0
        content=('unavailable' if failure in GENERATION_STAGES else
            'recovered' if event.get_extra('dafeiyu_generation_valid',False) and attempts else
            'accepted' if event.get_extra('dafeiyu_generation_valid',False) else 'untracked')
        return {'trace_id': self.trace_id, 'at': self.at, 'scope': self.scope, 'lane': self.lane, 'session_hash': self.session,
                'message_id': self.message_id, 'outcome': outcome, 'total_ms': round(max(0, now - self.started) * 1000, 2),
                'content_status':content,'generation_failure':failure if failure in GENERATION_STAGES else None,'recovery_attempts':attempts,
                'phases_ms': {k: round(v, 2) for k, v in self.phases.items()},
                'reported_tokens': self.usage, 'calls': self.calls.copy(), 'failures': self.failures.copy(), 'metrics': self.metrics.copy()}


def clean_row(row):
    """Accept only our explicit numeric schema, including on disk reload."""
    if not isinstance(row, dict) or not re.fullmatch(r'[a-f0-9]{32}', str(row.get('trace_id', ''))):
        return None
    if not number(row.get('at')) or not number(row.get('total_ms')) or row.get('outcome') not in OUTCOMES:
        return None
    if row.get('scope') not in ('private', 'group') or not re.fullmatch(r'[a-f0-9]{16}', str(row.get('session_hash', ''))):
        return None
    result = {k: row[k] for k in ('trace_id', 'at', 'scope', 'session_hash', 'outcome', 'total_ms')}
    result['lane']=row.get('lane') if row.get('lane') in ('private','group','world','other') else 'other'
    result['content_status']=row.get('content_status') if row.get('content_status') in CONTENT_STATES else 'untracked'
    result['generation_failure']=row.get('generation_failure') if row.get('generation_failure') in GENERATION_STAGES else None
    result['recovery_attempts']=1 if row.get('recovery_attempts')==1 else 0
    mid = str(row.get('message_id', ''))
    result['message_id'] = mid if re.fullmatch(r'-?\d{1,24}', mid) else ''
    for key, allowed in (('phases_ms', PHASES), ('failures', PHASES), ('metrics', METRICS), ('calls', CALLS)):
        source = row.get(key, {})
        result[key] = {k: v for k, v in source.items() if k in allowed and number(v)} if isinstance(source, dict) else {}
    usage = row.get('reported_tokens', {})
    result['reported_tokens'] = {k: usage_values(usage.get(k)) if isinstance(usage, dict) else None for k in ('main', 'vision')}
    return result


class Journal:
    def __init__(self, path):
        self.path = Path(path)
        self.rows = deque(maxlen=200)
        self.daily = {}
        self.io_failures = 0
        self.lock = asyncio.Lock()
        try:
            if self.path.exists() and self.path.stat().st_size <= 2 * 1024 * 1024:
                data = json.loads(self.path.read_text(encoding='utf-8'))
                self.daily = _valid_daily(data.get('daily'),_day(time.time()))
                for raw in data.get('turns', [])[-200:]:
                    row = clean_row(raw)
                    if row and time.time() - 7 * 86400 <= row['at'] <= time.time() + 60:
                        self.rows.append(row)
        except Exception:
            self.io_failures += 1

    def append(self, row):
        row = clean_row(row)
        if row:
            self.rows.append(row)
            key=f"{_day(row['at'])}/{row['lane']}/{TIMING_VERSION}"
            stats=self.daily.setdefault(key,{})
            for name,delta in (('turns',1),('replies',int(row['outcome']=='reply')),
                               ('timeouts',int(row['outcome']=='timeout')),
                               ('model_calls',row['calls'].get('model',0)),
                               ('accelerated',row['calls'].get('bubble_accelerated',0))):
                stats[name]=stats.get(name,0)+delta
            if row['outcome'] in ('delivery_failed','partial','cancelled'):
                stats[row['outcome']]=stats.get(row['outcome'],0)+1
            for name,ms in dict(row['phases_ms'],total=row['total_ms']).items():
                hist=stats.setdefault(name,[0]*(len(BOUNDS_MS)+3))
                hist[0]=round(hist[0]+ms,2)
                hist[1]=max(hist[1],ms)
                hist[2+bisect.bisect_left(BOUNDS_MS,ms)]+=1

    def status(self):
        cutoff = time.time() - 7 * 86400
        self.daily=_valid_daily(self.daily,_day(time.time()))
        self.rows = deque((r for r in self.rows if r['at'] >= cutoff), maxlen=200)
        return {'enabled': True, 'retained_turns': len(self.rows), 'retention_days': 7, 'max_turns': 200,
                'daily':{time.strftime('%Y-%m-%d',time.gmtime(int(k.split('/')[0])*86400))+'/'+k.split('/',1)[1]:v
                         for k,v in self.daily.items()},
                'daily_schema':{'key':'Beijing day/lane/runtime','phases':'sum_ms, max_ms, bucket counts, overflow',
                                'upper_ms':BOUNDS_MS},
                'io_failures': self.io_failures, 'turns': list(self.rows)[-20:][::-1],
                'coverage': 'main=core cumulative reported usage; vision=separate caption calls; TTS=characters, not tokens; no price estimate',
                'timing': ('Milliseconds. preparation includes merge_wait, follow_up_wait, session_wait and context reads. '
                           'follow_up_wait includes ticket resolution and activation in arrival order. '
                           'model sums primary and fallback calls. first_model and next_model separate the first and later attempts. '
                           'http_headers measures HTTP request to response headers, not time to first token. '
                           'review includes grounding and expression. first_interim is an optional delivered opening only. '
                           'first_response includes any preceding tool rounds. '
                           'first_reply runs from arrival to the first confirmed reply, excluding progress notices. '
                           'bubble_gap counts actual waits between paced text segments. Phases overlap.'),
                'persist_interval_seconds': 120, 'contains_chat_content': False}

    async def flush(self):
        async with self.lock:
            try:
                self.status()  # Physically expire old rows even if nobody opens diagnostics.
                payload = json.dumps({'turns': list(self.rows),'daily':self.daily}, ensure_ascii=True, allow_nan=False)
                # Cancelling the await cannot stop an in-flight os.replace.
                # Keep the lock until this write ends, even on repeated cancellation.
                write = asyncio.get_running_loop().run_in_executor(None, self._write, payload)
                try:
                    await asyncio.shield(write)
                except asyncio.CancelledError:
                    while not write.done():
                        with contextlib.suppress(asyncio.CancelledError):
                            await asyncio.wait((write,))
                    if not write.cancelled() and write.exception() is not None:
                        self.io_failures += 1
                    raise
            except Exception:
                self.io_failures += 1

    def _write(self, payload):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + '.' + uuid.uuid4().hex + '.tmp')
        try:
            with temporary.open('x', encoding='utf-8') as file:
                temporary.chmod(0o600)
                file.write(payload)
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)
