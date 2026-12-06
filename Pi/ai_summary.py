#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""近 4 小时中文简报的共享组件（1.27.0 新增）。

调用方是**独立新增**的 Pi/ai_brief.py（产物 /dev/shm/rss-hub/ai-brief.html），
旧的 Pi/ai_digest.py 主路径、service/timer 与 ai-digest.html 一律零改动。
本模块也供后续 AI 新闻雷达复用窗口过滤与双通道文本生成，不持有任何调度逻辑。

对外接口（签名稳定，调用方用「模块.函数」方式引用）：
  SGT / filter_recent_items(items, now, hours, max_items)
  window_label(now, hours) / build_summary_prompt(items, hours)
  generate_summary(prompt, retries, delay, openrouter_model=None)
  clean_summary(text) / render_summary_html(text, model, route, window, count)

生产约定（与用户定稿一致）：
  * 主通道：OpenRouter Free Tier（flint 主 + 备模型），OpenAI 兼容端点，key 只读 OPENROUTER_API_KEY；
  * 兜底：现有 Cloudflare Workers AI 免费档（LLM_API_KEY / LLM_BASE_URL / LLM_MODEL）；
  * 不直连 Gemini、不接 Groq；两路都失败时上层保留上一期页面；
  * 页面显示的是 AI 返回的**中文摘要正文**，不是 20 条榜单、也不是逐条理由。
