"""Request-local JSON mode for the inspected AstrBot OpenAI-compatible adapter."""
import asyncio
import functools
import inspect
import json
import re
import copy
from contextvars import ContextVar
import uuid
import hashlib
import time
from dafeiyu.runtime.diagnostics import phase
from dafeiyu.runtime.provider_health import routes
from dafeiyu.runtime import model_routes

from .prompt_cache import project_turn_data, turn_input_index
from .route_receipts import route_tools
from .personal_actions import personal_tools
from .wardrobe import outfit_tools
from . import turn_audit, reply_transport

MARKER='<!-- BEGIN_DAFEIYU_GENERATION -->'
STRUCTURED_MARKER='<!-- DAFEIYU_STRUCTURED_TASK -->'
from .wire_prefix import (
    DEFAULT_THINKING_SWITCHES,
    _FORMAT_NOTICE,
    _MEMORY_TOOL_CATS,
    _PUBLIC_TOOL_CATS,
    _WirePrefix,
    _complete_tool_tail,
    _draw_proposal,
    _draw_text_usable,
    _finished_picture,
    _log_usage,
    _normalize_thinking_switches,
    _prefix_change,
    _system_diff,
    _system_profile,
    _tool_category,
    _tool_schema_map,
    _tools_diff,
)
CURRENT=ContextVar('dafeiyu_generation_capability',default=None)
STRUCTURED=ContextVar('dafeiyu_structured_task',default=False)
OUTPUT_BUDGET=ContextVar('dafeiyu_output_budget',default=None)
WIRE_SCOPE=ContextVar('dafeiyu_wire_scope',default=(False,False,(),False,False))
WIRE_PREFIX=ContextVar('dafeiyu_wire_prefix',default=None)
DRAW_INFERENCE=ContextVar('dafeiyu_draw_inference',default=None)
_PREPARED_HISTORY=ContextVar('dafeiyu_prepared_history',default=None)


async def _draw_inference(responses, runner):
    """One guard across native empty-output retries and all provider candidates."""
    guard = {'request': runner.req, 'sealed': False}
    iterator = aiter(responses)
    missing = object()
    try:
        while True:
            # A plugin reload can remove class-level hooks while the model is
            # answering. Keep the candidate boundary with this one runner
            # until the current native attempt returns, including its retries.
            native = runner._iter_llm_responses
            previous = vars(runner).get('_iter_llm_responses', missing)

            @functools.wraps(native)
            def candidate(*args, **kwargs):
                if DRAW_INFERENCE.get() is guard and guard.get('sealed'):
                    raise RuntimeError('Background picture reply already attempted')
                return native(*args, **kwargs)

            # Do not carry the context token across a yield. The consumer may
            # close this generator from a different task, or start a new turn.
            runner._iter_llm_responses = candidate
            token = DRAW_INFERENCE.set(guard)
            try:
                item = await anext(iterator)
            except StopAsyncIteration:
                return
            finally:
                DRAW_INFERENCE.reset(token)
                if vars(runner).get('_iter_llm_responses') is candidate:
                    if previous is missing:
                        del runner._iter_llm_responses
                    else:
                        runner._iter_llm_responses = previous
            yield item
    finally:
        guard.clear()
        close = getattr(iterator, 'aclose', None)
        if close is not None:
            await close()


def _bind_once(native):
    """Reuse a validated history only during the exact reset which prepared it."""
    @functools.wraps(native)
    def bind(history):
        prepared = _PREPARED_HISTORY.get()
        if (prepared and prepared[0] is history and prepared[1] is asyncio.current_task()
                and prepared[2] is native and prepared[3] is not None):
            messages, prepared[3] = prepared[3], None
            return messages
        return native(history)
    return bind


async def _reset_with_history(owner, original, runner, args, kwargs):
    request = kwargs.get('request', args[1] if len(args)>1 else None)
    binding = getattr(request,'_dafeiyu_generation_binding',None)
    history = getattr(request,'contexts',None)
    adapter = owner.history_adapter
    if (owner.closed or not binding or binding[0] is not owner or not adapter
            or not isinstance(history,list) or len(history)<12
            or getattr(adapter[0], 'bind_checkpoint_messages', None) is not adapter[2]):
        return await original(runner,*args,**kwargs)
    # Native validation, including checkpoint placement and _no_save, is
    # synchronous. Do it once outside the QQ loop without altering the request.
    def prepare():
        # A request normally owns a plain JSON history. Snapshot mutable parts
        # too, so a concurrent redaction cannot leave stale validated content.
        source = copy.deepcopy(history)
        return source, adapter[1](source)

    with phase('history_bind'):
        source,validated = await asyncio.to_thread(prepare)
    if (owner.closed or request.contexts is not history or history != source
            or getattr(request,'_dafeiyu_generation_binding',None) is not binding):
        return await original(runner,*args,**kwargs)
    # The hook consumes this reference before the first media/network await.
    prepared = [history, asyncio.current_task(), adapter[1], validated]
    del source, validated
    token = _PREPARED_HISTORY.set(prepared)
    try:
        return await original(runner,*args,**kwargs)
    finally:
        prepared.clear()
        _PREPARED_HISTORY.reset(token)

_EXAMPLE_METADATA = {
    'focus': ['social'], 'claims': [],
    'learning': {'privacy': {'action':'none','evidence':'','ids':[],'subject':'speaker','modality':'direct'}, 'items':[]},
    'expression': 'neutral',
}
# Keep the opening brace. A comma replaces the closing brace before "reply".
_EXAMPLE_METADATA_LENGTH = len(json.dumps(_EXAMPLE_METADATA, separators=(',',':'))) - 1
# The strict parser expands learning={} to exactly the same empty proposal.
# Only the generated envelope changes. Never normalize a real learning record.
_COMPACT_EXAMPLE_METADATA = {**_EXAMPLE_METADATA, 'learning': {}}
_LEARNING_OVERHEAD = len(json.dumps(_EXAMPLE_METADATA['learning'], separators=(',', ':'))) - 2

PRIVATE_LIMIT_NOTICE = (
    "[SYSTEM NOTICE: Agent step budget exhausted] 本轮工具已结束。按每项实际结果完成原来的回复，"
    "用平时的口吻说办好了什么、还剩什么。停在这里的已知原因是本轮工具结束；"
    "剩下的事可以直接说还没办，不另编个人打算、物品情况或其他原因。无需对方再提醒，也不用许诺下一步。"
    "只有对方问起调用限制时才解释技术细节。"
)


class WireMessages(list):
    _dafeiyu_protocol_projected=True


