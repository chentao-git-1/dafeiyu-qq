"""Retain whole conversation turns and keep their prefix through tool calls."""

from collections import Counter
import json
from astrbot.core.agent.context.token_counter import EstimateTokenCounter
from astrbot.core.agent.context.truncator import ContextTruncator
from astrbot.core.agent.message import Message, TextPart, ThinkPart


_ARCHIVED = "【较早的工具回执已省略。需要细节请查证，不推断当时或当前的状态。】"
_PRIVATE_RAW = 77824
_PRIVATE_PREVIOUS = 90112
_PREVIOUS_SLACK = 4096
_PRIVATE_RECHECK = 98304  # Reserve at least 32k of every supported context for tools and output.
_WORLD_BLOCK = 10
_WORLD_SPAN = 2 * _WORLD_BLOCK


class DialogueTurnTruncator(ContextTruncator):
    """Apply the history window once per runner reset."""

    def __init__(self, *, owner_cache_window: bool = False) -> None:
        self._applied = False
        self._owner_cache_window = owner_cache_window
        self._extended_private = False
        self._bound_world = False
        self._previous_usage = None
        self._schema_tokens = None
        self._old_tools = frozenset()
        self.saved_turns = 0
        self.window_mode = 'normal'
        self.capacity = 0
        self.extended = False
        self.removed = 0
        self.kept = 0

    @classmethod
    def for_runner(cls, runner, enabled):
        """Do not widen other profiles or a smaller fallback model's window."""
        if enabled is not True:
            return cls()
        providers = [getattr(runner, 'provider', None), *(getattr(runner, 'fallback_providers', None) or ())]
        limits = [(getattr(p, 'provider_config', None) or {}).get('max_context_tokens') for p in providers]
        supported = all(type(limit) is int and limit >= 131072 for limit in limits)
        window = cls(owner_cache_window=supported)
        window._extended_private = supported and getattr(getattr(runner, 'req', None), '_owner_private_memory', False) is True
        binding = getattr(getattr(runner, 'req', None), '_dafeiyu_generation_binding', None)
        window._bound_world = bool(supported and not window._extended_private and isinstance(binding, tuple)
                                   and len(binding) >= 4 and binding[1] and binding[3] is False)
        conversation = getattr(getattr(runner, 'req', None), 'conversation', None)
        window._previous_usage = getattr(conversation, 'token_usage', None)
        if (window._extended_private and window._previous_usage in (0, None) or
                type(window._previous_usage) is int and (
                window._extended_private and _PRIVATE_PREVIOUS < window._previous_usage <= _PRIVATE_RECHECK
                or window._bound_world and 0 < window._previous_usage <= _PRIVATE_RECHECK)):
            window._schema_tokens = cls._tool_cost(getattr(runner.req, 'func_tool', None))
        return window

    @staticmethod
    def _tool_cost(tools):
        """Estimate the current registry once. Never retain tools or their schemas."""
        if tools is None:
            return 0
        try:
            describe = getattr(tools, 'openai_schema', None) or tools.get_func_desc_openai_style
            schema = describe(omit_empty_parameter_field=False)
            if not isinstance(schema, list):
                return None
            text = json.dumps(schema, ensure_ascii=False, allow_nan=False)
            return EstimateTokenCounter().count_tokens([Message(role='system', content=text)])
        except Exception:
            # Unknown schemas are ineligible for extra room, not a chat failure.
            return None

    @staticmethod
    def _old_receipts(messages, starts):
        """Identify exactly the old textual receipts compact_wire can replace."""
        edge = min(starts[-16], len(messages)-18)
        ids = Counter(m.tool_call_id for m in messages if m.role == 'tool')
        for i in range(starts[0], edge):
            m = messages[i]
            if (m.role != 'tool' or not m.tool_call_id or ids[m.tool_call_id] != 1
                    or getattr(m, '_checkpoint_after', None)):
                continue
            body = m.content
            if isinstance(body,list) and all(isinstance(p,TextPart) for p in body):
                body = ''.join(p.text for p in body)
            if isinstance(body,str) and len(body)>384:
                yield i, m

    def _fits_private_prefix(self, messages, starts, counter, total, receipts):
        # Previous usage already includes wire compaction. Credit its savings
        # only against the raw estimate, never against the previous usage.
        previous = self._previous_usage
        if len(starts) > 120 or total > _PRIVATE_PREVIOUS or previous > _PRIVATE_RECHECK:
            return False
        tail = messages[starts[-1]:]
        incoming = counter.count_tokens(tail)
        if (incoming > 2048 or any(m.role != 'user' or
                not (isinstance(m.content,str) or isinstance(m.content,list)
                     and all(isinstance(p,TextPart) for p in m.content)) for m in tail)):
            return False
        marker = counter.count_tokens([Message(role='tool', content=_ARCHIVED, tool_call_id='estimate')])
        savings = sum(max(0, counter.count_tokens([m]) - marker) for _,m in receipts)
        room = _PRIVATE_RAW - (total - savings)
        if room >= 0 and previous <= _PRIVATE_PREVIOUS + min(room, _PREVIOUS_SLACK):
            self.window_mode = 'private_stable'
            return True
        # A large final tool step or reply can inflate the last billed total.
        # Only extend the old policy for a bounded text request. Check the last
        # usage plus new input independently of the current compacted estimate.
        if self._schema_tokens is None or previous + incoming > _PRIVATE_RECHECK:
            return False
        for m in messages:
            if isinstance(m.content, list) and any(
                    not isinstance(p, TextPart) and not (m.role == 'assistant' and
                    isinstance(p, ThinkPart) and not getattr(p, 'encrypted', None)) for p in m.content):
                return False
        # Reserve framing, historical answer envelopes and request-local policy
        # inserted after native token counting. The runner's hard guard stays on.
        replies = sum(m.role == 'assistant' and not m.tool_calls for m in messages)
        overhead = self._schema_tokens + 8 * len(messages) + 96 * replies + 3072
        if total - savings + overhead > _PRIVATE_RECHECK:
            return False
        self.window_mode = 'private_recheck'
        return True

    def _checked_prefix(self, messages, starts, baseline):
        """Recover a full block on a cold or rolled-over private request.

        Estimate this actual snapshot including tools and answer envelopes.
        Don't borrow a count or any of the previous request's content.
        """
        if self._schema_tokens is None or len(messages) > 1024 or len(starts) <= baseline:
            return baseline
        cap = len(starts) if len(starts) <= 120 else 101
        system, _ = self._split_system_rest(messages)
        counter = EstimateTokenCounter()
        for keep in range(cap, baseline, -10):
            candidate = system + messages[starts[-keep]:]
            if any(not isinstance(m, Message) or
                   not (isinstance(m.content, str) or m.content is None or
                        isinstance(m.content, list) and all(isinstance(p, TextPart)
                        or m.role == 'assistant' and isinstance(p, ThinkPart)
                        and not getattr(p, 'encrypted', None) for p in m.content))
                   for m in candidate):
                return baseline
            size = counter.count_tokens(candidate)
            replies = sum(m.role == 'assistant' and not m.tool_calls for m in candidate)
            overhead = self._schema_tokens + 8 * len(candidate) + 96 * replies + 3072
            if size <= _PRIVATE_RAW and size + overhead <= _PRIVATE_RECHECK:
                self.saved_turns = keep - baseline
                self.window_mode = 'private_counted'
                return keep
        return baseline

    def _private_window(self, messages, starts):
        """Prefer the same complete history prefix while both size guards hold."""
        previous = self._previous_usage
        if (len(starts)<44 or len(messages)>1024
                or any(not isinstance(row, Message) for row in messages)):
            return None
        try:
            if previous is None or type(previous) is int and previous == 0:
                if len(starts) <= 53:
                    return None
                baseline = len(starts)-10 if len(starts) <= 63 else 44
                measured = self._checked_prefix(messages, starts, baseline)
                return measured if measured > baseline else None
            if type(previous) is not int or previous < 0:
                return None
            counter = EstimateTokenCounter()
            total = counter.count_tokens(messages)
            excess = max(0, total - _PRIVATE_RAW, previous - _PRIVATE_PREVIOUS)
            receipts = list(self._old_receipts(messages, starts))
            count = len(starts)
            keep = count if count<=120 else 101
            if excess:
                # Drop the fewest complete turns required, with some margin
                # so small fluctuations don't churn the recent prefix.
                removed = 0
                for i, start in enumerate(starts[:-1]):
                    removed += counter.count_tokens(messages[start:starts[i+1]])
                    if removed >= excess + 2048:
                        keep = min(keep, count-i-1)
                        break
                else:
                    # A single new attachment may dominate the entire request.
                    # Leave the final token guard to AstrBot in that case.
                    keep = min(keep,44)
            if (keep < count and count <= 120 and
                    self._fits_private_prefix(messages, starts, counter, total, receipts)):
                self.saved_turns = count - keep
                keep = count
            elif count > 120 and keep < 101 and previous <= _PRIVATE_RECHECK:
                # A preceding large tool result need not shrink the next
                # complete block. On uncertainty leave the old count intact.
                try:
                    keep = self._checked_prefix(messages, starts, keep)
                except (AttributeError,TypeError,ValueError,OverflowError,RecursionError):
                    pass
            first = starts[-keep]
            if keep>32:
                # Keep all messages in native history. Only old textual tool
                # payloads may be shortened when the provider builds a wire copy.
                self._old_tools = frozenset(m.tool_call_id for i,m in receipts if i>=first)
            return keep
        except (AttributeError,TypeError,ValueError,OverflowError,RecursionError):
            return None

    def compact_wire(self, messages):
        """Do not touch tool calls, current receipts, media or stored messages."""
        if not self._extended_private or not self._old_tools:
            return
        ids = Counter(r.get('tool_call_id') for r in messages if r.get('role')=='tool')
        users = [i for i,r in enumerate(messages) if r.get('role')=='user']
        if len(users)<=16:
            return
        for i,row in enumerate(messages[:min(users[-16],len(messages)-18)]):
            key = row.get('tool_call_id')
            if row.get('role')!='tool' or key not in self._old_tools or ids[key]!=1:
                continue
            body = row.get('content')
            if isinstance(body,list) and all(isinstance(p,dict) and p.get('type')=='text' for p in body):
                body = ''.join(p.get('text','') for p in body)
            if isinstance(body,str) and len(body)>384:
                messages[i] = dict(row,content=_ARCHIVED)

    def _has_room(self, messages: list[Message], starts: list[int]) -> bool:
        # Measure the *current* request as well. The previous billed total can
        # be a short closing step and cannot bound a new attachment/tool result.
        previous = self._previous_usage
        if type(previous) is not int or not 0 < previous <= 65536:
            return False
        if not 44 <= len(starts) <= 64 or len(messages) > 384:
            return False
        if any(not isinstance(row, Message) for row in messages):
            return False
        counter = EstimateTokenCounter()
        try:
            # Protect the tool and response budget even on a large private window.
            return (counter.count_tokens(messages[starts[0]:starts[10]]) <= 8192
                    and counter.count_tokens(messages) <= 65536)
        except (AttributeError, TypeError, ValueError, OverflowError, RecursionError):
            return False

    def _world_window(self, messages, starts, keep):
        """Round the number removed down to a complete block, never up.

        A wake reads the owner's evolving conversation. Holding the first row
        steady when another private turn arrives avoids moving every message.
        This is local to one snapshot, with no retained messages across wakes.
        """
        extra = (len(starts) - keep) % _WORLD_BLOCK
        if (not extra or not self._bound_world or len(starts)<64 or len(messages)>1024
                or type(self._previous_usage) is not int or not 0 < self._previous_usage <= 98304):
            return keep
        first = starts[-keep-extra]
        added = messages[first:starts[-keep]]
        system, _ = self._split_system_rest(messages)
        candidate = system + messages[first:]
        if len(candidate)>384 or not all(isinstance(m,Message) for m in candidate):
            self.window_mode = 'world_shape'
            return keep
        # Native assistant text can include ThinkPart. The framework already
        # counts these parts. Do not re-encode them or include unpriced media.
        for m in added:
            if m.role=='system' or isinstance(m.content,list) and any(
                    not isinstance(p,TextPart) and not (m.role=='assistant' and
                        isinstance(p,ThinkPart) and not getattr(p,'encrypted',None)) for p in m.content):
                self.window_mode = 'world_media'
                return keep
        try:
            counter = EstimateTokenCounter()
            if counter.count_tokens(added)>8192 or counter.count_tokens(candidate)>65536:
                self.window_mode = 'world_budget'
                return keep
        except (AttributeError,TypeError,ValueError,OverflowError,RecursionError):
            return keep
        self.saved_turns = extra
        self.window_mode = 'world_block'
        return keep + extra

    def _stable_world(self, messages, starts, keep):
        """Extend the existing window backwards only, at a complete user turn.

        Use the same starting turn for a longer run of wakes. If an earlier
        attachment cannot be priced, keep the eligible turns after it. No
        message, ID or position is carried between requests.
        """
        baseline = self._world_window(messages, starts, keep)
        count = len(starts)
        if (not self._bound_world or not self._schema_tokens or count < 64
                or len(messages) > 1024 or count - baseline <= 0):
            return baseline
        first = count - baseline
        anchor = (count - keep) // _WORLD_SPAN * _WORLD_SPAN
        if first <= anchor:
            return baseline
        try:
            for turn in range(first - 1, anchor - 1, -1):
                block = messages[starts[turn]:starts[turn+1]]
                if any(not isinstance(m, Message) or m.role == 'system'
                       or isinstance(m.content, list) and any(
                           not isinstance(p, TextPart) and not (m.role == 'assistant'
                               and isinstance(p, ThinkPart) and not getattr(p, 'encrypted', None))
                           for p in m.content) for m in block):
                    anchor = turn + 1
                    break
            if anchor >= first:
                return baseline
            system, _ = self._split_system_rest(messages)
            candidate = system + messages[starts[anchor]:]
            if len(candidate) > 384 or any(not isinstance(m, Message) for m in candidate):
                return baseline
            counter = EstimateTokenCounter()
            size = counter.count_tokens(candidate)
            overhead = self._schema_tokens + 8 * len(candidate) + 3072
            overhead += 96 * sum(m.role == 'assistant' and not m.tool_calls for m in candidate)
            if (size > 65536 or size + overhead > _PRIVATE_RECHECK
                    or counter.count_tokens(messages[starts[anchor]:starts[first]]) > 8192):
                return baseline
        except (AttributeError, TypeError, ValueError, OverflowError, RecursionError):
            return baseline
        self.saved_turns = count - anchor - keep
        self.window_mode = 'world_span'
        self.capacity = max(self.capacity, keep + _WORLD_SPAN - 1)
        return count - anchor

    def truncate_by_turns(
        self,
        messages: list[Message],
        keep_most_recent_turns: int,
        drop_turns: int = 1,
    ) -> list[Message]:
        if self._applied or keep_most_recent_turns < 0:
            return messages
        self._applied = True

        user_starts = [index for index, message in enumerate(messages) if message.role == "user"]
        count = len(user_starts)
        self.kept = count
        if self._owner_cache_window and (keep_most_recent_turns, drop_turns) == (48, 5):
            self.extended = True
            keep = self._private_window(messages, user_starts) if self._extended_private else None
            if keep is not None:
                self.capacity = 120 if keep==count or (count>120 and keep==101) else keep
                self.kept, self.removed = keep, count-keep
                if keep==count:
                    return messages
                system, _ = self._split_system_rest(messages)
                return self.fix_messages(system + messages[user_starts[-keep]:])
            if not self._extended_private and self._has_room(messages, user_starts):
                keep_most_recent_turns, drop_turns = 63, 20
            else:
                keep_most_recent_turns, drop_turns = 53, 10
        self.capacity = keep_most_recent_turns
        if not user_starts or count <= keep_most_recent_turns:
            return messages

        turns_to_keep = max(1, keep_most_recent_turns - max(1, drop_turns) + 1)
        if self.extended and self.capacity == 53 and 54 <= count <= 63:
            # Downshift by the same ten turns as the 53-turn policy. A
            # temporary budget spike should not discard a second partial block.
            turns_to_keep = count - 10
        if self.extended and self._bound_world:
            turns_to_keep = self._stable_world(messages, user_starts, turns_to_keep)
        self.kept = turns_to_keep
        self.removed = len(user_starts) - turns_to_keep
        system_messages, _ = self._split_system_rest(messages)
        return self.fix_messages(system_messages + messages[user_starts[-turns_to_keep]:])
