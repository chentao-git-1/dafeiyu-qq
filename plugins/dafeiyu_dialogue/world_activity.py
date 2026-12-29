"""Turn-scoped FishWorld facts and deliberate QQ sharing on autonomous wakes."""
import hashlib
import json
import re
import time
from dataclasses import replace

from dafeiyu.dialogue.generation import _generation_object, empty_learning, parse_generation
from dafeiyu.world.photo_light import overview_weather
from .self_mood import PROPOSAL as MOOD_PROPOSAL, TURN as MOOD_TURN
from .world_observation import binding_scope, personal_fields


FLOW = "dafeiyu_world_activity"
EXT = "dafeiyu_world_choice"
ALTERNATE = "dafeiyu_world_alternate"
FALLBACK = {"quiet", "progress", "chat"}
WEAR = re.compile(r"^·\s*(.{1,45}?)\s+([\w-]{1,40})\s+——\s*(.+)$")
INTERNAL_REPLY = frozenset(("不动", "本轮自主活动", "无", "略", "安静", "继续", "保持安静", "不发", "不分享"))
META_BRACKET_ONLY = re.compile(r"^[（(\[【][^）)\]】]{1,80}[）)\]】]$")
META_SELF_TALK = re.compile(r"发给你|没发|没有|不发|不动|安静|本轮|系统|回执|工具|心跳")


def is_internal_reply(text: str) -> bool:
    stripped = str(text or "").strip()
    if not stripped:
        return True
    bare = stripped.strip("。！!？?，,、~～…（）()[]【】 ")
    if bare in INTERNAL_REPLY:
        return True
    return bool(META_BRACKET_ONLY.fullmatch(stripped) and META_SELF_TALK.search(stripped))


def fish_for(plugin, event, scope=None):
    meta=plugin.context.get_registered_star("astrbot_plugin_fishworld")
    fish=getattr(meta,"star_cls",None) if getattr(meta,"activated",False) else None
    if not fish or not hasattr(fish,"follow_scope"):
        return None
    actual=fish.follow_scope(event)
    return fish if actual and (scope is None or actual==scope) else None


def raw_text(result):
    if isinstance(result,str):
        return result
    parts=result.get("content") if isinstance(result,dict) else getattr(result,"content",None)
    vals=[]
    for p in parts if isinstance(parts,list) else ():
        kind=p.get("type") if isinstance(p,dict) else getattr(p,"type",None)
        val=p.get("text") if isinstance(p,dict) else getattr(p,"text",None)
        if kind=="text" and isinstance(val,str):
            vals.append(val)
    return "\n".join(vals)


def now_facts(text):
    fields, wardrobe = personal_fields(text), {}
    if fields.get("你在"):
        fields["photo_weather"] = overview_weather(text)
    in_closet=False
    for line in str(text or "").splitlines():
        line=line.strip()
        if line.startswith("衣柜（") and "world_update" in line:
            in_closet=True
            continue
        if in_closet:
            match=WEAR.fullmatch(line)
            if match:
                wardrobe[match[2]]=match[1]
                if "正穿着" in match[3]:
                    fields["worn_id"]=match[2]
                continue
            in_closet=False
        label,sep,value=line.partition("：")
        if sep and label == "今天到现在" and label not in fields:
            fields[label]=value[:900]
    fields["wardrobe"]=wardrobe
    summary=fields.pop("今天到现在","")
    fields["bought"]=next((p.strip()[2:].strip() for p in summary.split("；") if p.strip().startswith("买过")),"")
    return fields


