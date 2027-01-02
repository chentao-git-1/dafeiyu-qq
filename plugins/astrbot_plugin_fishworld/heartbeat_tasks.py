"""A heartbeat's local notebook, action receipts, and private activity log."""
from dataclasses import dataclass, field
from collections import Counter, defaultdict
from datetime import datetime, timedelta
import json
import re
import time

from astrbot.api import logger
from dafeiyu.life import vehicle_trades
from dafeiyu.world.expenses import wallet_goals
from dafeiyu.world.wardrobe import worn_item

from . import board, growth_actions, heartbeat_pace, own_interest, sleep_choice, wording_trial
from . import commitments, promise_progress
from .core import BEIJING, heartbeat_prompt, in_quiet_hours
from .heartbeat_notes import HeartbeatNotes
from .heartbeat_world import leisure_time, overview_minute, overview_text, parked_vehicles
from .self_mood import MAX_TURN_FEELINGS, TONES, audience, mood_view, number


TURN = "fishworld_heartbeat_tasks"
CHOICE = "fishworld_heartbeat_decision"
SPEECH = re.compile(r"^(?:已说出[。，,]|消息已(?:送到|送达|发出|发送)|已给.{1,25}发(?:去|了)|留言已(?:留|送|发))")
IN_PROGRESS = re.compile(r"出发|开始|正在|路上|还剩.{0,5}分钟|将在")
ARRIVED = re.compile(r"^(?:好的[。，,]\s*)?(?:你(?:已经|已)?(?:到了|到达)|已(?:经)?到达|到达[：:])")
DONE = re.compile(r"^(?:好的[。，,]\s*)?(?:你(?:已经|已|成功)?(?:完成|做完|买[到好下了]|卖[出了]|吃[完了]|"
                  r"喝[完了]|打包了|把.{1,45}(?:放进|放入|送给|交给)|拿到|钓到|领到)|完成[：:]|"
                  r"已(?:完成|办妥|发布|发表|送达|下单))")
MEETING = re.compile(r"见面|会面|碰面|碰头|赴约|会合|汇合")
MESSAGE_TASK = re.compile(r"回复|回信|答复|回话|回应|转告|捎话|通知|告诉|发消息|留言|问|聊|说")
DESTINATION_TASK = re.compile(r"^(?:去|到|抵达|前往|赶到|返回|回到|回家|出发去)")
WEAR = r"穿上|换上|换装"
ACTION_GROUPS = (r"买|购买|采购|打包|下单", r"吃|用餐", r"喝|饮用", r"卖|出售", r"钓|垂钓",
                 WEAR, r"发布|发表", r"阅读|读书|读完|看书")
REST = {"sleeping": "不动，继续睡。", "woke": "按自己定的时间起床了。", "quiet": "已查看世界，处于免打扰时段。",
        "continuing": "已查看世界，沿用上轮打算。",
        "chatting": "已查看世界，正在和爸爸私聊，先不空转。",
        "quota": "已查看世界，今天的模型唤醒额度已用完。", "failed": "本轮未取得可用的世界现状。",
        "unavailable": "已查看世界，排队时快照过期或本轮工具不可用，待办保留。"}


@dataclass
class Receipt:
    text: str
    kind: str
    context: str = ""


@dataclass
class HeartbeatTurn:
    notes: HeartbeatNotes
    scope: tuple
    wake: str
    tasks: dict
    p0_keys: list = field(default_factory=list)
    last_action: str = ""
    receipts: list = field(default_factory=list)
    finished: bool = False
    mood_sources: dict = field(default_factory=dict)
    free_to_browse: bool = False


