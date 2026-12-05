"""Expose an optional tool argument only on this admitted human QQ turn."""
import copy
import json
from astrbot.api import logger
from dafeiyu.dialogue.long_tools import eligible, interim_wording

KEY = 'dafeiyu_interim_receipts'


def prepare(event, req, threshold):
    if (not req.func_tool or not event.unified_msg_origin.startswith('dafeiyu-qq:')
            or any(event.get_extra(k) for k in ('fishworld_wake_id','cron_job','cron_payload'))):
        return
    tools = copy.copy(req.func_tool)
    tools.tools = []
    for original in req.func_tool.tools:
        tool = original
        if eligible(tool.name, threshold) and (tool.name != 'world_go' or getattr(tool,'mcp_server_name',None) == 'fish-world'):
            tool = copy.copy(original)
            tool.parameters = copy.deepcopy(original.parameters or {'type':'object','properties':{}})
            tool.parameters.setdefault('properties', {})['interim_text'] = {
                'type':'string', 'description':'可留空。若想在动手前先跟当前聊天的人说句话，自己写一句简短的过渡语，只说打算。'}
        tools.tools.append(tool)
    req.func_tool = tools
    req._dafeiyu_progress_event = event


async def before(plugin, event, tool, args):
    if not isinstance(args, dict) or 'interim_text' not in args or tool.name not in ('dafeiyu_draw','dafeiyu_sing','world_go'):
        return
    text = interim_wording(args.pop('interim_text'))
    req = event.get_extra('dafeiyu_native_request')
    if (not text or getattr(req, '_dafeiyu_progress_event', None) is not event
            or not eligible(tool.name, plugin.config.get('interim_min_expected_seconds',5))
            or (tool.name == 'world_go' and getattr(tool,'mcp_server_name',None) != 'fish-world')):
        return
    runtime = plugin.context.get_registered_star('dafeiyu_runtime')
    sender = getattr(getattr(getattr(runtime,'star_cls',None),'replies',None),'send_interim',None)
    if sender is None:
        return
    try:
        if await sender(event,text):
            event.set_extra(KEY, [*event.get_extra(KEY, []), text])
    except Exception as error:
        logger.warning('Interim delivery unavailable: %s', type(error).__name__)


def project(messages, req):
    event = getattr(req, '_dafeiyu_progress_event', None)
    rows = event.get_extra(KEY, []) if event else []
    if not rows:
        return messages
    # Keep native tool calls paired with their results. This receipt describes speech only.
    note = '本轮已经向当前聊天发送的过渡语（仅证明说过，工具成败另看返回）：' + json.dumps(rows,ensure_ascii=False)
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
    rows = event.get_extra(KEY, [])
    if not rows or event.get_extra('dafeiyu_interim_saved') or event.get_extra('dafeiyu_semantic_forgetting'):
        return
    pos = len(context.messages)
    if pos and context.messages[-1].role == 'assistant' and not context.messages[-1].tool_calls:
        pos -= 1
    context.messages[pos:pos] = [AssistantMessageSegment(content=text) for text in rows]
    event.set_extra('dafeiyu_interim_saved',True)