def parse_scoped(event, text):
    from dafeiyu.initiative import stickers, meal_intent
    from dafeiyu.dialogue import qq_bonds
    bond=event.get_extra(qq_bonds.READY)
    event.set_extra(qq_bonds.RAW,None)
    event.set_extra(qq_bonds.PENDING,None)
    enabled = bool(event.get_extra(stickers.READY))
    event.set_extra(stickers.CHOICE, None)
    meals = event.get_extra(meal_intent.READY)
    event.set_extra(meal_intent.CHOICE, None)
    flow=event.get_extra(FLOW)
    mood=event.get_extra(MOOD_TURN)
    heartbeat = bool(event.get_extra("fishworld_heartbeat_tasks"))
    if not bond and not flow and not mood and not heartbeat and not enabled and not meals and not event.get_extra("dafeiyu_living_turn"):
        return parse_generation(text,recover_claims=True,recover_metadata=True)
    if mood:
        event.set_extra(MOOD_PROPOSAL,None)
    obj, recovered=_generation_object(text,True)
    proposal=obj.pop("rapport",None)
    if bond and not recovered:event.set_extra(qq_bonds.RAW,proposal)
    if event.get_extra("dafeiyu_living_turn"):
        from . import living
        living.propose(event,obj,recovered)
    plan = meal_intent.extract(obj, meals)
    stamp = ''
    if enabled and flow and flow.get("auto") and (
            not isinstance(obj.get("fishworld"), dict) or obj["fishworld"].get("share") not in ("chat","progress")):
        obj.pop("meme", None)
        obj.pop("meme_backup", None)
    elif enabled:
        stamp,reason = stickers.decision(obj, 'reply')
        if (event.get_extra('dafeiyu_group_contract') and stamp.removeprefix('动态_') in stickers.TITLES
                and not recovered and isinstance(obj.get('reply'), str)):
            # Keep the sticker in the quoted group response, through its usual
            # mention, whitelist and quota checks. Never send an extra group post.
            obj['reply'] = obj['reply'].rstrip() + '〔Q版·' + stamp + '〕'
            stamp = ''
        event.set_extra(stickers.DECISION, "recovered" if stamp and recovered else reason)
    if heartbeat:
        event.set_extra("fishworld_heartbeat_decision", {})
        event.set_extra("fishworld_heartbeat_resting", False)
        heartbeat_choice = obj.pop("heartbeat", None)
        if event.get_extra("fishworld_interest_offer"):
            # Keep only the suggestion from this parse. A new attempt may not
            # inherit a value from a malformed draft.
            event.set_extra("fishworld_interest_proposal",None)
            if isinstance(heartbeat_choice,dict) and heartbeat_choice.get("interest") not in (None,"",{},[]):
                event.set_extra("fishworld_interest_attempted",True)
    if mood:
        event.set_extra("dafeiyu_mood_field_present","self_mood" in obj)
    proposal=obj.pop("self_mood",None)
    if flow:
        extra=obj.pop("fishworld",{})
        if not isinstance(extra,dict):
            extra={}
        share=extra.get("share")
        # Switching the topic belongs to the author too. An unused draft
        # does not grant permission to replace her selected wording.
        event.set_extra(ALTERNATE,extra.get("alternate") if flow["auto"] and not recovered
                        and extra.get("if_covered")=="alternate" and not stamp and not plan else None)
        event.set_extra("dafeiyu_quiet_if_covered",bool(flow["auto"] and not recovered and
                        extra.get("if_covered")=="quiet" and not stamp and not plan))
        choice={"share":share if isinstance(share,str) and share in FALLBACK else "quiet",
                "topic":str(extra.get("topic") or "")[:75],
                "photo":extra.get("photo") if isinstance(extra.get("photo"),dict) else {}}
        # Only an intentionally quiet autonomous wake may use an internal reply.
        if flow["auto"] and choice["share"]=="quiet" and obj.get("reply")=="":
            obj["reply"]="本轮自主活动。"
    generated=parse_generation(json.dumps(obj,ensure_ascii=False),recover_claims=True,recover_metadata=True)
    if plan and not recovered and generated.metadata_valid and (not flow or not flow.get('auto') or choice['share']=='chat'):
        event.set_extra(meal_intent.CHOICE, plan)
    if stamp and not recovered and (not flow or not flow.get("auto") or choice["share"] != "quiet"):
        event.set_extra(stickers.CHOICE, stamp)
    if heartbeat and isinstance(heartbeat_choice,dict) and not recovered:
        if generated.metadata_valid:
            event.set_extra("fishworld_heartbeat_decision",heartbeat_choice)
        if (event.get_extra("fishworld_interest_offer") and isinstance(heartbeat_choice.get("interest"),dict)
                and heartbeat_choice["interest"] and obj.get("learning") in ({},[],empty_learning())
                and not plan and not event.get_extra("dafeiyu_confirmed_delivery")):
            event.set_extra("fishworld_interest_proposal",heartbeat_choice["interest"])
    if heartbeat and generated.metadata_valid and not recovered and generated.reply.strip("。！ ") == "不动":
        event.set_extra("fishworld_heartbeat_resting", True)
    if flow:
        event.set_extra(EXT,choice)
        if flow.get("auto"):
            from dafeiyu.initiative import continuity
            view=event.get_extra(continuity.WATCH)
            if choice["share"]=="quiet":
                continuity.finish_draft(view)
            else:
                continuity.drafting(view,generated.reply)
    if mood and isinstance(proposal,dict):
        event.set_extra(MOOD_PROPOSAL,proposal)
    return replace(generated,framing_recovered=True) if recovered else generated


