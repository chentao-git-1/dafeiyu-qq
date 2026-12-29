"""Owner-only context on the paired long routes. All size decisions are request-local."""
import json
import re

from dafeiyu.runtime.model_routes import PRIMARY, BACKUP
from .turn_history import DialogueTurnTruncator

CONTEXT = 1_048_000
LEGACY = 131_072
MAX_TURNS = 160
ROLLOVER = 141
HISTORY_ITEMS = 800
HISTORY_TOKENS = 140_000
PREVIOUS = 172_000
RECHECK = 192_000
RECENT = 16
# Leave room for API conversion, assistant envelopes, tools and protocol notices.
MAX_ITEMS = 944
MAX_BYTES = 46 * 1024 * 1024
OUTPUT = 32_000
ROUTES = {PRIMARY: ('opendesign', 'deepseek-v4.1-flash-1214'),
          BACKUP: ('deepseek', 'deepseek-flash')}


def supported(provider):
    cfg = getattr(provider, 'provider_config', None) or {}
    capacity = cfg.get('max_context_tokens')
    return (type(capacity) is int and capacity >= CONTEXT
            and ROUTES.get(cfg.get('id')) == (cfg.get('provider_source_id'), cfg.get('model')))


def policy_status(plugin):
    """Advertise the loaded pair only. A request with a smaller fallback is rechecked."""
    ready = False
    if getattr(plugin, 'model_routes_ready', False) and plugin.config.get('owner_cache_window') is True:
        config = plugin.context.get_config().get('agent_runner', {}).get('config', {})
        compression = config.get('compression', {})
        ready = ((compression.get('max_turns'), compression.get('trim_turns')) == (48, 5)
                 and all(supported(plugin.context.get_provider_by_id(k)) for k in ROUTES))
    if not ready:
        return dict(long_ready=False, max_turns=120)
    return dict(long_ready=True, max_turns=MAX_TURNS, context_tokens=CONTEXT,
                rollover=ROLLOVER, history_items=HISTORY_ITEMS, history_tokens=HISTORY_TOKENS,
                previous_usage=PREVIOUS, recheck=RECHECK, recent=RECENT)


def configure(runner, owner):
    """Use the common capacity, never change provider objects shared by other sessions."""
    config = getattr(runner, 'request_context_manager_config', None)
    if config is None:
        return
    provider = getattr(runner, 'provider', None)
    cfg = getattr(provider, 'provider_config', None) or {}
    if cfg.get('id') not in ROUTES or config.max_context_tokens < CONTEXT:
        return
    req = runner.req
    binding = getattr(req, '_dafeiyu_generation_binding', None)
    window = getattr(req, '_dafeiyu_history_window', None)
    pool = [provider, *(getattr(runner, 'fallback_providers', None) or ())]
    if (not owner.closed and isinstance(binding, tuple) and len(binding) >= 4
            and binding[0] is owner and binding[3] is True
            and getattr(window, '_extended_private', False)
            and not getattr(req, 'model', None)
            and (config.enforce_max_turns, config.truncate_turns) == (48, 5)
            and all(supported(p) for p in pool)):
        config.max_context_tokens = CONTEXT
        active = OwnerWindow(config)
        active._schema_tokens = active._tool_cost(getattr(req, 'func_tool', None))
        req._dafeiyu_history_window = runner.request_context_manager = active
    else:
        # Other QQ contacts, group, world, cron and unknown/short fallbacks.
        sizes = [(getattr(p, 'provider_config', None) or {}).get('max_context_tokens') for p in pool]
        config.max_context_tokens = min([LEGACY] + [n for n in sizes if type(n) is int and n > 0])


def _size(obj):
    """Estimate the serialized request. Account for base64 in bytes, not as text tokens."""
    raw = json.dumps(obj, ensure_ascii=False, separators=(',', ':'), default=str)
    size = len(raw.encode('utf-8'))
    media = 0
    if 'base64,' in raw:
        raw, media = re.subn(r'data:(?:image|audio)/[^";]+;base64,[a-zA-Z0-9+/=_-]+', '', raw)
    # CJK ~1 token/character, ASCII ~1/3, supplementary characters can take more.
    ascii_count = len(raw.encode('ascii', 'ignore'))
    extra = len(re.findall(r'[\U00010000-\U0010ffff]', raw))
    return len(raw) - ascii_count + (ascii_count + 2)//3 + extra*2 + media*2048, size


def _starts(messages):
    return [i for i, row in enumerate(messages) if row.get('role') == 'user']


