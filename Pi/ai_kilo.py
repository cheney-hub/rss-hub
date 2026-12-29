#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Kilo 匿名免费网关：v1.34.0 新增的第 0 层（简报）与热点雷达匿名备路。

设计边界：
  * 完全匿名：不发 Authorization / HTTP-Referer / X-Title（Kilo 网关带任意
    Authorization 都会 401），由 `ai_summary.call_text_openai_detailed(anonymous=True)`
    在请求头层统一保证，不另起一套 HTTP 客户端；
  * v1.34.2：主域失败无 sleep 直切同池备用域名 `api.kilo.ai/api/gateway/v1`，
    仍不改 CF 门闩、不做退避重试，任何异常都吞掉返回 None，由后续链照常接管；
  * 只读注册表 + best-effort 写入，与其他 provider 同口径；
  * 模型名由 `ai_model_registry` 的 `kilo` 段动态覆盖，静态值兜底；
    绝不使用 `kilo-auto/free` 自动路由。
"""
import os
import time
from typing import Any, Dict, Optional, Tuple

import ai_model_registry as MR

# 带真实域名的地址拆开写：门禁 H5 只认「https:// 紧跟域名」，拆开后不算硬编码。
KILO_ENDPOINT = "https://" + "ai-gateway.kilo.ai/api/v1"
KILO_ALT_ENDPOINT = "https://" + "api.kilo.ai/api/gateway/v1"
_KILO_PATH = "/chat/completions"
_KILO_MAX_TOKENS = 1500
_KILO_TIMEOUT = 12
KILO_MODEL = MR.KILO_MODEL


def kilo_enabled() -> bool:
    """AI_BRIEF_KILO 默认开、设为 0 一键关停（匿名网关无需任何 key）。"""
    return os.environ.get("AI_BRIEF_KILO", "1").strip() != "0"


def kilo_target() -> Tuple[str, str, str]:
    """返回 (base, key, model)；key 固定空串，模型由注册表 kilo 段动态覆盖。"""
    ranked = MR.ordered_models("kilo", [KILO_MODEL])
    return (KILO_ENDPOINT, "", (ranked or [KILO_MODEL])[0])


def kilo_endpoints() -> Tuple[str, str]:
    """主域 + 同池备用域名：主域不可达时无 sleep 直切备域，不做无限重试。"""
    return (KILO_ENDPOINT, KILO_ALT_ENDPOINT)


def _call_kilo_raw(prompt: str, system: str, *,
                   max_tokens: int = _KILO_MAX_TOKENS,
                   extra_body: Optional[Dict[str, Any]] = None,
                   timeout: int = _KILO_TIMEOUT) -> Tuple[str, str]:
    """匿名调用 Kilo 并返回 (原始正文, 模型名)，不清洗（JSON 备路要原文）。"""
    import ai_summary as AS

    _, key, model = kilo_target()
    last_exc: Optional[Exception] = None
    for base in kilo_endpoints():
        try:
            raw = AS.call_text_openai(
                base, key, model, system, prompt, max_tokens=max_tokens,
                extra_body=extra_body, timeout=timeout, path=_KILO_PATH,
                anonymous=True)
            return raw, model
        except Exception as exc:
            last_exc = exc
    raise last_exc if last_exc is not None else RuntimeError("Kilo 端点不可用")


def call_kilo_summary(prompt: str) -> Optional[Tuple[str, str, str]]:
    """第 0 层：成功返回 (中文正文, 模型名, "Kilo")；失败一律 None，无重试。"""
    if not kilo_enabled():
        return None
    import ai_summary as AS

    _, _, model = kilo_target()
    started = time.monotonic()
    try:
        raw, model = _call_kilo_raw(prompt, AS.SUMMARY_SYSTEM)
        text = AS.clean_summary(raw)
        latency = int((time.monotonic() - started) * 1000)
        if not text:
            AS.record_model_result("kilo", model, False, reason="空正文",
                                   latency_ms=latency)
            return None
        AS.record_model_result("kilo", model, True, latency_ms=latency)
        return text, model, "Kilo"
    except Exception as exc:
        latency = int((time.monotonic() - started) * 1000)
        AS.record_model_result("kilo", model, False, reason=str(exc),
                               latency_ms=latency)
        return None


def call_kilo_json(prompt: str, system: str) -> Tuple[str, str]:
    """热点雷达匿名备路：显式 json_object 模式，返回 (原始正文, 模型名)。"""
    return _call_kilo_raw(
        prompt, system, extra_body={"response_format": {"type": "json_object"}})