def qualify_interest(event,generated,*,original,verified,privacy):
    """Keep a private preference independent of an unrelated expression tag.

    A non-authoritative proposal can never become an action, a release request,
    or an ordinary heartbeat decision. The city still validates every field
    and compares the live scope, wake, previous version and privacy epoch.
    """
    if not event.get_extra("fishworld_interest_offer"):return
    event.set_extra("fishworld_interest_trusted",False)
    event.set_extra("fishworld_interest_independent",False)
    if (privacy.get("action","none")!="none" or event.get_extra("dafeiyu_semantic_forgetting")
            or event.get_extra("dafeiyu_public_privacy")):
        reason="privacy"
    elif (not original or generated.framing_recovered or event.get_extra("dafeiyu_envelope_repaired")
          or event.get_extra("dafeiyu_format_retries") or event.get_extra("dafeiyu_recovery_attempts")
          or event.get_extra("dafeiyu_format_model_called") or event.get_extra("dafeiyu_format_incident")):
        reason="repaired"
    elif verified:
        event.set_extra("fishworld_interest_trusted",True)
        reason="verified"
    else:
        # No unverified claims, extra actions, learning or privacy operations.
        if (not generated.metadata_valid and generated.claims_valid and not generated.claims
                and generated.learning==empty_learning() and not generated.fishworld_plan
                and not generated.sharing and not generated.relationship
                and event.get_extra("fishworld_interest_proposal") is not None):
            event.set_extra("fishworld_interest_independent",True)
            reason="independent"
        else:
            reason="evidence"
    event.set_extra("fishworld_interest_review",reason)


def choose_alternate(event, generated, history, now, *, live=None):
    """Prefer a verified change of topic without changing whether to speak."""
    from dafeiyu.dialogue.generation import empty_learning
    from dafeiyu.initiative import activity_progress, continuity
    from dafeiyu.memory.owner_days import safe
    from dafeiyu.world.live_progress import claims_progress

    choice = event.get_extra(EXT) or {}
    flow = event.get_extra(FLOW) or {}
    other = event.get_extra(ALTERNATE)
    from dafeiyu.initiative import stickers
    if event.get_extra(stickers.CHOICE):return generated
    if (not history or event.unified_msg_origin != continuity.ORIGIN
            or not flow.get("auto") or not event.get_extra("fishworld_wake_id")
            or choice.get("share") not in ("chat", "progress") or choice.get("photo")
            or flow.get("image_done") or flow.get("resume") or is_internal_reply(generated.reply)
            or any(event.get_extra(k) for k in ("fishworld_heartbeat_resting","fishworld_manual_wake",
                    "fishworld_manual_test","dafeiyu_confirmed_delivery","dafeiyu_share_tool_sent",
                    "dafeiyu_semantic_forgetting","dafeiyu_format_retries","cron_job","cron_payload"))
            or generated.framing_recovered or not generated.metadata_valid or not generated.claims_valid
            or generated.learning != empty_learning() or generated.sharing or generated.relationship
            or generated.fishworld_plan or generated.keep_wording or generated.await_reply is True
            or not isinstance(other,str) or not 1 <= len(other.strip()) <= 120 or not safe(other)
            or is_internal_reply(other) or other != continuity.public_text(other)
            or not re.search(r'觉得|感觉|好奇|好像|喜欢|想起|忽然想|突然想|要是|好想|开心|高兴|忍不住|有点|你说|你更',other)
            or claims_progress(other) or re.search(
                r'已发送|给你发|帮你|替你|答应|提醒你|已安排|已完成|我已经|买了|买到|刚到|办好|预订|记住|已付|拍了|发了|转账',other)):
        return generated
    primary = continuity.fresh_text(generated.reply,history,now=now,live=live,
                                    new_sale=event.get_extra("dafeiyu_confirmed_sale"))
    repeated_detail=continuity.shared_detail_overlap(generated.reply,history,now)
    if (repeated_detail and not event.get_extra('dafeiyu_confirmed_sale')
            and not re.search(r'[？！!?]|新|改|感|想|多|少|夹|剩|你|发现|遇见|第一次|又一|还有|刚好|好奇|忍不住|顺便',generated.reply)
            and "。 " not in generated.reply.strip() and "。" not in generated.reply.strip().rstrip("。")
            and "\n" not in generated.reply.strip()):
        primary=""
    if primary:
        repeated = activity_progress.repeated_topics(history)
        if (not repeated.intersection(activity_progress.topics(generated.reply))
                or repeated.intersection(activity_progress.topics(other))
                or continuity.changed(primary,history)):
            return generated
    # This slot can express a new thought, not issue a command or inherit
    # the primary's claims, photo, delivery instructions or reminder choice.
    if continuity.fresh_text(other,history,now=now,live=live) != other:
        return generated
    event.set_extra(EXT,dict(share="chat",topic=other[:75],photo={}))
    return replace(generated,reply=other.strip(),claims=(),focus=("social",),delivery="",split_bubbles=None,
                   await_reply=None,reply_after_minutes=None)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()[:20]


