"""Owner-only author context and confirmed receipt links. No decision or send controls."""
import asyncio
from datetime import datetime, timedelta
import logging
import time

from astrbot.core.agent.run_context import ContextWrapper
from dafeiyu.initiative import spoken_memory
from dafeiyu.memory.owner_days import ORIGIN
from dafeiyu.world import experience_context as life
from dafeiyu.world.verified_context import GUIDANCE
from dafeiyu.world.observation import SHANGHAI
from dafeiyu.world.recent_activity import genuine_signals
from .route_receipts import fish_tool, read_route
from .world_activity import add_packet, fish_for, raw_text

LOG = logging.getLogger(__name__)


async def _timeline(context, tools, day):
    # Inside a dialogue respect that turn's tool set. Background choices have
    # no model tools; use the same native read as the FishWorld outfit history.
    if tools is not None:
        tool = fish_tool(tools, "world_history")
    else:
        manager = getattr(context, "get_llm_tool_manager", None)
        tool = manager().get_func("world_history") if callable(manager) else None
    if not (tool and getattr(tool, "active", False) and getattr(tool, "mcp_server_name", "") == "fish-world"):
        return ""
    result = await asyncio.wait_for(tool.call(ContextWrapper(context=None, tool_call_timeout=2),
                                              date=day, limit=30), timeout=2)
    if getattr(result, "isError", False) or (isinstance(result, dict) and result.get("isError")):
        return ""
    return raw_text(result)


async def for_draft(context, fish, memory, current, clock, cutoff, subject, *,
                    view=None, tools=None, question_at=None, native=False, automatic=False,
                    root=None, signals=(), growth_rows=None):
    """A failed read leaves the original model choice available."""
    if not current():
        return {}
    now = clock()
    if cutoff >= now:
        return {}
    journal = getattr(memory, "experience", None) or life.Experience()
    interests = life.topics(subject)
    # Previous words can explain a follow-up, but must not replay an old milestone request.
    kind = "" if automatic else life.recall_kind(subject.partition("\n")[0])
    revision = getattr(memory, "revision", None)
    today = datetime.fromtimestamp(now, SHANGHAI)
    midnight = today.replace(hour=0,minute=0,second=0,microsecond=0).timestamp()
    days = [today.date().isoformat()]
    if cutoff < midnight and ((question_at and question_at < midnight)
                              or "昨晚" in subject or "昨天" in subject
                              or (today.hour < 2 and (automatic or interests))):
        days.insert(0, (today.date() - timedelta(days=1)).isoformat())
    version = (tuple(days), revision, cutoff)
    # The board can end while QQ is silent. Read the resident's dated events
    # when returning to a topic, including a question from an earlier turn.
    revisit = bool(interests or question_at or automatic)
    needs_history = (revisit and (journal.history_version != version
                     or not 0 <= now-journal.history_at < 30
                     or question_at and journal.history_at <= question_at))
    cached_view = getattr(memory, "view", None)
    fresh_local = cached_view is not None and cached_view.fresh(now)
    needs_watch = (view is None and not native and revisit
                   and (question_at or not fresh_local or "五子棋" in interests or "钱包" in interests))

    async def optional(call):
        try:
            return await call
        except Exception as error:
            LOG.info("[owner-experience] read unavailable (%s)", type(error).__name__)
            return None

    reads, found = {}, {}
    if kind and kind != "board" and callable(growth_rows):
        reads["growth"] = asyncio.to_thread(growth_rows)
    if root is not None:
        reads["spoken"] = asyncio.to_thread(spoken_memory.context, root, getattr(memory, "scope_id", ""),
                                             now, cutoff, signals, tuple(getattr(memory, "reply_actions", ())))
    if needs_history:
        for day in days:
            reads[day] = _timeline(context, tools, day)
    if needs_watch:
        reads["watch"] = read_route(fish, current, details=True, wallet=True)
    if reads:
        values = await asyncio.gather(*(optional(call) for call in reads.values()))
        if not current():
            return {}
        found = dict(zip(reads, values))
        now = clock()
        if needs_history:
            # This is a replaceable read of dated history, separate from direct receipts.
            # A corrected or no longer visible result must not survive as a second witness.
            journal.refresh_history(days, (item for day in days
                                          for item in life.history_events(found.get(day) or "", day, now)
                                          if item.at > cutoff))
        if needs_history and all(found.get(day) for day in days):
            journal.history_at = now
            journal.history_version = version
        if found.get("watch"):
            view = found["watch"]
    packet = life.compose(journal, memory, view, now, cutoff, interests, question_at=question_at)
    if kind and (hint := life.milestone(kind, journal, found.get("growth"), now, cutoff,
                                       packet.get("经历时间线", ()))):
        packet["经历线索"] = hint
    if found.get("spoken"):
        packet["已向爸爸分享"] = found["spoken"]
    return packet


