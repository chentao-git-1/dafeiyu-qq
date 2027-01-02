"""Per-request QQ tool speech. Drawing waits for an actual render in progress."""
import copy
import json
import re
from astrbot.api import logger
from dafeiyu.dialogue.long_tools import DRAW_FRAMING, DRAW_HINT, DRAW_INTERIM, allow_draw_line, draw_line, eligible, interim_wording
from dafeiyu.dialogue.long_tools import CITY_HINT, CITY_STEPS, city_line
from dafeiyu.runtime.flow import private_message
from dafeiyu.runtime import diagnostics as diag
import time
from dafeiyu.initiative import continuity

KEY = 'dafeiyu_interim_receipts'
DRAW_SENT = 'dafeiyu_draw_spoken_preface'
CITY_DRAFT = 'dafeiyu_city_draft_seen'
CITY_SENT = 'dafeiyu_city_spoken_preface'
ACTION_STEPS = frozenset(('world_go', 'world_say', 'world_update'))
ACTION_HINT = ('可省略。想先回应这次私聊时，可以一并拟一句自己的感受或打算。'
               '这句话只给当前私聊的人看，不是给城里的人。别转述私话，结果等拿到回执再说。')


def _draw_schema_eligible(event):
    """Structural session eligibility for interim_text schema, independent of message wording."""
    return (private_message(event) and event.unified_msg_origin.startswith('dafeiyu-qq:FriendMessage:')
            and not event.get_extra('dafeiyu_semantic_forgetting'))


def _city_schema_eligible(event, tool):
    return (getattr(tool, 'mcp_server_name', None) == 'fish-world'
            and event.unified_msg_origin == continuity.ORIGIN and _draw_schema_eligible(event))


def _action_schema_eligible(event, tool):
    return (tool.name in ACTION_STEPS and diag.reply_enabled(3) and diag.reply_enabled(5)
            and _city_schema_eligible(event, tool) and event.get_extra('dafeiyu_generation_contract')
            and type(event.get_extra('dafeiyu_context_epoch')) is int)


def _action(event, tool):
    return (tool.name in ACTION_STEPS and diag.reply_enabled(3) and diag.reply_enabled(5)
            and _city_allowed(event, tool) and event.get_extra('dafeiyu_generation_contract')
            and type(event.get_extra('dafeiyu_context_epoch')) is int)


def _city_allowed(event, tool):
    return (getattr(tool, 'mcp_server_name', None) == 'fish-world'
            and event.unified_msg_origin == continuity.ORIGIN and _draw_allowed(event))


def _draw_allowed(event):
    return _draw_schema_eligible(event) and allow_draw_line(event.message_str)


def _decorate_tool_schema(event, original, threshold, req, *, record_flags=True):
    tool = original
    background = (tool.name == 'dafeiyu_draw' and event.unified_msg_origin==continuity.ORIGIN
                  and event.get_extra("dafeiyu_generation_contract")
                  and type(event.get_extra("dafeiyu_context_epoch")) is int)
    # Keep the SDK tool schema stable across ordinary wording shifts (e.g.
    # "只发图片"). Runtime silence is still enforced in before() and started().
    if tool.name == 'dafeiyu_draw' and (not _draw_schema_eligible(event) or
            (background and not (diag.reply_enabled(3) and diag.reply_enabled(5) and diag.reply_enabled(6)))):
        return original
    if tool.name in CITY_STEPS and not _city_schema_eligible(event, tool):
        return original
    if (tool.name=='world_go' and event.unified_msg_origin==continuity.ORIGIN
            and diag.reply_enabled(5) and not _draw_schema_eligible(event)):
        return original
    action = _action_schema_eligible(event, tool) and eligible('world_do',threshold)
    if action or (eligible(tool.name, threshold) and (tool.name != 'world_go' or getattr(tool,'mcp_server_name',None) == 'fish-world')):
        tool = copy.copy(original)
        tool.parameters = copy.deepcopy(original.parameters or {'type':'object','properties':{}})
        tool.parameters.setdefault('properties', {})['interim_text'] = {
            'type':'string', 'description':'可留空。若想在动手前先跟当前聊天的人说句话，自己写一句简短的过渡语，只说打算。'}
        if tool.name in CITY_STEPS:
            tool.parameters['properties']['interim_text']['description'] = CITY_HINT
        if action:
            tool.parameters['properties']['interim_text']['description'] = ACTION_HINT
        if tool.name == 'dafeiyu_draw':
            props = tool.parameters['properties']
            props['interim_text']['description'] = ('可省略。若想先回应这一句，写自己的想法或取景打算。'
                '只在任务实际开始后告诉对方，画面和送达等回执确认。' if background else DRAW_HINT)
            # Put the short spoken field before the long visual brief, on this turn's copy.
            tool.parameters['properties'] = {'interim_text': props['interim_text'], **props}
            required = [k for k in tool.parameters.get('required') or () if k != 'interim_text']
            tool.parameters['required'] = required if background else ['interim_text', *required]
            if record_flags:
                req._dafeiyu_background_draft = bool(background)
                req._dafeiyu_draw_line = True
        if record_flags and (action or background):
            req._dafeiyu_reply_fields.append({'interim_text':tool.parameters['properties']['interim_text']})
    return tool


