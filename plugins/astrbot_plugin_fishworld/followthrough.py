"""Small durable records scoped to the fish and the bound private conversation."""
import copy
import math
import re
import time

from .self_mood import apply_feelings, audience, mood_view
from . import mood_history
from .intentions import Intentions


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
            old=self.store.data.get("self_mood")
            now=time.time()
            accepted=[]
            new = apply_feelings(old, turn, changes, now, audience(event.unified_msg_origin),accepted=accepted)
            if new is None:
                seen=(old or {}).get("seen",[])
                duplicate=any(t==turn for _,t,_ in seen) or bool(changes) and all(
                    isinstance(c,dict) and any(s==c.get("source") for _,_,s in seen) for c in changes)
                event.set_extra("dafeiyu_mood_write_result","duplicate" if duplicate else "rejected")
                return False
            previous=self.store.data.get("mood_journal")
            journal=mood_history.append(previous,scope,old,new,accepted,now)
            self.store.data["self_mood"]=new
            self.store.data["mood_journal"]=journal
            try:
                self.store.save()
            except Exception:
                self.store.data["self_mood"]=old
                self.store.data["mood_journal"]=previous
                raise
            event.set_extra("dafeiyu_mood_accepted",len(accepted))
            return True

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
                self._save()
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
                self._save()
            except Exception:
                self.store.data["world_shares"]=old
                raise
