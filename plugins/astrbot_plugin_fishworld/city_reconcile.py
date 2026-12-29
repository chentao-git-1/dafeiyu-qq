"""A small durable request for an observation. No commands or notice text are stored here."""
from hashlib import sha256

KEY = "city_reconcile_v1"


def _scope(state):
    binding = state.get("binding") or {}
    if not binding.get("umo") or not state.get("key_hash"):return ""
    return sha256((binding["umo"]+"\0"+state["key_hash"]).encode()).hexdigest()


def marker(state):
    row=state.get(KEY)
    scope=_scope(state)
    return dict(row) if scope and isinstance(row,dict) and row.get("scope")==scope else {"scope":scope}


def offline(state):
    row=marker(state)
    if not row["scope"] or not state.get("cursor") or row.get("waiting"):return False
    state[KEY]=dict(row,waiting=True)
    return True


def cursor_received(state,payload,now):
    # Called by StateStore.ingest inside the same durable cursor / inbox commit.
    row=marker(state)
    skipped=payload.get("skipped",0)
    gap=skipped if type(skipped)is int and skipped>0 else 0
    if not row["scope"] or not (row.get("waiting") or gap):return
    row.pop("waiting",None)
    row.update(due=True,since=row.get("since",now),gap=row.get("gap",0)+gap)
    state[KEY]=row


def request(state,now):
    row=marker(state)
    if row["scope"]:
        row.update(due=True,since=row.get("since",now))
        state[KEY]=row


def due(state,now):
    row=marker(state)
    return bool(row.get("due") and now>=row.get("next",0))


def observed(state,now,success):
    row=marker(state)
    if not row.get("due"):return
    if success:
        if row.get("waiting"):
            state[KEY]={"scope":row["scope"],"waiting":True}
        else:
            state.pop(KEY,None)
        return
    # On failure the same read remains due, even across a restart. A new job
    # or incoming message may still use the normal observation path sooner.
    failures=row.get("failed",0)+1
    row.update(failed=failures,next=now+min(300,12*2**min(5,failures-1)))
    state[KEY]=row