def prepare(event, req, threshold):
    req._dafeiyu_progress_event = None
    req._dafeiyu_draw_line = False
    req._dafeiyu_background_draft = False
    req._dafeiyu_reply_fields = []
    if (not req.func_tool or not event.unified_msg_origin.startswith('dafeiyu-qq:')
            or any(event.get_extra(k) for k in ('fishworld_wake_id','cron_job','cron_payload'))):
        return
    tools = copy.copy(req.func_tool)
    tools.tools = [_decorate_tool_schema(event, original, threshold, req, record_flags=True)
                   for original in req.func_tool.tools]
    req.func_tool = tools
    # Apply identical schema decoration to wire-shadowed tools (without adding them to req.func_tool).
    shadowed = getattr(req, '_dafeiyu_wire_shadow_tools', None)
    if isinstance(shadowed, dict) and shadowed:
        for name, tool in list(shadowed.items()):
            shadowed[name] = _decorate_tool_schema(event, tool, threshold, req, record_flags=False)
    req._dafeiyu_progress_event = event


async def _send(plugin, event, text):
    try:
        if event.unified_msg_origin==continuity.ORIGIN:
            text=continuity.public_text(text)
            if not text or not text.strip():return False
            async with continuity.dispatch(getattr(plugin,'root',None),text,interim=True) as novel:
                if not novel:
                    logger.info('[owner-repeat] source=interim outcome=already_said')
                    return False
                return await _deliver(plugin,event,text)
        return await _deliver(plugin,event,text)
    except Exception as error:
        logger.warning('Interim delivery unavailable: %s', type(error).__name__)


async def _deliver(plugin,event,text):
    runtime = plugin.context.get_registered_star('dafeiyu_runtime')
    adapter = getattr(runtime, 'star_cls', None)
    key = event.get_extra('dafeiyu_flow_key')
    if key and getattr(adapter, 'flow', None) and not adapter.flow.fresh(key, event.get_extra('dafeiyu_flow_epoch')):
        return
    sender = getattr(getattr(adapter, 'replies', None), 'send_interim', None)
    if sender and await sender(event,text):
        event.set_extra(KEY, [*event.get_extra(KEY, []), text])
        turn = diag.active(event)
        if turn:
            diag.increment('early_words',event)
            diag.record_ms('first_interim',(time.monotonic()-turn.started)*1000,event,first=True)
        return True


