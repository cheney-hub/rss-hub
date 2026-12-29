#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""独立新增：近 4 小时 AI 中文简报页（1.27.0）。

**严格不改变旧功能**：不 import 任何会触发 ai_digest.main() 的逻辑，不写
ai-digest.html，不碰 ai-digest.service/timer。旧 AI 页仍是每小时 20 条榜单 +
一句话理由；本脚本只产出 /dev/shm/rss-hub/ai-brief.html，由 moreaix.com/rss/
ai-brief.html 暴露。

复用的纯工具（以「模块.函数」调用，绝不改它们的行为）：
  ai_digest._load_accum / _pool_signature / _read_sig / _write_sig /
  _LLM_RETRIES / _LLM_RETRY_DELAY / DEFAULT_ACCUM_PATH
  ai_summary.SGT / filter_recent_items / window_label / build_summary_prompt /
  generate_summary / clean_summary / render_summary_html

原子写自己实现、tmp 前缀独立（.ai-brief-），不与 ai-digest / accum_update 撞名。
"""
import os
import sys
import tempfile
import time
from datetime import datetime

import ai_digest as AD
import ai_summary as AS

DEFAULT_OUT = "/dev/shm/rss-hub/ai-brief.html"


def _log(msg):
    """日志前缀标明是新增的简报页，排障时不会与旧 AI 页混淆。"""
    ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    print("[ai-brief %s] %s" % (ts, msg), flush=True)


def _atomic_write_brief(path, text):
    """独立 tmp 名的原子写：同目录 mkstemp + os.replace，异常清理残骸。"""
    d = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".ai-brief-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _fallback(out, reason, window, count):
    """有上一期就一字节不碰；从没有过才写自包含占位页。"""
    if os.path.exists(out):
        _log("兜底：保留上一期页面（%s）" % reason)
        return
    placeholder = AS.render_summary_html(
        "今日暂时无法生成中文简报，请稍后再试。", "unavailable", "none",
        window, count)
    _atomic_write_brief(out, placeholder)
    _log("兜底：写入占位页（%s）" % reason)


def main():
    """当日池 → 近 4 小时窗口 → 匿名/免费多级摘要链 → 独立页，恒返回 0。"""
    out = os.environ.get("OUT_HTML", DEFAULT_OUT)
    accum_path = os.environ.get("AI_ACCUM_PATH", AD.DEFAULT_ACCUM_PATH)
    experimental = os.environ.get("AI_BRIEF_USE_OPENROUTER", "0").strip() == "1"
    or_model = os.environ.get("OPENROUTER_MODEL", AS.OPENROUTER_MODEL)

    items = AD._load_accum(accum_path)
    now = datetime.now(AS.SGT)
    recent = AS.filter_recent_items(items, now=now)
    window = AS.window_label(now)
    _log("窗口 %s · 当日缓存 %d 条 · 窗口内 %d 条 · 通道模式 %s"
         % (window, len(items), len(recent),
            "OpenRouter 实验链" if experimental
            else "Kilo→Pollinations→BlockRun→OpenRouter→智谱→CF 免费链"))
    if now.hour < AS.SUMMARY_WINDOW_HOURS:
        _log("跨零点：当日缓存只覆盖 00:00 起，按实际可用窗口处理（不取昨日缓存）")
    if len(recent) < AS.MIN_SUMMARY_ITEMS:
        _fallback(out, "近 4 小时窗口内仅 %d 条（不足 %d），不拿旧条目凑数"
                  % (len(recent), AS.MIN_SUMMARY_ITEMS), window, len(recent))
        return 0

    sig = AD._pool_signature(recent)
    sig_path = out + ".sig"
    if (os.path.exists(out) and os.path.getsize(out) > 0
            and sig == AD._read_sig(sig_path)):
        _log("窗口条目指纹未变，跳过 LLM 调用，保留现有页面 -> %s" % out)
        return 0

    prompt = AS.build_summary_prompt(recent)
    text, model, route = AS.generate_summary(
        prompt, AD._LLM_RETRIES, AD._LLM_RETRY_DELAY, or_model)
    if not text:
        _fallback(out, "Kilo / Pollinations / BlockRun / OpenRouter / 智谱 / Cloudflare 均未产出摘要",
                  window, len(recent))
        return 0
    _atomic_write_brief(out, AS.render_summary_html(
        text, model, route, window, len(recent)))
    AD._write_sig(sig_path, sig)
    _log("已生成近 4 小时中文简报 -> %s（通道 %s / 模型 %s / 窗口 %s / 条目 %d）"
         % (out, route, model, window, len(recent)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