class OwnerWindow(DialogueTurnTruncator):
    """Keep native rounds separate from a potentially much shorter SDK request."""

    def __init__(self, config):
        super().__init__(owner_cache_window=True)
        self.config = config
        self._extended_private = self.extended = True
        self.capacity = MAX_TURNS
        self.window_mode = 'owner_long'
        self.wire_kept = self.wire_items = self.wire_tokens = 0

    async def process(self, messages, trusted_token_usage=0):
        # A provider can run several times for the same turn. Never drop the
        # original human input to make space for a closing notice or tool result.
        self._previous_usage = trusted_token_usage if type(trusted_token_usage) is int else 0
        if self._applied:
            return messages
        self._applied = True
        starts = [i for i, row in enumerate(messages) if row.role == 'user']
        self.kept = len(starts)
        if self.kept > MAX_TURNS:
            self.kept = ROLLOVER
            self.removed = len(starts) - self.kept
            system, _ = self._split_system_rest(messages)
            messages = system + messages[starts[-self.kept]:]
            starts = [i for i, row in enumerate(messages) if row.role == 'user']
        if len(starts) > RECENT:
            self._old_tools = frozenset(m.tool_call_id for _, m in self._old_receipts(messages, starts))
        return messages

    def fit(self, payload, messages, *, closing=False):
        """Before building cross-references, choose a suffix of whole user turns.

        A previous bill includes the last tool step. It can trigger a fresh check
        but must never be subtracted from the space for this turn.
        """
        starts = _starts(messages)
        if not starts:
            return
        # AstrBot can append a synthetic user notice after tool results.
        if closing and len(starts) > 1 and starts[-1] == len(messages)-1:
            starts.pop()
        self.compact_wire(messages)
        fixed = {k: v for k, v in payload.items() if k != 'messages'}
        tokens, size = _size(fixed)
        if not fixed.get('tools'):
            # AstrBot adds the live schema after _finally_convert_payload.
            tokens += self._schema_tokens if self._schema_tokens is not None else 24_000
        maximum = max(int(payload.get('max_tokens') or 0),
                      int(payload.get('max_completion_tokens') or 0), OUTPUT)
        ceiling = CONTEXT - maximum - 16_384
        tokens += 4096
        sizes = []
        for row in messages:
            t, b = _size(row)
            envelope = 96 if row.get('role') == 'assistant' and not row.get('tool_calls') else 0
            items = 1 + bool(row.get('reasoning_content'))
            sizes.append((t + 10 + envelope, b + 4, items))
        nitems = 0
        for t, b, count in sizes[:starts[0]]:
            tokens += t
            size += b
            nitems += count

        history = old_items = 0
        cut = len(messages)
        for i in reversed(range(len(starts))):
            first = starts[i]
            block = sizes[first:cut]
            t = sum(v[0] for v in block)
            b = sum(v[1] for v in block)
            count = sum(v[2] for v in block)
            recent = len(starts) - i <= RECENT
            if (tokens+t > ceiling or size+b > MAX_BYTES or nitems+count > MAX_ITEMS):
                if cut == len(messages):
                    raise ValueError('Owner request exceeds the remaining context for one complete turn')
                break
            if i < len(starts)-1:
                old_items += count
                history += t
                # Large current input can use the full window. Keep recent
                # evidence when safe; ordinary history does not fill 1M by default.
                if (old_items > HISTORY_ITEMS or len(starts)-i > MAX_TURNS
                        or not recent and (tokens+t > RECHECK or
                            history > HISTORY_TOKENS and
                            (self._previous_usage > PREVIOUS or tokens+t > PREVIOUS))):
                    break
            tokens += t
            size += b
            nitems += count
            cut = first
        if cut > starts[0]:
            del messages[starts[0]:cut]
        self.wire_kept = len(starts) - starts.index(cut)
        self.wire_items = nitems
        self.wire_tokens = tokens
        self.window_mode = 'owner_trim' if self.wire_kept < len(starts) else 'owner_long'

    def verify(self, payload, extra):
        """Check after SDK conversion, including tools and any closing/retry note."""
        if 'messages' in extra:
            raise ValueError('Unexpected owner message override')
        final = {**payload, **extra}
        messages = final.get('messages', ())
        total, size = _size(final)
        maximum = max(OUTPUT, int(final.get('max_tokens') or 0),
                      int(final.get('max_completion_tokens') or 0))
        items = len(messages) + sum(bool(m.get('reasoning_content')) for m in messages)
        if size > MAX_BYTES or items > MAX_ITEMS or total + maximum + 8 * items > CONTEXT:
            raise ValueError('Owner request exceeds the safe context after conversion')
        self.wire_tokens = total + 8 * items
        self.wire_items = items
