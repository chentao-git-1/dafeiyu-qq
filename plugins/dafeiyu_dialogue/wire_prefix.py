"""Wire prefix management, cache-round telemetry, and draw handoff proposal inspection."""
import copy
import hashlib
import json
import re
import time

from . import turn_audit

_FORMAT_NOTICE = '[SYSTEM NOTICE] 仅修复上一轮输出格式，沿用原消息和已有回执。'


def _prefix_change(current, previous):
    if previous is None:
        return 'initial'
    if current[0] != previous[0]:
        return 'both' if current[1] != previous[1] else 'tools'
    return 'system' if current[1] != previous[1] else 'stable'


def _tool_schema_map(tools):
    """Per-tool digest map for sanitized change telemetry, never arguments or prompt text."""
    result = {}
    if not isinstance(tools, list):
        return result
    for row in tools:
        if not isinstance(row, dict) or not isinstance(row.get('function'), dict):
            continue
        name = row['function'].get('name')
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', name):
            continue
        encoded = json.dumps(row, ensure_ascii=False, separators=(',', ':')).encode()
        result[name] = hashlib.sha256(encoded).digest()
    return result


_PUBLIC_TOOL_CATS = frozenset({'world_say', 'world_feed', 'llm_view_feed', 'dafeiyu_qzone_publish', 'dafeiyu_qzone_draft'})
_MEMORY_TOOL_CATS = frozenset({'dafeiyu_recall', 'dafeiyu_cognition', 'dafeiyu_self', 'dafeiyu_personality',
                               'jingjing_episodes', 'memorize_long_term_memory', 'recall_long_term_memory',
                               'forget_long_term_memory', 'dafeiyu_memory_review'})


def _tool_category(name):
    """Map tool names to fixed diagnostic buckets. Never log raw tool names."""
    if name == 'dafeiyu_draw':
        return 'draw'
    if name in _PUBLIC_TOOL_CATS:
        return 'pub'
    if name.startswith('world_'):
        return 'world'
    if 'tieba' in name:
        return 'tieba'
    if name in _MEMORY_TOOL_CATS:
        return 'mem'
    return 'other'


def _tools_diff(current, previous):
    if previous is None:
        return ''
    added = current.keys() - previous.keys()
    removed = previous.keys() - current.keys()
    modified = {k for k in (current.keys() & previous.keys()) if current[k] != previous[k]}
    if not (added or removed or modified):
        return 'order'
    parts = []
    if added:
        parts.append(f'add:{len(added)}')
    if removed:
        parts.append(f'del:{len(removed)}')
    if modified:
        parts.append(f'mod:{len(modified)}')
    cats = sorted({_tool_category(k) for k in (added | removed | modified)})
    parts.append('cat:' + '+'.join(cats))
    return ','.join(parts)


_SYS_SECTION_RE = re.compile(r'<!-- BEGIN_([A-Z0-9_]{2,40}) -->(.*?)<!-- END_\1 -->', re.S)
_MEME_SECTION_RE = re.compile(r'<!-- meme_manager_prompt:start -->(.*?)<!-- meme_manager_prompt:end -->', re.S)


def _system_profile(system):
    """Sanitized structural digest of system_prompt (length, 1KB chunk hashes, marker tag hashes).

    Never retains raw prompt text, chat content, or identifiers outside uppercase marker tags.
    """
    if not isinstance(system, str):
        return None
    chunks = tuple(hashlib.sha256(system[i:i + 1024].encode()).digest()
                   for i in range(0, len(system), 1024))
    sections = {}
    for m in _SYS_SECTION_RE.finditer(system):
        name = m.group(1)
        sections[name] = hashlib.sha256(m.group(0).encode()).digest()
    meme = _MEME_SECTION_RE.search(system)
    if meme:
        sections['MEME_MENU'] = hashlib.sha256(meme.group(0).encode()).digest()
    return (len(system), chunks, sections)