async def before(plugin, event, tool, args):
    native = getattr(tool, 'mcp_server_name', None) == 'fish-world'
    action = native and tool.name in ACTION_STEPS and _action(event,tool)
    city = native and (tool.name in CITY_STEPS or action)
    if not isinstance(args, dict):return
    if not city and tool.name not in ('dafeiyu_draw','dafeiyu_sing','world_go'):
        if native and tool.name in ACTION_STEPS:args.pop('interim_text',None)
        return
    supplied = 'interim_text' in args
    text = interim_wording(args.pop('interim_text', None))
    if city and supplied:
        event.set_extra(CITY_DRAFT, True)
    if (native and tool.name=='world_go' and event.unified_msg_origin==continuity.ORIGIN
            and diag.reply_enabled(5) and not _draw_allowed(event)):
        return
    if city and not _city_allowed(event, tool):
        return
    drawing = tool.name == 'dafeiyu_draw'
    if drawing and supplied:
        event.set_extra('dafeiyu_draw_draft_seen', True)
        if not text:
            logger.info('[draw-preface] outcome=empty')
            return
    req = event.get_extra('dafeiyu_native_request')
    if (getattr(req, '_dafeiyu_progress_event', None) is not event
            or not eligible('world_do' if action else tool.name, plugin.config.get('interim_min_expected_seconds',5))
            or (tool.name == 'world_go' and getattr(tool,'mcp_server_name',None) != 'fish-world')):
        return
    if city:
        line = city_line(continuity.public_text(text))
        if action and (re.search(r'刚(?:到|说|发)|到(?:家|了|啦)|说(?:了|完)|已(?:经|发|说|更新)|发(?:出|过|了)|改好了|回复了|转告了',line)
                       or tool.name=='world_say' and line and line in str(args.get('text') or '')):
            return
        if (line and _city_allowed(event, tool) and not event.is_stopped()
                and not (event.get_extra('dafeiyu_reply_delivery') or {}).get('expired')
                and not (event.get_extra('dafeiyu_world_activity') or {}).get('cancelled')
                and await _send(plugin, event, line)):
            event.set_extra(CITY_SENT, line)
            logger.info('[city-preface] outcome=delivered tool=%s', tool.name)
        return
    if not drawing:
        if text:
            await _send(plugin, event, text)
        return
    if getattr(req,'_dafeiyu_background_draft',False) and not supplied:
        return
    if supplied and not draw_line(text):
        logger.info('[draw-preface] outcome=filtered')
        return
    if (not getattr(req, '_dafeiyu_draw_line', False) or not _draw_allowed(event)
            or args.get('action') == 'resend' or event.get_extra(DRAW_INTERIM)
            or event.get_extra('dafeiyu_draw_attempted')):
        return

    async def started(current):
        if (current is not event or event.get_extra(DRAW_INTERIM) is not started
                or event.get_extra('dafeiyu_native_request') is not req):
            return
        event.set_extra(DRAW_INTERIM, None)
        if (not _draw_allowed(event) or event.get_extra(KEY) or event.get_extra('dafeiyu_confirmed_delivery')
                or (event.get_extra('dafeiyu_world_activity') or {}).get('cancelled')
                or (event.get_extra('dafeiyu_reply_delivery') or {}).get('expired')
                or event.is_stopped()):
            return
        # Missing tool argument is distinct from a deliberate empty or rejected draft.
        # Never speak the raw image prompt, memory, tool arguments or wardrobe data.
        framing = event.get_extra(DRAW_FRAMING, '')
        lines = framing if isinstance(framing, tuple) else (framing,)
        options = tuple(s for option in lines if (s := draw_line(continuity.public_text(option))))
        draft = draw_line(continuity.public_text(text)) if supplied else ''
        line = draft if supplied else next(iter(options), '')
        if not line:
            logger.info('[draw-preface] outcome=no_framing')
            return
        source = 'model' if supplied else 'framing'
        if event.unified_msg_origin == continuity.ORIGIN and options:
            async with continuity.drawing_line(getattr(plugin,'root',None), draft, options) as selected:
                if not selected:
                    logger.info('[draw-preface] outcome=already_said')
                    return
                if selected != line:
                    source = 'alternate_framing'
                line = selected
                if (event.get_extra('dafeiyu_native_request') is not req or event.get_extra(KEY)
                        or event.get_extra('dafeiyu_confirmed_delivery') or event.is_stopped()
                        or (event.get_extra('dafeiyu_world_activity') or {}).get('cancelled')
                        or (event.get_extra('dafeiyu_reply_delivery') or {}).get('expired')):
                    return
                delivered = await _deliver(plugin, event, line)
        else:
            delivered = await _send(plugin, event, line)
        if delivered:
            event.set_extra(DRAW_SENT, line)
        logger.info('[draw-preface] outcome=%s source=%s', 'delivered' if delivered else 'unconfirmed', source)

    event.set_extra(DRAW_INTERIM, started)


def without_draw_echo(event, text):
    """Only remove a complete leading line actually sent for this same photo."""
    line=event.get_extra(DRAW_SENT)
    if not line or line not in (event.get_extra(KEY) or []) or not text:return text
    prefix=line.rstrip("，,。！!~～… \n")
    if len(prefix)<3:return text
    match=re.match(r"^\s*"+re.escape(prefix)+r"(?:[，,。！!~～…\s]+|$)",text)
    return text[match.end():] if match else text


def without_city_echo(event, text):
    """A confirmed opening can be omitted only when a real answer follows."""
    line = event.get_extra(CITY_SENT)
    if not line or line not in (event.get_extra(KEY) or []) or not text:
        return text
    prefix = line.rstrip("，,。！!~～… \n")
    match = re.match(r"^\s*" + re.escape(prefix) + r"[，,。！!~～…\s]+", text) if len(prefix) >= 3 else None
    return (text[match.end():] or text) if match else text


