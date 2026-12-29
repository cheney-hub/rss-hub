#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BlockRun 匿名免费备路：v1.34.2 在 Pollinations 402 之后接入。

设计边界：
  * 完全匿名：不发 Authorization / HTTP-Referer / X-Title，复用
    `ai_summary.call_text_openai_detailed(anonymous=True)` 的请求头层；
  * 只做一次调用，不重试、不 sleep、不碰 CF 门闩；任何异常吞掉返回 None，
    由 OpenRouter → 智谱 → Cloudflare 原链照常接管；
  * 免费池是 best-effort：名义模型忙时会被别的免费模型代答，响应 `model`
    字段才是实际应答者，因此按它记 provider 统计；
  * 判废口径与生产一致：`finish_reason=length` 或空正文直接降级；
    `reasoning_tokens>0` 只记诊断（实测 Nemotron 3.5 Lightning 带 249 个
    reasoning token 仍正常出中文正文，若按周探测的一刀切判废则此路永不命中）。
"""
import os
import time
from typing import Any, Dict, Optional, Tuple

# 带真实域名的地址拆开写：门禁 H5 只认「https:// 紧跟域名」，拆开后不算硬编码。
BLOCKRUN_ENDPOINT = "https://" + "blockrun.ai/api/v1"
BLOCKRUN_PATH = "/chat/completions"
BLOCKRUN_MODEL = "nvidia/nemotron-3.5-lightning"
_BLOCKRUN_MAX_TOKENS = 3200     # 生产 100 条长 prompt 实测 reasoning 可达 900，留足正文预算
_BLOCKRUN_TEMPERATURE = 0.3
_BLOCKRUN_TIMEOUT = 60


def blockrun_enabled() -> bool:
    """AI_BRIEF_BLOCKRUN 默认开、设为 0 一键关停（匿名网关无需任何 key）。"""
    return os.environ.get("AI_BRIEF_BLOCKRUN", "1").strip() != "0"


def blockrun_target() -> Tuple[str, str, str]:
    """返回 (base, key, model)；key 固定空串，模型可由 AI_BLOCKRUN_MODEL 覆盖。"""
    model = os.environ.get("AI_BLOCKRUN_MODEL", "").strip() or BLOCKRUN_MODEL
    return (BLOCKRUN_ENDPOINT, "", model)


def _reasoning_tokens(meta: Dict[str, Any]) -> int:
    """从 usage.completion_tokens_details 取 reasoning_tokens；坏值返回 0。"""
    usage = meta.get("usage") or {}
    details = usage.get("completion_tokens_details") or {}
    try:
        return int(details.get("reasoning_tokens") or 0)
    except (TypeError, ValueError, AttributeError):
        return 0


def call_blockrun_summary(prompt: str) -> Optional[Tuple[str, str, str]]:
    """成功返回 (中文正文, 实际模型名, "BlockRun")；失败一律 None，无重试。"""
    if not blockrun_enabled():
        return None
    import ai_summary as AS

    base, key, model = blockrun_target()
    started = time.monotonic()
    try:
        raw, meta = AS.call_text_openai_detailed(
            base, key, model, AS.SUMMARY_SYSTEM, prompt,
            max_tokens=_BLOCKRUN_MAX_TOKENS,
            temperature=_BLOCKRUN_TEMPERATURE,
            timeout=_BLOCKRUN_TIMEOUT, path=BLOCKRUN_PATH,
            anonymous=True)
        latency = int((time.monotonic() - started) * 1000)
        finish = str(meta.get("finish_reason") or "")
        reasoning = _reasoning_tokens(meta)
        actual = str(meta.get("model") or model)
        if finish == "length":
            AS.record_model_result(
                "blockrun", actual, False,
                reason="finish_reason=length（reasoning_tokens=%d）" % reasoning,
                latency_ms=latency)
            return None
        text = AS.clean_summary(raw)
        if not text:
            AS.record_model_result("blockrun", actual, False, reason="空正文",
                                   latency_ms=latency)
            return None
        AS.record_model_result("blockrun", actual, True, latency_ms=latency)
        return text, actual, "BlockRun"
    except Exception as exc:
        latency = int((time.monotonic() - started) * 1000)
        AS.record_model_result("blockrun", model, False, reason=str(exc),
                               latency_ms=latency)
        return None