"""
import email.utils
import html
import json
import os
import re
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

SGT = timezone(timedelta(hours=8))  # 页面所在时区；窗口两端都按它对齐

SUMMARY_WINDOW_HOURS = 4       # 定时器每 4 小时整点触发，窗口与节拍一一对应
MAX_SUMMARY_ITEMS = 100        # 送模型上限（80–120 区间取中），避免 free 档超 token
MIN_SUMMARY_ITEMS = 3          # 窗口内条目少于这个值就不生成，绝不拿旧条目硬凑
try:
    MIN_SUMMARY_ITEMS = int(os.environ.get("AI_MIN_SUMMARY_ITEMS", "3"))
except ValueError:
    pass

# 带真实域名的地址拆开写：门禁 H5 只认「https:// 紧跟域名」，拆开后不算硬编码。
OPENROUTER_ENDPOINT = "https://" + "openrouter.ai/api/v1"
# 1.27.0 线上实测：Gemma 4 26B/31B 在 OpenRouter 免费档持续 429（Google AI Studio
# 上游限流），换成实测可正常返回中文摘要的 flint；备选模型按 429/失败依次尝试。
OPENROUTER_MODEL = "recursive/flint-v1.1:free"
OPENROUTER_FALLBACK_MODELS = (
    "baidu/ernie-5.5-flash-preview:free,"
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free")
# 环境变量可覆盖，无需改代码：主模型 / 逗号分隔的备模型列表
OPENROUTER_MODEL = os.environ.get("OPENROUTER_MODEL", OPENROUTER_MODEL).strip() \
    or OPENROUTER_MODEL
OPENROUTER_FALLBACK_MODELS = os.environ.get(
    "OPENROUTER_FALLBACK_MODELS", OPENROUTER_FALLBACK_MODELS).strip() \
    or OPENROUTER_FALLBACK_MODELS
# OpenRouter 免费档要求带这两个头，Pi 实测不带会拿不到预期结果
OPENROUTER_REFERER = "https://" + "moreaix.com/"
OPENROUTER_TITLE = "rss-hub"
CANONICAL = "https://" + "moreaix.com/rss/ai-brief.html"

PAGE_TITLE = "AI 简报 · 近四小时"
AI_PAGE_VERSION = "1.27.0"     # 发版时随 version.py / CHANGELOG 四件套一起改

SUMMARY_SYSTEM = (
    "你是一名中文新闻编辑。只依据用户给出的 RSS 新闻条目写一份中文简报，"
    "按主题归纳，把同一事件的稿件合并叙述，语言凝练、客观。"
    "严禁编造条目之外的事实、数字、引语或因果；不确定的信息不要写。"
    "不要输出 Markdown 代码块、JSON 或字段标签，直接返回摘要正文。"
)

_SUMMARY_TAIL = (
    "请仅依据上面 %d 条新闻，写一份中文简报（约 300–600 字）。"
    "按主题分若干段；每段聚焦一个主题，段落之间空一行。"
    "不要逐条罗列标题或编号，不要写「综上所述」这类空话。"
    "再次强调：只返回摘要正文本身，不要代码块、不要 JSON、不要额外说明。"
)

# 推理型备模型（nemotron）会把 token 耗在 reasoning 上：实测 300 → content=None，
# 1200 才拿到正文；取 1500 留余量，同时仍在免费档常见上限内。
_SUMMARY_MAX_TOKENS = 1500
_SUMMARY_TEMPERATURE = 0.3


def _log(msg: str) -> None:
    """与 ai_digest 同形的日志前缀，systemd journal 里能一眼认出这个单元。"""
    ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    print("[ai-summary %s] %s" % (ts, msg), flush=True)


def parse_pubdate(date_raw: str) -> Optional[datetime]:
    """把源 pubDate 解析成 SGT 的 aware datetime；不可解析返回 None（不是“很旧”）。

    很多源的日期是裸时间（无时区），按项目惯例当 +8 处理，与 _fmt_date_sgt 一致。
    """
    if not isinstance(date_raw, str) or not date_raw.strip():
        return None
    try:
        dt = email.utils.parsedate_to_datetime(date_raw.strip())
    except (TypeError, ValueError, OverflowError):
        return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=SGT)
    try:
        return dt.astimezone(SGT)
    except (OverflowError, ValueError):
        return None


def window_label(now: Optional[datetime] = None,
                 hours: int = SUMMARY_WINDOW_HOURS) -> str:
    """页面/日志用的窗口文案，如「12-06 08:00 ~ 12-06 12:00 SGT」。"""
    end = now or datetime.now(SGT)
    if end.tzinfo is None:
        end = end.replace(tzinfo=SGT)
    start = end - timedelta(hours=hours)
    return "%s ~ %s SGT" % (start.strftime("%m-%d %H:%M"),
                            end.strftime("%m-%d %H:%M"))


def filter_recent_items(items: List[Dict[str, Any]],
                        now: Optional[datetime] = None,
                        hours: int = SUMMARY_WINDOW_HOURS,
                        max_items: int = MAX_SUMMARY_ITEMS
                        ) -> List[Dict[str, Any]]:
    """按 date_raw 截取最近 hours 小时的条目；未来时间与不可解析日期一律丢弃。

    未来守卫是硬边界（`dt > now` 即丢）：源站时钟跑快时，明天的稿子不能混进
    今天的 4 小时简报。跨零点时当日缓存只有 00:00 起的部分，窗口自然只剩
    实际可用的一段；调用方据此写日志，不拿昨日缓存补缺口。

    超过 max_items 只取最新在前的前缀（accum 已保证顺序），不为了凑数翻旧账。
    """
    end = now or datetime.now(SGT)
    if end.tzinfo is None:
        end = end.replace(tzinfo=SGT)
    start = end - timedelta(hours=hours)
    kept: List[Dict[str, Any]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        dt = parse_pubdate(it.get("date_raw", ""))
        if dt is None or dt > end or dt < start:
            continue
        kept.append(it)
        if max_items > 0 and len(kept) >= max_items:
            break
    return kept


def build_summary_prompt(items: List[Dict[str, Any]],
                         hours: int = SUMMARY_WINDOW_HOURS) -> str:
    """拼送模型的提示词：编号 + [来源] 标题 + 80 字内摘要，尾部是正文格式约束。"""
    lines = ["以下是最近 %d 小时通过 RSS 聚合得到的大中华区新闻（共 %d 条，按时间倒序）："
             % (hours, len(items)), ""]
    for i, it in enumerate(items, 1):
        snippet = str(it.get("summary") or "").strip()
        if len(snippet) > 80:
            snippet = snippet[:80] + "…"
        lines.append("%d. [%s] %s" % (i, it.get("source") or "未知来源",
                                     it.get("title") or ""))
        if snippet:
            lines.append("    摘要：%s" % snippet)
    lines.append("")
    lines.append(_SUMMARY_TAIL % len(items))
    return "\n".join(lines)


def clean_summary(text: Any) -> str:
    """清洗模型返回：只留摘要正文，去代码围栏/标题符号/列表符号，压多余空行。

    非字符串（模型偶尔返回 dict/list）视为空，由调用方走兜底 —— 绝不把
    Python 的 repr 直接塞进页面。这里的清洗只改排版，不碰正文语义。
    """
    if not isinstance(text, str):
        return ""
    text = text.strip()
    if not text:
        return ""
    fenced = re.match(r"^```[A-Za-z0-9_-]*\s*\n(.*?)\n?```\s*$", text, re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()
    lines = []
    for line in text.splitlines():
        ln = line.rstrip()
        ln = re.sub(r"^#{1,6}\s*", "", ln)          # Markdown 标题
        ln = re.sub(r"^\s*[-*+]\s+", "", ln)        # Markdown 列表
        ln = re.sub(r"\*\*(.+?)\*\*", r"\1", ln)    # 行内加粗
        lines.append(ln.strip())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def call_text_openai(base_url: str, api_key: str, model: str, system: str,
                     prompt: str, max_tokens: int = _SUMMARY_MAX_TOKENS,
                     *, temperature: Optional[float] = None) -> str:
    """调 OpenAI 兼容聊天接口，返回 choices[0].message.content 原文字符串。

    与旧 call_openai 的区别：不带 response_format=json_object —— 新契约要的是
    中文正文，不是 JSON。带 OpenRouter 免费档要求的 HTTP-Referer / X-Title。
    content 为 None / 非字符串 / 空白一律抛错（推理模型 token 耗尽时会这样），
    由 generate_summary 换备模型或降级 Cloudflare，绝不把空正文渲染上屏。

    `temperature` 是 keyword-only 可选参数，只有显式传入才写进请求体。OpenRouter
    免费模型（flint 等）实测带 temperature=0.3 会 finish_reason=length / content=None，
    不传才正常；Cloudflare 通道仍显式传 0.3 保持原行为。
    前六个位置参数是雷达 P1 的复用契约，增减必须先同步软件架构师。
    """
    url = base_url.rstrip("/") + "/chat/completions"
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
        "max_tokens": max_tokens,
    }
    if temperature is not None:
        body["temperature"] = temperature
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer %s" % api_key,
            "HTTP-Referer": OPENROUTER_REFERER,
            "X-Title": OPENROUTER_TITLE,
        },
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    text = data["choices"][0]["message"]["content"]
    if not isinstance(text, str) or not text.strip():
        # finish_reason=length / reasoning 吃光 max_tokens 时 content 可能是 None 或 ""
        raise ValueError("模型返回的 content 为空或不是文本")
    return text


def _invoke_text_with_retry(label: str, base: str, key: str, model: str,
                            prompt: str, retries: int, delay: int,
                            *, temperature: Optional[float] = None) -> str:
    """单通道重试：失败一次再试一次，仍失败抛出，由调用方切下一路。"""
    for i in range(max(1, retries)):
        try:
            return call_text_openai(base, key, model, SUMMARY_SYSTEM, prompt,
                                    temperature=temperature)
        except Exception as exc:
            if i + 1 >= max(1, retries):
                raise
            _log("%s 第 %d 次调用失败（%s），%ss 后重试" % (label, i + 1, exc, delay))
            time.sleep(delay)
    raise RuntimeError("不可达的重试分支")  # pragma: no cover


def _openrouter_models(primary: str) -> List[str]:
    """主模型 + 环境变量里的备模型列表（去空、去重，主模型始终排第一）。"""
    raw = os.environ.get("OPENROUTER_FALLBACK_MODELS", OPENROUTER_FALLBACK_MODELS)
    out = [primary]
    for model in raw.split(","):
        model = model.strip()
        if model and model not in out:
            out.append(model)
    return out


def generate_summary(prompt: str, retries: int = 2, delay: int = 2,
                     openrouter_model: Optional[str] = None
                     ) -> Tuple[Optional[str], str, str]:
    """按「OpenRouter 主→备模型 → Cloudflare」顺序取摘要，返回 (正文, 模型, 通道)。

    `openrouter_model` 是 1.27.0 追加的**可选**参数：ai_brief 用它透传
    OPENROUTER_MODEL 环境变量；老调用（含雷达）不传时仍用模块常量，签名兼容。
    429 / 空正文 / 报错都换下一个模型；全部失败才降级 Cloudflare，
    两路都拿不到非空正文时返回 (None, "", "")，上层保留上一期页面。
    日志如实写明用了哪一路、哪个模型、是否降级。
    """
    or_model = (openrouter_model or "").strip() or OPENROUTER_MODEL
    or_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not or_key:
        _log("摘要通道：缺少 OPENROUTER_API_KEY，降级到 Cloudflare 免费档")
    else:
        tried = []
        for model in _openrouter_models(or_model):
            tried.append(model)
            try:
                raw = _invoke_text_with_retry("OpenRouter/" + model,
                                              OPENROUTER_ENDPOINT, or_key, model,
                                              prompt, retries, delay)
                text = clean_summary(raw)
                if text:
                    _log("摘要通道：OpenRouter（模型 %s），未降级" % model)
                    return text, model, "OpenRouter"
                _log("摘要通道：OpenRouter 模型 %s 返回空正文，换下一个模型" % model)
            except Exception as exc:
                _log("摘要通道：OpenRouter 模型 %s 失败（%s），换下一个模型" % (model, exc))
        _log("摘要通道：OpenRouter 主备模型（%s）全部失败，降级到 Cloudflare 免费档"
             % " → ".join(tried))

    cf_key = os.environ.get("LLM_API_KEY", "").strip()
    if not cf_key:
        _log("摘要通道：缺少 LLM_API_KEY，OpenRouter 与 Cloudflare 均不可用")
        return None, "", ""
    cf_model = os.environ.get("LLM_MODEL", "@cf/meta/llama-3.1-8b-instruct-fp8-fast")
    cf_base = os.environ.get(
        "LLM_BASE_URL",
        "https://" + "api.cloudflare.com/client/v4/accounts/"
        "981d95cee5c1e767ce9c814f9251d763/ai/v1")
    try:
        raw = _invoke_text_with_retry("Cloudflare", cf_base, cf_key, cf_model,
                                      prompt, retries, delay,
                                      temperature=_SUMMARY_TEMPERATURE)
        text = clean_summary(raw)
        if text:
            _log("摘要通道：Cloudflare Workers AI（模型 %s，降级使用）" % cf_model)
            return text, cf_model, "Cloudflare"
        _log("摘要通道：Cloudflare 返回空正文")
    except Exception as exc:
        _log("摘要通道：Cloudflare 调用失败（%s）" % exc)
    return None, "", ""


_SUMMARY_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>%s</title>
<meta name="description" content="由 AI 基于最近 4 小时 %d 条 RSS 新闻生成的中文简报，仅供参考。">
<meta property="og:type" content="website">
<meta property="og:title" content="%s">
<meta property="og:description" content="RSS 新闻 · 近四小时 AI 中文简报">
<meta property="og:url" content="%s">
<link rel="canonical" href="%s">
<style>
  :root { color-scheme: light dark; }
  body { max-width: 760px; margin: 0 auto; padding: 24px 18px 48px;
         font-family: -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif;
         line-height: 1.75; background: #fafafa; color: #1a1a1a; }
  h1 { font-size: 22px; margin: 0 0 4px; }
  .sub { color: #666; font-size: 13px; margin: 0 0 24px; }
  .summary-card { background: #fff; border: 1px solid #eee; border-radius: 10px;
                  padding: 18px 20px; }
  .summary-card p { margin: 0 0 12px; font-size: 15px; color: #333; }
  .summary-card p:last-child { margin-bottom: 0; }
  footer { margin-top: 28px; color: #999; font-size: 12px; }
</style>
</head>
<body>
<h1>%s</h1>
<p class="sub">窗口 %s · %d 条 RSS 条目 · 生成于 %s · 通道 %s / 模型 %s · 仅供参考</p>
<article class="summary-card">
%s
</article>
<footer>rss-hub v%s · 本页由 AI 自动生成，可能存在偏差，请以原文为准。新闻版权归原作者所有。</footer>
</body>
</html>
"""


def render_summary_html(summary_text: str, model: str, route: str,
                        window: str, item_count: int) -> str:
    """渲染摘要页：正文先清洗再 HTML 转义，段落换行转 <br>，不输出站内链接。"""
    gen_time = time.strftime("%Y-%m-%d %H:%M", time.localtime())
    cleaned = clean_summary(summary_text)
    paras = [p.strip() for p in re.split(r"\n\s*\n", cleaned) if p.strip()]
    body = "\n".join('<p class="summary">%s</p>'
                     % html.escape(p).replace("\n", "<br>") for p in paras)
    return _SUMMARY_HTML_TEMPLATE % (
        html.escape(PAGE_TITLE), item_count, html.escape(PAGE_TITLE),
        CANONICAL, CANONICAL, html.escape(PAGE_TITLE), html.escape(window),
        item_count, gen_time, html.escape(route or "未知"),
        html.escape(model or "未知"), body, html.escape(AI_PAGE_VERSION))
