"""Separate owner and automatic FishWorld windows on the paired chat routes."""
import copy
import hashlib
import json
import re
from typing import NamedTuple

from dafeiyu.runtime.model_routes import PRIMARY, BACKUP
from .turn_history import DialogueTurnTruncator
from . import world_count

CONTEXT = 1_048_000
LEGACY = 131_072
RECENT = 16
RECHECK = 192_000  # Diagnostic review mark, never a discard threshold.
# Leave room for API conversion, assistant envelopes, tools and protocol notices.
MAX_ITEMS = 944
# Each user turn needs at least one item. This is a storage guard, not a target.
MAX_TURNS = MAX_ITEMS
# Align only a full owner message list. Smaller subdivisions protect dense turns.
SEGMENT_TURNS = 8
# Conservative cross-wake history anchoring for automatic FishWorld turns.
WORLD_SEGMENT_TURNS = 4
WORLD_ANCHOR_MAX_EXTRA = 6
MAX_BYTES = 46 * 1024 * 1024
OUTPUT = 32_000
ROUTES = {PRIMARY: ('opendesign', 'deepseek-v4.1-flash-1214'),
          BACKUP: ('deepseek', 'deepseek-flash')}


def supported(provider, minimum=CONTEXT):
    cfg = getattr(provider, 'provider_config', None) or {}
    capacity = cfg.get('max_context_tokens')
    return (type(capacity) is int and capacity >= minimum
            and ROUTES.get(cfg.get('id')) == (cfg.get('provider_source_id'), cfg.get('model')))


def _ready(plugin, minimum):
    ready = False
    if getattr(plugin, 'model_routes_ready', False) and plugin.config.get('owner_cache_window') is True:
        config = plugin.context.get_config().get('agent_runner', {}).get('config', {})
        compression = config.get('compression', {})
        ready = ((compression.get('max_turns'), compression.get('trim_turns')) == (48, 5)
                 and all(supported(plugin.context.get_provider_by_id(k), minimum) for k in ROUTES))
    return ready


def policy_status(plugin):
    """Advertise the loaded pair only. A request with a smaller fallback is rechecked."""
    if not _ready(plugin, CONTEXT):
        return dict(long_ready=False, max_turns=120)
    return dict(long_ready=True, max_turns=MAX_TURNS, context_tokens=CONTEXT,
                mode='tokens_and_items', max_items=MAX_ITEMS, max_bytes=MAX_BYTES,
                output_reserve=OUTPUT, recent=RECENT, segment_turns=SEGMENT_TURNS,
                segment_max_extra=SEGMENT_TURNS - 1)


def world_policy(plugin):
    return dict(enabled=_ready(plugin, LEGACY), mode='tokens_and_items',
                context_tokens=LEGACY, max_items=MAX_ITEMS, max_bytes=MAX_BYTES,
                output_reserve=OUTPUT, recent=RECENT, previous_private_usage=False,
                segment_turns=WORLD_SEGMENT_TURNS, anchor_max_extra=WORLD_ANCHOR_MAX_EXTRA,
                text_counter='flash_1214_cjk' if world_count.vocabulary() else 'generic')


def configure_world(runner, owner=None):
    """Called only for an armed autonomous wake, before the shared turn selector."""
    # AstrBot reads AND updates this value on each step. Isolate the wake even
    # if a short or unknown route requires the framework's compatibility path.
    conversation = getattr(runner.req, 'conversation', None)
    if conversation is not None:
        runner.req.conversation = copy.copy(conversation)
        runner.req.conversation.token_usage = 0
    config = getattr(runner, 'request_context_manager_config', None)
    pool = [runner.provider, *(getattr(runner, 'fallback_providers', None) or ())]
    if (config is None or config.max_context_tokens < LEGACY
            or (config.enforce_max_turns, config.truncate_turns) != (48, 5)
            or getattr(runner.req, 'model', None)
            or not all(supported(p, LEGACY) for p in pool)):
        return False
    config.max_context_tokens = LEGACY
    active = WorldWindow(config)
    cid = getattr(conversation, 'cid', None)
    if owner is not None and not getattr(owner, 'closed', False) and isinstance(cid, str) and cid:
        active._scope = hashlib.sha256(cid.encode()).digest()
        active._anchor_store = vars(owner).setdefault('_world_window_anchor', {})
    runner.req._dafeiyu_history_window = runner.request_context_manager = active
    return True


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
        active.measure_tools(getattr(req, 'func_tool', None))
        fields = getattr(req, '_dafeiyu_reply_fields', None)
        if fields:
            # Do not take the optional opening fields out of the conversation budget.
            active._reply_overhead = _size(fields)[0] + 8 * len(fields)
        active._reply_overhead += _size(getattr(req, '_dafeiyu_extra_status', '') or '')[0] - _size('')[0]
        cid = getattr(getattr(req, 'conversation', None), 'cid', None)
        if isinstance(cid, str) and cid:
            active._scope = hashlib.sha256(cid.encode()).digest()
            active._feedback = vars(owner).setdefault('_owner_window_feedback', {})
        req._dafeiyu_history_window = runner.request_context_manager = active
    else:
        # Other QQ contacts, group, manual tasks and unknown/short fallbacks.
        sizes = [(getattr(p, 'provider_config', None) or {}).get('max_context_tokens') for p in pool]
        config.max_context_tokens = min([LEGACY] + [n for n in sizes if type(n) is int and n > 0])