class NativeContexts(list):
    """Capability attached by the owned runner, never inferred from chat text."""
    def __init__(self,messages,nonce,first_route_choice=False,outfit_choice=None,voice_tones=(),private_chat=False,final_acks=(),private_input=(None,None),private_request=None):
        super().__init__(messages);self.nonce=nonce;self.first_route_choice=first_route_choice;self.outfit_choice=outfit_choice
        self.voice_tones=voice_tones
        self.private_chat=private_chat
        self.final_acks=final_acks
        self.private_input=private_input
        self.private_request=private_request

    def __copy__(self):return list(self)

    def __deepcopy__(self,memo):return copy.deepcopy(list(self),memo)


def arm_contract(enabled):
    nonce=uuid.uuid4().hex if enabled else None
    CURRENT.set(nonce)
    return nonce


def contract_request(kwargs):
    contexts=kwargs.get('contexts')
    if isinstance(contexts,NativeContexts):
        nonce=contexts.nonce
        prompts=[m.get('content') if isinstance(m,dict) else getattr(m,'content',None)
            for m in contexts if (m.get('role') if isinstance(m,dict) else getattr(m,'role',None))=='system']
    else:
        nonce=CURRENT.get();prompts=[kwargs.get('system_prompt')]
    return bool(nonce and any(isinstance(p,str) and MARKER in p and '<!-- DAFEIYU_CAP:'+nonce+' -->' in p for p in prompts))


def _project_examples(messages, *, world_wake, cache_window, window=None, savings=None, closing=False):
    """Wrap historical assistant words only on the outgoing model copy."""
    replies = []
    # A tool-budget notice is not the wake. Use the same input boundary as
    # project_turn_data so closing never re-encodes the already-sent wake.
    current = turn_input_index(messages, closing=bool(cache_window and world_wake and closing))
    if current is None:
        current = -1
    for index, message in enumerate(messages):
        # Some native paths return a plain string and others one text part.
        # Touch neither a real multipart input nor a part with extra metadata.
        if cache_window and index < current and message.get('role') == 'user':
            parts = message.get('content')
            if (isinstance(parts, list) and len(parts) == 1 and isinstance(parts[0], dict)
                    and set(parts[0]) == {'type', 'text'} and parts[0]['type'] == 'text'
                    and isinstance(parts[0]['text'], str)):
                messages[index] = dict(message, content=parts[0]['text'])
        if message.get('role') != 'assistant' or message.get('tool_calls'):
            continue
        body = message.get('content')
        if isinstance(body, list) and body and all(
                isinstance(p, dict) and p.get('type') == 'text' and isinstance(p.get('text'), str)
                for p in body):
            body = ''.join(p['text'] for p in body)
        if isinstance(body, str):
            replies.append((index, body))

    # These are synthetic examples, never real learning proposals. The parser
    # expands {} to the same empty record. One representation also keeps old
    # answers byte-stable when a new message arrives.
    # A tool loop may repeatedly project the very same conversation. Keep
    # only the current runner's encodings, never a reply or a prompt cache
    # shared between turns. Recheck each body after privacy edits or truncation.
    previous_rows = getattr(window, '_encoded_replies', {}) if cache_window else {}
    encoded = {}
    saved = 0
    for position, (index, body) in enumerate(replies):
        previous = previous_rows.get(index)
        if previous and previous[0] == body and index < current:
            encoded[index] = previous
            messages[index] = dict(messages[index], content=previous[1])
            if savings is not None:
                savings['reused'] = savings.get('reused', 0) + 1
            continue
        if cache_window:
            metadata = _COMPACT_EXAMPLE_METADATA
        elif world_wake and position < len(replies) - 6:
            metadata = {}
            saved += _EXAMPLE_METADATA_LENGTH
        else:
            metadata = _EXAMPLE_METADATA
        content = json.dumps({**metadata, 'reply':body}, ensure_ascii=False,
                             separators=(',', ':') if world_wake or cache_window else None)
        messages[index] = dict(messages[index], content=content)
        if cache_window and window is not None and index < current:
            encoded[index] = (body, content)
    if cache_window and window is not None:
        window._encoded_replies = encoded
    if saved:
        turn_audit.logger.info('[world-history] metadata_characters_saved=%d', saved)
    if cache_window:
        # Count just the change from the old anchored examples, not all
        # historical wrappers. This is a character count, not billed tokens.
        head, recent = (37, 6) if world_wake else (31, 12)
        previous = min(head, max(0, len(replies) - recent))
        return (len(replies) - previous) * _LEARNING_OVERHEAD
    return 0


def constrain_payload(payload,allow_contract=False,allow_structured=False,sanitize_messages=None,voice_tones=(),final_acks=(),*,private_chat=False,private_input=(None,None),private_request=None,cache_window=False):
    messages=payload.get('messages',[])
    if not (allow_contract or allow_structured):
        return
    payload['response_format']={'type':'json_object'}
    if getattr(messages,'_dafeiyu_protocol_projected',False):return
    world_wake = allow_contract and not private_chat and turn_audit.is_world_attempt()
    if allow_contract:
        messages=WireMessages(messages)
        payload['messages']=messages
        if final_acks and messages and messages[-1].get('role')=='user':
            last=messages[-1]
            body=last.get('content')
            if body==PRIVATE_LIMIT_NOTICE or body==[{'type':'text','text':PRIVATE_LIMIT_NOTICE}]:
                facts=json.dumps(final_acks,ensure_ascii=False).replace('<','\\u003c')
                messages[-1]=dict(last,content=PRIVATE_LIMIT_NOTICE+'\n本轮鱼世界已确认的各项操作：'+facts
                                  +'\n合起来说清本次托办的进度，措辞由你自己选。已经回答了对方的话，就可以在这里收住。')
    if allow_contract:
        prefix = WIRE_PREFIX.get()
        closing = bool(prefix and prefix.closing and world_wake)
        if private_chat and cache_window and isinstance(prefix, _WirePrefix):
            # Capture the native input before projections append live tool facts.
            prefix._source_input = prefix._user_input(messages)
        window = getattr(private_request, '_dafeiyu_history_window', None)
        if world_wake and prefix and getattr(prefix.window, 'lane', None) == 'world':
            # Select complete rounds before projecting any references to their receipts.
            prefix.window.fit(payload, messages, closing=closing)
        elif private_chat and cache_window and callable(getattr(window, 'fit', None)):
            window.fit(payload, messages, closing=bool(prefix and prefix.closing))
        savings = {}
        savings['example'] = _project_examples(messages, world_wake=world_wake,
                                  cache_window=cache_window and (private_chat or world_wake),
                                  window=getattr(prefix,'window',None),savings=savings,closing=closing)
        if prefix is not None:
            prefix.savings = savings
        from .world_format import RETRY_NOTE
        note = RETRY_NOTE.get()
        inline = note if cache_window and not closing and (world_wake or private_chat) else ''
        # A retry of a tool-using turn should not rewrite the earlier user
        # message ahead of a long receipt. This notice exists only on the
        # text-only SDK copy, never in the persisted chat or runner context.
        after_tools = bool(inline and prefix and prefix.repair and _complete_tool_tail(messages))
        dedup = project_turn_data(messages,MARKER,sanitize_messages,voice_tones,private_chat=private_chat,
                                  private_input=private_input,private_request=private_request,world_wake=world_wake,
                                  cache_window=cache_window,closing=closing,retry_note='' if after_tools else inline,
                                  savings=savings)
        if after_tools and dedup is not None:
            messages.append(dict(role='user',content=_FORMAT_NOTICE+note))
        elif note and (not inline or dedup is None):
            # Only the outbound retry copy gets the correction. The real input
            # stays last, and tool messages stay paired with the original call.
            for index in range(len(messages)-1, -1, -1):
                row = messages[index]
                if not isinstance(row, dict) or row.get('role') != 'user':
                    continue
                body = row.get('content')
                if isinstance(body, str):
                    messages[index] = dict(row, content=note+'\n\n'+body)
                elif isinstance(body, list):
                    messages[index] = dict(row, content=[{'type':'text', 'text':note+'\n\n'}, *body])
                break
        return dedup


