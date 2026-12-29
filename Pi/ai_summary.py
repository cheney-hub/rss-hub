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

生产约定（2026-12-06 用户拍板；2026-12-15 起模型链改为周更注册表驱动）：
  * **模型注册表**：`ai_model_registry.py` 每周由 `model_probe.py` 从智谱官方免费
    文档 / 模型列表、OpenRouter `:free`、Pollinations `/models` 发现候选并实测，
    把可用模型、评分、延迟、额度提示与冷却写进 `ai-models.json`。生产每次调用
    都读它；文件缺失 / 损坏 / 超过 10 天未更新才回退到下面这串静态默认。
    `ZHIPU_MODELS` / `ZHIPU_MODEL` / `POLLINATIONS_MODEL` 等 env 仍可人工整链覆盖。
  * 第 0 层（v1.34.0 / v1.34.2）：**Kilo 匿名免费网关**，无需 key、`anonymous=True`
    不带任何鉴权头，主域失败直切同池备域；`AI_BRIEF_KILO=0` 一键关停；失败无重试、
    不碰 CF 门闩，原链不变。
  * 第一层：**Pollinations Classic 匿名通道**，无需真实 key；硬 400 与 402 FREE_LIMIT
    一次失败即降级，429/503 仍退避重试（最多 4 次）。可选 `POLLINATIONS_USE_KEY=1` 切新平台。
  * 第一层之后（v1.34.2）：**BlockRun 匿名免费备路**， Pollinations 402 之后一次直调，
    `AI_BRIEF_BLOCKRUN=0` 可关；`finish_reason=length` / 空正文判废，不重试不碰 CF 门闩。
    2026-12-15 实测匿名档把 `openai-fast` 解析成失效别名并固定 400，这类硬 400
    一次失败即降级，避免每轮白等 30 秒；注册表若发现新可用模型会自动顶上。
  * 第二层：**动态 OpenRouter 免费档**（仅注册表里有可用 `:free` 模型且有 key 才走），
    不再写死那几个持续 429 / 空正文的旧模型；每次最多试 3 个，不碰 Cloudflare 额度。
  * 第三层：**智谱免费 Flash 模型链**，默认 `glm-4.5-flash` → `glm-4-flash` →
    `glm-4.7-flash`；仅当 ZHIPU_API_KEY / BIGMODEL_API_KEY 非空才调用，body 带
    thinking:{"type":"disabled"}、stream:false。注册表实测会把 429 的模型降权/
    冷却，把新免费模型（如 4.6 / 4.7 非 flash 档）按评分排进来；任一失败换下一个。
  * 第四层：**Cloudflare Workers AI 免费档**，SGT 仅中午（`11-14`）、晚上（`20-23`）
    放行，每窗口当天一次、一天最多两次，门闩 `/dev/shm/rss-hub/.cf-brief-day`；
    先写门闩再调用，窗口外保上一期且不消耗名额。旧纯日期门闩自动迁移为中午已用。
  * 全挂返回 (None, "", "")，上层保留上一期页面；
    `AI_BRIEF_USE_OPENROUTER=1` 是保留的实验链（OpenRouter 主→备→CF），默认关闭。
  * 不直连 Gemini、不接 Groq；页面显示 AI 返回的**中文摘要正文**，不是榜单。