async def remember(plugin, event):
    """QQ has already confirmed the message. No draft, pending attempt or manual wake."""
    from . import action_continuity
    try:
        turn = event.get_extra(action_continuity.KEY)
        wake = event.get_extra("fishworld_wake_id")
        if (not turn or getattr(event, "unified_msg_origin", None) != ORIGIN
                or event.get_extra("fishworld_manual_wake") or event.get_extra("fishworld_manual_test")
                or not action_continuity.still_bound(plugin, event, turn)):
            return
        memory = turn["memory"]
        if not turn.get("auto") and not wake and turn.get("work_result"):
            # Direct replies use the incoming message ID in the confirmed exchange
            # store. Keep only a reference and verify that exchange when needed.
            mid = str(getattr(event.message_obj, "message_id", "") or "")
            if mid and event.get_extra("dafeiyu_confirmed_delivery"):
                ref = spoken_memory.reply_reference(mid, turn["work_result"])
                if ref and ref not in memory.reply_actions:
                    memory.reply_actions.append(ref)
            return
        if not turn.get("auto") or not wake:
            return
        receipts = tuple(r for r in event.get_extra("dafeiyu_confirmed_delivery", ()) or ()
                         if isinstance(r, dict) and r.get("kind") == "reply" and r.get("message_id")
                         and (turn.get("work_result") or "audio" in r.get("media_types", ())))
        if not receipts:
            return
        fish = fish_for(plugin, event, memory.identity[0])
        if fish and getattr(fish, "watch_key_matches", lambda:False)():
            await asyncio.to_thread(spoken_memory.remember, plugin.root, memory.scope_id, "world:"+str(wake),
                                    receipts, turn.get("work_result"), time.time())
    except Exception as error:
        LOG.info("[spoken-memory] receipt unavailable (%s)", type(error).__name__)


async def attach(plugin, event, req, cutoff):
    from . import action_continuity
    turn = event.get_extra(action_continuity.KEY)
    if (not turn or getattr(event, "unified_msg_origin", None) != ORIGIN
            or event.get_extra("fishworld_manual_wake") or event.get_extra("fishworld_manual_test")
            or not getattr(req, "func_tool", None)):
        return
    try:
        memory = turn["memory"]
        fish = fish_for(plugin, event, memory.identity[0])
        if not fish or not getattr(fish, "watch_key_matches", lambda:False)():
            return
        version = memory.revision

        def current():
            return (action_continuity.still_bound(plugin, event, turn) and not memory.lock.locked()
                    and memory.revision == version and fish_for(plugin, event, memory.identity[0]) is fish
                    and fish.watch_key_matches())

        # Synthetic wake text contains engine instructions, not a human request.
        subject = "" if turn["auto"] else turn["human"] + "\n" + turn["previous"]
        native = bool(action_continuity.current_overview(event, turn))
        growth = getattr(plugin, "world_growth_rows", None)
        if not callable(getattr(plugin, "growth_enabled", None)) or not plugin.growth_enabled():
            growth = None
        packet = await for_draft(plugin.context, fish, memory, current, time.time, cutoff,
                                 subject, tools=req.func_tool, native=native, automatic=turn["auto"],
                                 root=plugin.root, signals=genuine_signals(event), growth_rows=growth)
        ledger = getattr(plugin, "world_receipts", None)
        if ledger and current() and ledger.scope == (*memory.identity[0], memory.identity[1]):
            if facts := ledger.evidence.packet(ledger.expenses, time.time(), cutoff=cutoff):
                packet.update(verified=facts, 核对说明=GUIDANCE)
        if packet and current():
            add_packet(req, "WORLD_EXPERIENCE", packet)
    except Exception as error:
        LOG.info("[owner-experience] context unavailable (%s)", type(error).__name__)