def tool_receipt(tool, arguments, result):
    if getattr(tool, "mcp_server_name", None) != "fish-world":
        return None
    name = getattr(tool, "name", "")
    if name not in {"world_go", "world_say", "world_do", "world_update", "world_feed"}:
        return None
    if isinstance(result, dict):
        parts, error, meta = result.get("content"), result.get("isError"), result.get("_meta")
    else:
        parts = getattr(result, "content", None)
        error, meta = getattr(result, "isError", False), getattr(result, "meta", None)
    if error or (meta or {}).get("dafeiyu_local_action_notice"):
        return None
    if isinstance(result, str):
        text = result
    else:
        text = "\n".join(part.get("text", "") if isinstance(part, dict) else getattr(part, "text", "")
                         for part in parts or ())
    lines = text.strip().splitlines()
    if not lines:
        return None
    head = lines[0].strip()
    if not head or len(head) > 500 or head.startswith(("[E_", "错误", "Error")):
        return None
    if name == "world_do" and vehicle_trades.receipt(arguments.get("id"), head):
        return Receipt(head, "trade", arguments["id"])
    if name == "world_do" and arguments.get("id") == "work" and re.match(r"^好的[，。]\s*你在[^。，]{1,35}上了一班[（(]",head):
        return Receipt(head, "progress")
    if name == "world_do" and re.search(r"[，,]\s*(?:[01]\d|2[0-3]):[0-5]\d\s*(?:读完|看完|听完|结束|完成)", head):
        return Receipt(head, "progress")
    if name == "world_say" and SPEECH.match(head):
        # A nearby recipient can hear an in-person utterance. A sent letter proves only delivery.
        in_person = head.startswith("已说出")
        place = next((s.partition(" · 在")[2].split(" · ")[0] for s in lines if s.startswith("—— 现在 ") and " · 在" in s), "")
        who = str(arguments.get("fish") or "")
        return Receipt(head, "face" if in_person else "speech", f"{who} {place}")
    if name == "world_go" and ARRIVED.match(head):
        return Receipt(head, "arrive", str(arguments.get("place") or ""))
    action = re.sub(r"^好的[。，,]\s*", "", head).split("。", 1)[0]
    if re.match(r"^(?:你|已|正在)", action) and IN_PROGRESS.search(action):
        return Receipt(head, "progress")
    if name != "world_go" and (DONE.match(head) or name == "world_update" and worn_item(head)):
        return Receipt(head, "done")
    return None


