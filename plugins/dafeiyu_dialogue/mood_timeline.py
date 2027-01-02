"""Owner-visible evidence for QQ and the authenticated AstrBot timeline."""
import asyncio
from datetime import datetime
import sqlite3

from dafeiyu.dialogue.privacy_cache import privacy_cutoff
from . import self_mood


def identity(fish):
    state=fish.store.data if fish and getattr(fish,"store",None) else {}
    binding=state.get("binding") or {}
    if binding.get("umo") and binding.get("sender_id") and state.get("key_hash") and not binding.get("group_id"):
        return binding["umo"],state["key_hash"],str(binding["sender_id"])
    return None


async def report(plugin,event=None):
    unavailable={"available":False}
    fish=self_mood.fish_instance(plugin)
    owner=identity(fish)
    if not owner or not callable(getattr(fish,"owner_mood_history",None)):
        return unavailable
    scope=owner[:2]
    if event is not None and (fish.follow_scope(event)!=scope or event.get_extra("fishworld_wake_id")):
        return unavailable
    path=plugin.root/"plugin_data/dafeiyu_dialogue/learning.db"
    cutoff=await asyncio.to_thread(privacy_cutoff,path,owner[0])
    result=fish.owner_mood_history(scope,cutoff)
    if result is None:return unavailable
    refs=result.pop("refs")
    mids={r["cause"]["mid"] for r in refs.values() if r["cause"].get("kind")=="chat"}
    messages={}
    if mids:
        try:
            messages=await asyncio.to_thread(self_mood.read_chat_sources,plugin.root,owner[0],owner[2],True,sorted(mids))
        except (OSError,ValueError,sqlite3.Error):
            pass
    if (await asyncio.to_thread(privacy_cutoff,path,owner[0])!=cutoff or self_mood.fish_instance(plugin) is not fish
            or identity(fish)!=owner or (event is not None and fish.follow_scope(event)!=scope)):
        return unavailable
    # Reading locators may yield to a new exchange or natural fading.
    # Reproject in memory after the final await. New chat excerpts not read
    # above remain absent unless the same source and digest were verified.
    result=fish.owner_mood_history(scope,cutoff)
    if result is None:return unavailable
    refs=result.pop("refs")
    for point in result["points"]:
        sources=[]
        for key in point.pop("refs"):
            item=refs[key]
            cause=item["cause"]
            kind=cause.get("kind")
            row={"tone":item["tone"],"kind":kind or "unknown"}
            if kind=="chat":
                original=messages.get(item["source"],"")
                selected=original[cause["start"]:cause["start"]+cause["size"]]
                if selected and self_mood.excerpt_digest(item["source"],original,selected)==cause["digest"]:
                    row["text"]=selected
            elif kind in self_mood.WORLD_KINDS:
                row["text"]=cause["text"]
            sources.append(row)
        point["sources"]=sources
    return dict(result,available=True)


def summary(data):
    lines=[f'听澜现在 {data["current"]}/100 · {data["tone"]}']
    for point in data["points"][-5:]:
        clock=datetime.fromtimestamp(point["at"],self_mood.BEIJING).strftime("%m-%d %H:%M")
        after=int(point["after"]+.5)
        if point["before"] is None:
            lines.append(f"{clock}　{after} 分（留存起点）")
            continue
        parts=[]
        for source in point["sources"]:
            label="对方原话" if source["kind"]=="chat" else self_mood.WORLD_KINDS.get(source["kind"],"当时记录")
            detail="（"+label+"「"+source["text"]+"」）" if source.get("text") else ""
            parts.append(source["tone"]+detail)
        sources="、".join(parts)
        lines.append(f'{clock}　{int(point["before"]+.5)} → {after}　听澜当时的感受：{sources}')
    lines.append("完整曲线在 AstrBot 管理面板 → 听澜统一对话 → 心情曲线。")
    return "\n".join(lines)