def isolate_background(payload):
    # A summarizer can copy the current system message into contexts. That does
    # not make it a chat generation, nor authorize the chat's JSON instructions.
    messages=list(payload.get('messages',[]));changed=False
    for index,message in enumerate(messages):
        body=message.get('content')
        if message.get('role') != 'system' or not isinstance(body, str):
            continue
        # A copied or truncated FishWorld prompt may have lost the chat capability.
        # Its optional interest is neither a lasting fact nor an instruction for a summary.
        if '<!-- BEGIN_FISHWORLD_INTEREST -->' in body:
            body = re.sub(r'\n?<!-- BEGIN_FISHWORLD_INTEREST -->.*?(?:<!-- END_FISHWORLD_INTEREST -->|\Z)',
                          '', body, flags=re.S)
        if MARKER in body and re.search(r'<!-- DAFEIYU_CAP:[a-f0-9]{32} -->', body):
            for name in ('GENERATION','REQUEST_DATA','RELATIONSHIP','WORLD_PLAN','DIARY','ROUTES','PREFERENCES','OWNER_CONTACT_BUDGET'):
                body=re.sub(r'\n?<!-- BEGIN_DAFEIYU_'+name+r' -->.*?<!-- END_DAFEIYU_'+name+r' -->','',body,flags=re.S)
        if body != message['content']:
            messages[index] = dict(message, content=body)
            changed = True
    if changed:payload['messages']=messages