def _size(obj, *, flash_text=False):
    """Estimate the serialized request. Account for base64 in bytes, not as text tokens."""
    raw = json.dumps(obj, ensure_ascii=False, separators=(',', ':'), default=str)
    size = len(raw.encode('utf-8'))
    media = 0
    if 'base64,' in raw:
        raw, media = re.subn(r'data:(?:image|audio)/[^";]+;base64,[a-zA-Z0-9+/=_-]+', '', raw)
    # CJK ~1 token/character, ASCII ~1/3, supplementary characters can take more.
    ascii_count = len(raw.encode('ascii', 'ignore'))
    extra = len(re.findall(r'[\U00010000-\U0010ffff]', raw))
    tokens = len(raw) - ascii_count + (ascii_count + 2)//3 + extra*2
    if flash_text:
        tokens = world_count.estimate(raw, tokens)
    return tokens + media*2048, size


def _starts(messages):
    return [i for i, row in enumerate(messages) if row.get('role') == 'user']


def _plain(row):
    """Only unannotated, text-only assistant bubbles can share an envelope."""
    # The OpenAI-compatible adapter may insert an empty reasoning field.
    if (row.get('role') != 'assistant' or row.get('reasoning_content') not in (None, '')
            or row.keys() - {'role', 'content', 'reasoning_content'}):
        return None
    text = row.get('content')
    if isinstance(text, list) and len(text) == 1:
        part = text[0]
        if isinstance(part, dict) and set(part) == {'type', 'text'} and part['type'] == 'text':
            text = part['text']
    return text if isinstance(text, str) and text.strip() else None


def _pack_bubbles(messages, start, end):
    """Combine old adjacent text on the API copy only, never across speakers or tools."""
    packed, group = [], []

    def flush():
        if len(group) == 1:
            packed.append(group[0])
        elif group:
            packed.append(dict(group[0], content='\n'.join(_plain(m) for m in group)))
        group.clear()

    for row in messages[start:end]:
        if _plain(row) is not None:
            group.append(row)
        else:
            flush()
            packed.append(row)
    flush()
    saved = end - start - len(packed)
    if saved:
        messages[start:end] = packed
    return saved


def _block(rows, start, end, *, flash_text=False):
    """Account for the successful-reply wrapper before projecting history references."""
    tokens = size = items = 0
    for i in range(start, end):
        row = rows[i]
        t, b = _size(row, flash_text=flash_text)
        example = row.get('role') == 'assistant' and not row.get('tool_calls')
        tokens += t + 10 + (96 if example else 0)
        size += b + 4 + (192 if example else 0)
        items += 1 + bool(row.get('reasoning_content'))
    return tokens, size, items