def tokens(text):
    chunks=re.findall(r"[\u3400-\u9fff]{2,}|[a-z]{2,}",text.lower())
    return {chunk[n:n+2] for chunk in chunks for n in range(len(chunk)-1)}


def sharing_state(facts):
    place=facts.get("你在","")
    trip=re.search(r"去(.{1,40}?)的路上",place)
    if trip:
        eta=re.search(r"\d{1,2}:\d{2}\s*到",place)
        place=trip[1]+(eta[0] if eta else "")
    def activity(s):
        return re.sub(r"还剩\s*\d+\s*分钟|已(?:经)?\s*\d+\s*分钟|剩余\s*\d+\s*分钟","",s)
    return digest("|".join([place,activity(facts.get("在做","")),activity(facts.get("同时","")),
                            facts.get("穿着",""),facts.get("自行车","")]))


def proposed_share(event, body, choice=None):
    f=event.get_extra(FLOW) or {}
    choice=choice or event.get_extra(EXT) or {}
    kind=choice.get("share","quiet")
    if not f.get("auto") or not body.strip() or kind not in ("progress","chat"):
        return None
    if event.get_extra("fishworld_heartbeat_resting") or is_internal_reply(body):
        return None
    text=body.strip()
    norm=re.sub(r"[\W\d_]+","",text)
    if not norm:
        return None
    topic=re.sub(r"[\W\d_]+","",str(choice.get("topic") or ""))
    state=sharing_state(f.get("facts") or {})
    changed=f.get("change") or ""
    signals=f.get("signals",[])
    outcome=digest(changed+"|"+json.dumps(signals,sort_keys=True,ensure_ascii=False)) if changed or signals else ""
    words=sorted(digest(w)[:12] for w in tokens(norm))[:70]
    row=dict(state=state,event=outcome,topic=digest(topic or norm),words=words,stamp=time.time())
    # The historical hashes are still recorded for context. They never identify
    # a transport request (they omit digits and can conflate two real shifts).
    store = event.get_extra('dafeiyu_contact_store')
    if store and not f.get('resume'):
        key = 'world:' + str(event.get_extra('fishworld_wake_id'))
        if event.get_extra('dafeiyu_contact_reservation') != key:
            if not store.reserve_contact(key):
                return None
            event.set_extra('dafeiyu_contact_reservation',key)
    return row


def quiet_result(event,response):
    chain=getattr(response,"result_chain",None)
    if chain is not None and isinstance(getattr(chain,"chain",None),list):
        chain.chain.clear()
    response.result_chain=None
    response.completion_text=""
    event.set_extra("dafeiyu_generation_final_text","")
    event.set_extra("dafeiyu_generation_delivery_only",True)
    event.set_extra("dafeiyu_world_quiet",True)


def add_packet(request,name,data):
    request.system_prompt+=("\n<!-- BEGIN_DAFEIYU_"+name+" -->\n"
                           +json.dumps(data,ensure_ascii=False).replace("<","\\u003c")
                           +"\n<!-- END_DAFEIYU_"+name+" -->")
