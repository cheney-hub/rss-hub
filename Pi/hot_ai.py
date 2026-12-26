#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""热点榜的事件归并与通道路由（v1.34.0）。

三条路：匿名 Pollinations（主）→ 可选智谱（备，按 ai_summary 免费模型链逐路尝试）
→ Kilo 匿名网关（备，显式 JSON 模式）。整批失败由 hot_core.AICluster 退回
KeywordCluster，绝不白屏、绝不重试风暴。
本模块不读任何按天计次的一次性门闩——热点榜每小时跑，那种门闩会吃掉当天名额。
"""
import json
import re
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import ai_kilo as KILO
import ai_summary as AS

RADAR_SYSTEM = (
    "你是新闻事件归并器。只依据给出的标题判断哪些编号属于同一事件，"
    "输出严格 JSON；不要编造标题以外的任何事实、数字或因果。"
)
_PROMPT_TAIL = (
    "\n\n输出格式：{\"groups\":[{\"event\":\"事件名\",\"indices\":[编号,...]}]}；"
    "indices 必须来自上面的编号；不同事件不要合并；"
    "没有可合并的就输出 {\"groups\":[]}。"
)


def _log(msg: str) -> None:
    """日志前缀标明是热点榜，排障时不会和旧 AI 页混淆。"""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    print("[hot-topics %s] %s" % (stamp, msg), flush=True)


def build_prompt(numbered_samples: Sequence[Tuple[int, str]]) -> str:
    """Classic 匿名只发一条 user 消息，规则写在 user prompt 开头。"""
    lines = ["%d: %s" % (index, title) for index, title in numbered_samples]
    return (RADAR_SYSTEM + "\n\n候选簇（编号:标题）：\n"
            + "\n".join(lines) + _PROMPT_TAIL)


def parse_radar_json(text: str, max_index: int) -> Optional[List[Dict[str, Any]]]:
    """解析严格 JSON；任何越界 / 非整数 / 重复索引丢整组，全部无效返回 None。"""
    if not isinstance(text, str) or not text.strip():
        return None
    raw = text.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("groups"), list):
        return None
    groups: List[Dict[str, Any]] = []
    for row in data["groups"]:
        parsed = _parse_group(row, max_index)
        if parsed is not None:
            groups.append(parsed)
    # 合法空结果 `{"groups":[]}` 表示没有可归并事件，不能当成解析失败；
    # 但非空输入里所有组都非法时仍返回 None，避免把坏模型记成成功。
    return groups if groups or not data["groups"] else None


def _parse_group(row: Any, max_index: int) -> Optional[Dict[str, Any]]:
    """单组校验：event 非空截 40 字；indices 是 1-based 正整数且不重复。"""
    if not isinstance(row, dict):
        return None
    event = row.get("event")
    if not isinstance(event, str) or not event.strip():
        return None
    indices = row.get("indices")
    if not isinstance(indices, list) or not indices:
        return None
    good: List[int] = []
    for idx in indices:
        if isinstance(idx, bool) or not isinstance(idx, int):
            return None
        if idx < 1 or idx > max_index or idx in good:
            return None
        good.append(idx)
    return {"event": event.strip()[:40], "indices": good}


def _primary(prompt: str) -> str:
    """主路：匿名 Classic；模型与端点走 ai_summary 的统一目标（注册可热替换）。"""
    base, key, model, path, _ = AS._pollinations_target()
    return AS.call_text_openai(
        base, key, model, RADAR_SYSTEM, prompt,
        max_tokens=AS._POLLINATIONS_MAX_TOKENS,
        temperature=AS._POLLINATIONS_TEMPERATURE,
        include_system=False, timeout=AS._POLLINATIONS_TIMEOUT, path=path)


def _backup(prompt: str, key: str, model: Optional[str] = None) -> str:
    """备路：仅 key 非空时调用；与 ai_summary / m_filter 的智谱口径保持一致。
    显式关思考模式（免得 token 全烧在推理上）+ stream=False（要求是完整 JSON，
    流式返回会让 call_text_openai 的一次性 json 解析失败，白降级到关键词榜）。
    model 默认取 ai_summary 的首选免费模型；调用方按顺序换模型时显式传入。"""
    return AS.call_text_openai(
        AS.ZHIPU_ENDPOINT, key, model or AS.ZHIPU_MODEL, RADAR_SYSTEM, prompt,
        max_tokens=AS._ZHIPU_MAX_TOKENS,
        extra_body={"thinking": {"type": "disabled"}, "stream": False})


def _zhipu_radar(prompt: str, key: str, max_index: int
                 ) -> Tuple[Optional[str], List[str]]:
    """智谱备路：按 ai_summary 的免费模型链逐路尝试，返回 (正文, 失败原因列表)。"""
    failures: List[str] = []
    for model in AS._zhipu_models():
        started = time.monotonic()
        try:
            text = _backup(prompt, key, model)
            latency = int((time.monotonic() - started) * 1000)
            if text and text.strip() and parse_radar_json(
                    text, max_index) is not None:
                AS.record_model_result("zhipu", model, True, latency_ms=latency)
                return text, failures
            why = "JSON 无效" if text and text.strip() else "空正文"
            failures.append("%s: %s" % (model, why))
            AS.record_model_result("zhipu", model, False, reason=why,
                                   latency_ms=latency)
        except Exception as exc:
            latency = int((time.monotonic() - started) * 1000)
            failures.append("%s: %s: %s" % (model, type(exc).__name__, exc))
            AS.record_model_result("zhipu", model, False, reason=str(exc),
                                   latency_ms=latency)
        _log("智谱免费模型 %s 不可用，换下一个" % model)
    return None, failures


def _kilo_radar(prompt: str, max_index: int) -> Tuple[Optional[str], str]:
    """Kilo 匿名备路：显式 JSON 模式且必须过 parse_radar_json 同门槛。"""
    if not KILO.kilo_enabled():
        return None, ""
    _, _, model = KILO.kilo_target()
    started = time.monotonic()
    try:
        text, model = KILO.call_kilo_json(prompt, RADAR_SYSTEM)
        latency = int((time.monotonic() - started) * 1000)
        if text and text.strip() and parse_radar_json(text, max_index) is not None:
            AS.record_model_result("kilo", model, True, latency_ms=latency)
            return text, ""
        why = "JSON 无效" if text and text.strip() else "空正文"
        AS.record_model_result("kilo", model, False, reason=why,
                               latency_ms=latency)
        return None, "Kilo: %s" % why
    except Exception as exc:
        latency = int((time.monotonic() - started) * 1000)
        AS.record_model_result("kilo", model, False, reason=str(exc),
                               latency_ms=latency)
        return None, "Kilo: %s: %s" % (type(exc).__name__, exc)


def call_radar_ai(numbered_samples: Sequence[Tuple[int, str]],
                  config: Dict[str, Any]) -> Tuple[Optional[str], str]:
    """三路依序尝试，返回 (正文, 失败原因)；正文成功时原因空串。"""
    prompt = build_prompt(numbered_samples)
    max_index = len(numbered_samples)
    primary_model = AS._pollinations_target()[2]
    started = time.monotonic()
    try:
        text = _primary(prompt)
        latency = int((time.monotonic() - started) * 1000)
        # 主路与备路必须同一套 JSON 门槛：非空散文/HTML/截断 JSON 不能记成功，
        # 否则绕过备用模型还会污染周更注册表（把坏模型评成可用）。
        if (text and text.strip()
                and parse_radar_json(text, max_index) is not None):
            AS.record_model_result("pollinations", primary_model, True,
                                   latency_ms=latency)
            return text, ""
        primary_error = "JSON 无效" if text and text.strip() else "返回空正文"
        AS.record_model_result("pollinations", primary_model, False,
                               reason=primary_error, latency_ms=latency)
    except Exception as exc:
        primary_error = "%s: %s" % (type(exc).__name__, exc)
        AS.record_model_result("pollinations", primary_model, False,
                               reason=primary_error)
    _log("匿名通道失败（%s），尝试备用通道" % primary_error)
    failures = ["匿名通道失败（%s）" % primary_error]
    key = str(config.get("zhipu_key") or "")
    if key:
        text, zhipu_failures = _zhipu_radar(prompt, key, max_index)
        if text:
            return text, ""
        failures.extend(zhipu_failures)
    else:
        _log("缺少 zhipu_key，跳过智谱备用通道")
    # Kilo 匿名备路无需 key，不带任何鉴权头；关闭时静默跳过、不记失败统计。
    text, kilo_error = _kilo_radar(prompt, max_index)
    if text:
        return text, ""
    if kilo_error:
        failures.append(kilo_error)
    return None, "备用通道也失败（%s）" % "; ".join(failures)


def merge_clusters(numbered_samples: Sequence[Tuple[int, str]],
                   config: Dict[str, Any]) -> Tuple[Optional[List[Dict[str, Any]]], str]:
    """一次调用判全部候选簇；JSON 无效就整批降级，不逐条重试。"""
    if not numbered_samples:
        return None, "没有可归并的候选标题"
    text, reason = call_radar_ai(numbered_samples, config)
    if text is None:
        return None, reason
    groups = parse_radar_json(text, len(numbered_samples))
    if groups is None:
        return None, "归并结果不是有效 JSON（正文可能被截断）"
    _log("归并完成：%d 组事件 / %d 条候选标题" % (len(groups), len(numbered_samples)))
    return groups, ""
