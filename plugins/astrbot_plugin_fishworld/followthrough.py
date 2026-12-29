"""Small durable records scoped to the fish and the bound private conversation."""
import asyncio
import copy
from dataclasses import dataclass
import math
import re
import time

from .core import StateStore
from .self_mood import apply_feelings, audience, mood_view, number
from . import growth_actions, mood_history
from .intentions import Intentions


REPLY_WAIT_POLARITY = {"委屈": -1, "生气": -1, "别扭": -1, "失落": -1, "烦躁": -1,
                      "期待": 1, "惦记": 0, "平静": 0}


@dataclass(frozen=True, eq=False, repr=False)
class _ReplyWaitBinding:
    """In-process snapshot held only while the confirmed QQ send is in flight."""
    state: dict
    binding: dict
    key_hash: str


def valid_photo(row):
    if row is None:
        return True
    if not isinstance(row, dict) or set(row) != {
        "id", "target", "choices", "initial", "change", "stage", "wait", "created",
        "not_before", "expires", "meal", "meal_until", "change_at"
    }:
        return False
    return (isinstance(row["id"], str) and bool(re.fullmatch(r"[a-f0-9]{24}", row["id"]))
            and type(row["change"]) is bool
            and row["stage"] in ("waiting", "changing", "sending", "held", "sent", "cancelled")
            and row["wait"] in ("ready", "meal", "later")
            and isinstance(row["choices"], list) and len(row["choices"]) <= 80
            and all(isinstance(i,str) and re.fullmatch(r"[\w-]{1,40}", i) for i in row["choices"])
            and all(isinstance(row[k],str) and len(row[k]) <= 100 for k in ("initial","target","meal"))
            and (not row["target"] or row["target"] in row["choices"])
            and all(type(row[k]) in (int,float) and math.isfinite(row[k]) for k in ("created","not_before","expires","meal_until","change_at"))
            and row["created"] <= row["not_before"] <= row["expires"])


def valid_shares(rows):
    return (isinstance(rows,list) and len(rows) <= 6
            and all(isinstance(r,dict) and set(r)=={"state","event","topic","words","stamp"}
                    and all(isinstance(r[k],str) and re.fullmatch(r"[a-f0-9]{20}",r[k]) for k in ("state","topic"))
                    and isinstance(r["event"],str) and (not r["event"] or bool(re.fullmatch(r"[a-f0-9]{20}",r["event"])))
                    and isinstance(r["words"],list) and len(r["words"])<=70
                    and all(isinstance(w,str) and re.fullmatch(r"[a-f0-9]{12}",w) for w in r["words"])
                    and type(r["stamp"]) in (int,float) and math.isfinite(r["stamp"]) for r in rows))