def _system_diff(current, previous):
    """Format a privacy-safe structural diff between two _system_profile snapshots."""
    if not current or not previous:
        return ''
    cur_len, cur_chunks, cur_sec = current
    prev_len, prev_chunks, prev_sec = previous
    delta = cur_len - prev_len
    first_kb = next((i for i, (a, b) in enumerate(zip(cur_chunks, prev_chunks)) if a != b),
                    min(len(cur_chunks), len(prev_chunks)))
    total_kb = max(1, (max(cur_len, prev_len) + 1023) // 1024)
    parts = [f'd:{delta:+d}', f'at:{first_kb}k/{total_kb}k']
    added = sorted(cur_sec.keys() - prev_sec.keys())
    removed = sorted(prev_sec.keys() - cur_sec.keys())
    modified = sorted(k for k in (cur_sec.keys() & prev_sec.keys()) if cur_sec[k] != prev_sec[k])
    sec_tags = [*('+' + k for k in added), *('-' + k for k in removed), *('~' + k for k in modified)]
    if sec_tags:
        shown = sec_tags[:4]
        if len(sec_tags) > 4:
            shown.append(f'+{len(sec_tags) - 4}more')
        parts.append('sec:' + ','.join(shown))
    else:
        parts.append('bare')
    return ';'.join(parts)


def _log_usage(result, nonce, started, scope, *, repair=False, window=None, prefix=None):
    usage = getattr(result, 'usage', None)
    if not nonce or not usage or usage.input <= 0:
        return
    from astrbot.api import logger
    counts = (f' window={window.capacity} kept={window.kept} removed={window.removed}'
              if window is not None and window.extended else '')
    if prefix is not None and prefix.mode:
        counts += ' prefix=' + prefix.mode
        # SDK descriptions and provider-reported cache hits are separate signals.
        if prefix.mode == 'draw_pending':
            counts += ' draw_schema=' + ('retained' if getattr(prefix, 'draw_schema_reused', False) else 'live')
            choice = getattr(prefix, 'draw_choice', None)
            if choice in ('auto', 'none'):
                counts += ' draw_choice=' + choice
        elif prefix.mode == 'draw_text':
            counts += ' draw_schema=plain'
        skip = getattr(prefix, 'draw_skip', None)
        if (scope == 'private' and not repair and prefix.mode in ('private', 'draw_pending')
                and not getattr(prefix, 'draw_schema_reused', False)
                and type(skip) is str and skip in ('wording', 'handoff', 'input', 'no_offer', 'candidate')):
            counts += ' draw_skip=' + skip
    if getattr(prefix, 'close_skipped', 0):
        counts += f' close_skipped={prefix.close_skipped}'
    if window is not None and window.extended:
        counts += f" layout={getattr(window,'window_mode','normal')} retained_extra={getattr(window,'saved_turns',0)}"
        if hasattr(window, 'wire_kept'):
            counts += f" wire_kept={window.wire_kept} wire_items={window.wire_items} estimate={window.wire_tokens}"
            measured = scope == 'private' or (scope == 'world' and getattr(window, 'lane', None) == 'world')
            if measured and not repair and callable(getattr(window, 'observe_usage', None)):
                window.observe_usage(usage)
                counts += (f" folded={window.folded} trim_reason={window.limit}"
                           f" calibrated={int(window.calibrated)} review={int(window.reviewed)}")
                if scope == 'private' and getattr(window, 'lane', None) == 'owner':
                    counts += f" segment_step={window.segment_step} segment_extra={window.segment_extra}"
                elif scope == 'world' and getattr(window, 'lane', None) == 'world':
                    counts += f" deferred_turns={getattr(window, 'deferred_turns', 0)}"
                    anchor = getattr(window, 'world_anchor', 'none')
                    if anchor != 'none' or getattr(window, 'segment_extra', 0):
                        counts += f" world_anchor={anchor} segment_extra={getattr(window, 'segment_extra', 0)}"
    if savings := getattr(prefix, 'savings', None):
        counts += ''.join(f' {k}_chars_saved={savings.get(k,0)}' for k in ('example','menu','memory'))
        counts += f" reused_replies={savings.get('reused',0)}"
        counts += f" json_reused={savings.get('json_reused',0)}"
        counts += f" media_blocks={savings.get('media_blocks',0)}"
    # A failed primary attempt must not consume the first reported call.
    # These compare tools and system instructions only, not the history or billed hits.
    stamp = getattr(prefix, 'wire_signature', None)
    if stamp is not None and hasattr(window, '__dict__'):
        signatures, lane, current = stamp[:3]
        tool_maps = stamp[3] if len(stamp) > 3 else None
        cur_tools = stamp[4] if len(stamp) > 4 else None
        sys_maps = stamp[5] if len(stamp) > 5 else None
        cur_sys = stamp[6] if len(stamp) > 6 else None
        previous = getattr(window, '_last_wire_signature', None)
        prev_tools = getattr(window, '_last_wire_tools', None)
        prev_sys = getattr(window, '_last_wire_sys', None)
        if previous is not None:
            change = 'route' if previous[0] != lane else _prefix_change(current, previous[1])
            counts += ' step_change=' + change
            if change in ('tools', 'both') and cur_tools is not None and prev_tools is not None:
                diff = _tools_diff(cur_tools, prev_tools)
                if diff:
                    counts += ' tools_diff=' + diff
            if change in ('system', 'both') and cur_sys is not None and prev_sys is not None:
                sdiff = _system_diff(cur_sys, prev_sys)
                if sdiff:
                    counts += ' sys_diff=' + sdiff
        elif not (prefix.repair or prefix.closing):
            change = _prefix_change(current, signatures.get(lane))
            counts += ' prefix_change=' + change
            if change in ('tools', 'both') and tool_maps is not None and cur_tools is not None:
                diff = _tools_diff(cur_tools, tool_maps.get(lane))
                if diff:
                    counts += ' tools_diff=' + diff
            if change in ('system', 'both') and sys_maps is not None and cur_sys is not None:
                sdiff = _system_diff(cur_sys, sys_maps.get(lane))
                if sdiff:
                    counts += ' sys_diff=' + sdiff
            signatures[lane] = current
            if tool_maps is not None and cur_tools is not None:
                tool_maps[lane] = cur_tools
            if sys_maps is not None and cur_sys is not None:
                sys_maps[lane] = cur_sys
        window._last_wire_signature = (lane, current)
        if cur_tools is not None:
            window._last_wire_tools = cur_tools
        if cur_sys is not None:
            window._last_wire_sys = cur_sys
    logger.info(
        '[cache-round] turn=%s input=%d hit=%d miss=%d elapsed_ms=%d tool_calls=%d scope=%s repair=%d%s',
        hashlib.sha256(nonce.encode()).hexdigest()[:12],
        usage.input, usage.input_cached, usage.input_other,
        round((time.perf_counter()-started)*1000), len(getattr(result, 'tools_call_name', None) or ()),
        scope, repair, counts,
    )


def _complete_tool_tail(messages):
    """A repair note may follow a complete tool exchange, never split one."""
    i = len(messages)
    ids = []
    while i and messages[i-1].get('role') == 'tool':
        row = messages[i-1]
        key = row.get('tool_call_id')
        if (not isinstance(key, str) or not key or key in ids
                or '[SYSTEM NOTICE] User sent follow-up messages' in str(row.get('content'))):
            return False
        ids.append(key)
        i -= 1
    if not ids or i < 2 or messages[i-1].get('role') != 'assistant':
        return False
    calls = messages[i-1].get('tool_calls')
    return (isinstance(calls, list) and len(calls) == len(ids)
            and all(isinstance(c, dict) and c.get('id') == key for c,key in zip(calls, reversed(ids))))


DEFAULT_THINKING_SWITCHES = {
    ('aliyun-bailian', 'deepseek-v4.1-flash'): ('enable_thinking', True),
    ('deepseek', 'deepseek-flash'): ('thinking', {'type': 'enabled'}),
    ('opendesign', 'deepseek-v4.1-flash-1214'): ('thinking', {'type': 'enabled'}),
}


def _normalize_thinking_switches(custom=None):
    switches = dict(DEFAULT_THINKING_SWITCHES)
    if isinstance(custom, dict):
        for target, spec in custom.items():
            if isinstance(target, tuple) and len(target) == 2 and all(isinstance(x, str) and x for x in target):
                key_pair = target
            elif isinstance(target, str) and '/' in target:
                route, _, model = target.partition('/')
                if not route or not model:
                    continue
                key_pair = (route, model)
            else:
                continue
            if spec is None:
                switches.pop(key_pair, None)
            elif isinstance(spec, (tuple, list)) and len(spec) == 2 and isinstance(spec[0], str) and spec[0]:
                switches[key_pair] = (spec[0], spec[1])
            elif isinstance(spec, dict) and isinstance(spec.get('key'), str) and spec['key'] and 'value' in spec:
                switches[key_pair] = (spec['key'], spec['value'])
    return switches


SHADOWABLE_TOOLS = frozenset(('dafeiyu_draw', 'world_say'))


def record_shadow_tools(req, tools):
    """Remember non-privacy guard-removed tools on this request for wire-only KV cache stability.

    Never writes back to req.func_tool; execution remains strictly blocked in AstrBot and invoke().
    """
    if req is None or not tools:
        return
    bucket = getattr(req, '_dafeiyu_wire_shadow_tools', None)
    if not isinstance(bucket, dict):
        bucket = {}
        req._dafeiyu_wire_shadow_tools = bucket
    for tool in tools:
        name = getattr(tool, 'name', None)
        if name in SHADOWABLE_TOOLS and name not in bucket:
            bucket[name] = copy.copy(tool)


def _finished_picture(request):
    """A real, delivered image from this request, never a receipt quoted in chat."""
    from .photo_reply import confirmed_image, private_owner
    event = getattr(request, '_dafeiyu_progress_event', None)
    return (event is not None and private_owner(event)
            and event.get_extra('dafeiyu_native_request') is request
            and event.get_extra('dafeiyu_draw_request') is request
            and event.get_extra('dafeiyu_draw_tool_called') is True
            and not (event.get_extra('dafeiyu_reply_delivery') or {}).get('expired')
            and confirmed_image(event))


class _WirePrefix:
    """Only SDK descriptions, never a ToolSet. Scoped to one admitted runner."""
    def __init__(self, window, nonce, *, closing=False, repair=False, picture=False, private_turn=None,
                 guarded_draw=False):
        self.window = window
        self.nonce = nonce
        self.closing = closing
        self.repair = repair
        self.mode = ''
        self.disabled = False
        self.close_skipped = 0
        self.picture = picture
        self.private_turn = private_turn
        self.guarded_draw = guarded_draw is True
        self.draw_offer = None
        self.private_offer = None
        self.draw_schema_reused = False
        self._draw_scope = None
        self._draw_text_sent = False
        self._source_input = None
        self._diary_filter = None
        self._diary_retry = None
        self.shadowed_tools = frozenset()
        self._compound_draw = None

    @staticmethod
    def _user_input(messages):
        """Bind user positions and the exact current text parts, never the full history."""
        try:
            users = [i for i, row in enumerate(messages) if row.get('role') == 'user']
            current = messages[users[-1]]
            content = current['content']
            if isinstance(content, str):
                size = len(content)
            elif isinstance(content, list) and all(
                    isinstance(p, dict) and set(p) == {'type', 'text'} and p['type'] == 'text'
                    and isinstance(p['text'], str) for p in content):
                size = sum(len(p['text']) for p in content)
            else:
                return False
            if not 0 < size <= 65536:
                return False
            raw = json.dumps((users, current), ensure_ascii=False, sort_keys=True, separators=(',', ':'))
            return hashlib.sha256(raw.encode()).digest()
        except (AttributeError, IndexError, KeyError, TypeError, ValueError, RecursionError, OverflowError):
            return False

    @staticmethod
    def _diary_stamp(request, registry, visible):
        """Bind the private_tools projection to its native input. Keep only a digest."""
        try:
            from datetime import date
            from astrbot.core.agent.tool import ToolSet
            from .private_diary import PUBLIC_TOOLS, private_tools
            pages = request._dafeiyu_diary_pages
            if (type(pages) is not list or not 1 <= len(pages) <= 2
                    or registry is not request.func_tool or type(registry) is not ToolSet
                    or type(visible) is not ToolSet):
                return False
            # Only owner entries and excerpts in the exact format returned by lookup.
            days, sources = set(), []
            for page in pages:
                if (type(page) is not dict or set(page) != {'id', 'scope', 'mode', 'date', 'text'}
                        or not all(type(v) is str for v in page.values())
                        or page['scope'] != 'owner' or page['mode'] not in ('entry', 'excerpt')
                        or not 0 < len(page['text']) <= 24000 or not page['text'].strip()):
                    return False
                day = page['date']
                if day in days or date.fromisoformat(day).isoformat() != day:
                    return False
                days.add(day)
                view = {k: v for k, v in page.items() if k != 'id'}
                digest = hashlib.sha256(json.dumps(view, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
                if page['id'] != 'diary:' + day + ':' + digest[:16]:
                    return False
                sources.append((id(page), digest))
            native = {t.name: t for t in registry.tools}
            if (len(native) != len(registry.tools) or any(t.active is not True for t in registry.tools)
                    or len(visible.tools) != len(set(visible.names()))
                    or set(visible.names()) != native.keys() - PUBLIC_TOOLS
                    or any(native[t.name] is not t for t in visible.tools)):
                return False
            # Include even the hidden tools. A replaced handler or in-place schema
            # change invalidates the handoff even when the SDK cannot see it.
            definitions = []
            for tool in registry.tools:
                if tool.name == 'dafeiyu_draw':
                    continue
                # AstrBot normalizes MCP names for the SDK, then dispatches
                # with the original name. Both identities must remain stable.
                target = getattr(tool, 'mcp_tool', None)
                definitions.append((tool.name, id(tool), id(tool.handler), id(vars(tool).get('call')),
                                    tool.description, tool.parameters, getattr(tool, 'mcp_server_name', None),
                                    id(getattr(tool, 'mcp_client', None)), id(target),
                                    getattr(target, 'name', None), getattr(target, 'inputSchema', None)))
            evidence = (id(request), id(registry), id(private_tools), sorted(PUBLIC_TOOLS),
                        id(pages), sources, definitions)
            return hashlib.sha256(json.dumps(evidence, sort_keys=True, ensure_ascii=False,
                                             separators=(',', ':'), allow_nan=False).encode()).digest()
        except Exception:
            return False

    def _handoff_scope(self, provider, route, schemas):
        """Bind a one-step SDK description to the same live owner request and tools."""
        from .owner_window import OwnerWindow, supported
        turn = self.private_turn
        req = getattr(turn, 'private_request', None)
        if (not isinstance(self.window, OwnerWindow) or not req or not turn.private_chat
                or getattr(turn, 'request', None) is not req or turn.nonce != self.nonce
                or getattr(req, '_dafeiyu_history_window', None) is not self.window
                or getattr(req, '_dafeiyu_owner_cache_window', False) is not True
                or getattr(req, '_owner_private_memory', False) is not True
                or not supported(provider) or route[1] != provider.provider_config.get('model')):
            return
        binding = getattr(req, '_dafeiyu_generation_binding', None)
        cid = getattr(getattr(req, 'conversation', None), 'cid', None)
        event = getattr(req, '_dafeiyu_progress_event', None)
        registry = getattr(req, 'func_tool', None)
        native = getattr(registry, 'tools', None)
        if (not isinstance(cid, str) or not cid.strip() or not self._source_input
                or self._source_input != self._user_input(turn)
                or self.window._scope not in (None, hashlib.sha256(cid.encode()).digest())
                or not isinstance(binding, tuple) or len(binding) < 6 or binding[1] != self.nonce
                or binding[3] is not True or getattr(binding[0], 'closed', True)
                or not isinstance(binding[5], str) or binding[5] != turn.private_input[0]
                or event is None or event.get_extra('dafeiyu_native_request') is not req
                or event.get_extra('dafeiyu_draw_request') is not req
                or not event.get_extra('dafeiyu_generation_contract')
                or event.get_extra('dafeiyu_semantic_forgetting')
                or not isinstance(native, list)):
            return
        visible = native
        stamp = self._diary_filter
        if stamp is not None or getattr(req, '_dafeiyu_diary_pages', None):
            if not stamp:
                return
            from .private_diary import private_tools
            projected = private_tools({'func_tool': registry}, req)['func_tool']
            if self._diary_stamp(req, registry, projected) != stamp:
                return
            visible = projected.tools
            expected = projected.openai_schema(omit_empty_parameter_field=False)
            if schemas is None:
                # A third, tool-free packet rechecks the live projection in memory.
                schemas = expected
            elif ({r['function']['name']: r for r in expected}
                  != {r['function']['name']: r for r in schemas}):
                return
        if schemas is None or len(visible) != len(schemas):
            return
        epoch = event.get_extra('dafeiyu_context_epoch')
        names = {row['function'].get('name') for row in schemas}
        if (type(epoch) is not int or len(names) != len(schemas)
                or names != {t.name for t in visible}
                or any(getattr(t, 'active', False) is not True for t in native)):
            return
        # No reference to the request, principal, event, executable registry or payload survives.
        live = [(t.name, id(t), id(getattr(t, 'handler', None)), id(getattr(t, 'mcp_client', None)),
                 id(getattr(t, '__dict__', {}).get('call'))) for t in native if t.name != 'dafeiyu_draw']
        scope = (id(self.window), id(req), id(binding), id(event), id(registry), id(provider),
                 route, self.nonce, cid, epoch, event.unified_msg_origin, event.get_sender_id(),
                 event.message_obj.message_id, live)
        raw = json.dumps(scope, separators=(',', ':')).encode()
        return self._source_input, hashlib.sha256(raw + (stamp or b'')).digest()

    def check_diary_retry(self, provider, payload, extra):
        """Seal the handoff before the SDK await and verify again at the text-only send."""
        turn = self.private_turn
        req = getattr(turn, 'private_request', None)
        if (self._diary_filter is None and self._diary_retry is None
                and not getattr(req, '_dafeiyu_diary_pages', None)):
            return
        current = None
        try:
            from .photo_reply import cacheable_photo_handoff
            config = provider.provider_config
            route = (config.get('provider_source_id'), payload.get('model') or config.get('model'))
            scope = self._handoff_scope(provider, route, None)
            messages = payload['messages']
            if self.repair and messages[-1].get('role') == 'user':
                # Only the exact local notice may follow the tool exchange.
                from .world_format import RETRY_NOTE
                note = RETRY_NOTE.get()
                if note and messages[-1] == dict(role='user', content=_FORMAT_NOTICE + note):
                    messages = messages[:-1]
            receipt = messages[-1]
            job = req._dafeiyu_progress_event.get_extra('dafeiyu_background_picture')
            if (scope and not any(k in extra for k in ('tools', 'tool_choice', 'messages', 'model'))
                    and _complete_tool_tail(messages) and messages[-2].get('role') == 'assistant'
                    and messages[-2]['tool_calls'][0].get('type') == 'function'
                    and messages[-2]['tool_calls'][0]['function']['name'] == 'dafeiyu_draw'
                    and receipt.get('name') in (None, 'dafeiyu_draw')
                    and receipt.get('tool_call_id') == turn[-1].get('tool_call_id')
                    and cacheable_photo_handoff(req, turn.private_input[0], receipt.get('content')) is True):
                evidence = (id(job), job.work_epoch, receipt['tool_call_id'], getattr(req, 'prompt', None))
                current = (scope, hashlib.sha256(json.dumps(evidence, ensure_ascii=False).encode()).digest())
        except Exception:
            # Never expose a page or provider exception as diagnostic text.
            pass
        if self.mode == 'draw_pending':
            self._diary_retry = current
            if current or not self.draw_schema_reused:
                return
        elif current and current == self._diary_retry:
            return
        raise ValueError('Background picture reply binding expired')

    def _remember_pending_draw(self, call_id, size):
        """Remember one bounded SDK description and digests, never the model's arguments."""
        stamp = getattr(self, 'wire_signature', None)
        if not self._draw_scope or not stamp or not self._text_offer_fits(size, 0):
            return
        try:
            draw = self.draw_offer[3][-1]
            if (set(draw) != {'type', 'function'} or draw['type'] != 'function'
                    or draw['function'].get('name') != 'dafeiyu_draw'
                    or not set(draw['function']) <= {'name', 'description', 'parameters', 'strict'}):
                return
            encoded = json.dumps(draw, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
            if len(encoded) <= 65536:
                self.window._pending_draw_schema = (
                    self._draw_scope, hashlib.sha256(call_id.encode()).digest(), stamp[2][0], encoded)
        except (AttributeError, IndexError, KeyError, TypeError, ValueError, RecursionError, OverflowError):
            # An adapter can normalize its copy after sending it. Never interrupt the draw.
            return

    def _pending_tools(self, provider, route, payload, extra, schemas, previous):
        """Build an SDK-only candidate. Never write to the executable ToolSet."""
        if not previous:
            return
        try:
            from .photo_reply import cacheable_photo_handoff
            scope, call_digest, signature, encoded = previous
            messages = payload['messages']
            call_id = messages[-1]['tool_call_id']
            if (not scope or hashlib.sha256(call_id.encode()).digest() != call_digest
                    or messages[-2]['tool_calls'][0].get('type') != 'function'
                    or messages[-1].get('name') not in (None, 'dafeiyu_draw')
                    or self._handoff_scope(provider, route, schemas) != scope
                    or any(row.get('tool_call_id') == call_id or any(
                        c.get('id') == call_id for c in row.get('tool_calls') or ()) for row in messages[:-2])):
                return
            turn = self.private_turn
            if cacheable_photo_handoff(turn.private_request, turn.private_input[0],
                                        messages[-1].get('content')) is not True:
                return
            candidate = [*schemas, json.loads(encoded)]
            raw = json.dumps(candidate, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
            if (hashlib.sha256(raw.encode()).digest() != signature
                    or self.window.can_restore_tools(payload, extra, candidate) is not True):
                return
        except Exception:
            # Missing admission helper, unavailable budget or malformed evidence:
            # keep the original text-only call with just its remaining tools.
            return
        return candidate

    def _pending_photo(self, messages, previous_id):
        turn = self.private_turn
        if (not turn or not previous_id or self.picture or self.repair or self.closing
                or turn.private_request is not getattr(turn, 'request', None)
                or not isinstance(messages, list) or len(messages) < 3
                or not all(isinstance(m, dict) for m in messages[-3:])
                or messages[-2].get('role') != 'assistant'
                or previous_id != (self.nonce, messages[-1].get('tool_call_id'))
                or not _complete_tool_tail(messages)):
            return False
        calls = messages[-2]['tool_calls']
        function = calls[0].get('function')
        if not isinstance(function, dict) or function.get('name') != 'dafeiyu_draw':
            return False
        from .photo_reply import pending_photo_reply
        request, human = turn.private_request, turn.private_input[0]
        accepted = pending_photo_reply(request, human, messages[-1].get('content'))
        # A positive handoff already checked this event and its live reservation.
        # On rejection, a model proposal alone is insufficient for telemetry.
        try:
            if (calls[0].get('type') != 'function' or messages[-1].get('name') not in (None, 'dafeiyu_draw')
                    or not isinstance(human, str) or not human.strip()):
                return accepted
            if accepted:
                self._draw_admitted = True
                return accepted
            from .photo_reply import private_owner, standalone_photo_request
            event = request._dafeiyu_progress_event
            job = event.get_extra('dafeiyu_background_picture')
            if (job is not None and job.event is event and job.plugin.pending is job
                    and job.admitted is True and job.detached is True and job.state == 'rendering'
                    and not job.mid and not job.cancelled and private_owner(event)
                    and event.get_extra('dafeiyu_native_request') is request
                    and event.get_extra('dafeiyu_draw_request') is request
                    and event.get_extra('dafeiyu_draw_tool_called') is True):
                self.draw_skip = 'handoff' if standalone_photo_request(human) else 'wording'
        except Exception:
            # An unavailable diagnostic must not change the original decision.
            pass
        return accepted

    def _pending_receipt_tools(self, provider, route, payload, extra, schemas, previous, *, require_draw_tail=True):
        """Build a wire-only dafeiyu_draw candidate for non-standalone background draw continuations.

        Remaining live tools (e.g. world_now) stay auto-callable; req.func_tool still omits
        dafeiyu_draw and invoke() discards any repeat dafeiyu_draw proposal before the runner.
        """
        if not previous:
            return
        try:
            from .photo_reply import cacheable_draw_receipt
            messages = payload.get('messages') or []
            if not isinstance(messages, list) or len(messages) < 2 or not all(isinstance(m, dict) for m in messages[-2:]):
                return
            if '[SYSTEM NOTICE] User sent follow-up messages' in str(messages[-1].get('content')):
                return
            if require_draw_tail:
                scope, call_digest, signature, encoded = previous
                call_id = messages[-1].get('tool_call_id')
                if (not scope or not isinstance(call_id, str)
                        or hashlib.sha256(call_id.encode()).digest() != call_digest
                        or messages[-2].get('role') != 'assistant'
                        or not _complete_tool_tail(messages)
                        or messages[-2]['tool_calls'][0].get('type') != 'function'
                        or messages[-2]['tool_calls'][0].get('function', {}).get('name') != 'dafeiyu_draw'
                        or messages[-1].get('name') not in (None, 'dafeiyu_draw')
                        or any(row.get('tool_call_id') == call_id or any(
                            c.get('id') == call_id for c in row.get('tool_calls') or ()) for row in messages[:-2])):
                    return
                receipt_content = messages[-1].get('content')
            else:
                scope, signature, encoded = previous
                if not scope:
                    return
                receipt_content = None
            turn = self.private_turn
            if (not turn or self._source_input != scope[0]
                    or self._source_input != self._user_input(turn)
                    or self._handoff_scope(provider, route, schemas) != scope):
                return
            if cacheable_draw_receipt(turn.private_request, turn.private_input[0], receipt_content) is not True:
                return
            candidate = [*schemas, json.loads(encoded)]
            raw = json.dumps(candidate, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
            if (hashlib.sha256(raw.encode()).digest() != signature
                    or self.window.can_restore_tools(payload, extra, candidate) is not True):
                return
            return candidate, (scope, signature, encoded)
        except Exception:
            return

    def _apply_shadow_tools(self, provider, route, payload, extra):
        """Re-attach wire-only copies of non-privacy guard-removed tools to preserve KV cache prefix."""
        self.shadowed_tools = frozenset()
        turn = self.private_turn
        req = getattr(turn, 'private_request', None) if turn else None
        shadow = getattr(req, '_dafeiyu_wire_shadow_tools', None) if req is not None else None
        if (not isinstance(shadow, dict) or not shadow
                or self.disabled or self.closing or self.repair
                or payload.get('tool_choice', 'auto') != 'auto'):
            return
        schemas = payload.get('tools')
        if not isinstance(schemas, list) or not schemas:
            return
        existing = {row['function'].get('name') for row in schemas}
        allowed = set(SHADOWABLE_TOOLS) - existing
        if not allowed:
            return
        # Privacy boundary: never shadow any PUBLIC_TOOL when owner diary pages are loaded.
        from .private_diary import PUBLIC_TOOLS, has_owner_pages
        if has_owner_pages(req):
            allowed -= PUBLIC_TOOLS
        chosen = [shadow[name] for name in sorted(allowed) if name in shadow]
        if not chosen:
            return
        try:
            from astrbot.core.agent.tool import ToolSet
            extra_schemas = ToolSet(tools=chosen).openai_schema(omit_empty_parameter_field=False)
            if not isinstance(extra_schemas, list) or len(extra_schemas) != len(chosen):
                return
            merged = self._ordered([*schemas, *extra_schemas])
            draw = [row for row in merged if row['function'].get('name') == 'dafeiyu_draw']
            if len(draw) == 1:
                merged = [row for row in merged if row is not draw[0]] + draw
            check = getattr(self.window, 'can_restore_tools', None)
            if callable(check) and check(payload, extra, merged) is not True:
                return
            payload['tools'] = merged
            self.shadowed_tools = frozenset(t.name for t in chosen)
            if 'dafeiyu_draw' in self.shadowed_tools:
                self.mode = 'private_shadow'
        except Exception:
            self.shadowed_tools = frozenset()

    def _private_tools(self, provider, route, payload, schemas, previous, previous_id=None, *, pending=None, compound=None, extra=None):
        self.mode = 'private'
        self.draw_skip = None
        self._draw_admitted = False
        self._compound_draw = None
        draw = [row for row in schemas if row['function'].get('name') == 'dafeiyu_draw']
        if (not draw and payload.get('tool_choice', 'auto') == 'auto'
                and self._pending_photo(payload.get('messages'), previous_id)):
            from .photo_reply import PHOTO_ONLY
            # A new user entry can arrive before the follow-up flag is set.
            if pending and (self._source_input != pending[0][0]
                            or self._source_input != self._user_input(self.private_turn)):
                if self._draw_admitted:
                    self.draw_skip = 'input'
                return
            candidate = self._pending_tools(provider, route, payload, extra, schemas, pending)
            # A missing offer differs from a rejected candidate. The latter may
            # fail the exact call, binding, receipt, schema or budget checks.
            if candidate is None and self._draw_admitted:
                self.draw_skip = 'candidate' if pending else 'no_offer'
            # Additional short forms require the full same-request proof before
            # disabling any live actions. Preserve the original PHOTO_ONLY policy.
            if candidate is None and not PHOTO_ONLY.fullmatch(self.private_turn.private_input[0].strip()):
                return
            self.mode = 'draw_pending'
            # Keep auto only when the runner guard discards every tool proposal
            # before execution and the complete first-step schema is verified.
            payload['tool_choice'] = 'auto' if self.guarded_draw and candidate is not None else 'none'
            if candidate is not None:
                payload['tools'] = candidate
                self.draw_schema_reused = True
            return
        if (not draw and not self.picture and not self.repair and not self.closing
                and payload.get('tool_choice', 'auto') == 'auto'):
            if self.draw_skip == 'wording' and pending:
                reused = self._pending_receipt_tools(provider, route, payload, extra, schemas, pending, require_draw_tail=True)
                if reused is not None:
                    payload['tools'], self._compound_draw = reused
                    self.mode = 'draw_receipt'
                    self.draw_schema_reused = True
                    return
            elif compound is not None:
                reused = self._pending_receipt_tools(provider, route, payload, extra, schemas, compound, require_draw_tail=False)
                if reused is not None:
                    payload['tools'], self._compound_draw = reused
                    self.mode = 'draw_receipt'
                    self.draw_schema_reused = True
                    return
        if len(draw) == 1:
            payload['tools'] = [row for row in schemas if row is not draw[0]] + draw
            self.mode = 'draw_last'
            if not self.picture and payload.get('tool_choice', 'auto') == 'auto':
                self.draw_offer = (provider, route, self.nonce, payload['tools'])
            return
        if (draw or not previous or not self.picture or self.repair or self.closing
                or previous[0] is not provider or previous[1:3] != (route, self.nonce)
                or payload.get('tool_choice', 'auto') != 'auto'):
            return
        # Preserve the SDK prefix only for the result of the exact single call
        # we observed. Never restore a tool to AstrBot's executable registry.
        saved, call_id = previous[3:]
        messages = payload.get('messages') or []
        if (not isinstance(messages,list) or len(messages) < 2 or not all(isinstance(m,dict) for m in messages[-2:])
                or messages[-1].get('role') != 'tool' or messages[-1].get('tool_call_id') != call_id
                or messages[-2].get('role') != 'assistant'
                or '[SYSTEM NOTICE] User sent follow-up messages' in str(messages[-1].get('content'))):
            return
        calls = messages[-2].get('tool_calls') or []
        if (not isinstance(calls,list) or len(calls) != 1 or not isinstance(calls[0],dict)
                or calls[0].get('id') != call_id or not isinstance(calls[0].get('function'),dict)
                or calls[0]['function'].get('name') != 'dafeiyu_draw'
                or saved[:-1] != schemas):
            return
        payload['tools'] = copy.deepcopy(saved)
        self.mode = 'draw_receipt'

    @staticmethod
    def _ordered(schemas):
        """Use a deterministic SDK order, with per-turn selectors at the end."""
        names = [row['function'].get('name') for row in schemas]
        if not all(isinstance(n, str) and n for n in names) or len(set(names)) != len(names):
            return schemas
        from dafeiyu.dialogue.long_tools import CITY_STEPS
        variable = {'world_do', 'world_go', 'world_update', 'world_say', 'dafeiyu_draw'} | CITY_STEPS
        ordered=sorted(schemas, key=lambda row:(row['function']['name'] in variable, row['function']['name']))
        # SDK copy only. Preserve array order (including enums and required
        # parameters), tool identity and each turn's current executable schema.
        def stable(value):
            if isinstance(value,dict) and all(isinstance(k,str) for k in value):
                return {k:stable(value[k]) for k in sorted(value)}
            if isinstance(value,list):return [stable(item) for item in value]
            return value
        return [stable(row) for row in ordered]

    def prepare(self, provider, payload, extra, private):
        self.draw_schema_reused = False
        if self.mode in ('draw_pending', 'draw_text'):
            # AstrBot can retry internally with tools removed but the rejected
            # choice still present. This is the one permitted text fallback.
            if self._draw_text_sent:
                raise ValueError('Background picture text fallback exhausted')
            self.mode = 'draw_text'
            self.disabled = self._draw_text_sent = True
            for packet in (payload, extra):
                packet.pop('tools', None)
                packet.pop('tool_choice', None)
            return
        pending = getattr(self.window, '_pending_draw_schema', None)
        if pending is not None:
            self.window._pending_draw_schema = None
        compound = getattr(self.window, '_compound_draw_schema', None)
        if compound is not None:
            self.window._compound_draw_schema = None
        self._draw_scope = None
        self.shadowed_tools = frozenset()
        self._compound_draw = None
        if self.disabled or not (self.nonce and self.window and self.window.extended):
            return
        previous_draw = getattr(self.window, '_draw_wire', None)
        previous_id = getattr(self.window, '_draw_call_id', None)
        self.window._draw_call_id = None
        self.window._draw_wire = self.draw_offer = None
        self.private_offer = None
        if not (self.closing or self.repair):
            # A normal call with a reduced/absent tool list supersedes the
            # previous one, including overrides or provider fallback.
            self.window._world_schema = None
            self.window._world_schema_fits = False
            self.window._private_retry = None
            self.mode = ''
        config = getattr(provider, 'provider_config', {}) or {}
        model = payload.get('model') or config.get('model')
        route = (config.get('provider_source_id'), model)
        if route not in DEFAULT_THINKING_SWITCHES or any(
                key in extra for key in ('tools', 'tool_choice', 'messages', 'model')):
            return
        schemas = payload.get('tools')
        if schemas:
            if not isinstance(schemas, list) or not all(
                    isinstance(row, dict) and row.get('type') == 'function'
                    and isinstance(row.get('function'), dict) for row in schemas):
                return
            if (payload.get('tool_choice', 'auto') == 'auto' and not (self.closing or self.repair)
                    and (private or turn_audit.is_world_attempt())):
                schemas = payload['tools'] = self._ordered(schemas)
            if private:
                if self._source_input is None:
                    self._source_input = self._user_input(payload.get('messages'))
                self._private_tools(provider, route, payload, schemas, previous_draw, previous_id,
                                    pending=pending, compound=compound, extra=extra)
                if self.mode in ('private', 'draw_last'):
                    self._apply_shadow_tools(provider, route, payload, extra)
                if self.shadowed_tools:
                    self.draw_offer = None
                if self.draw_offer and not self.shadowed_tools and not (self.closing or self.repair):
                    try:
                        self._draw_scope = self._handoff_scope(provider, route, payload['tools'])
                    except Exception:
                        self._draw_scope = None
                # A pending render or shadowed tool set must not seed a later format
                # repair with descriptions which have already left the live registry.
                if (self.mode not in ('draw_pending', 'draw_receipt') and not self.shadowed_tools
                        and not (self.closing or self.repair or self.picture)
                        and payload.get('tool_choice', 'auto') == 'auto'):
                    self.private_offer = (provider, route, self.nonce, payload['tools'])
            elif turn_audit.is_world_attempt() and not (self.closing or self.repair):
                self.window._world_schema = (provider, route, self.nonce, copy.deepcopy(schemas))
                self.mode = 'world'
            return
        if 'tools' in payload or 'tool_choice' in payload:
            return
        if private:
            if not self.repair or self.closing:
                return
            previous = getattr(self.window, '_private_retry', None)
        elif (turn_audit.is_world_attempt() and (self.closing or self.repair)
              and getattr(self.window, '_world_schema_fits', False)):
            previous = getattr(self.window, '_world_schema', None)
        else:
            return
        if not previous or previous[0] is not provider or previous[1:3] != (route, self.nonce):
            return
        # AstrBot still receives func_tool=None, so even a non-compliant reply
        # cannot run a tool. Preserve the preceding wire prefix for text only.
        check = getattr(self.window, 'can_restore_tools', None)
        if getattr(self.window, 'lane', None) in ('owner', 'world') and (
                not callable(check) or not check(payload, extra, previous[3])):
            self.close_skipped = 1
            return
        payload['tools'] = copy.deepcopy(previous[3])
        payload['tool_choice'] = 'none'
        self.mode = 'private_retry' if private else 'closed'

    def _text_offer_fits(self, size, legacy_limit):
        # Only measured windows can recheck the complete, converted text-only
        # request. Short adapters keep their old conservative thresholds.
        if type(size) is not int or size <= 0:
            return False
        if size <= legacy_limit:
            return True
        from .owner_window import OUTPUT, OwnerWindow, WorldWindow
        return (isinstance(self.window, (OwnerWindow, WorldWindow))
                and callable(getattr(self.window, 'can_restore_tools', None))
                and size + OUTPUT + self.window.margin <= self.window.context_tokens)

    def observe(self, result):
        if self.private_offer:
            size = getattr(getattr(result, 'usage', None), 'input', 0) or 0
            if not getattr(result, 'tools_call_name', None) and self._text_offer_fits(size, 98304):
                self.window._private_retry = (*self.private_offer[:3], copy.deepcopy(self.private_offer[3]))
            self.private_offer = None
        if self.mode == 'draw_last' and self.draw_offer:
            ids = getattr(result, 'tools_call_ids', None) or []
            size = getattr(getattr(result, 'usage', None), 'input', 0) or 0
            if (getattr(result, 'tools_call_name', None) == ['dafeiyu_draw'] and len(ids) == 1
                    and isinstance(ids[0], str) and ids[0]):
                # Delivered images keep the existing small-window, exact-call rules.
                # The separate pending copy is for a text-only handoff.
                self.window._draw_call_id = (self.nonce, ids[0])
                if 0 < size <= 98304:
                    self.window._draw_wire = (*self.draw_offer[:3], copy.deepcopy(self.draw_offer[3]), ids[0])
                self._remember_pending_draw(ids[0], size)
            self.draw_offer = None
            self._draw_scope = None
        if self.mode == 'draw_receipt' and self._compound_draw is not None:
            called = getattr(result, 'tools_call_name', None) or ()
            if called and 'dafeiyu_draw' not in called:
                self.window._compound_draw_schema = self._compound_draw
            self._compound_draw = None
        if self.picture and 'dafeiyu_draw' in (getattr(result, 'tools_call_name', None) or ()):
            raise ValueError('Duplicate draw after confirmed delivery')
        if self.mode == 'world':
            size = getattr(getattr(result, 'usage', None), 'input', 0) or 0
            self.window._world_schema_fits = self._text_offer_fits(size, 65536)
        if self.mode in ('closed','private_retry') and getattr(result, 'tools_call_name', None):
            raise ValueError('Unexpected tool in text-only closing step')


def _draw_proposal(response):
    """Inspect the whole SDK reply. Text-only parsing can omit tool fields."""
    def field(obj, name):
        return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)

    def proposed(obj):
        if not obj:
            return False
        if (field(obj, 'role') in ('tool', 'function')
                or field(obj, 'finish_reason') in ('tool_calls', 'function_call', 'tool_use')
                or field(obj, 'function_call') is not None or field(obj, 'tool_call') is not None
                or any(field(obj, key) for key in ('tool_calls', 'tools_call_name', 'tools_call_ids',
                                                   'tools_call_args', 'tools_call_extra_content'))):
            return True
        content = field(obj, 'content')
        return isinstance(content, list) and any(
            field(part, 'type') in ('tool_call', 'tool_use', 'function_call', 'custom_tool_call')
            for part in content)

    raw = field(response, 'raw_completion')
    for source in (response, raw, field(raw, 'data')):
        if proposed(source):
            return True
        for choice in field(source, 'choices') or ():
            if proposed(choice) or proposed(field(choice, 'message')) or proposed(field(choice, 'delta')):
                return True
    return False


def _draw_text_usable(response):
    text = getattr(response, 'completion_text', None)
    return isinstance(text, str) and bool(text.strip()) and not _draw_proposal(response)
