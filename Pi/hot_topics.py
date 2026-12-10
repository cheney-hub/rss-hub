#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每小时生成「近期热点」榜（v1.28.0 新增入口，恒返回 0）。

数据流：feed.xml + 当日滚动池 → link 去重 → 24h 窗口 → 同稿聚类 →
n-gram 预筛 → AI 判同事件并命名 → 本地热度排序 → /dev/shm/rss-hub/ai-radar.json。
AI 两路全挂则退回关键词统计，mode 写实际执行模式，绝不白屏。
"""
import os
import sys
import tempfile
import time
from datetime import datetime

import ai_summary as AS
import hot_core as HC
import hot_render as HR


def _log(msg: str) -> None:
    """日志前缀标明是热点榜，排障时不会和旧 AI 页混淆。"""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    print("[hot-topics %s] %s" % (stamp, msg), flush=True)


def atomic_write(path: str, text: str) -> None:
    """同目录 mkstemp + os.replace；异常清理残骸，绝不留下半份 JSON。"""
    directory = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".ai-radar-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _degrade(out: str, window: str, config, reason: str) -> None:
    """有上一期就一字节不碰；从没有过才写空榜 payload。"""
    if os.path.exists(out):
        _log("兜底：保留上一期热点榜（%s）" % reason)
        return
    atomic_write(out, HR.render_json(HR.empty_payload(config, window, reason)))
    _log("兜底：写入空榜（%s）" % reason)


def _run() -> int:
    """正常路径：取数、聚类、排序、落盘；返回 0。"""
    config = HC.load_config()
    now = datetime.now(AS.SGT)
    window = AS.window_label(now, hours=config["window_hours"])
    items = HC.load_items(config["feed_xml"], config["accum_path"])
    recent = HC.recent_items(items, now, config["window_hours"])
    total_recent = len(recent)
    # 计算层截断：只取窗口内最新 1000 条送聚类。load_items 的 feed 与 accum
    # 都按「最新在前」并入（见 ai_digest._merge_accum），截前缀即取最新，
    # 不重排以保持既有热度并列语义。丢弃的是最早那批（半衰期 12h 后贡献 ≤25%）。
    # 存储层 ai-accum.json 不动，reader 全天缓存仍读完整历史。
    cap = config["input_cap"]
    recent = recent[:cap]
    _log("窗口 %s · 合并 %d 条 · 窗口内 %d 条 · 送聚类 %d 条（上限 %d）"
         % (window, len(items), total_recent, len(recent), cap))
    if total_recent > len(recent):
        _log("输入截断：窗口内 %d 条 → 送聚类 %d 条（丢弃最早 %d 条）"
             % (total_recent, len(recent), total_recent - len(recent)))
    if len(recent) < config["min_items"]:
        _degrade(config["out"], window, config,
                 "窗口内仅 %d 条（不足 %d）" % (len(recent), config["min_items"]))
        return 0

    clusterer = HC.get_clusterer(config)
    events = clusterer.group(recent, now)
    kept = [event for event in events
            if event["report_count"] >= config["min_reports"]]
    mode = getattr(clusterer, "mode", "keyword")
    reason = getattr(clusterer, "degraded_reason", "") if mode != "ai" else ""
    # 显式关掉 AI 是正常模式选择，不算降级；只有失败留下 reason 才是 degraded。
    payload = HR.build_payload(kept, config, window, mode, bool(reason), reason)
    atomic_write(config["out"], HR.render_json(payload))
    _log("已生成热点榜 -> %s（模式 %s / 事件 %d / 窗口 %s）"
         % (config["out"], mode, len(payload["all_topics"]), window))
    return 0


def main() -> int:
    """任何异常都吞掉并记日志，退出码恒 0，不让 timer 变成失败单元。"""
    try:
        return _run()
    except Exception as exc:
        _log("运行异常（%s: %s），保留上一期数据" % (type(exc).__name__, exc))
        return 0


if __name__ == "__main__":
    sys.exit(main())
