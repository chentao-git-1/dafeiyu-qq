"""Receipt checks and persistent, bounded suppression for the host monitors."""
from __future__ import annotations

import json
import urllib.error
import urllib.request


def qq_result(request, timeout):
    """Only a successful OneBot result with a concrete message ID confirms delivery."""
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                return "unknown"
            result = json.loads(response.read(65536))
    except urllib.error.HTTPError as error:
        return "limited" if error.code == 429 else "failed" if 400 <= error.code < 500 and error.code != 408 else "unknown"
    except (OSError, ValueError, TypeError):
        return "unknown"
    if not isinstance(result, dict):
        return "unknown"
    code, status, data = result.get("retcode"), result.get("status"), result.get("data")
    if code in (429, "429"):
        return "limited"
    if status == "failed":
        return "failed"
    if status != "ok" or type(code) is not int or code != 0 or not isinstance(data, dict):
        return "unknown"
    mid = data.get("message_id")
    if type(mid) not in (str, int):
        return "unknown"
    digits = str(mid).removeprefix("-")
    return "sent" if digits.isascii() and digits.isdigit() and digits.strip("0") else "unknown"


def wx_result(result):
    if not isinstance(result, dict):
        return "unknown"
    if result.get("success") is True:
        return "sent"
    error = str(result.get("error", "")).lower()
    if any(x in error for x in ("rate limit", "rate_limit", "too many requests", "限流", "429")):
        return "limited"
    if "no weixin accounts" in error:
        return "failed"
    return "unknown"


def ready(row, now, repeat=None):
    if row.get("status") in ("pending", "unknown"):
        return False
    if row.get("status") == "sent":
        return repeat is not None and now - row.get("last_sent_at", now) >= repeat
    return now >= row.get("retry_after", 0)


def reserve(row, now):
    # A crash between dispatch and readback must not turn into a second send.
    row.update(status="pending", last_attempt_at=now)


def record(row, outcome, now, min_delay=300):
    row["status"] = outcome
    if outcome == "sent":
        row.update(last_sent_at=now, failures=0)
        row.pop("retry_after", None)
    elif outcome in ("failed", "limited"):
        failures = min(5, int(row.get("failures", 0)) + 1)
        delay = max(1800 if outcome == "limited" else 0, min_delay)
        row.update(failures=failures, retry_after=now + min(14400, delay * 2 ** (failures - 1)))


def notify_once(state, key, text, now, send, persist, *, repeat=None):
    row = state.setdefault("notifications", {}).setdefault(key, {})
    if not ready(row, now, repeat):
        return False
    reserve(row, now)
    persist(state)
    try:
        outcome = send(text)
    except Exception:
        outcome = "unknown"
    record(row, outcome, now)
    persist(state)
    return outcome == "sent"


def check_health(state, problems, now, threshold, send, persist, log):
    notices = state.setdefault("notifications", {})
    if problems:
        state["failures"] = int(state.get("failures", 0)) + 1
        count = state["failures"]
        if count in (1, threshold) or count % 12 == 0:
            log(f"健康检查连续失败 {count} 次")
        if count < threshold or state.get("alerting"):
            return
        state["incident"] = True
        notices.pop("recovery", None)
        # OneBot itself is down. Preserve the incident for the first healthy poll.
        if any(p.startswith("OneBot ") for p in problems):
            return
        text = "【大肥鱼监控】健康检查连续失败。\n" + "\n".join(problems)
        if notify_once(state, "health", text, now, send, persist):
            state["alerting"] = True
        return
    state["failures"] = 0
    if state.get("incident") or state.get("alerting"):
        state.update(incident=False, alerting=False, recovery_pending=True)
        notices.pop("health", None)
    if state.get("recovery_pending"):
        ok = notify_once(state, "recovery", "【大肥鱼监控】此前检查异常，目前已恢复正常。",
                         now, send, persist)
        if ok or notices["recovery"]["status"] in ("pending", "unknown", "sent"):
            state["recovery_pending"] = False
            log("恢复通知已确认" if ok else "恢复通知未确认，不重复发送")


def wx_available(state, now):
    return now >= state.get("wx_channel", {}).get("retry_after", 0)


def wx_record(state, outcome, now):
    channel = state.setdefault("wx_channel", {})
    if outcome == "sent":
        channel.clear()
    elif outcome == "limited":
        record(channel, outcome, now)


def wx_health(state, key, title, detail, now, send, persist, log, repeat, grace=30):
    """Debounce short restarts. Unstable diagnostic strings do not start new incidents."""
    alerts = state.setdefault("health_alerts", {})
    old = alerts.get(key, {})
    if "first_bad" not in old:
        row = {"first_bad": now, "status": "observing"}
        if old.get("success") and old.get("last_sent_at"):
            row.update(status="sent", last_sent_at=float(old["last_sent_at"]))
        alerts[key] = row
    row = alerts[key]
    if now - row["first_bad"] < grace or not wx_available(state, now) or not ready(row, now, repeat):
        return
    reserve(row, now)
    persist(state)
    try:
        success, result, _ = send(title, detail)
        outcome = wx_result(result)
        if success is not True and outcome == "sent":
            outcome = "unknown"
    except Exception:
        outcome = "unknown"
    record(row, outcome, now, min_delay=600)
    wx_record(state, outcome, now)
    row["success"] = outcome == "sent"
    persist(state)
    log("微信健康通知 %s %s", key, outcome)
