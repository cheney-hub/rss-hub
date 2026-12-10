#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读巡检：ai-radar.json 是否超过 2 小时没更新，只写 journal，不改任何产物。

为什么需要：hot_topics.main() 吞掉所有异常并恒返回 0（不让 timer 变失败单元），
降级路径又「有上期就一字节不碰」。于是持续性配置错 / 依赖错时，单元永远「成功」、
ai-radar.json 静默停在最后一期（页面 degraded 也是旧的 false），systemctl --failed
看不到任何异常。这条旁路巡检把「静默陈旧」变成 journal 里可查的一行。

只做 os.stat + json.load，不写产物、不接 Wants、不进门禁 —— 纯观测，恒返回 0。
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone

SGT = timezone(timedelta(hours=8))
STALE_HOURS = 2


def check(path, now=None):
    """返回 (status, msg)：fresh / stale / missing / bad，供测试与日志共用。"""
    end = now or datetime.now(SGT)
    try:
        st = os.stat(path)
    except OSError:
        return "missing", "ai-radar.json 不存在（冷启动或热点榜未跑）"
    age = (end - datetime.fromtimestamp(st.st_mtime, SGT)).total_seconds()
    if age > STALE_HOURS * 3600:
        return "stale", "ai-radar.json 已 %.1f 小时未更新" % (age / 3600.0)
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return "bad", "ai-radar.json 无法解析"
    if not isinstance(data, dict) or "all_topics" not in data:
        return "bad", "ai-radar.json 缺少 all_topics 字段"
    return "fresh", "热点榜新鲜（%.1f 小时前）" % (age / 3600.0)


def main():
    """只观测、恒返回 0：不让巡检单元本身变成失败项。"""
    path = os.environ.get("AI_RADAR_OUT", "/dev/shm/rss-hub/ai-radar.json")
    status, msg = check(path)
    print("[hot-freshness %s] %s" % (status, msg), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