class _RequestWindow(DialogueTurnTruncator):
    """Keep native rounds separate from a potentially much shorter SDK request."""

    lane = 'owner'
    context_tokens = CONTEXT
    margin = 16_384

    def __init__(self, config):
        super().__init__(owner_cache_window=True)
        self.config = config
        self.extended = True
        self._extended_private = self.lane == 'owner'
        self._bound_world = self.lane == 'world'
        self.capacity = MAX_TURNS
        self._reply_overhead = 0
        self._schema_bytes = 0
        self._flash_schema_tokens = None
        self._feedback = self._scope = self._route = self._sample = None
        self.reviewed = False
        self.folded = 0
        self.segment_step = self.segment_extra = self._phase = 0
        self.limit = 'none'
        self.window_mode = self.lane + '_long'
        self.wire_kept = self.wire_items = self.wire_tokens = 0

    async def process(self, messages, trusted_token_usage=0):
        # A provider can run several times for the same turn. Never drop the
        # original human input to make space for a closing notice or tool result.
        if self._extended_private:
            self._previous_usage = trusted_token_usage if type(trusted_token_usage) is int else 0
        if self._applied:
            return messages
        self._applied = True
        starts = [i for i, row in enumerate(messages) if row.role == 'user']
        self.kept = len(starts)
        if self.kept > MAX_TURNS:
            self.kept = MAX_TURNS
            self.removed = len(starts) - self.kept
            system, _ = self._split_system_rest(messages)
            messages = system + messages[starts[-self.kept]:]
            starts = [i for i, row in enumerate(messages) if row.role == 'user']
        # After the native storage guard rolls over, offsets are relative to
        # a different first turn. Carry just its position modulo the segment.
        if self.removed and self._extended_private and self._scope:
            feedback = self._feedback or {}
            last = feedback.get('last')
            same = last and last[0] == self._scope and last[2] == self._previous_usage
            phase = feedback.get('phase', 0) if same else 0
            self._phase = (phase + self.removed) % SEGMENT_TURNS
        if self._extended_private and len(starts) > RECENT:
            self._old_tools = frozenset(m.tool_call_id for _, m in self._old_receipts(messages, starts))
        return messages

    def measure_tools(self, tools):
        """Use the same schema form as the chat adapter; retain only its two sizes."""
        self._flash_schema_tokens = None
        if tools is None:
            self._schema_tokens = self._schema_bytes = 0
            return
        try:
            describe = getattr(tools, 'openai_schema', None) or tools.get_func_desc_openai_style
            schema = describe(omit_empty_parameter_field=False)
            if isinstance(schema, list):
                self._schema_tokens, self._schema_bytes = _size(schema)
                if self._bound_world:
                    self._flash_schema_tokens = _size(schema, flash_text=True)[0]
                return
        except Exception:
            # An unavailable schema must not break an otherwise valid request.
            pass
        self._schema_tokens, self._schema_bytes = None, 0

    def observe_usage(self, usage):
        """Remember one numeric calibration, never the message or tool payload."""
        actual = getattr(usage, 'input', None)
        total = getattr(usage, 'total', None)
        if (self._feedback is None or not self._route or not self.wire_tokens
                or type(actual) is not int or type(total) is not int
                or not 0 < actual <= total <= self.context_tokens):
            return
        self._feedback['last'] = (self._scope, self._route, total, actual, self.wire_tokens, self._reply_overhead)
        if self._extended_private:
            self._feedback['phase'] = self._phase
        elif self._bound_world:
            # Only a successful call can set the boundary for the next tool step.
            self._feedback['history'] = self._pending_history
            if self._anchor_store is not None and self._scope:
                key = (self._scope, self._route)
                if self._pending_anchor is not None:
                    self._anchor_store[key] = self._pending_anchor
                else:
                    self._anchor_store.pop(key, None)

    @property
    def calibrated(self):
        return self._sample is not None

    def _match(self, model):
        sample = (self._feedback or {}).get('last')
        if (sample and self._scope and model and
                sample[:3] == (self._scope, model, self._previous_usage)):
            return sample[3:]
        return None

    def _adjust(self, amount, history):
        # Only the carried history can benefit from a prior estimate. A large
        # attachment, changed prompt and current tools must pay their own cost.
        if not self._sample:
            return amount
        actual, estimate, opening = self._sample
        # Optional current-status fields never count as reusable history.
        shared = min(history, max(0, estimate - opening))
        correction = (actual - estimate) * shared // estimate
        # Previous overestimation may use half the framing reserve, never
        # the output allowance or the final SDK size and item checks.
        return amount + max(-(self.margin // 2), correction)

    def fit(self, payload, messages, *, closing=False):
        """Select the longest safe contiguous suffix before cross-references are built."""
        model = payload.get('model')
        self._route = model if any(model == route[1] for route in ROUTES.values()) else None
        self._sample = self._match(self._route)
        self.wire_tokens = self.folded = self.wire_kept = self.wire_items = 0
        self.segment_step = self.segment_extra = 0
        if self._bound_world:
            self._pending_history = None
            self._pending_anchor = None
            self.world_anchor = 'none'
            self.deferred_turns = 0
        self.limit = 'none'
        starts = _starts(messages)
        if not starts:
            return
        # The final-step notice and the request that triggered it are one turn.
        skip_notice = closing and len(starts) > 1 and starts[-1] == len(messages)-1
        if skip_notice:
            starts.pop()
        self.compact_wire(messages)
        fixed = {k: v for k, v in payload.items() if k != 'messages'}
        flash_text = self._bound_world and model == ROUTES[PRIMARY][1]
        base, body_bytes = _size(fixed, flash_text=flash_text)
        if not fixed.get('tools'):
            schema = self._schema_tokens
            if flash_text and self._flash_schema_tokens is not None:
                schema = self._flash_schema_tokens
            base += schema if schema is not None else 24_000
            body_bytes += self._schema_bytes
        output = max(int(payload.get('max_tokens') or 0),
                     int(payload.get('max_completion_tokens') or 0), OUTPUT)
        ceiling = self.context_tokens - output - self.margin
        base += 4096

        first = starts[0]

        def select(rows, offsets):
            system, size, items = _block(rows, 0, first, flash_text=flash_text)
            tokens = base + system
            size += body_bytes
            history = kept = 0
            cut = len(rows)
            limit = 'none'
            for index in reversed(offsets):
                t, b, count = _block(rows, index, cut, flash_text=flash_text)
                next_history = history + (t if kept else 0)
                if size + b > MAX_BYTES:
                    limit = 'bytes'
                elif items + count > MAX_ITEMS - 1:
                    limit = 'items'
                elif self._adjust(tokens + t, next_history) > ceiling:
                    limit = 'tokens'
                if limit != 'none':
                    if not kept:
                        raise ValueError(f'{self.lane.title()} request exceeds the remaining context for one complete turn')
                    break
                tokens += t
                history = next_history
                size += b
                items += count
                kept += 1
                cut = index
            return kept, items, tokens, history, cut, limit

        # First find the ordinary maximum, even on a continuation. An earlier
        # successful cut cannot excuse a larger receipt from the budget checks.
        rows, offsets = messages, starts
        plain = choice = select(rows, offsets)
        previous = signature = None
        if self._bound_world and self._route:
            previous = self._feedback.get('history') if self._sample else None
            if previous or choice[-1] != 'none':
                signature = self._history_signature(messages, starts)
                if previous and previous.signature != signature:
                    previous = None
        keep_layout = previous and previous.packed
        if (choice[-1] != 'none' or keep_layout) and len(starts) > RECENT:
            packed = list(messages)
            saved = _pack_bubbles(packed, first, starts[-RECENT])
            if saved:
                packed_starts = _starts(packed)
                if skip_notice:
                    packed_starts.pop()
                alternative = select(packed, packed_starts)
                if (self._extended_private or alternative[0] > choice[0]
                        or (keep_layout and alternative[0] == choice[0])):
                    rows, offsets, choice = packed, packed_starts, alternative

        if signature is not None:
            if previous:
                # Calibration or a tool-free closing step can free space. Do
                # not prepend older turns, or fold just to recover those turns.
                self.deferred_turns = max(0, choice[0] - previous.kept)
                if not previous.packed and plain[0] >= previous.kept:
                    rows, offsets, choice = messages, starts, plain
                if choice[0] > previous.kept:
                    _, items, tokens, history, cut, limit = choice
                    boundary = offsets[-previous.kept]
                    cost, _, count = _block(rows, cut, boundary, flash_text=flash_text)
                    choice = (previous.kept, items - count, tokens - cost, history - cost,
                              boundary, previous.limit if limit == 'none' else limit)
            elif (self._bound_world and self._anchor_store is not None
                  and self._scope and self._route and choice[-1] in ('tokens', 'items')):
                rows, offsets, choice = self._align_world_anchor(
                    messages, starts, plain, rows, offsets, choice, flash_text=flash_text)
            if choice[0] < len(starts) or rows is not messages:
                self._pending_history = _WorldHistory(signature, choice[0], rows is not messages, choice[-1])
            if (self._bound_world and self._anchor_store is not None
                    and self._scope and self._route and choice[0] < len(offsets)):
                first_pos = len(offsets) - choice[0]
                end_idx = offsets[first_pos + 1] if first_pos + 1 < len(offsets) else len(rows)
                digest = self._turn_digest(rows, offsets[first_pos], end_idx)
                if digest is not None:
                    self._pending_anchor = (digest, rows is not messages)

        if (self._extended_private and self._scope and self._route
                and choice[-1] == 'items' and len(offsets) == self.kept):
            choice = self._align_segment(rows, offsets, choice)
        kept, items, tokens, history, cut, self.limit = choice
        if rows is not messages:
            self.folded = (len(messages) - starts[-kept]) - (len(rows) - cut)
            messages[first:] = rows[cut:]
        elif cut > first:
            del messages[first:cut]
        self.wire_kept = kept
        self.wire_items = items
        self.wire_tokens = tokens
        self.reviewed = (self._adjust(tokens, history) - self._reply_overhead > RECHECK
                         if self._extended_private else self.limit == 'tokens')
        self.window_mode = self.lane + ('_trim' if kept < len(starts) else '_long')

    def can_restore_tools(self, payload, extra, tools):
        """A cached text-only prefix must never displace the required closing answer."""
        candidate = {**payload, 'tools': tools, 'tool_choice': 'none', **extra}
        flash_text = self._bound_world and candidate.get('model') == ROUTES[PRIMARY][1]
        tokens, size = _size(candidate, flash_text=flash_text)
        messages = candidate.get('messages', ())
        items = len(messages) + sum(bool(m.get('reasoning_content')) for m in messages)
        reserve = max(OUTPUT, int(candidate.get('max_tokens') or 0),
                      int(candidate.get('max_completion_tokens') or 0))
        return (items <= MAX_ITEMS and size <= MAX_BYTES
                and tokens + reserve + 8 * MAX_ITEMS <= self.context_tokens)

    def verify(self, payload, extra):
        """Check after SDK conversion, including tools and any closing/retry note."""
        if 'messages' in extra:
            raise ValueError(f'Unexpected {self.lane} message override')
        final = {**payload, **extra}
        messages = final.get('messages', ())
        flash_text = self._bound_world and final.get('model') == ROUTES[PRIMARY][1]
        total, size = _size(final, flash_text=flash_text)
        maximum = max(OUTPUT, int(final.get('max_tokens') or 0),
                      int(final.get('max_completion_tokens') or 0))
        items = len(messages) + sum(bool(m.get('reasoning_content')) for m in messages)
        if size > MAX_BYTES or items > MAX_ITEMS or total + maximum + 8 * items > self.context_tokens:
            raise ValueError(f'{self.lane.title()} request exceeds the safe context after conversion')
        self.wire_tokens = total + 8 * items
        self.wire_items = items
        # Projection may omit a redundant exchange or add a retry notice.
        self.wire_kept = min(self.wire_kept, len(_starts(messages)))


class OwnerWindow(_RequestWindow):
    """Owner-only long history with optional matching conversation feedback."""

    def _align_segment(self, rows, offsets, choice):
        """Move the required cut forward to a stable whole-turn boundary.

        Always start from the maximal safe suffix of this request. No previous
        payload is reused, including after forgetting or correcting a message.
        """
        kept, items, tokens, history, cut, limit = choice
        drop = len(offsets) - kept
        step = SEGMENT_TURNS
        while step > 1:
            extra = -(self._phase + drop) % step
            if not extra:
                self.segment_step = step
                return choice
            # Protect recent turns and retain at least 95% of the longest
            # fitting suffix. Avoid sacrificing a large receipt or attachment.
            if extra * 20 <= kept and kept - extra >= RECENT:
                aligned = offsets[drop + extra]
                cost, size, count = _block(rows, cut, aligned)
                if (count * 16 <= MAX_ITEMS and cost * 10 <= history
                        and size * 32 <= MAX_BYTES):
                    self.segment_step, self.segment_extra = step, extra
                    return kept - extra, items - count, tokens - cost, history - cost, aligned, limit
            step //= 2
        self.segment_step = 1
        return choice


class _WorldHistory(NamedTuple):
    signature: bytes
    kept: int
    packed: bool
    limit: str


class WorldWindow(_RequestWindow):
    """One wake, one calibration. Never read or update the owner's token meter."""

    lane = 'world'
    context_tokens = LEGACY
    margin = 4096

    def __init__(self, config):
        super().__init__(config)
        self._feedback = {}
        self._schema_tokens = 0
        self._pending_history = None
        self._anchor_store = None
        self._pending_anchor = None
        self.world_anchor = 'none'
        self.deferred_turns = 0

    @staticmethod
    def _turn_digest(rows, start, end):
        """Hash one complete turn's wire rows without retaining any text."""
        digest = hashlib.sha256()
        encode = json.JSONEncoder(ensure_ascii=False, separators=(',', ':'), default=str).encode
        try:
            for i in range(start, end):
                digest.update(encode(rows[i]).encode('utf-8'))
        except (TypeError, ValueError, RecursionError, OverflowError):
            return None
        return digest.digest()

    def _try_world_shift(self, rows, offsets, choice, extra, *, flash_text):
        kept, items, tokens, history, cut, limit = choice
        if extra <= 0:
            return choice
        if kept - extra < RECENT or extra * 5 > kept:
            return None
        drop = len(offsets) - kept
        if drop + extra >= len(offsets):
            return None
        aligned = offsets[drop + extra]
        cost, size, count = _block(rows, cut, aligned, flash_text=flash_text)
        if count * 16 > MAX_ITEMS or cost * 5 > history or size * 32 > MAX_BYTES:
            return None
        return kept - extra, items - count, tokens - cost, history - cost, aligned, limit

    def _align_world_anchor(self, messages, starts, plain, rows, offsets, choice, *, flash_text):
        """Pin consecutive trimmed wakes to the same first retained turn when safe."""
        stored = self._anchor_store.get((self._scope, self._route))
        if stored is not None:
            anchor_digest, anchor_packed = stored
            # Prefer the same bubble-folding layout when it still fits the anchor.
            candidates = ([(messages, starts, plain)] if not anchor_packed and rows is not messages else [])
            candidates.append((rows, offsets, choice))
            for cand_rows, cand_offsets, cand_choice in candidates:
                kept = cand_choice[0]
                drop = len(cand_offsets) - kept
                max_extra = min(WORLD_ANCHOR_MAX_EXTRA, max(0, kept - RECENT))
                for extra in range(max_extra + 1):
                    pos = drop + extra
                    if pos >= len(cand_offsets):
                        break
                    end_idx = cand_offsets[pos + 1] if pos + 1 < len(cand_offsets) else len(cand_rows)
                    if self._turn_digest(cand_rows, cand_offsets[pos], end_idx) != anchor_digest:
                        continue
                    shifted = self._try_world_shift(cand_rows, cand_offsets, cand_choice, extra, flash_text=flash_text)
                    if shifted is not None:
                        self.world_anchor = 'hit'
                        self.segment_step = WORLD_SEGMENT_TURNS
                        self.segment_extra = extra
                        return cand_rows, cand_offsets, shifted
        # No matching anchor: establish a new boundary with conservative headroom
        # so the next few wakes can keep this exact starting turn.
        step = WORLD_SEGMENT_TURNS
        while step >= 1:
            shifted = self._try_world_shift(rows, offsets, choice, step, flash_text=flash_text)
            if shifted is not None:
                self.world_anchor = 'new'
                self.segment_step = step
                self.segment_extra = step
                return rows, offsets, shifted
            step //= 2
        self.world_anchor = 'new'
        self.segment_step = 1
        return rows, offsets, choice

    @staticmethod
    def _history_signature(rows, starts):
        # Exclude the growing tool tail and optional closing notice. Never
        # reuse messages: edits, deletions and a new input must take effect.
        digest = hashlib.sha256()
        encode = json.JSONEncoder(ensure_ascii=False, separators=(',', ':'), default=str).encode
        try:
            for i in range(starts[0], starts[-1] + 1):
                digest.update(encode(rows[i]).encode('utf-8'))
        except (TypeError, ValueError, RecursionError, OverflowError):
            # An invalid, already excluded old row must not block a valid call.
            return None
        return digest.digest()

    def _match(self, model):
        sample = self._feedback.get('last')
        if sample and model and sample[1] == model:
            return sample[3:]
        return None
