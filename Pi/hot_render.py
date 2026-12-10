#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""热点榜 payload 组装（v1.28.0）。

schema 冻结：radar_schema / mode / window_end_label / top_topics / all_topics /
degraded / degraded_reason。事件字段由 hot_core.make_event 产出，这里只做
截断、排序结果透传与 JSON 序列化，不重新计算热度。
产品版本不进 radar payload（架构决策 D9）：热点页版本由 docs/hot-topics.html
页脚承担，并受 gate_contracts.VERSION_DOCS 核对。
"""
import json
from typing import Any, Dict, List


def build_payload(events: List[Dict[str, Any]], config: Dict[str, Any],
                  window_label: str, mode: str, degraded: bool = False,
                  degraded_reason: str = "") -> Dict[str, Any]:
    """按 TOP_N 截断 all_topics，top_topics 取前 3；页面不重排。"""
    all_topics = list(events[:config["top_n"]])
    return {
        "radar_schema": "1.0",
        "mode": mode if mode in ("ai", "keyword") else "keyword",
        "window_end_label": window_label,
        "top_topics": all_topics[:3],
        "all_topics": all_topics,
        "degraded": bool(degraded),
        "degraded_reason": str(degraded_reason or ""),
    }


def empty_payload(config: Dict[str, Any], window_label: str,
                  reason: str) -> Dict[str, Any]:
    """首次空窗写空榜：自包含、degraded=true，页面不留白。"""
    return build_payload([], config, window_label, "keyword", True, reason)


def render_json(payload: Dict[str, Any]) -> str:
    """稳定可读的 UTF-8 JSON；尾随换行便于直接查看 tmpfs 产物。"""
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