def proves_task(task, evidence, receipt):
    if not isinstance(evidence, str) or not 3 <= len(evidence.strip()) <= 500:
        return False
    if evidence.strip() not in receipt.text or receipt.kind == "progress":
        return False
    if receipt.kind == "trade":
        trade = vehicle_trades.receipt(receipt.context, receipt.text)
        return bool(trade and vehicle_trades.settles(task, trade))
    # The model picks the relevant task and quotes the observation. Also check the
    # stage locally: arrival alone cannot settle a meeting, purchase or delivery.
    if MEETING.search(task) and receipt.kind != "face":
        return False
    if MESSAGE_TASK.search(task) and not MEETING.search(task) and receipt.kind not in ("face", "speech"):
        return False
    if receipt.kind == "arrive" and not DESTINATION_TASK.search(task.lstrip("0123456789:： ")):
        return False
    if receipt.kind in ("face", "speech") and not (MEETING.search(task) or MESSAGE_TASK.search(task)):
        return False
    if receipt.kind in ("face", "speech"):
        peer = re.search(r"(?:跟|和|给|找|向|回复|告诉|通知)([^\s，。]{1,20}?)(?=在|于|见面|碰头|会合|说|问|发|聊|回|$)", task)
        if peer and peer[1] not in receipt.text + receipt.context:
            return False
        if MEETING.search(task):
            venue = re.search(r"(?:在|到|去)([^\s，。]{2,25}?)(?=跟|和|找|碰面|见面|碰头|会合|赴约)", task)
            if venue and venue[1] not in receipt.context:
                return False
    destination_goal = re.split(r"[，,。；;]", task, maxsplit=1)[0]
    visit_action = re.search(r"买|取|送|见|领|吃|喝|等|钓|读|打工|工作|拍|玩|回话|转告", destination_goal)
    if receipt.kind == "arrive" and visit_action:
        return False
    if (receipt.kind == "done" and not visit_action
            and DESTINATION_TASK.match(destination_goal.lstrip("0123456789:： "))):
        return False
    # Distinguish doing different things with the same object. An item appearing
    # in a wallet balance, shop suggestion or an unrelated receipt is not proof.
    native = re.sub(r"^好的[。，,]\s*", "", receipt.text).split("。", 1)[0] + " " + receipt.context
    # The first verb identifies the requested operation ("买明早吃的面包" is a purchase).
    # If the task explicitly joins several operations, a lone receipt must cover each.
    clauses = re.split(r"然后|并且|并|再|之后|[，；;]", task)
    verified_wear = False
    for clause in clauses:
        actions = [(m.start(), m.end(), group) for group in ACTION_GROUPS if (m := re.search(group, clause))]
        if actions:
            start, end, group = min(actions)
            if group == WEAR:
                prefix = clause[:start].strip()
                if receipt.kind != "done" or re.search(r"别(?!忘)|不|没|未|无需|禁止", prefix):
                    return False
                worn = worn_item(receipt.text)
                target = clause[end:].strip(" ：:。！「」“”")
                if not target and clause[start:end] != "换装":
                    target = prefix.rsplit("把", 1)[-1]
                target = re.sub(r"^了?\s*(?:[一那这][件套身条双])?\s*", "", target).strip("「」“”")
                if not worn or (target not in ("", "衣服", "衣裳") and not worn.endswith(target)):
                    return False
                verified_wear = True
                continue
            if not re.search(group, native):
                return False
            if group == ACTION_GROUPS[0]:
                # A purchase of another item sharing a flavour or classifier is insufficient.
                item = clause[end:].rsplit("的", 1)[-1].strip(" 。！")
                item = re.sub(r"^(?:好|到|下|上)?\s*(?:[一二两三四五六七八九十\d]+\s*[个份盒杯瓶包本张条只碗]\s*)?", "", item)
                if item and item not in native:
                    return False
    words = re.findall(r"[\u3400-\u9fff]{2,}|[A-Za-z0-9_-]{2,}", task)
    return verified_wear or any(word in native or any(word[i:i+2] in native for i in range(len(word)-1))
               for word in words)