class ProviderContracts:
    def __init__(self, is_current=None, thinking_switches=None, queue_owner=None):
        self.installed = []
        self.runner_adapter = None
        self.capture_adapter = None
        self.queue_owner=queue_owner
        self.capture_layer=None
        self.history_adapter = None
        self.closed = False
        self.is_current = is_current
        self.thinking_switches = _normalize_thinking_switches(thinking_switches)
        self.private_low_requests = 0
        self.wire_signatures={}
        self.wire_tool_maps={}
        self.wire_sys_maps={}
        self.connections=reply_transport.Connections()
        self.route_context=None

    def bind_routes(self, context):
        self.route_context=context
        if self.closed or not model_routes.paired(context.get_config()):
            return False
        return all(self.install(context.get_provider_by_id(key))
                   for key in (model_routes.PRIMARY, model_routes.BACKUP))

    def auxiliary_backup(self, provider):
        context=self.route_context
        if self.closed or not context or not model_routes.paired(context.get_config()):
            return None
        if context.get_provider_by_id(model_routes.PRIMARY) is not provider:
            return None
        alternate=context.get_provider_by_id(model_routes.BACKUP)
        if alternate is not provider and self.install(alternate):
            return alternate
        return None

    def observe_prefix(self, frame, provider, payload, private):
        # Update the baseline only after the provider actually reports usage.
        # The request and lane hold digests, never prompt text or tool arguments.
        frame.wire_signature = None
        if frame.mode == 'draw_pending':
            frame.draw_choice = payload.get('tool_choice')
        if not getattr(frame.window, 'extended', False):
            return
        try:
            system=next((r.get('content') for r in payload.get('messages',())
                         if isinstance(r,dict) and r.get('role')=='system'),'')
            if not isinstance(system,str):return
            tools=json.dumps(payload.get('tools',()),ensure_ascii=False,separators=(',',':'))
            current=(hashlib.sha256(tools.encode()).digest(),hashlib.sha256(system.encode()).digest())
            tool_maps = getattr(self, 'wire_tool_maps', None)
            tool_map = _tool_schema_map(payload.get('tools')) if tool_maps is not None else None
            sys_maps = getattr(self, 'wire_sys_maps', None)
            sys_prof = _system_profile(system) if sys_maps is not None else None
            frame.wire_signature = (self.wire_signatures, (id(provider), private), current,
                                    tool_maps, tool_map, sys_maps, sys_prof)
        except (AttributeError,ValueError,TypeError,RecursionError):
            return

    def install_runner(self):
        if self.closed:
            return
        if self.runner_adapter is None:
            from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
            from .turn_history import DialogueTurnTruncator

            original=ToolLoopAgentRunner._sanitize_contexts_for_provider
            original_reset=ToolLoopAgentRunner.reset
            from astrbot.core.agent.runners import tool_loop_agent_runner as runner_module
            native_bind = getattr(runner_module, 'bind_checkpoint_messages', None)
            if callable(native_bind):
                prepared_bind = _bind_once(native_bind)
                self.history_adapter = (runner_module, native_bind, prepared_bind)
                runner_module.bind_checkpoint_messages = prepared_bind
            owner=self
            @functools.wraps(original)
            def contexts(runner,messages):
                result=original(runner,messages)
                binding=getattr(runner.req,'_dafeiyu_generation_binding',None)
                if not owner.closed and binding and binding[0] is owner:
                    owner.install(runner.provider)
                    runner.req._dafeiyu_word_provider=runner.provider
                    from dafeiyu.runtime.outbound import project_history
                    result=project_history(result,binding[2])
                    from .private_diary import project as project_diary
                    result=project_diary(result,runner.req,MARKER)
                    from .self_mood import project_receipts
                    result=project_receipts(result,runner.req,MARKER)
                    ceiling=getattr(runner,'_step_budget_max',None)
                    closing=(binding[3] and binding[4] and not runner.req.func_tool and ceiling
                             and runner._step_budget_used>=ceiling)
                    reminder=next((p.text for p in getattr(runner.req,'extra_user_content_parts',()) or ()
                                   if isinstance(getattr(p,'text',None),str) and p.text.startswith('<system_reminder>')
                                   and p.text.endswith('</system_reminder>')),None) if binding[3] else None
                    from .turn_progress import project
                    result = project(result, runner.req)
                    bound = NativeContexts(result,binding[1],getattr(runner.req,'_dafeiyu_route_decision',False),
                                          getattr(runner.req,'_dafeiyu_outfit_choice',None),
                                          getattr(runner.req,'_dafeiyu_voice_tones',()),binding[3],
                                          binding[4]() if closing else (),(binding[5],reminder),runner.req if binding[3] else None)
                    if getattr(runner.provider, '_dafeiyu_generation_json_owner', None) is not owner:
                        async def retry_format():
                            reply = await runner.provider.text_chat(
                                contexts=bound, func_tool=None, session_id=runner.req.session_id,
                                conversation_id=getattr(runner.req.conversation, 'cid', None),
                                extra_user_content_parts=runner.req.extra_user_content_parts,
                                model=runner.req.model, abort_signal=runner._abort_signal, request_max_retries=1)
                            if getattr(reply, 'tools_call_name', None):
                                raise ValueError('Unexpected tool in format recovery')
                            return reply.completion_text
                        runner.req._dafeiyu_retry_format = retry_format
                    bound.request = runner.req
                    bound.final_step = bool(ceiling and runner.req.func_tool is None
                                            and runner._step_budget_used >= ceiling)
                    return bound
                return result
            @functools.wraps(original_reset)
            async def reset(runner, *args, **kwargs):
                result = await _reset_with_history(owner, original_reset, runner, args, kwargs)
                binding = getattr(runner.req, '_dafeiyu_generation_binding', None)
                if not owner.closed and binding and binding[0] is owner:
                    from .owner_window import configure_world
                    enabled = getattr(runner.req, '_dafeiyu_owner_cache_window', False)
                    if (enabled is True and len(binding) >= 4 and binding[3] is False
                            and not getattr(runner.req, '_owner_private_memory', False)
                            and turn_audit.active_turn(binding[1]) is not None
                            and configure_world(runner, owner)):
                        return
                    window = DialogueTurnTruncator.for_runner(runner, enabled)
                    from .local_context import LocalContext
                    config = runner.request_context_manager.config

                    class WindowedLocalContext(LocalContext):
                        async def process(self, messages, trusted_token_usage=0):
                            messages = window.truncate_by_turns(
                                messages, config.enforce_max_turns, config.truncate_turns)
                            return await super().process(messages, trusted_token_usage)

                    runner.request_context_manager = WindowedLocalContext(runner)
                    runner.req._dafeiyu_history_window = window  # default policy before scoping the route
                from .owner_window import configure
                configure(runner, owner)
                return result

            original_steps=ToolLoopAgentRunner.step_until_done
            @functools.wraps(original_steps)
            async def steps(runner, *args, **kwargs):
                binding=getattr(runner.req,'_dafeiyu_generation_binding',None)
                private=not owner.closed and binding and binding[0] is owner and binding[3]
                if private:
                    previous=vars(runner).get('MAX_STEPS_REACHED_PROMPT')
                    runner.MAX_STEPS_REACHED_PROMPT=PRIVATE_LIMIT_NOTICE
                try:
                    async for reply in original_steps(runner,*args,**kwargs):
                        yield reply
                finally:
                    window = getattr(runner.req, '_dafeiyu_history_window', None)
                    if getattr(window, '_encoded_replies', None):
                        window._encoded_replies.clear()
                    if private:
                        if previous is None:
                            del runner.MAX_STEPS_REACHED_PROMPT
                        else:
                            runner.MAX_STEPS_REACHED_PROMPT=previous

            methods = {
                '_sanitize_contexts_for_provider': (original, contexts),
                'reset': (original_reset, reset),
                'step_until_done': (original_steps, steps),
            }
            original_handle_tools = getattr(ToolLoopAgentRunner, '_handle_function_tools', None)
            if inspect.isasyncgenfunction(original_handle_tools):
                @functools.wraps(original_handle_tools)
                async def guarded_tools(runner, req, llm_response):
                    binding = getattr(req, '_dafeiyu_generation_binding', None)
                    saved_tools = None
                    if not owner.closed and binding and binding[0] is owner and len(binding) >= 4 and binding[3] is True:
                        from .private_diary import PUBLIC_TOOLS, has_owner_pages, private_tools
                        proposed = set(getattr(llm_response, 'tools_call_name', None) or ())
                        if has_owner_pages(req) and (proposed & PUBLIC_TOOLS):
                            saved_tools = req.func_tool
                            req.func_tool = private_tools({'func_tool': saved_tools}, req)['func_tool']
                    try:
                        async for item in original_handle_tools(runner, req, llm_response):
                            yield item
                    finally:
                        if saved_tools is not None:
                            req.func_tool = saved_tools
                methods['_handle_function_tools'] = (original_handle_tools, guarded_tools)
            # Keep AstrBot's streaming, stop, fallback and message assembly. Reorder only
            # the current inference, without restarting a run or its tool executor.
            run_model=getattr(ToolLoopAgentRunner,"_iter_llm_responses_with_fallback",None)
            if run_model:
                @functools.wraps(run_model)
                async def inference(runner,*args,**kwargs):
                    req=runner.req
                    binding=getattr(req,"_dafeiyu_generation_binding",None)
                    if owner.closed or not binding or binding[0] is not owner:
                        async for item in run_model(runner,*args,**kwargs):yield item
                        return
                    pool=getattr(req,"_dafeiyu_route_pool",None)
                    if not pool:
                        pool=req._dafeiyu_route_pool=(runner.provider,*runner.fallback_providers)
                    ordered=routes.order(runner.provider,pool,explicit=bool(getattr(req,"model",None)))
                    if getattr(req,'_dafeiyu_city_inference',False) is True and not getattr(req,'model',None):
                        ordered=routes.city_backups(runner.provider,ordered)
                    old=runner.fallback_providers
                    runner.provider,runner.fallback_providers=ordered[0],ordered[1:]
                    try:
                        responses = run_model(runner,*args,**kwargs)
                        window = getattr(req, '_dafeiyu_history_window', None)
                        if (len(binding) >= 4 and binding[3] is True
                                and getattr(window, '_draw_call_id', None)):
                            responses = _draw_inference(responses, runner)
                        async for item in responses:yield item
                    finally:
                        runner.fallback_providers=old
                methods["_iter_llm_responses_with_fallback"]=(run_model,inference)
            for name, (_, wrapper) in methods.items():
                setattr(ToolLoopAgentRunner, name, wrapper)
            self.runner_adapter = (ToolLoopAgentRunner, methods)
            from astrbot.core.pipeline.process_stage import follow_up
            from astrbot.core.pipeline.process_stage.method.agent_sub_stages import internal
            from .photo_reply import capture_filter
            original_capture=internal.try_capture_follow_up
            guarded_capture=capture_filter(original_capture,follow_up._ACTIVE_AGENT_RUNNERS,lambda:not self.closed)
            # With a hot dialogue reload the runtime can already own this hook.
            # Compose with that exact live queue callback. Keep the runtime's
            # uninstaller and our own uninstaller correct in either order.
            runtime=self.queue_owner() if self.queue_owner else None
            if runtime and callable(getattr(runtime,'parallel_world_ready',None)) and runtime.parallel_world_ready():
                hooks=runtime.work_hooks
                for idx,slot in enumerate(hooks):
                    module,attr,native,queued=slot
                    if module is internal and attr=='try_capture_follow_up' and queued is original_capture:
                        fallback=capture_filter(native,follow_up._ACTIVE_AGENT_RUNNERS,lambda:not self.closed)
                        stacked=(module,attr,fallback,guarded_capture)
                        hooks[idx]=stacked
                        self.capture_layer=(hooks,idx,slot,stacked)
                        break
            internal.try_capture_follow_up=guarded_capture
            self.capture_adapter=(internal,original_capture,guarded_capture)

    def bind_request(self,request,nonce,outgoing=(),*,private_chat=False,action_acks=None,human=None,owner_cache_window=False):
        if self.closed:
            return
        self.install_runner()
        request._dafeiyu_generation_binding=(self,nonce,copy.deepcopy(list(outgoing)),private_chat,action_acks,human)
        request._dafeiyu_owner_cache_window = owner_cache_window is True
        request._dafeiyu_history_window = None
        request._dafeiyu_settled_private=False

    def install(self,provider):
        if self.closed or provider is None:
            return False
        previous = getattr(provider, '_dafeiyu_generation_json_owner', None)
        if previous is self:
            return True
        if previous is not None:
            # After a module reload the old class has the same qualified name but
            # a different Python identity. Only the registered live plugin may
            # retire its own predecessor, and only for a provider it actually owns.
            cls = type(previous)
            if (not self.is_current or not self.is_current() or cls.__module__ != __name__
                    or cls.__name__ != 'ProviderContracts'
                    or not any(item[0] is provider for item in previous.installed)):
                return False
            registered = getattr(previous, 'is_current', None)
            if registered and registered() and not previous.closed:
                return False
            if not hasattr(previous, 'closed'):
                # Pre-retirement versions can reinstall hooks after close() when
                # a companion job resumes with an old controller. Its old
                # metered_provider ignores False, so stop it before a model call.
                def retired_install(*args, **kwargs):
                    raise RuntimeError('Dialogue provider binding has retired')
                previous.install = retired_install
                previous.install_runner = retired_install
            previous.close()
            if getattr(provider, '_dafeiyu_generation_json_owner', None) is not None:
                return False
            from astrbot.api import logger
            logger.info('[dialogue-binding] released a retired dialogue provider owner')
        convert=getattr(provider,'_finally_convert_payload',None)
        chat=getattr(provider,'text_chat',None)
        if not callable(convert) or not callable(chat):return False
        originals={'_finally_convert_payload':convert,'text_chat':chat}
        sanitize_messages = getattr(provider, '_sanitize_assistant_messages', None)

        @functools.wraps(convert)
        def convert_payload(payload):
            convert(payload)
            if self.closed:
                return
            own,structured,voice_tones,private,cache_window=WIRE_SCOPE.get()
            if not own:isolate_background(payload)
            dedup = constrain_payload(payload,own,structured,sanitize_messages,voice_tones,
                                      private.final_acks if private else (),private_chat=bool(private),
                                      private_input=private.private_input if private else (None,None),
                                      private_request=private.private_request if private else None,
                                      cache_window=cache_window)
            if dedup and dedup[0]:
                from astrbot.api import logger

                logger.info('[cache-history-refs] refs=%d characters_saved=%d', *dedup)

        @functools.wraps(chat)
        async def text_chat(*args,**kwargs):
            if self.closed:
                return await chat(*args, **kwargs)
            own=contract_request(kwargs)
            try_auto_choice=False
            if own:
                scoped=route_tools(kwargs)
                if scoped is kwargs:scoped=outfit_tools(kwargs)
                if scoped is kwargs:scoped=personal_tools(kwargs)
                try_auto_choice=scoped.get('tool_choice') == 'required' and kwargs.get('tool_choice') != 'required'
                kwargs=scoped
                kwargs['request_max_retries']=1
            structured=bool(STRUCTURED.get() and STRUCTURED_MARKER in str(kwargs.get('system_prompt') or ''))
            contexts=kwargs.get('contexts')
            voice_tones=contexts.voice_tones if own and isinstance(contexts,NativeContexts) else ()
            private_chat=contexts if own and isinstance(contexts,NativeContexts) and contexts.private_chat else None
            diary_filter = None
            if private_chat and private_chat.private_request is not None:
                from .private_diary import private_tools
                before = kwargs.get('func_tool')
                kwargs=private_tools(kwargs,private_chat.private_request)
                if (before is not kwargs.get('func_tool')
                        or getattr(private_chat.private_request, '_dafeiyu_diary_pages', None)):
                    # Actual input and output of the existing filter. A selector
                    # which already narrowed the registry cannot claim this scope.
                    diary_filter = _WirePrefix._diary_stamp(private_chat.private_request, before,
                                                           kwargs.get('func_tool'))
            request = getattr(contexts, 'request', None) if own and isinstance(contexts, NativeContexts) else None
            candidates=getattr(request,"_dafeiyu_route_pool",())
            window = getattr(request, '_dafeiyu_history_window', None)
            cache_window = window is not None and window.extended
            nonce = contexts.nonce if isinstance(contexts, NativeContexts) else None
            closing = bool(cache_window and getattr(contexts, 'final_step', False)
                           and kwargs.get('func_tool') is None)
            guard = DRAW_INFERENCE.get()
            same_inference = request is not None and guard is not None and guard.get('request') is request
            if same_inference and guard.get('sealed'):
                raise ValueError('Background picture reply already attempted')
            binding = getattr(request, '_dafeiyu_generation_binding', None)
            guarded = bool(same_inference and private_chat and private_chat.private_request is request
                           and isinstance(binding, tuple) and len(binding) >= 4 and binding[0] is self
                           and binding[1] == nonce and binding[3] is True)
            prefix = _WirePrefix(window, nonce, closing=closing, guarded_draw=guarded,
                                 picture=bool(private_chat and _finished_picture(request)),
                                 private_turn=private_chat) if cache_window else None
            if prefix:
                prefix._diary_filter = diary_filter

            async def call_provider(options):
                if not own:
                    if self.route_context and model_routes.auxiliary(provider,args,options):
                        return await model_routes.generate(chat,lambda:self.auxiliary_backup(provider),
                                                           options,'background')
                    return await chat(*args, **options)
                frame = WIRE_PREFIX.get()
                if frame and frame.mode == 'draw_text':
                    if (self.closed or getattr(provider, '_dafeiyu_generation_json_owner', None) is not self
                            or getattr(request, '_dafeiyu_generation_binding', None) is not binding
                            or getattr(request, '_dafeiyu_history_window', None) is not window
                            or (frame._diary_filter is not None and (not frame._diary_retry
                                or getattr(provider, '_apply_provider_specific_request_overrides', None)
                                is not request_overrides))):
                        raise ValueError('Background picture reply binding expired')
                    if official:
                        # Empty ToolSet sends no schema. The native parser still
                        # recognizes a tool-only answer instead of logging its body.
                        from astrbot.core.agent.tool import ToolSet
                        options = dict(options, func_tool=ToolSet())
                if official and frame:
                    frame._parser_tools = id(options.get('func_tool'))
                # Count each real provider call, including a schema retry. Tool
                # execution and inter-bubble delays have their own timers.
                with phase('model'), self.connections.attempt(provider,private_chat):
                    city=getattr(request,'_dafeiyu_city_inference',False) is True
                    began=time.monotonic() if city else 0
                    try:
                        answer=await chat(*args, **options)
                    except RetiredHandoff as retired:
                        # The native adapter has returned without replaying the packet.
                        from astrbot.core.exceptions import EmptyModelOutputError
                        if isinstance(retired.__cause__, EmptyModelOutputError):
                            raise ValueError('Background picture reply binding expired') from None
                        raise retired.__cause__ from None
                    except Exception as exc:
                        if city:
                            from dafeiyu.runtime.provider_health import temporary
                            if temporary(exc)[0]:
                                routes.city_result(provider,time.monotonic()-began,False)
                        routes.failure(provider,exc,"chat")
                        if active_handoff(frame):
                            from astrbot.core.exceptions import EmptyModelOutputError
                            if isinstance(exc, EmptyModelOutputError):
                                if frame.mode == 'draw_pending':
                                    return None
                                # A native empty-output retry would start a fresh tool request.
                                raise ValueError('Empty text after background picture handoff') from None
                        raise
                    if answer is not None and getattr(answer,"role","")!="err":
                        if city:routes.city_result(provider,time.monotonic()-began,True)
                        prior=getattr(request,"_dafeiyu_route_last",candidates[0] if candidates else provider)
                        routes.success(provider,"chat",switched=prior is not provider)
                        if request is not None:request._dafeiyu_route_last=provider
                    return answer

            async def invoke(options, frame):
                with turn_audit.provider_attempt(nonce):
                    call_scope = 'world' if turn_audit.is_world_attempt() else 'private' if private_chat else 'other'
                    if getattr(window, 'lane', None) == 'world':
                        if call_scope != 'world':
                            raise RuntimeError('FishWorld request is no longer active')
                        # The tool registry can change between calls in the same wake.
                        window.measure_tools(options.get('func_tool'))
                    try:
                        response = await call_provider(options)
                    except Exception as error:
                        # Retry only a definite schema/choice rejection. Use
                        # the original remaining tools or the tool-free close.
                        if frame and frame.mode == 'draw_pending':
                            if not active_handoff(frame) or not text_retry_allowed(error):
                                raise
                        elif (not frame or frame.mode not in ('closed','private_retry','draw_receipt')
                              or getattr(error, 'status_code', None) not in (400, 422)
                              or not any(k in str(error).lower() for k in ('tool_choice', 'tools', 'tool choice'))):
                            raise
                        frame.disabled = True
                        frame.mode = 'draw_text' if frame.mode == 'draw_pending' else 'plain'
                        frame.close_skipped = 0
                        frame.window._world_schema = None
                        frame.window._private_retry = None
                        response = None if frame.mode == 'draw_text' else await call_provider(options)
                    if frame and frame.mode in ('draw_pending', 'draw_text'):
                        if getattr(response, 'role', None) == 'err':
                            raise ValueError('Background picture reply failed')
                        if frame.mode == 'draw_pending' and not _draw_text_usable(response):
                            # Discard the entire proposal, including any accompanying text.
                            _log_usage(response, nonce, started, call_scope, window=window, prefix=frame)
                            frame.mode = 'draw_text'
                    if frame and frame.mode == 'draw_text' and not frame.repair and not frame._draw_text_sent:
                        # Some adapters reject or ignore tool_choice. Drop the
                        # unexecuted proposal and ask for text only, at most once.
                        frame.disabled = True
                        frame.draw_schema_reused = False
                        plain = dict(options, func_tool=None)
                        plain.pop('tool_choice', None)
                        response = await call_provider(plain)
                    if frame and frame.mode == 'draw_text' and (
                            getattr(response, 'role', None) == 'err' or not _draw_text_usable(response)):
                        _log_usage(response, nonce, started, call_scope, window=window, prefix=frame)
                        if _draw_proposal(response):
                            raise ValueError('Unexpected tool after background picture handoff')
                        raise ValueError('Empty text after background picture handoff')
                    if private_chat and private_chat.private_request is not None:
                        from .private_diary import PUBLIC_TOOLS, has_owner_pages
                        proposed_names = set(getattr(response, 'tools_call_name', None) or ())
                        if has_owner_pages(private_chat.private_request) and (proposed_names & PUBLIC_TOOLS):
                            _log_usage(response, nonce, started, call_scope, window=window, prefix=frame)
                            raise ValueError('Hidden public tool proposed with private diary context')
                    if (frame and getattr(frame, 'shadowed_tools', None)
                            and (set(getattr(response, 'tools_call_name', None) or ()) & frame.shadowed_tools)):
                        # Discard any proposal referencing a wire-shadowed tool before the runner
                        # sees it, and re-query once with only the real narrowed live tool set.
                        _log_usage(response, nonce, started, call_scope, window=window, prefix=frame)
                        frame.disabled = True
                        frame.draw_schema_reused = False
                        frame.shadowed_tools = frozenset()
                        if private_chat and private_chat.private_request is not None:
                            private_chat.private_request._dafeiyu_wire_shadow_tools = {}
                        response = await call_provider(options)
                        frame.observe(response)
                        frame.mode = 'shadow_fallback'
                        return response, call_scope
                    if (frame and frame.mode == 'draw_receipt'
                            and 'dafeiyu_draw' in (getattr(response, 'tools_call_name', None) or ())):
                        # Discard the entire unexecuted proposal. Re-query once with
                        # just the remaining live tools, before the runner sees it.
                        _log_usage(response, nonce, started, call_scope, window=window, prefix=frame)
                        frame.disabled = True
                        frame.draw_schema_reused = False
                        frame._compound_draw = None
                        if getattr(frame, 'window', None) is not None:
                            frame.window._compound_draw_schema = None
                        response = await call_provider(options)
                        frame.observe(response)
                        frame.mode = 'draw_fallback'
                        return response, call_scope
                    if frame:
                        frame.observe(response)
                    return response, call_scope

            token=WIRE_SCOPE.set((own,structured,voice_tones,private_chat,cache_window))
            marker = WIRE_PREFIX.set(prefix)
            started=time.perf_counter()
            try:
                try:
                    result, scope_name = await invoke(kwargs, prefix)
                except Exception as error:
                    message=str(error).lower()
                    if (not try_auto_choice or (prefix and prefix.mode in ('draw_pending', 'draw_text'))
                            or getattr(error,'status_code',None) not in (400,422)
                            or 'tool_choice' not in message or not any(s in message for s in ('not support','unsupported','invalid','not allowed'))):
                        raise
                    result, scope_name = await invoke(dict(kwargs, tool_choice='auto'), prefix)
            finally:
                WIRE_PREFIX.reset(marker)
                WIRE_SCOPE.reset(token)
            if own:
                usage_nonce = nonce or CURRENT.get()
                _log_usage(result, usage_nonce, started, scope_name, window=window, prefix=prefix)
                if request is not None:
                    # Preserve the provider that actually answered, including native fallback.
                    request._dafeiyu_word_provider=provider
                    begin_reads=getattr(request,'_dafeiyu_new_read_batch',None)
                    if callable(begin_reads):begin_reads()
                if request is not None and not getattr(result, 'tools_call_name', None):
                    # Preserve this final invocation, including every native tool result.
                    # A retry can only produce text and never replays a tool.
                    retry_kwargs = dict(kwargs, func_tool=None)
                    retry_kwargs.pop('tool_choice', None)
                    handoff = prefix and prefix.mode in ('draw_pending', 'draw_text')
                    text_used = handoff and prefix.mode == 'draw_text'
                    diary_retry = prefix._diary_retry if handoff else None
                    async def retry_format():
                        nonlocal text_used
                        if handoff:
                            # Format repair shares the same single text-only allowance.
                            if text_used:
                                raise ValueError('Background picture text fallback exhausted')
                            text_used = True
                        scope = WIRE_SCOPE.set((True, False, voice_tones, private_chat, cache_window))
                        repair = _WirePrefix(window, nonce, closing=closing, repair=True,
                                             private_turn=private_chat if handoff else None) if cache_window else None
                        if handoff:
                            repair.mode = 'draw_text'
                            repair._diary_filter = diary_filter
                            repair._diary_retry = diary_retry
                        repair_marker = WIRE_PREFIX.set(repair)
                        try:
                            recovery_start = time.perf_counter()
                            recovered, _ = await invoke(retry_kwargs, repair)
                            _log_usage(recovered, usage_nonce, recovery_start, scope_name, repair=True,
                                       window=window, prefix=repair)
                            if getattr(recovered, 'tools_call_name', None):
                                raise ValueError('Unexpected tool in format recovery')
                            return recovered.completion_text
                        finally:
                            WIRE_PREFIX.reset(repair_marker)
                            WIRE_SCOPE.reset(scope)
                    request._dafeiyu_retry_format = retry_format
                turn_audit.observe_choice(nonce,result,kwargs.get("func_tool"))
                if getattr(result,'tools_call_name',None):result.completion_text=''
            return result

        class RetiredHandoff(RuntimeError):
            """Keep a retired SDK call out of the native string-based retry paths."""

        handoff_binding = object()

        def active_handoff(frame):
            return (not self.closed and frame is not None and frame is WIRE_PREFIX.get()
                    and getattr(frame, 'mode', None) in ('draw_pending', 'draw_text')
                    and getattr(frame, '_handoff_binding', None) is handoff_binding
                    and frame.private_turn is not None and frame.private_turn is WIRE_SCOPE.get()[3]
                    and getattr(provider, '_dafeiyu_generation_json_owner', None) is self)

        def text_retry_allowed(error):
            if getattr(error, 'status_code', None) not in (400, 422):
                return False
            # Match structured fields independently. Concatenating code and
            # param can turn an unrelated invalid_parameter into a false match.
            code = str(getattr(error, 'code', None) or '').lower()
            param = str(getattr(error, 'param', None) or '').lower()
            reason = str(getattr(error, 'type', None) or '').lower()
            message = re.sub(r"[_\s'\":-]+", ' ', str(error).lower())
            if re.search(r'permission|denied|forbidden|authori[sz]|authentication|not allowed|not permitted|'
                         r'policy|quota|rate ?limit|too many requests|insufficient|billing|权限|无权|限流|配额|'
                         r'function arguments|tool arguments|invalid json|invalid (?:function|tools?) schema',
                         ' '.join((code, reason, message)).replace('_', ' ')):
                return False
            if code == 'context_length_exceeded' or re.search(
                    r'\b(?:maximum context length|context length (?:limit )?exceeded)\b', message):
                return True
            if param and param not in ('tool_choice', 'tools'):
                return False
            if code == 'unsupported_parameter' and param in ('tool_choice', 'tools'):
                return True
            if code == 'unsupported_value' and param:
                return param == 'tool_choice'
            return bool(re.search(
                r'\b(?:invalid tool choice|unsupported (?:value for )?tool choice|'
                r'unsupported (?:parameter )?tools|tool choice does not support none|'
                r'(?:tool choice|tools|function calling) (?:is |are )?(?:not supported|unsupported))\b',
                message))

        wrappers={'_finally_convert_payload':convert_payload,'text_chat':text_chat}
        handle_error = getattr(provider, '_handle_api_error', None)
        if inspect.iscoroutinefunction(handle_error):
            originals['_handle_api_error'] = handle_error

            @functools.wraps(handle_error)
            async def handoff_error(*args, **kwargs):
                # AstrBot's native retry may replace projected messages with raw
                # context_query and pop the current user or tool call. Let invoke
                # rebuild the one text fallback from the untouched request.
                frame = WIRE_PREFIX.get()
                if active_handoff(frame):
                    error = args[0] if args else kwargs.get('e')
                    packet = args[1] if len(args) > 1 else kwargs.get('payloads')
                    if isinstance(error, Exception) and id(packet) == frame._handoff_packet:
                        raise error
                return await handle_error(*args, **kwargs)

            wrappers['_handle_api_error'] = handoff_error

        official = False
        query = getattr(provider, '_query', None)
        if inspect.iscoroutinefunction(query) and inspect.iscoroutinefunction(handle_error):
            from astrbot.core.provider.sources.openai_source import ProviderOpenAIOfficial
            official = type(provider) is ProviderOpenAIOfficial
        if official:
            originals['_query'] = query

            @functools.wraps(query)
            async def handoff_query(*args, **kwargs):
                try:
                    return await query(*args, **kwargs)
                except Exception as error:
                    # A reload during the SDK await restores the native error
                    # handler before text_chat can catch the error. That handler
                    # would retry a context error using unprojected messages.
                    frame = WIRE_PREFIX.get()
                    packet = args[0] if args else kwargs.get('payloads')
                    if (getattr(frame, '_handoff_binding', None) is handoff_binding
                            and frame.mode in ('draw_pending', 'draw_text')
                            and id(packet) == frame._handoff_packet
                            and getattr(provider, '_handle_api_error', None) is not handoff_error):
                        raise RetiredHandoff('Background picture request expired') from error
                    raise

            wrappers['_query'] = handoff_query
            parse = originals['_parse_openai_completion'] = provider._parse_openai_completion

            @functools.wraps(parse)
            async def handoff_parse(completion, tools):
                frame = WIRE_PREFIX.get()
                if (active_handoff(frame) and tools is not None
                        and id(tools) == getattr(frame, '_parser_tools', None) and completion.choices):
                    first = completion.choices[0]
                    message = first.message
                    text = message.content
                    # Native parsing sees only first.message.tool_calls. With
                    # no text, a legacy call or another choice would be logged
                    # verbatim as an empty response. Retain only its metering.
                    if (first.finish_reason != 'content_filter' and not getattr(message, 'refusal', None)
                            and not message.tool_calls and (text is None or isinstance(text, str) and not text.strip())
                            and _draw_proposal(completion)):
                        from astrbot.core.provider.entities import LLMResponse
                        usage = provider._extract_usage(completion.usage) if completion.usage else None
                        return LLMResponse(role='tool', usage=usage)
                return await parse(completion, tools)

            wrappers['_parse_openai_completion'] = handoff_parse
        overrides=getattr(provider,'_apply_provider_specific_request_overrides',None)
        if callable(overrides):
            originals['_apply_provider_specific_request_overrides']=overrides
            @functools.wraps(overrides)
            def request_overrides(payload,extra_body):
                overrides(payload,extra_body)
                if self.closed:
                    return
                if WIRE_SCOPE.get()[3]:
                    config=getattr(provider,'provider_config',{})
                    model=payload.get('model') or config.get('model')
                    route=config.get('provider_source_id')
                    switch=self.thinking_switches.get((route,model))
                    if switch:
                        key,value=switch
                        payload.pop(key,None)
                        payload.pop('reasoning_effort',None)
                        extra_body[key]=value
                        extra_body['reasoning_effort']='low'
                        self.private_low_requests+=1
                budget=OUTPUT_BUDGET.get()
                if WIRE_SCOPE.get()[1] and type(budget) is int and budget>0:
                    # AstrBot merges custom_extra_body after conversion. Override here,
                    # on this request only; shared provider configuration stays intact.
                    key='max_completion_tokens' if 'max_completion_tokens' in payload or 'max_completion_tokens' in extra_body else 'max_tokens'
                    for name in ('max_tokens','max_completion_tokens'):
                        payload.pop(name,None);extra_body.pop(name,None)
                    payload[key]=budget
                prefix = WIRE_PREFIX.get()
                if prefix and WIRE_SCOPE.get()[0]:
                    prefix.prepare(provider, payload, extra_body, bool(WIRE_SCOPE.get()[3]))
                    if prefix.mode in ('draw_pending', 'draw_text'):
                        prefix._handoff_binding = handoff_binding
                        prefix._handoff_packet = id(payload)
                        guard = DRAW_INFERENCE.get()
                        if (guard and prefix.private_turn is not None
                                and guard.get('request') is prefix.private_turn.private_request):
                            # Seal before the SDK runs, including exceptions and nested attempts.
                            guard['sealed'] = True
                    self.observe_prefix(prefix,provider,payload,bool(WIRE_SCOPE.get()[3]))
                    if (WIRE_SCOPE.get()[3] or getattr(prefix.window, 'lane', None) == 'world') and callable(
                            getattr(prefix.window, 'verify', None)):
                        prefix.window.verify(payload, extra_body)
                turn_audit.observe_payload(payload, extra_body)
                if prefix and prefix.mode in ('draw_pending', 'draw_text') and WIRE_SCOPE.get()[0]:
                    prefix.check_diary_retry(provider, payload, extra_body)
            wrappers['_apply_provider_specific_request_overrides']=request_overrides
        stream=getattr(provider,'text_chat_stream',None)
        if callable(stream) and inspect.isasyncgenfunction(stream):
            originals['text_chat_stream']=stream
            @functools.wraps(stream)
            async def text_chat_stream(*args,**kwargs):
                if self.closed:
                    async for chunk in stream(*args, **kwargs):yield chunk
                    return
                if contract_request(kwargs):
                    # A partial JSON envelope must never become a streaming QQ message.
                    result=await text_chat(*args,**kwargs)
                    result.is_chunk=False
                    yield result
                    return
                token=WIRE_SCOPE.set((False,False,(),False,False))
                try:
                    async for chunk in stream(*args,**kwargs):yield chunk
                finally:WIRE_SCOPE.reset(token)
            wrappers['text_chat_stream']=text_chat_stream
        for name,method in wrappers.items():setattr(provider,name,method)
        provider._dafeiyu_generation_json_owner=self
        self.installed.append((provider,originals,wrappers))
        self.connections.attach(provider)
        return True

    def close(self):
        self.closed = True
        self.connections.close()
        if self.history_adapter is not None:
            module,native,wrapper = self.history_adapter
            if getattr(module, 'bind_checkpoint_messages', None) is wrapper:
                module.bind_checkpoint_messages = native
            self.history_adapter = None
        if self.capture_adapter is not None:
            module,original,wrapper=self.capture_adapter
            if self.capture_layer:
                hooks,idx,slot,stacked=self.capture_layer
                if idx<len(hooks) and hooks[idx] is stacked:
                    hooks[idx]=slot
                elif module.try_capture_follow_up is stacked[2]:
                    module.try_capture_follow_up=slot[2]
                self.capture_layer=None
            if module.try_capture_follow_up is wrapper:
                module.try_capture_follow_up=original
            self.capture_adapter=None
        if self.runner_adapter is not None:
            runner, methods = self.runner_adapter
            for name, (original, wrapper) in methods.items():
                if getattr(runner, name) is wrapper:
                    setattr(runner, name, original)
            self.runner_adapter=None
        for provider,originals,wrappers in self.installed:
            for name,original in originals.items():
                if getattr(provider,name,None) is wrappers[name]:setattr(provider,name,original)
            if getattr(provider,'_dafeiyu_generation_json_owner',None) is self:
                delattr(provider,'_dafeiyu_generation_json_owner')
        self.installed.clear()