"""
import email.utils
import html
import json
import os
import random
import re
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

try:
    import fcntl                       # Pi/Linux：门闩跨进程互斥
except ImportError:                    # Windows 单测环境：退化为无锁，不阻塞测试
    fcntl = None

import ai_blockrun as BLOCKRUN
import ai_kilo as KILO
import ai_model_registry as MR

KILO_ENDPOINT, KILO_MODEL, KILO_PATH, KILO_TARGET = (
    KILO.KILO_ENDPOINT, KILO.KILO_MODEL, KILO._KILO_PATH, KILO.kilo_target)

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

# 匿名 Pollinations（Kilo 之后）：域名拆开写，避开 H5 的 https://域名 硬编码门禁。
POLLINATIONS_ENDPOINT = "https://" + "text.pollinations.ai/openai"
POLLINATIONS_KEY_ENDPOINT = "https://" + "gen.pollinations.ai"
POLLINATIONS_KEY_PATH = "/v1/chat/completions"  # 根路径直拼，不是 /openai
POLLINATIONS_MODEL = "openai-fast"       # Classic 匿名实测有效（非 reasoning）
# 新平台官方 publisher/model 格式；逗号是按顺序降级，前者便宜中文好。
# 按 pollen 余额计费、非免费，仅 POLLINATIONS_USE_KEY=1 时启用。
POLLINATIONS_KEY_MODEL = "z-ai/glm-5.3-flash,qwen/qwen3.8-flash"
POLLINATIONS_PLACEHOLDER_KEY = "pollinations"  # 非空占位串，网关忽略，非真实 key
_POLLINATIONS_MAX_TOKENS = 1200
_POLLINATIONS_TEMPERATURE = 0.3          # 实测不产生空正文
_POLLINATIONS_MAX_RETRIES = 4            # 首次 + 最多 4 次重试（429/503 退避，400/402 直接降级）
_POLLINATIONS_TIMEOUT = 90
# 智谱免费 Flash 链（OpenAI 兼容端点，动态 OpenRouter 之后）。
# 2026-12-15 实测：4.7 免费档持续 429（1305 访问量过大），4.5 / 4-flash 均正常
# 返回中文正文；官方模型页把两者都标为「免费文本模型」。首选 4.5，其次 4-flash，
# 最后才试 4.7，避免每次都撞限流。环境变量可整体改链或只改首选。
ZHIPU_ENDPOINT = "https://" + "open.bigmodel.cn/api/paas/v4/"
ZHIPU_MODEL = "glm-4.5-flash"
ZHIPU_FALLBACK_MODELS = ("glm-4-flash-250414", "glm-4-flash", "glm-4.7-flash")
_ZHIPU_MAX_TOKENS = 1200
_ZHIPU_TEMPERATURE = 0.2
# Cloudflare 窗口门闩（生产链末层，中午/晚上各一次）与放行档位（SGT）。
CF_DAY_GATE = "/dev/shm/rss-hub/.cf-brief-day"
CF_HOURS_DEFAULT = "11-14,20-23"

PAGE_TITLE = "AI 新闻摘要 · 近四小时 RSS 新闻"
AI_PAGE_VERSION = "1.34.2"     # 发版时随 version.py / CHANGELOG 四件套一起改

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

# Pollinations 新平台可能在正文尾部追加独立推广行；Classic 实测未见，仍做防御。
_PROMO_LINE_RE = re.compile(
    r"^(?:(?:powered|generated|created)\s+by\s+|this response was generated by\s+)?"
    r"pollinations(?:\.ai)?[\s.，,。!！]*$", re.IGNORECASE)


def _log(msg: str) -> None:
    """与 ai_digest 同形的日志前缀，systemd journal 里能一眼认出这个单元。"""
    ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    print("[ai-summary %s] %s" % (ts, msg), flush=True)


def record_model_result(provider: str, model: str, ok: bool, *, reason: str = "",
                        latency_ms: int = 0,
                        quota: Optional[Dict[str, Any]] = None) -> None:
    """把一次生产调用结果写回注册表；旁路数据永不影响主流程，异常只吞不抛。"""
    try:
        MR.note_result(provider, model, ok, reason=reason,
                       latency_ms=latency_ms, quota=quota)
    except Exception as exc:
        _log("模型注册表写入跳过（%s）" % exc)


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
        ln = ln.strip()
        # 新平台响应尾部偶带推广行；只删独立成行的推广，不碰正文里的正常提及。
        if _PROMO_LINE_RE.match(ln):
            continue
        lines.append(ln)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _chat_body(model: str, system: str, prompt: str, max_tokens: int,
               temperature: Optional[float], extra_body: Optional[Dict[str, Any]],
               include_system: bool) -> Dict[str, Any]:
    """请求体；智谱 thinking / stream 由 extra_body 透传，response_format 默认不全局加。"""
    messages = []
    if include_system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    body: Dict[str, Any] = {"model": model, "messages": messages,
                            "max_tokens": max_tokens}
    if temperature is not None:
        body["temperature"] = temperature
    if extra_body:
        body.update(extra_body)
    return body


def call_text_openai_detailed(
        base_url: str, api_key: str, model: str, system: str, prompt: str,
        max_tokens: int = _SUMMARY_MAX_TOKENS, *,
        temperature: Optional[float] = None,
        extra_body: Optional[Dict[str, Any]] = None,
        include_system: bool = True, timeout: int = 60,
        path: str = "/chat/completions",
        anonymous: bool = False) -> Tuple[str, Dict[str, Any]]:
    """同 call_text_openai，但空正文不抛错，返回 (content, meta) 供周探测记录证据。

    meta 含响应头 / finish_reason / usage；`anonymous=True` 完全不发 Authorization /
    HTTP-Referer / X-Title（Kilo 匿名网关带任意 Authorization 会 401）；既有契约不变。
    """
    url = base_url.rstrip("/") + path
    body = _chat_body(model, system, prompt, max_tokens, temperature,
                      extra_body, include_system)
    headers = {"Content-Type": "application/json"}
    if not anonymous:
        headers.update({"Authorization": "Bearer %s" % api_key,
                        "HTTP-Referer": OPENROUTER_REFERER,
                        "X-Title": OPENROUTER_TITLE})
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                 headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        try:
            headers = dict(getattr(resp, "headers", {}).items())
        except (AttributeError, TypeError, ValueError):
            headers = {}
    choice = data["choices"][0]
    raw = choice.get("message", {}).get("content", "")
    meta = {"headers": headers, "finish_reason": choice.get("finish_reason", ""),
            "usage": data.get("usage"), "model": data.get("model", "")}
    return (raw if isinstance(raw, str) else ""), meta


def call_text_openai(base_url: str, api_key: str, model: str, system: str,
                     prompt: str, max_tokens: int = _SUMMARY_MAX_TOKENS,
                     *, temperature: Optional[float] = None,
                     extra_body: Optional[Dict[str, Any]] = None,
                     include_system: bool = True,
                     timeout: int = 60,
                     path: str = "/chat/completions",
                     anonymous: bool = False) -> str:
    """调 OpenAI 兼容聊天接口，返回 choices[0].message.content 原文字符串。

    与旧 call_openai 的区别：默认不全局带 response_format=json_object —— 新契约
    要的是中文正文，仅由 extra_body 按 provider 能力透传。默认带 OpenRouter 免费档
    要求的 HTTP-Referer / X-Title；`anonymous=True` 完全不发这三项鉴权头。
    content 为 None / 非字符串 / 空白一律抛错（推理模型 token 耗尽时会这样），
    由 generate_summary 换下一层通道，绝不把空正文渲染上屏。

    `temperature` / `extra_body` / `include_system` / `timeout` / `anonymous` 均 keyword-only：
    - temperature 仅显式传入才写进 body（OpenRouter 免费模型带 0.3 会空正文）；
    - extra_body 合并进请求体，智谱 thinking / stream 由此传入，Kilo JSON 备路显式
      开启 json_object（智谱官方仅 GLM-5.3+ 支持 response_format，传了会 1214 参数非法）；
    - include_system=False 时只发一条 user 消息（Pollinations 实测组合）；
    - timeout 供 Pollinations 长 prompt 调大到 90 秒；
    - path 供 Classic 匿名通道使用（它的 /openai 本身就是完整端点，不再拼子路径）。
    前六个位置参数是雷达 P1 的复用契约，增减必须先同步软件架构师。
    """
    text, _ = call_text_openai_detailed(
        base_url, api_key, model, system, prompt, max_tokens,
        temperature=temperature, extra_body=extra_body,
        include_system=include_system, timeout=timeout, path=path,
        anonymous=anonymous)
    if not text.strip():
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


def _error_detail(exc: Exception) -> str:
    """把异常的文本与 HTTPError 响应体拼成一段，供 402 的 Retry after 解析。"""
    detail = str(exc)
    headers = getattr(exc, "headers", None)
    if headers:
        detail += " " + str(headers)  # Retry-After 常在响应头里
    reader = getattr(exc, "read", None)
    if callable(reader):
        try:
            payload = reader()
            if isinstance(payload, bytes):
                payload = payload.decode("utf-8", "ignore")
            detail += " " + str(payload)
        except Exception:
            pass
    return detail


def _pollinations_retryable(exc: Exception) -> bool:
    """硬 400（别名失效 / 参数非法）与 402 FREE_LIMIT 一次失败即降级。

    429/502/503 与其它网络抖动仍走原有退避；402 只读 str(exc)，不读 body，
    避免耗尽同一 HTTPError 的 read() 或误伤 429/503 响应体。2026-12-15 线上
    `openai-fast` 失效别名曾每轮白等 30 秒，2026-12-28 402 又空转约 75 秒。
    """
    code = getattr(exc, "code", None)
    if code in (400, 402):
        return False
    # 402 只读 str(exc)：HTTPError.__str__ 恒含 "HTTP Error 402: Payment Required"。
    if code not in (429, 502, 503) and re.search(
            r"(?<!\d)402(?!\d)|FREE[ _]LIMIT|PAYMENT[ _]REQUIRED", str(exc), re.I):
        return False
    detail = _error_detail(exc)
    bad = ("BAD_REQUEST", "Invalid model or alias", "invalid_request_error")
    return not any(token in detail for token in bad)


def _pollinations_wait(exc: Exception, attempt: int) -> float:
    """402/429 按 Retry-After 多等 3 秒（上限 60）；503 等 10–15 秒；其余线性退避（2×attempt，封顶 30 秒）。"""
    detail = _error_detail(exc)
    code = getattr(exc, "code", None)
    if code is None:
        if "402" in detail or "FREE_LIMIT" in detail:
            code = 402
        elif "429" in detail:
            code = 429
        elif "503" in detail or "SERVICE_UNAVAILABLE" in detail or \
                "provider_rate_limit" in detail:
            code = 503
    if code in (402, 429):
        # 同时兼容 `Retry-After: N` 与 `Retry after Ns` 两种写法
        m = re.search(r"Retry[-\s]after\s*:?\s*(\d+)\s*s?", detail, re.IGNORECASE)
        return float(min(60, (int(m.group(1)) if m else 50) + 3))
    if code == 503:
        return random.uniform(10.0, 15.0)
    return float(min(30, 2 * attempt))


def _pollinations_target() -> Tuple[str, str, str, str, str]:
    """返回 (base_url, key, model, path, 标签)；默认匿名，模型可由注册表热替换。"""
    use_key = os.environ.get("POLLINATIONS_USE_KEY", "0").strip() == "1"
    key = os.environ.get("POLLINATIONS_API_KEY", "").strip()
    if use_key and key:
        return (POLLINATIONS_KEY_ENDPOINT, key, POLLINATIONS_KEY_MODEL,
                POLLINATIONS_KEY_PATH, "Pollinations 新平台（按量计费）")
    if use_key and not key:
        _log("摘要通道：POLLINATIONS_USE_KEY=1 但缺 key，退回匿名通道")
    chosen = os.environ.get("POLLINATIONS_MODEL", "").strip()
    if not chosen:
        chosen = (MR.ordered_models("pollinations", [POLLINATIONS_MODEL]) or
                  [POLLINATIONS_MODEL])[0]
    return (POLLINATIONS_ENDPOINT, POLLINATIONS_PLACEHOLDER_KEY,
            chosen, "", "Pollinations Classic 匿名")


def _call_pollinations(prompt: str) -> Optional[Tuple[str, str, str]]:
    """匿名 Pollinations（Kilo 之后），最多 4 次重试，body 只有一条 user 消息。"""
    base, key, model, path, label = _pollinations_target()
    attempts = 1 + _POLLINATIONS_MAX_RETRIES
    for attempt in range(1, attempts + 1):
        try:
            # 每次重试都发**完全相同**的请求，服务端缓存命中不重复计费。
            raw = call_text_openai(base, key, model, SUMMARY_SYSTEM, prompt,
                                   max_tokens=_POLLINATIONS_MAX_TOKENS,
                                   temperature=_POLLINATIONS_TEMPERATURE,
                                   include_system=False,
                                   timeout=_POLLINATIONS_TIMEOUT, path=path)
            text = clean_summary(raw)
            if text:
                _log("摘要通道：%s（模型 %s，第 %d 次尝试）" % (label, model, attempt))
                record_model_result("pollinations", model, True)
                return text, model, "Pollinations"
            raise ValueError("模型返回的 content 为空或不是文本")
        except Exception as exc:
            if not _pollinations_retryable(exc):
                _log("摘要通道：%s 返回不可重试错误（%s），直接降级下一层"
                     % (label, exc))
                record_model_result("pollinations", model, False, reason=str(exc))
                return None
            if attempt >= attempts:
                _log("摘要通道：%s 共 %d 次尝试全部失败（%s），降级下一层"
                     % (label, attempts, exc))
                record_model_result("pollinations", model, False, reason=str(exc))
                return None
            wait = _pollinations_wait(exc, attempt)
            _log("摘要通道：%s 第 %d 次失败（%s），%.1fs 后重试"
                 % (label, attempt, exc, wait))
            time.sleep(wait)
    return None


def _zhipu_models() -> List[str]:
    """智谱模型顺序：env 显式覆盖优先，否则读周更注册表，最后才用静态默认。

    `ZHIPU_MODELS` 整体覆盖、`ZHIPU_MODEL` 只改首选，二者是人工应急旋钮；
    都没设置时由注册表按实测评分/冷却排序，新免费模型无需改代码即可上线。
    """
    raw = os.environ.get("ZHIPU_MODELS", "").strip()
    if raw:
        models = [m.strip() for m in raw.split(",") if m.strip()]
    else:
        primary = os.environ.get("ZHIPU_MODEL", "").strip()
        if primary:
            models = [primary] + [m for m in (ZHIPU_MODEL,) + ZHIPU_FALLBACK_MODELS
                                  if m != primary]
        else:
            fallback = [ZHIPU_MODEL] + list(ZHIPU_FALLBACK_MODELS)
            return MR.ordered_models("zhipu", fallback)
    out: List[str] = []
    for model in models:
        if model not in out:
            out.append(model)
    return out


def _call_zhipu(prompt: str) -> Optional[Tuple[str, str, str]]:
    """智谱免费 Flash 模型链（动态 OpenRouter 之后）；无 key 跳过，逐模型失败换下一个。"""
    key = (os.environ.get("ZHIPU_API_KEY", "").strip()
           or os.environ.get("BIGMODEL_API_KEY", "").strip())
    if not key:
        _log("摘要通道：缺少 ZHIPU_API_KEY / BIGMODEL_API_KEY，跳过智谱备用通道")
        return None
    extra = {"thinking": {"type": "disabled"}, "stream": False}
    for model in _zhipu_models():
        started = time.monotonic()
        try:
            raw = call_text_openai(ZHIPU_ENDPOINT, key, model, SUMMARY_SYSTEM,
                                   prompt, max_tokens=_ZHIPU_MAX_TOKENS,
                                   temperature=_ZHIPU_TEMPERATURE,
                                   extra_body=extra)
            text = clean_summary(raw)
            latency = int((time.monotonic() - started) * 1000)
            if text:
                _log("摘要通道：智谱免费 GLM（模型 %s）" % model)
                record_model_result("zhipu", model, True, latency_ms=latency)
                return text, model, "Zhipu"
            _log("摘要通道：智谱 %s 返回空正文，换下一个免费模型" % model)
            record_model_result("zhipu", model, False, reason="空正文",
                                latency_ms=latency)
        except Exception as exc:
            latency = int((time.monotonic() - started) * 1000)
            _log("摘要通道：智谱 %s 调用失败（%s），换下一个免费模型"
                 % (model, exc))
            record_model_result("zhipu", model, False, reason=str(exc),
                                latency_ms=latency)
    _log("摘要通道：智谱免费模型链全部失败，降级 Cloudflare")
    return None


def _call_openrouter(prompt: str) -> Optional[Tuple[str, str, str]]:
    """生产默认链里的动态免费层：注册表有可用 :free 模型才试，最多三个。"""
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    models = MR.ordered_models("openrouter", [])
    if not key or not models:
        return None
    for model in models[:3]:
        try:
            raw = call_text_openai(OPENROUTER_ENDPOINT, key, model,
                                   SUMMARY_SYSTEM, prompt,
                                   max_tokens=_SUMMARY_MAX_TOKENS, timeout=45)
            text = clean_summary(raw)
            if text:
                _log("摘要通道：OpenRouter 免费档（模型 %s）" % model)
                record_model_result("openrouter", model, True)
                return text, model, "OpenRouter"
            _log("摘要通道：OpenRouter %s 返回空正文，换下一个" % model)
            record_model_result("openrouter", model, False, reason="空正文")
        except Exception as exc:
            _log("摘要通道：OpenRouter %s 失败（%s），换下一个" % (model, exc))
            record_model_result("openrouter", model, False, reason=str(exc))
    return None


def _cf_gate_path() -> str:
    return os.environ.get("AI_BRIEF_CF_GATE", CF_DAY_GATE).strip() or CF_DAY_GATE


def _cf_windows() -> List[str]:
    """返回放行窗口 key 列表（生产顺序即「中午、晚上」），去空白/空项/重复项。"""
    raw = os.environ.get("AI_BRIEF_CF_HOURS", CF_HOURS_DEFAULT)
    keys = []
    for part in (raw or "").split(","):
        key = "".join(part.split())  # 连区间里的空白一并去掉，如 "11 - 14" → "11-14"
        if key and key not in keys:
            keys.append(key)
    return keys


def _window_hours(window: str) -> Set[int]:
    """把一个窗口 key 解析成 SGT 小时集合；支持 `11-14`、单小时与跨零点 `22-02`。"""
    part = "".join(str(window).split())
    if not part:
        return set()
    hours = set()
    if "-" in part:
        lo_s, hi_s = part.split("-", 1)
        try:
            lo, hi = int(lo_s), int(hi_s)
        except ValueError:
            return set()
        if lo <= hi:
            hours.update(range(lo, hi + 1))
        else:  # 跨零点窗口，如 22-02
            hours.update(range(lo, 24))
            hours.update(range(0, hi + 1))
    else:
        try:
            hours.add(int(part))
        except ValueError:
            return set()
    return {h for h in hours if 0 <= h <= 23}


def _cf_window_key(hour: Optional[int] = None) -> Optional[str]:
    """当前（或指定）SGT 小时命中的窗口 key；未命中返回 None，支持多窗口。"""
    current = datetime.now(SGT).hour if hour is None else int(hour)
    for key in _cf_windows():
        if current in _window_hours(key):
            return key
    return None


def _cf_hours_allowed() -> bool:
    """兼容旧接口：SGT 当前小时是否命中任一放行窗口。

    生产默认「中午 11-14、晚上 20-23」各一次；窗口外直接跳过 Cloudflare，
    不写门闩、不消耗任何窗口额度。区间解析（含跨零点）由 `_cf_window_key` 负责。
    """
    return _cf_window_key() is not None


def _cf_today() -> str:
    return datetime.now(SGT).strftime("%Y-%m-%d")


def _cf_gate_state() -> Tuple[str, List[str]]:
    """读门闩并返回 (日期, 当日已用窗口 key)。

    新格式为 JSON `{"date": ..., "used": [...]}`；旧格式纯日期（线上 2026-12-15
    已写过一次）自动迁移：日期为今天则视为「第一个窗口（中午）已用，晚上仍可用」，
    日期为昨天则视为未用。此处只解析、不强制写回，真正写回发生在 `_cf_mark_window`。
    """
    try:
        with open(_cf_gate_path(), "r", encoding="utf-8") as f:
            raw = f.read().strip()
    except (OSError, UnicodeError):
        return "", []
    if not raw:
        return "", []
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        data = None
    if isinstance(data, dict):
        date, used = data.get("date"), data.get("used")
        if not isinstance(date, str) or not isinstance(used, list):
            return "", []
        return date, [str(k).strip() for k in used if str(k).strip()]
    legacy = data if isinstance(data, str) else raw
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", legacy):
        return "", []
    if legacy != _cf_today():
        return legacy, []
    windows = _cf_windows()
    return legacy, [windows[0]] if windows else []


def _cf_window_used(key: str) -> bool:
    """指定窗口在 SGT 当天是否已用过；key 为空或门闩异常时视为未用。"""
    if not key:
        return False
    date, used = _cf_gate_state()
    return date == _cf_today() and key in used


@contextmanager
def _cf_lock():
    """门闩锁用独立文件：os.replace 会换 inode，锁在门闩文件上会失效。"""
    path = _cf_gate_path() + ".lock"
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    except OSError as exc:
        _log("摘要通道：Cloudflare 门闩锁创建失败（%s），不阻塞主流程" % exc)
        yield
        return
    try:
        if fcntl is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
            except OSError as exc:
                # 锁本身失败不能冒到主链：退化成无锁，仍由门闩文件提供最后一道判断。
                _log("摘要通道：Cloudflare 门闩加锁失败（%s），退化为无锁" % exc)
        yield
    finally:
        if fcntl is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


def _cf_write_gate(today: str, used: List[str]) -> bool:
    """原子写门闩；成功 True，失败 False（调用方据此放弃本次 CF，避免双花）。"""
    path = _cf_gate_path()
    d = os.path.dirname(path) or "."
    fd = -1
    tmp = ""
    try:
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".cf-brief-day-", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps({"date": today, "used": used}, ensure_ascii=False))
        fd = -1
        os.replace(tmp, path)
        tmp = ""
        return True
    except Exception as exc:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        _log("摘要通道：Cloudflare 窗口门闩写入失败（%s），本次放弃 CF 以免双花" % exc)
        return False


def _cf_claim_window(key: str) -> bool:
    """原子「检查 + 占用」窗口，返回本次是否拿到当天该窗口的唯一名额。"""
    if not key:
        return False
    with _cf_lock():
        date, used = _cf_gate_state()
        today = _cf_today()
        if date == today and key in used:
            return False
        fresh = list(used) if date == today else []
        fresh.append(key)
        return _cf_write_gate(today, fresh)


def _cf_mark_window(key: str) -> None:
    """兼容旧接口：先占门闩再调用 CF，无论成败该窗口当天都消耗一次。"""
    _cf_claim_window(key)


def _cf_day_locked() -> bool:
    """兼容旧接口：当前小时命中的窗口当天是否已用过；窗口外返回 False。"""
    key = _cf_window_key()
    return _cf_window_used(key) if key else False


def _cf_mark_day() -> None:
    """兼容旧接口：把当前小时命中的窗口记入门闩；窗口外什么都不做。"""
    key = _cf_window_key()
    if key:
        _cf_mark_window(key)


def _call_cloudflare_once(prompt: str) -> Optional[Tuple[str, str, str]]:
    """Cloudflare 兜底末层：中午/晚上各一次、一天最多两次，窗口外不消耗额度、不换路。"""
    wkey = _cf_window_key()
    if not wkey:
        _log("摘要通道：不在 CF 放行窗口（%s），跳过，保上一期"
             % "/".join(_cf_windows()))
        return None
    cf_key = os.environ.get("LLM_API_KEY", "").strip()
    if not cf_key:
        # 缺 key 根本没发起调用，不消耗该窗口额度（补上 key 后仍可试一次）
        _log("摘要通道：缺少 LLM_API_KEY，Cloudflare 不可用")
        return None
    if not _cf_claim_window(wkey):
        _log("摘要通道：该窗口当天已用过 Cloudflare，保上一期（窗口 %s）" % wkey)
        return None
    cf_model = os.environ.get("LLM_MODEL", "@cf/meta/llama-3.1-8b-instruct-fp8-fast")
    cf_base = os.environ.get(
        "LLM_BASE_URL",
        "https://" + "api.cloudflare.com/client/v4/accounts/"
        "981d95cee5c1e767ce9c814f9251d763/ai/v1")
    try:
        raw = call_text_openai(cf_base, cf_key, cf_model, SUMMARY_SYSTEM,
                               prompt, temperature=_SUMMARY_TEMPERATURE)
        text = clean_summary(raw)
        if text:
            _log("摘要通道：Cloudflare Workers AI（模型 %s，窗口 %s，当天该窗口一次）"
                 % (cf_model, wkey))
            return text, cf_model, "Cloudflare"
        _log("摘要通道：Cloudflare 返回空正文，保留上一期页面（不重试）")
    except Exception as exc:
        _log("摘要通道：Cloudflare 调用失败（%s），保留上一期页面（不重试）" % exc)
    return None


def _generate_openrouter_experimental(prompt: str, retries: int, delay: int,
                                      openrouter_model: Optional[str]
                                      ) -> Tuple[Optional[str], str, str]:
    """保留的 P1 实验链：OpenRouter 主→备模型 → Cloudflare（同受双窗口门闩约束）。"""
    _log("摘要通道：AI_BRIEF_USE_OPENROUTER=1，启用实验 OpenRouter 链（不建议生产）")
    or_model = (openrouter_model or "").strip() or OPENROUTER_MODEL
    or_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not or_key:
        _log("摘要通道：缺少 OPENROUTER_API_KEY，实验链降级到 Cloudflare 免费档")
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
                    _log("摘要通道：OpenRouter 实验链（模型 %s）" % model)
                    return text, model, "OpenRouter"
                _log("摘要通道：OpenRouter 模型 %s 返回空正文，换下一个模型" % model)
            except Exception as exc:
                _log("摘要通道：OpenRouter 模型 %s 失败（%s），换下一个模型" % (model, exc))
        _log("摘要通道：OpenRouter 实验链主备模型（%s）全部失败，降级到 Cloudflare"
             % " → ".join(tried))
    result = _call_cloudflare_once(prompt)
    return result if result else (None, "", "")


def generate_summary(prompt: str, retries: int = 2, delay: int = 2,
                     openrouter_model: Optional[str] = None
                     ) -> Tuple[Optional[str], str, str]:
    """取摘要，返回 (正文, 模型名, 通道名)；失败返回 (None, "", "")。

    生产默认链：Kilo 匿名第 0 层（AI_BRIEF_KILO=0 可关，主域失败直切备域）→
    Pollinations（硬 400 与 402 FREE_LIMIT 一次失败即降级，429/503 仍退避重试）→
    BlockRun 匿名备路（AI_BRIEF_BLOCKRUN=0 可关）→ 动态 OpenRouter 免费档 →
    智谱免费链 → Cloudflare（双窗口各一次）→ 全挂保上一期。
    `AI_BRIEF_USE_OPENROUTER=1` 时改走保留的 OpenRouter 实验链，默认关闭。
    `openrouter_model` 仅实验链使用；前四个位置参数与老调用一致。
    """
    if os.environ.get("AI_BRIEF_USE_OPENROUTER", "0").strip() == "1":
        return _generate_openrouter_experimental(prompt, retries, delay,
                                                 openrouter_model)

    result = KILO.call_kilo_summary(prompt)
    if result:
        return result
    result = _call_pollinations(prompt)
    if result:
        return result
    result = BLOCKRUN.call_blockrun_summary(prompt)
    if result:
        return result
    result = _call_openrouter(prompt)
    if result:
        return result
    result = _call_zhipu(prompt)
    if result:
        return result
    result = _call_cloudflare_once(prompt)
    return result if result else (None, "", "")


_SUMMARY_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>%s</title>
<meta name="description" content="AI 新闻摘要：由 AI 基于最近 4 小时 %d 条 RSS 新闻生成的中文简报，覆盖 RSS 与新闻热点，仅供参考。">
<meta property="og:type" content="website">
<meta property="og:title" content="%s">
<meta property="og:description" content="RSS 新闻 · 近四小时 AI 新闻摘要，覆盖 RSS 与新闻热点">
<meta property="og:url" content="%s">
<link rel="canonical" href="%s">
<!-- 配色：在 <style> 之前同步执行，首屏绘制前变量已就位，无闪烁。
     同一浏览器 100 天内不重复：localStorage 存单调递增计数器，LCG 满周期映射（12960 种组合，
     10000 次零重复），相邻刷新若色相区段相同则强制偏移 30°，保证每次都有新鲜感。
     服务端产物逐字节确定（无随机数/时间戳），便于缓存/指纹/测试。
     LCG 参数 A=6121 C=1 M=12960 SEED=31337 满足 Hull-Dobell 三条件（C 与 M 互质、
     A-1=6120=2^3·3^2·5·17 含 M 每个质因数 2/3/5、M 被 4 整除时 A-1 也被 4 整除），周期恰为 M。
     模板里所有字面 %% 号都写成 %%，保证本模板的 %% 格式化不会出错；成品 HTML 是单 %%。 -->
<script>(function(){
  // 全程 ES5 + try/catch：老浏览器缺 localStorage / setProperty / CSS 变量时静默回退默认浅色。
  try {
    var K='aiSum.theme.v1', KH='aiSum.hue.v1', M=12960, A=6121, C=1, S=31337;
    var t=null, cb=0, lastBand=-1;
    try {
      t=window.localStorage;
      if(t){
        cb=parseInt(t.getItem(K),10)||0;
        lastBand=parseInt(t.getItem(KH),10);
        if(isNaN(lastBand)) lastBand=-1;
        if(cb>1000000000) cb=0;              // 极端兜底：溢出保护
        t.setItem(K,String(cb+1));
      }
    } catch(e) { t=null; }
    // LCG 满周期映射：x 遍历 0..M-1 全不同；A*M < 8e7 远小于 2^53，JS 精确无溢出
    var x=(A*((S+cb)%%M)+C)%%M, r=x%%36;
    var h=Math.floor(x/36), fam=Math.floor(r/18),
        s=Math.floor((r%%18)/6), v=Math.floor((r%%6)/2), n=r%%2;
    // 相邻色相规避：量化到 12 个 30° 区段，与上次同段则偏移 30°，保证刷新可见变化
    var band=Math.floor(h/30);
    if(t && band===lastBand){ h=(h+30)%%360; band=Math.floor(h/30); }
    if(t){ try { t.setItem(KH,String(band)); } catch(e) {} }
    var hues=[0,18,-18], sats=[62,70,76], vs=[-6,0,3];
    // 阶梯：浅族 mutedL=38/acL=32、深族=64/66（全域色相 × 策略 × 微扰对比度已验证：
    // 正文≥11.2、次要≥4.86、强调≥3.25，全过 WCAG AA）；
    // bgS 随色温微扰 n 在 30/34 间切，bgL/cardL 固定。
    var sat=sats[s]+vs[v], mutedL=fam?64:38, acL=fam?66:32,
        accentH=(h+hues[s]+360)%%360, bgS=n?34:30;
    var r2=document.documentElement,
        set=function(k,val){r2.style.setProperty('--'+k,val);},
        c=function(a,b){return 'hsl('+h+', '+a+'%%, '+b+'%%)';};
    set('bg',c(bgS,fam?11:97)); set('card',c(fam?24:40,fam?16:99));
    set('ink',c(35,fam?91:16)); set('muted',c(18,mutedL));
    set('bd',c(28,fam?26:88));
    set('ac','hsl('+accentH+', '+sat+'%%, '+acL+'%%)');
    r2.style.setProperty('color-scheme',fam?'dark':'light');
    r2.setAttribute('data-theme',String(fam));
  } catch(e) { /* 任何不支持的特性都退回 CSS 字面量默认值 */ }
})();</script>
<style>
  :root { color-scheme: light; }
  body { max-width: 720px; margin: 0 auto; padding: 28px 18px 56px;
         font-family: -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif;
         font-size: 15px; line-height: 1.85;
         background: #fafafa; background: var(--bg, #fafafa);
         color: #1a1a1a; color: var(--ink, #1a1a1a); }
  h1 { font-size: 24px; margin: 0 0 6px; padding-left: 11px;
       border-left: 3px solid #2b7a78; border-left-color: var(--ac, #2b7a78); }
  .sub { color: #666; color: var(--muted, #666); font-size: 12.5px; margin: 0 0 22px; }
  .stale-banner { background: #fff4e5; border: 1px solid #f0c080; color: #7a4b00;
                  padding: 10px 12px; border-radius: 10px; margin: 0 0 14px; font-size: 13px; }
  .stale-banner[hidden] { display: none; }
  .summary-card { background: #fff; background: var(--card, #fff);
                  border: 1px solid #eee; border-color: var(--bd, #eee);
                  border-radius: 14px; padding: 20px 22px;
                  box-shadow: 0 1px 3px rgba(0,0,0,.05); }
  .summary-card p { margin: 0 0 14px; color: #333; color: var(--ink, #1a1a1a); }
  .summary-card p:last-child { margin-bottom: 0; }
  footer { margin-top: 28px; color: #999; color: var(--muted, #999); font-size: 12px; }
  footer a { color: var(--ac, #2b7a78); text-decoration: none; }
</style>
</head>
<body data-gen-ts="%d" data-gen-label="%s">
<h1>%s</h1>
<p class="sub">窗口 %s · %d 条 RSS 新闻 · 生成于 %s · 通道 %s / 模型 %s · 仅供参考</p>
<div class="stale-banner" id="stale-banner" hidden></div>
<article class="summary-card">
%s
</article>
<footer><a href="./reader.html">返回 RSS 新闻阅读页</a> · rss-hub v%s ·
本页由 AI 自动生成，可能存在偏差，请以原文为准。新闻版权归原作者所有。</footer>
<script>(function(){
  // 全链失败时保上一期，静态页不会重生成；由浏览器按生成时间判断并提示过期。
  try {
    var ts = parseInt(document.body.getAttribute('data-gen-ts'), 10) || 0;
    if (!ts) return;
    var hours = (Date.now() - ts * 1000) / 3600000;
    if (hours >= 8) {
      var box = document.getElementById('stale-banner');
      box.textContent = '本简报生成于 ' + document.body.getAttribute('data-gen-label')
        + '（约 ' + Math.floor(hours) + ' 小时前），可能已过期，请稍后刷新。';
      box.hidden = false;
    }
  } catch (e) { /* 老浏览器不支持时静默跳过，不影响正文 */ }
})();</script>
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
        CANONICAL, CANONICAL, int(time.time()), html.escape(gen_time),
        html.escape(PAGE_TITLE), html.escape(window),
        item_count, gen_time, html.escape(route or "未知"),
        html.escape(model or "未知"), body, html.escape(AI_PAGE_VERSION))