class Followthrough(Intentions):
    def follow_scope(self,event):
        if self.storage_error or not self.store or not self.config.get("enabled",True) or not event.is_private_chat():
            return None
        state = self.store.data
        bind = state.get("binding") or {}
        if (not state.get("key_hash") or bind.get("group_id") or bind.get("umo") != event.unified_msg_origin
                or bind.get("sender_id") != str(event.get_sender_id())):
            return None
        return (bind["umo"],state["key_hash"])

    def follow_snapshot(self,event):
        scope = self.follow_scope(event)
        if not scope:
            return None
        state = self.store.data
        return scope,copy.deepcopy(state.get("outfit_photo")),copy.deepcopy(state.get("world_shares",[]))

    def mood_scope(self,event):
        """One character mood for admitted QQ turns on the same bot account."""
        if self.storage_error or not self.store or not self.config.get("enabled",True):
            return None
        state=self.store.data
        binding=state.get("binding") or {}
        if not binding or not state.get("key_hash") or binding.get("group_id"):
            return None
        if (getattr(event, "get_platform_id", lambda: None)() != binding["platform_id"]
                or str(getattr(event, "get_self_id", lambda: None)()) != binding["self_id"]):
            return None
        if self.follow_scope(event) or (event.get_extra("dafeiyu_generation_contract", False)
                and (event.is_private_chat() or event.get_extra("dafeiyu_group_contract", False))):
            return binding["umo"], state["key_hash"]
        return None

    def read_self_mood(self,event,scope):
        if not scope or self.mood_scope(event)!=scope:
            return None
        return mood_view(self.store.data.get("self_mood"), time.time(), audience(event.unified_msg_origin))

    async def update_self_mood(self,event,scope,turn,source,occurred,delta,tone):
        current = self.read_self_mood(event, scope)
        if not current or type(delta) is not int or (delta == 0 and tone == current["tone"]):
            return False
        return await self.update_feelings(event, scope, turn, [{
            "source": source, "at": occurred, "tone": tone, "delta": delta, "strength": max(1, abs(delta)),
        }])

    async def update_feelings(self, event, scope, turn, changes):
        async with self.lock:
            if not scope or self.mood_scope(event)!=scope:
                event.set_extra("dafeiyu_mood_write_result","scope_changed")
                return False
            links={}
            if self.follow_scope(event)==scope and self.watch_key_matches():
                links=growth_actions.feeling_links(event)
            status, count = await self._store_feelings_async(scope, event.unified_msg_origin, turn, changes, time.time(),links=links)
            if not count:
                event.set_extra("dafeiyu_mood_write_result", status)
                return False
            event.set_extra("dafeiyu_mood_accepted", count)
            return True

    def _attach_feelings(self,accepted,links,now,changes):
        old=self.store.data.get("growth_actions")
        if links:
            try:
                self.store.data["growth_actions"]=growth_actions.with_feelings(self.store.data,accepted,links,now,changes)
            except (KeyError,TypeError,ValueError,AttributeError,OverflowError):
                # An unavailable activity must not prevent saving a normal mood.
                pass
        return old

    async def _store_feelings_async(self, scope, origin, turn, changes, now,*,links=None):
        if type(self.store).save is not StateStore.save or "save" in vars(self.store):
            return self._store_feelings(scope, origin, turn, changes, now,links=links)
        old = self.store.data.get("self_mood")
        accepted = []
        new = apply_feelings(old, turn, changes, now, audience(origin), accepted=accepted)
        if new is None:
            seen = (old or {}).get("seen", [])
            duplicate = any(t == turn for _, t, _ in seen) or bool(changes) and all(
                isinstance(c, dict) and any(s == c.get("source") for _, _, s in seen) for c in changes)
            return ("duplicate" if duplicate else "rejected"), 0
        previous = self.store.data.get("mood_journal")
        journal = mood_history.append(previous, scope, old, new, accepted, now)
        self.store.data.update(self_mood=new, mood_journal=journal)
        ledger=self._attach_feelings(accepted,links,now,changes)
        try:
            payload = self.store.serialize()
            await asyncio.to_thread(self.store.write_serialized, payload)
        except Exception:
            self.store.data.update(self_mood=old, mood_journal=previous,growth_actions=ledger)
            raise
        return "updated", len(accepted)

    def _store_feelings(self, scope, origin, turn, changes, now,*,links=None):
        """Commit the mood and its journal together under the caller's binding lock."""
        old = self.store.data.get("self_mood")
        accepted = []
        new = apply_feelings(old, turn, changes, now, audience(origin), accepted=accepted)
        if new is None:
            seen = (old or {}).get("seen", [])
            duplicate = any(t == turn for _, t, _ in seen) or bool(changes) and all(
                isinstance(c, dict) and any(s == c.get("source") for _, _, s in seen) for c in changes)
            return ("duplicate" if duplicate else "rejected"), 0
        previous = self.store.data.get("mood_journal")
        journal = mood_history.append(previous, scope, old, new, accepted, now)
        self.store.data.update(self_mood=new, mood_journal=journal)
        ledger=self._attach_feelings(accepted,links,now,changes)
        try:
            self.store.save()
        except Exception:
            self.store.data.update(self_mood=old, mood_journal=previous,growth_actions=ledger)
            raise
        return "updated", len(accepted)

    def reply_wait_mood_binding(self, origin):
        """Capture the owner's current private binding before the companion sends."""
        owner = '7000000001'
        if (origin != "dafeiyu-qq:FriendMessage:" + owner or self.storage_error
                or not self.store or not self.config.get("enabled", True)):
            return None
        state = self.store.data
        bound = state.get("binding") or {}
        if (not state.get("key_hash") or bound.get("umo") != origin or bound.get("group_id")
                or bound.get("message_type") != "FriendMessage" or bound.get("platform_id") != "dafeiyu-qq"
                or bound.get("session_id") != owner or bound.get("sender_id") != owner
                or bound.get("self_id") != '7000000002'):
            return None
        return _ReplyWaitBinding(state, bound, state["key_hash"])

    def reply_wait_mood_view(self, origin):
        """Read current affect for the bound owner without private evidence or locators."""
        binding = self.reply_wait_mood_binding(origin)
        if binding is None:
            return None
        view = mood_view(binding.state.get("self_mood"), time.time())
        return {"score": view["score"], "tone": view["tone"],
                "feelings": [{"tone": f["tone"], "strength": f["strength"]} for f in view.get("feelings", [])]}

    async def record_reply_wait_mood(self, origin, key, sent_at, tone, *, binding, strength=2):
        """Record the companion's confirmed follow-up without inventing a chat or world source."""
        if (not isinstance(binding, _ReplyWaitBinding) or not isinstance(key, str) or not key.strip()
                or not isinstance(tone, str) or tone not in REPLY_WAIT_POLARITY
                or type(strength) is not int or not 1 <= strength <= 10 or not number(sent_at)):
            return False
        async with self.lock:
            current = self.reply_wait_mood_binding(origin)
            now = time.time()
            if (current is None or binding.state is not current.state or binding.binding is not current.binding
                    or binding.key_hash != current.key_hash or not 0 < sent_at <= now):
                return False
            source = audience("reply-wait:" + origin + "\0" + key)
            turn = audience("reply-wait-turn:" + source)
            changes = [{"source": source, "at": now, "tone": tone, "strength": strength,
                        "delta": REPLY_WAIT_POLARITY[tone] * strength, "span": "短"}]
            _, count = await self._store_feelings_async((origin, current.key_hash), origin, turn, changes, now)
            return bool(count)

    def owner_mood_history(self, scope, cutoff=0):
        if not self.store or self.storage_error or not self.config.get("enabled",True):
            return None
        state=self.store.data
        b=state.get("binding") or {}
        if not scope or b.get("group_id") or (b.get("umo"),state.get("key_hash"))!=scope:
            return None
        return mood_history.view(state,scope,time.time(),cutoff)

    async def change_photo(self,event,scope,expected,new):
        if not valid_photo(new):
            return False
        async with self.lock:
            if self.follow_scope(event)!=scope or self.store.data.get("outfit_photo")!=expected:
                return False
            if new == expected:
                return True
            self.store.data["outfit_photo"]=copy.deepcopy(new)
            try:
                await self._save_async()
            except Exception:
                self.store.data["outfit_photo"]=expected
                raise
            return True

    async def remember_share(self,event,scope,row):
        if not valid_shares([row]):
            return
        async with self.lock:
            if self.follow_scope(event)!=scope:
                return
            old=self.store.data.get("world_shares",[])
            if row in old:
                return
            self.store.data["world_shares"]=[*old[-5:],row]
            try:
                await self._save_async()
            except Exception:
                self.store.data["world_shares"]=old
                raise