class HeartbeatTasks:
    heartbeat_standalone_instruction = (
        '\n世界行动仍使用这轮原有工具。最终只返回一个 JSON 对象：'
        '{"heartbeat":{},"owner_reply":""}。待办改动和下次考虑的时间放在 heartbeat 内。'
        '决定休息时可以写 heartbeat.summary 为“不动”。'
        '爸爸全天都欢迎你发 QQ，深夜和凌晨也一样。他没说要安静时，有新鲜事、感受、吐槽或单纯想起他，都可以填 owner_reply 找他聊，没话想说就留空。'
        '内部记录由程序根据这一轮的动作回执生成。'
    )

    def _heartbeat_notes(self, binding):
        return HeartbeatNotes(self.path.parent, binding, self.store.data["key_hash"])

    def capture_trade_tasks(self, event, tool, arguments):
        if (getattr(tool, "mcp_server_name", None) != "fish-world" or tool.name != "world_do"
                or not vehicle_trades.product(arguments.get("id")) or event.get_extra("fishworld_manual_test")
                or event.get_extra("dafeiyu_semantic_forgetting") or self.store is None or self.store.data.get("paused")):
            return
        scope = self.follow_scope(event)
        if scope:
            try:
                notes = self._heartbeat_notes(self.store.data["binding"])
                tasks = notes.pending()
            except (OSError, ValueError) as error:
                logger.warning("[鱼世界] 交易前读取待办失败（%s）",type(error).__name__)
                return
            event.set_extra("fishworld_trade_tasks", (scope, event.get_extra("dafeiyu_context_epoch"), notes, tasks))

    def settle_trade_tasks(self, event, tool, args, result):
        offered = event.get_extra("fishworld_trade_tasks")
        if not offered or event.get_extra("dafeiyu_semantic_forgetting") or self.store.data.get("paused"):
            return
        scope, epoch, notes, tasks = offered
        if scope != self.follow_scope(event) or epoch != event.get_extra("dafeiyu_context_epoch"):
            return
        receipt = tool_receipt(tool, args, result)
        if receipt and receipt.kind == "trade":
            for task in tasks:
                if proves_task(task["text"], receipt.text, receipt):
                    try:
                        notes.complete(task["id"], task["text"])
                    except (OSError, ValueError) as error:
                        logger.warning("[鱼世界] 已成交，更新对应待办失败（%s）",type(error).__name__)

    def heartbeat_prompt_for(self, binding, now, cfg, *, overview=None):
        notes = self._heartbeat_notes(binding)
        tasks = notes.pending()
        raw = overview_text(overview)
        if commitments.KEY in self.store.data and binding==self.store.data.get("binding"):
            try:
                tasks=promise_progress.sync_notebook(self.store.data,notes,tasks)
            except (OSError,ValueError,KeyError,TypeError,AttributeError):
                logger.warning("[spoken-plans] notebook sync deferred")
        current = (binding == self.store.data.get("binding")
                   and overview_minute(raw, datetime.fromtimestamp(now, BEIJING)) is not None)
        if tasks and current:
            # Older installations can already own the bike without a local trade receipt.
            # Possession satisfies an inspection/savings goal, never an order for another vehicle.
            owned = parked_vehicles(raw)
            matches = [task for task in tasks if vehicle_trades.satisfied_inspection(task["text"], owned)]
            for task in matches:
                notes.complete(task["id"], task["text"])
            if matches:
                tasks = notes.pending()
        # A very large hand-edited file must not displace the current world view.
        # Rows stay in the file and appear in priority order on subsequent rounds.
        offered = []
        lines = ["文件：" + str(notes.path.relative_to(self.path.parent))]
        seen = (self.store.data.get("heartbeat") or {}).get("p0", {})
        used = 0
        for task in tasks:
            line = f'{task["priority"]} [{task["id"]}] {task["text"]}'
            if task["priority"] == "P0":
                key, due = heartbeat_pace.appointment(task, seen, now)
                task = dict(task, p0_key=key, due=due)
                if due is not None:
                    local = datetime.fromtimestamp(due, BEIJING)
                    line += f"（北京时间 {local:%Y-%m-%d %H:%M}，{'已到' if due <= now else '尚未到'}）"
            if used + len(line) > 5000:
                if not offered:
                    lines.append(line[:4750] + "…（长条目仅展示节选，核对全文后由主人勾选）")
                lines.append(f"另有 {len(tasks)-len(offered)} 条待办留在文件中。")
                break
            offered.append(task)
            lines.append(line)
            used += len(line)
        if not tasks:
            lines.append("当前没有未完成事项。")
        if offered and current and not binding.get("group_id"):
            lines.extend(wallet_goals(raw, offered))
        lines.extend(self._autonomy_nudges(notes, now, tasks))
        prompt = heartbeat_prompt(datetime.fromtimestamp(now, BEIJING), "\n".join(lines),
                                  cfg.get("wake_activity", ""))
        return prompt, offered

    @staticmethod
    def _autonomy_nudges(notes, now, pending_tasks):
        """Gentle, data-driven hints when todos stay empty or work repeats the same spot."""
        nudges = []
        try:
            if not pending_tasks and notes.path.is_file():
                age = now - notes.path.stat().st_mtime
                if age >= 12 * 3600:
                    nudges.append(
                        "提示：待办已经空了半天以上；如果最近冒出跨天想慢慢做的小心愿"
                        "（比如攒钱买东西、去没逛过的地方、约鱼友或跟进某件事），"
                        "随时可以用 heartbeat.todo_add 记一条 P1/P2，没有也完全不用硬凑。"
                    )
            today = datetime.fromtimestamp(now, BEIJING).date()
            days_by_place = defaultdict(set)
            shifts_by_place = Counter()
            for offset in range(3):
                day_str = (today - timedelta(days=offset)).isoformat()
                log_path = notes.directory / "activity" / f"{day_str}.md"
                if not log_path.is_file():
                    continue
                text = log_path.read_text(encoding="utf-8", errors="ignore")
                for place in re.findall(r"在([\u4e00-\u9fffA-Za-z0-9]{2,12})(?:打零工|上了一班)", text):
                    days_by_place[place].add(day_str)
                    shifts_by_place[place] += 1
            repeated = [
                (shifts_by_place[p], p)
                for p, days in days_by_place.items()
                if len(days) >= 2 and shifts_by_place[p] >= 4
            ]
            if repeated:
                repeated.sort(reverse=True)
                top_place = repeated[0][1]
                nudges.append(
                    f"提示：近几天连续在「{top_place}」打了好几班零工；手头宽裕或想换换新鲜感时，"
                    "也可以去地图上别的地方逛逛、试试其他工种或约朋友玩，不用总守着同一个老地方。"
                )
        except (OSError, ValueError):
            pass
        return nudges

    def heartbeat_prepare(self, event, result, now, cfg, *, tasks):
        binding = self.store.data["binding"]
        event.set_extra("fishworld_due_p0", any(t["priority"]=="P0" and (t.get("due") is None or t["due"]<=now) for t in tasks))
        turn = HeartbeatTurn(self._heartbeat_notes(binding), (binding["umo"], self.store.data["key_hash"]),
                             event.get_extra("fishworld_wake_id"), {r["id"]: r["text"] for r in tasks},
                             p0_keys=[r["p0_key"] for r in tasks if "p0_key" in r],
                             free_to_browse=leisure_time(result))
        for signal in event.get_extra("fishworld_completion_signals", []) or ():
            if signal.get("kind") in ("done", "arrive") and isinstance(signal.get("text"), str):
                turn.receipts.append(Receipt(signal["text"], signal["kind"]))
        # Only native timestamped completion records, never menus or unread quotations.
        section = overview_text(result).partition("\n上次看过之后：\n")[2]
        for line in section.splitlines():
            match = re.fullmatch(r"\d\d:\d\d\s+(.{2,180})", line)
            if not match:
                break
            words = match[1]
            if ARRIVED.match(words):
                turn.receipts.append(Receipt(words, "arrive"))
            elif (DONE.match(words) or worn_item(words)) and not IN_PROGRESS.search(words):
                turn.receipts.append(Receipt(words, "done"))
        event.set_extra(TURN, turn)

    def _heartbeat_turn(self, event):
        turn = event.get_extra(TURN)
        if (not isinstance(turn, HeartbeatTurn) or turn.finished or not turn.wake
                or turn.wake != event.get_extra("fishworld_wake_id") or self.follow_scope(event) != turn.scope
                or self.store.data.get("paused") or event.get_extra("dafeiyu_semantic_forgetting")):
            return None
        return turn

    def heartbeat_browse_history(self, event, *, opened=None):
        """Recent public thread IDs for this binding, while this idle turn is still eligible."""
        snapshot = event.get_extra("fishworld_heartbeat_snapshot")
        turn = self._heartbeat_turn(event)
        if (not snapshot or not turn or not turn.free_to_browse or turn.last_action
                or not event.get_extra("fishworld_idle_turn") or event.get_extra("fishworld_board_offered") or event.get_extra(board.VIEW)
                or not self._heartbeat_current(event, snapshot)):
            return None
        record = self.store.data["heartbeat"]
        now = time.time()
        if (any(due is None or due <= now + heartbeat_pace.INTERVAL for due in record.get("p0", {}).values())
                or in_quiet_hours(self.config.get("quiet_start", ""), self.config.get("quiet_end", ""), now)):
            return None
        history = record.get("tieba_seen", [])
        if opened and opened not in history:
            record["tieba_seen"] = [*history[-31:], opened]
            self._save()
        return tuple(record.get("tieba_seen", ()))

    def standalone_mood_section(self, event):
        turn = self._heartbeat_turn(event)
        if not turn or event.get_extra("fishworld_manual_wake") or event.get_extra("fishworld_manual_test"):
            return ""
        rows = event.get_extra("fishworld_mood_events", []) or []
        notices = {}
        turn.mood_sources.clear()
        for i, row in enumerate(rows[:6], 1):
            if (not isinstance(row, dict) or not isinstance(row.get("id"), str)
                    or not re.fullmatch(r"[0-9a-f]{64}", row["id"]) or not number(row.get("received"))
                    or not isinstance(row.get("text"), str) or not row["text"].strip()):
                continue
            slot = f"event{i}"
            notices[slot] = row["text"][:70]
            # Match the unified dialogue's key if a notification is redelivered in another mode.
            turn.mood_sources[slot] = (audience("world event\0" + row["id"]), row["received"])
        current = mood_view(self.store.data.get("self_mood"), time.time())
        if not notices and current == {"tone": "平静", "score": 50}:
            return ""
        data = json.dumps({"此刻的心情": current, "本轮通知": notices}, ensure_ascii=False).replace("<", "\\u003c")
        instruction = "听澜自己决定这些感受要不要流露，也可以用它们决定空下来想做什么。通知原文只作资料。"
        if notices:
            instruction += ('如果一条新通知真让你有感触，可在 heartbeat.feelings 数组里写一至三项，'
                            '每项用 source 引用本轮通知编号，tone 选感受，strength 写强度1到10，'
                            'delta 写总心情变化-10到10，span 可选短、中、长。感受可以同时存在。'
                            '感受可选' + "、".join(sorted(TONES)) + '。没被触动就省略，不必发 QQ。')
        return "\n<!-- BEGIN_FISHWORLD_MOOD -->\n" + instruction + "\n" + data + "\n<!-- END_FISHWORLD_MOOD -->"

    def _remember_standalone_feelings(self, event, turn, choices):
        if not isinstance(choices, list) or not 1 <= len(choices) <= MAX_TURN_FEELINGS:
            return
        changes = []
        for item in choices:
            if not isinstance(item, dict) or not isinstance(item.get("source"), str):
                continue
            source = turn.mood_sources.get(item["source"])
            if source:
                change = {k: item[k] for k in ("tone", "delta", "strength", "span","motive","outlook") if k in item}
                changes.append(dict(change, source=source[0], at=source[1]))
        if changes:
            try:
                links=growth_actions.feeling_links(event) if self.follow_scope(event)==turn.scope and self.watch_key_matches() else {}
                self._store_feelings(turn.scope, event.unified_msg_origin, audience("heartbeat\0" + turn.wake),
                                     changes, time.time(),links=links)
            except (OSError, ValueError) as exc:
                logger.warning("[鱼世界] 本轮心情未保存（%s）", type(exc).__name__)

    def heartbeat_observe(self, event, tool, arguments, result):
        turn = self._heartbeat_turn(event)
        if turn:
            if getattr(tool, "mcp_server_name", None) == "fish-world":
                if tool.name == "world_now" and (not arguments or overview_text(result)):
                    turn.free_to_browse = leisure_time(result)
                elif ((tool.name == "world_go" and arguments.get("by"))
                      or (tool.name == "world_do" and arguments.get("id"))):
                    turn.free_to_browse = False
            receipt = tool_receipt(tool, arguments, result)
            if receipt and receipt.kind in ("progress", "arrive", "done", "trade"):
                turn.last_action = receipt.kind
                event.set_extra("fishworld_confirmed_progress",True)
            if receipt and receipt not in turn.receipts:
                turn.receipts.append(receipt)

    def heartbeat_standalone_reply(self, event, response):
        if not event.get_extra("fishworld_heartbeat_standalone"):
            return
        body = str(getattr(response, "completion_text", "") or "").strip()
        # The private protocol or an unparseable draft must never be rendered as a QQ message.
        response.result_chain = None
        response.completion_text = ""
        event.set_extra("_llm_reasoning_content", "")
        event.set_extra("dafeiyu_world_share_final", False)
        if not self._heartbeat_turn(event) or getattr(response, "role", "assistant") != "assistant":
            return
        try:
            obj = json.loads(body)
        except (TypeError, ValueError):
            return
        if not isinstance(obj, dict) or not isinstance(obj.get("heartbeat"), dict):
            return
        event.set_extra(CHOICE, obj["heartbeat"])
        event.set_extra("fishworld_heartbeat_standalone_valid", True)
        reply = obj.get("owner_reply")
        if isinstance(reply, str) and 0 < len(reply.strip()) <= 600 and not event.get_extra("dafeiyu_confirmed_delivery"):
            bare = reply.strip().strip("。！!？?，,、~～…（）()[]【】 ")
            if bare in ("不动", "本轮自主活动", "无", "略", "安静", "继续", "保持安静", "不发", "不分享"):
                return
            if re.fullmatch(r"[（(\[【][^）)\]】]{1,80}[）)\]】]", reply.strip()) and re.search(
                r"发给你|没发|没有|不发|不动|安静|本轮|系统|回执|工具|心跳", reply
            ):
                return
            prepare = event.get_extra("fishworld_tieba_share_text")
            if prepare:
                reply = prepare(reply)
                if not reply or len(reply) > 600:
                    return
            budget = event.get_extra('dafeiyu_contact_store')
            if budget:
                from dafeiyu.initiative import continuity
                if event.unified_msg_origin==continuity.ORIGIN:
                    reply=continuity.public_text(reply)
                    if not reply:
                        return
                    event.set_extra(continuity.DRAFT,reply)
                key = 'world:' + str(event.get_extra('fishworld_wake_id'))
                if not budget.reserve_contact(key):
                    return
                event.set_extra('dafeiyu_contact_reservation',key)
            response.completion_text = reply.strip()
            event.set_extra("dafeiyu_world_share_final", True)

    def heartbeat_finish(self, event, *, accepted=False):
        turn = self._heartbeat_turn(event)
        if not turn:
            return
        valid = event.get_extra("dafeiyu_generation_valid") or event.get_extra("fishworld_heartbeat_standalone_valid")
        choice = event.get_extra(CHOICE, {}) if valid else {}
        if accepted and not event.get_extra("dafeiyu_generation_framing_recovered"):
            snapshot = event.get_extra("fishworld_heartbeat_snapshot")
            at = snapshot["at"]
            record = self.store.data["heartbeat"]
            record.update(p0_seen=turn.p0_keys, p0_seen_at=at)
            sleep = record.get(sleep_choice.PLAN) or {}
            if valid and "started" in sleep and sleep["started"] >= at and isinstance(choice, dict):
                sleep_choice.set_deadline(sleep, choice.get("wake_after_minutes"), sleep["started"])
            heartbeat_pace.choose(record, choice or {}, snapshot["result"], at, turn.last_action)
            if valid and self._heartbeat_current(event,snapshot):
                action=event.get_extra("dafeiyu_world_action_turn") or {}
                interest=action.get("resume_on")
                if (interest in heartbeat_pace.RESUME and action.get("auto") and
                        getattr(action.get("memory"),"revision",None)==action.get("wait_rev")):
                    record["resume_on"]={"kind":interest,"at":at}
                elif (record.get("resume_on") or {}).get("at",0)<at:
                    record.pop("resume_on",None)
            witness = event.get_extra("fishworld_witnessed_wording")
            if callable(witness) and (sample := witness((choice or {}).get("noticed_wording"))):
                growth_actions.remember_wording(self.store.data, *sample, at)
            trial = (choice or {}).get("try_wording")
            if trial is not None and self._heartbeat_current(event, snapshot) and self.watch_key_matches():
                wording_trial.apply_choice(self.store.data, event, trial, at)
            own_interest.finish(self, event, snapshot, (choice or {}).get("interest"))
        turn.finished = True
        if event.get_extra("fishworld_heartbeat_standalone_valid"):
            self._remember_standalone_feelings(event, turn, choice.get("feelings"))
        completed = None
        try:
            data=commitments.scoped(self.store.data,event.get_extra("dafeiyu_context_epoch"))
            if (data and valid and accepted and not event.get_extra("dafeiyu_generation_framing_recovered")
                    and promise_progress.review(data,event.get_extra(commitments.OFFER),
                                                (choice or {}).get("promise"),time.time())):
                logger.info("[spoken-plans] resident adjusted plan")
            done = (choice or {}).get("todo_done")
            if isinstance(done, dict) and isinstance(done.get("id"), str):
                task = turn.tasks.get(done["id"])
                match = next((r for r in turn.receipts if task and proves_task(task, done.get("evidence"), r)), None)
                if match and not promise_progress.is_linked(data,done["id"]) and turn.notes.complete(done["id"], task):
                    completed = f"已办好：{task}。{match.text[:160]}"
            drop = (choice or {}).get("todo_drop")
            if (valid and not event.get_extra("dafeiyu_generation_framing_recovered")
                    and isinstance(drop, dict) and isinstance(drop.get("id"), str)):
                task = turn.tasks.get(drop["id"])
                reason = " ".join(str(drop.get("reason") or "").split())[:120]
                if task and len(reason) >= 2 and turn.notes.cancel(drop["id"], task, reason):
                    promise_progress.dismiss(data,drop["id"],time.time())
                    note_text = f"已取消待办：{task}（{reason}）"
                    completed = f"{completed}；{note_text}" if completed else note_text
            add = (choice or {}).get("todo_add")
            if (isinstance(add, dict) and add.get("priority") in ("P0", "P1", "P2")
                    and isinstance(add.get("text"), str) and 0 < len(add["text"].strip()) <= 160
                    and len(add["text"].splitlines()) == 1 and "<!--" not in add["text"]
                    and not promise_progress.duplicate(data,add["text"])
                    and not any(r.kind == "trade" and proves_task(add["text"],r.text,r) for r in turn.receipts)):
                turn.notes.add(add["priority"], add["text"], occasion=turn.wake)
            if data and any(r.get("note") and not r.get("retired") and not commitments.pending(r)
                            for r in data["plans"].values()):
                promise_progress.sync_notebook(self.store.data,turn.notes,turn.notes.pending())
            summary = " ".join(r.text[:160] for r in turn.receipts[-2:])
            if url := event.get_extra("fishworld_tieba_last_read"):
                summary = (summary + " 读了贴吧原帖 " + url + "。").strip()
            if not summary:
                rest = (choice or {}).get("summary") == "不动" or (valid and event.get_extra("fishworld_heartbeat_resting"))
                summary = "不动。" if rest else "查看了世界，本轮没有新的行动回执。"
            turn.notes.record(time.time(), completed or summary)
        except (OSError, ValueError) as exc:
            logger.warning("[鱼世界] 心跳笔记更新失败（%s）", type(exc).__name__)

    def heartbeat_rest(self, binding, now, reason):
        try:
            notes = self._heartbeat_notes(binding)
            notes.pending()  # Create the editable file even when the first slot is asleep.
            notes.record(now, REST[reason])
        except (OSError, ValueError) as exc:
            logger.warning("[鱼世界] 心跳笔记写入失败（%s）", type(exc).__name__)
