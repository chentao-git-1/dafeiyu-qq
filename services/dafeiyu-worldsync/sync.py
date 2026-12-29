#!/usr/bin/env python3
"""Manual status query for the existing resident connection. No second MCP client."""
import json
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo

STATE = Path("/root/workspace/napcat/astrbot/data/plugin_data/astrbot_plugin_fishworld/state.json")


def main():
    data = json.loads(STATE.read_bytes())
    heartbeat = data.get("heartbeat") or {}
    stamp = heartbeat.get("at")
    if not data.get("binding") or not isinstance(stamp, (int,float)):
        print("未取得当前居民的心跳状态")
        return 1
    print(json.dumps(dict(last_heartbeat=datetime.fromtimestamp(stamp,ZoneInfo("Asia/Shanghai")).isoformat(),
                          paused=bool(data.get("paused")), pending=len(data.get("pending",[])),
                          busy=bool(data.get("busy")))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
