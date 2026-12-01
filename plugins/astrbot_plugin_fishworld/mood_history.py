"""Bounded, binding-scoped score transitions. Private QQ evidence stays a locator."""
from .self_mood import BASELINE, HALF_LIFE, MAX_MARKS, TONES, audience, level, marked, mood_view, number, valid_cause


HORIZON = 30 * 86400


def anchor(mood):
    return {"at":mood["at"],"before":None,"after":mood["score"],"refs":[]}

def owner_anchor(mood,viewer):
    items=(mood or {}).get("feelings",[])
    return bool(items) and all(f["scope"]==viewer for f in items)


def valid(journal):
    if journal is None:return True
    if not isinstance(journal,dict) or not marked(journal.get("binding")):return False
    points,refs=journal.get("points"),journal.get("refs")
    if not isinstance(points,list) or len(points)>MAX_MARKS or not isinstance(refs,dict) or len(refs)>3*MAX_MARKS:
        return False
    if not all(marked(k) and isinstance(v,dict) and marked(v.get("source")) and marked(v.get("scope")) and number(v.get("at"))
               and isinstance(v.get("tone"),str) and v["tone"] in TONES and valid_cause(v.get("cause")) for k,v in refs.items()):
        return False
    return all(isinstance(p,dict) and number(p.get("at")) and 0<=p["at"]<=32_503_680_000
               and number(p.get("after")) and 0<=p["after"]<=100
               and (p.get("before") is None or number(p["before"]) and 0<=p["before"]<=100)
               and isinstance(p.get("refs"),list) and len(p["refs"])<=3 and all(marked(k) and k in refs for k in p["refs"])
               for p in points)


def append(journal, binding, old, new, accepted, now):
    key = audience(repr(binding))
    same = isinstance(journal,dict) and journal.get("binding")==key
    points = [p for p in (journal.get("points",[]) if same else []) if p["at"] >= now-HORIZON]
    refs = dict(journal.get("refs",{})) if same else {}
    if owner_anchor(old,audience(binding[0])) and old["at"]>=now-HORIZON and (not points or
            (points[-1]["at"],points[-1]["after"])!=(old["at"],old["score"])):
        # An older writer can leave a reliable starting score but no before value.
        points.append(anchor(old))
    keys = []
    for item in accepted:
        cause = item["cause"]
        ref = audience(repr((item["scope"],item["source"],item["tone"],sorted(cause.items()))))
        refs[ref] = {k:item[k] for k in ("scope","source","tone","cause","at")}
        keys.append(ref)
    points.append({"at":new["at"],"before":round(level(old,now),4),"after":new["score"],"refs":keys})
    points = points[-MAX_MARKS:]
    kept = {ref for p in points for ref in p["refs"]}
    return {"binding":key,"points":points,"refs":{k:v for k,v in refs.items() if k in kept}}


def view(state, binding, now, cutoff=0):
    viewer = audience(binding[0])
    mood = state.get("self_mood")
    current = mood_view(mood,now,viewer)
    journal = state.get("mood_journal") or {}
    points = []
    refs = {}
    previous_visible = False
    if journal.get("binding")==audience(repr(binding)):
        for p in journal.get("points",[]):
            if p["at"]<max(cutoff,now-HORIZON):
                continue
            own = {k:journal["refs"][k] for k in p["refs"] if journal["refs"][k]["scope"]==viewer
                   and journal["refs"][k]["at"]>=cutoff}
            if own:
                # A mutation belongs to one originating conversation.
                refs.update(own)
                points.append(dict(p,refs=list(own),continuous=previous_visible))
            elif not p["refs"]:
                points.append(dict(p,continuous=False))
            previous_visible=bool(own or not p["refs"])
    if mood and not points and mood["at"]>=max(cutoff,now-HORIZON):
        # Legacy data has no reliable transition history. Expose only an owner's anchor.
        if owner_anchor(mood,viewer):
            points.append(dict(anchor(mood),continuous=False))
    tail=bool(points and mood and (points[-1]["at"],points[-1]["after"])==(mood["at"],mood["score"]))
    return {"now":now,"current":current["score"],"tone":current["tone"],"baseline":BASELINE,
            "half_life":HALF_LIFE,"tail":tail,"points":points,"refs":refs}