def _strip_drafts(messages, *, city=False):
    """A proposed line is not a sent message. Keep the call, ID and real arguments."""
    for pos in range(len(messages)-1, -1, -1):
        message = messages[pos]
        role = message.get('role') if isinstance(message,dict) else message.role
        if role == 'user':
            break
        if role != 'assistant':
            continue
        calls = message.get('tool_calls') if isinstance(message,dict) else message.tool_calls
        updated = list(calls or ())
        changed = False
        for index, call in enumerate(calls or ()):
            f = call.get('function') if isinstance(call,dict) else call.function
            name = f.get('name') if isinstance(f,dict) else getattr(f, 'name', None)
            if name not in (CITY_STEPS | ACTION_STEPS if city else ('dafeiyu_draw',)):
                continue
            raw = f.get('arguments') if isinstance(f,dict) else f.arguments
            try:
                args = json.loads(raw) if isinstance(raw, str) else raw
            except (ValueError, TypeError):
                if city:continue
                return pos
            if not isinstance(args,dict) or 'interim_text' not in args:
                if city:continue
                return pos
            args = {k:v for k,v in args.items() if k != 'interim_text'}
            cleaned = json.dumps(args,ensure_ascii=False) if isinstance(raw,str) else args
            changed = True
            if isinstance(call,dict):
                updated[index] = dict(call,function=dict(f,arguments=cleaned))
            else:
                updated[index] = call.model_copy(update={'function': f.model_copy(update={'arguments':cleaned})})
        if changed:
            messages[pos] = (dict(message,tool_calls=updated) if isinstance(message,dict)
                             else message.model_copy(update={'tool_calls':updated}))
            if not city:return pos
    return None


def project(messages, req):
    # Project only onto a copy of this turn's tool tail. The native result,
    # saved history and the next conversation must not contain our hints.
    progress = getattr(req, '_dafeiyu_world_progress', None)
    if callable(progress) and messages:
        last = messages[-1]
        role = last.get('role') if isinstance(last, dict) else last.role
        if role == 'tool' and (hint := progress()):
            return _with_note(messages, hint)
    event = getattr(req, '_dafeiyu_progress_event', None)
    if event and event.get_extra(CITY_DRAFT):
        messages = list(messages)
        _strip_drafts(messages, city=True)
    if event and event.get_extra('dafeiyu_draw_draft_seen'):
        messages = list(messages)
        _strip_drafts(messages)
    rows = event.get_extra(KEY, []) if event else []
    if not rows:
        return messages
    # Keep native tool calls paired with their results. This receipt describes speech only.
    note = '本轮已经向当前聊天发送的过渡语（仅证明说过，工具成败另看返回，结尾不用重复）：' + json.dumps(rows,ensure_ascii=False)
    return _with_note(messages, note)


def _with_note(messages, note):
    from astrbot.core.agent.message import TextPart
    result = list(messages)
    for index in range(len(result)-1, -1, -1):
        message = result[index]
        role = message.get('role') if isinstance(message,dict) else message.role
        if role != 'tool':
            continue
        content = message.get('content') if isinstance(message,dict) else message.content
        if isinstance(content,list):
            part = {'type':'text','text':note} if isinstance(message,dict) else TextPart(text=note)
            content = [*content, part]
        else:
            content = str(content or '') + '\n' + note
        result[index] = dict(message,content=content) if isinstance(message,dict) else message.model_copy(update={'content':content})
        return result
    return messages


def save(event, context):
    from astrbot.core.agent.message import AssistantMessageSegment
    draw_pos = None
    if event.get_extra(CITY_DRAFT):
        _strip_drafts(context.messages, city=True)
    if event.get_extra('dafeiyu_draw_draft_seen') or event.get_extra(DRAW_SENT):
        event.set_extra(DRAW_INTERIM, None)
        draw_pos = _strip_drafts(context.messages)
    rows = event.get_extra(KEY, [])
    if not rows or event.get_extra('dafeiyu_interim_saved') or event.get_extra('dafeiyu_semantic_forgetting'):
        return
    pos = len(context.messages)
    if pos and context.messages[-1].role == 'assistant' and not context.messages[-1].tool_calls:
        pos -= 1
    if draw_pos is not None:
        # Keep draw call -> tool result -> [图片] adjacent. The next "好看"
        # should still refer to this photo, not request a second one.
        pos = draw_pos
    context.messages[pos:pos] = [AssistantMessageSegment(content=text) for text in rows]
    event.set_extra('dafeiyu_interim_saved',True)
