#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每周 AI 免费模型探测器（v1.34.0）。

职责只有一件：把「现在到底哪些免费模型能出中文正文」实测一遍，写进
ai_model_registry.py 的注册表，供 ai_summary / hot_ai 下次调用直接读。
不碰 Cloudflare 窗口门闩、不改页面产物、不在探测失败时影响生产链。

候选来源：
  * 智谱：官方免费基线 + 文档 `/models/free/` 链接 + `/api/paas/v4/models`；
  * OpenRouter：`/api/v1/models` 里 `:free` 且定价为 0 的非 reasoning 模型；
  * Pollinations：`/models` 的 name 与 aliases（匿名档，实测多半 400，仍留证据）；
  * Kilo：注册表明确模型 `upstage/solar-mini-4-5-free`（匿名网关，无自动路由）。

探测用与生产同语义的 3 条合成新闻 prompt + max_tokens=1200，单模型超时 25 秒，
总预算 600 秒硬截止；判废优先级 reasoning_tokens > finish_reason=length > 空正文，
严格 JSON 探测再加一道双门，记录 HTTP 码、延迟、额度与证据，按评分写入 active。
额度未报告的模型按保守分处理，绝不假设「同一家的模型额度相同」。
"""
import argparse
import json
import os
import re
import tempfile
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Sequence, Tuple

import ai_model_registry as MR
import ai_summary as AS

DOCS_URL = "https://" + "docs.bigmodel.cn/cn/guide/start/model-overview"
POLLINATIONS_MODELS_URL = "https://" + "text.pollinations.ai/models"
# 生产同语义 prompt：SUMMARY_SYSTEM + _SUMMARY_TAIL 由 build_summary_prompt 拼好，
# 避免周探测复制一份提示词后与生产漂移。3 条合成 RSS 条目即可暴露 reasoning 假阳性。
_PROBE_ITEMS = [
    {"source": "探测源甲", "title": "城市轨道新线开通",
     "summary": "新线连接两个行政区，首日客流平稳。"},
    {"source": "探测源乙", "title": "春季展会发布议程",
     "summary": "主办方公布论坛与展区安排，报名通道已开放。"},
    {"source": "探测源丙", "title": "海岛风电场完成并网",
     "summary": "项目装机容量提升，配套储能同步投运。"},
]
PROBE_PROMPT = AS.build_summary_prompt(_PROBE_ITEMS)
JSON_PROBE_PROMPT = '只输出严格 JSON：{"ok":true}，不要任何解释或代码围栏'
PROBE_MAX_TOKENS = 1200
PROBE_TIMEOUT = 25
PROBE_TOTAL_BUDGET_SEC = 600
_DEADLINE: Optional[float] = None
ZHIPU_BASELINE = ("glm-4-flash-250414", "glm-4.5-flash", "glm-4-flash",
                  "glm-4.7-flash")
ZHIPU_BLACKLIST = {"glm-4-flashx", "glm-z1-flash", "glm-4.1v-thinking-flash"}
MAX_PROBES = {"zhipu": 8, "openrouter": 8, "pollinations": 6, "kilo": 1}
# 代码内巡检读的路径集中成常量，单测可整体改到临时目录，不碰 Pi 真实产物。
SERVICE_DIR = "/etc/systemd/system/"
BRIEF_OUT = "/dev/shm/rss-hub/ai-brief.html"
RADAR_OUT = "/dev/shm/rss-hub/ai-radar.json"
CF_GATE = "/dev/shm/rss-hub/.cf-brief-day"
CHECK_REPORT = "/var/lib/rss-hub-models/weekly-check.json"
WATCHED_SERVICES = ("ai-brief.service", "hot-topics.service", "m-landing.service")
_HEADERS = {"User-Agent": "rss-hub-model-probe/1.0"}


def _log(msg: str) -> None:
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    print("[model-probe %s] %s" % (stamp, msg), flush=True)


def _http_get(url: str, headers: Optional[Dict[str, str]] = None,
              timeout: int = 25) -> str:
    """GET 文本；失败抛异常，由各 discover 函数吞掉并继续其它来源。"""
    all_headers = dict(_HEADERS)
    if headers:
        all_headers.update(headers)
    request = urllib.request.Request(url, headers=all_headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", "ignore")


def _dedupe(items: Sequence[str]) -> List[str]:
    out: List[str] = []
    for name in items:
        clean = str(name).strip()
        if clean and clean not in out:
            out.append(clean)
    return out


def _json_ok(text: str) -> bool:
    """热点雷达要严格 JSON；能写中文不等于能出合法 JSON，周探测要一并验。"""
    raw = str(text or "").strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return False
    return isinstance(data, dict) and data.get("ok") is True


def _key(provider: str) -> str:
    names = {
        "zhipu": ("ZHIPU_API_KEY", "BIGMODEL_API_KEY"),
        "openrouter": ("OPENROUTER_API_KEY",),
        "pollinations": ("POLLINATIONS_API_KEY",),
    }
    for name in names.get(provider, ()):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def _zhipu_allowed(model: str) -> bool:
    """官方免费基线以外的候选过滤：只收文本 GLM，排除黑名单视觉/推理模型。"""
    return (model.startswith("glm") and not model.startswith("cog")
            and model not in ZHIPU_BLACKLIST)


def discover_zhipu() -> List[str]:
    """官方免费基线前置，文档/模型列表只补新名字；黑名单不进文本探测。"""
    names: List[str] = list(ZHIPU_BASELINE)
    try:
        page = _http_get(DOCS_URL)
        for slug in re.findall(r"/cn/guide/models/free/([a-z0-9.\-]+)", page):
            model = slug.lower()
            if not _zhipu_allowed(model):
                continue
            names.append(model)
            if model.startswith("glm-4-flash-"):
                names.append("glm-4-flash")       # 官方长名与 API 短别名都试
    except Exception as exc:
        _log("智谱免费文档读取失败（%s），继续用模型列表" % exc)
    try:
        key = _key("zhipu")
        headers = {"Authorization": "Bearer " + key} if key else None
        data = json.loads(_http_get(AS.ZHIPU_ENDPOINT + "models", headers))
        for row in data.get("data", []) if isinstance(data, dict) else []:
            model = str(row.get("id", "")).strip()
            if model and ("flash" in model or "free" in model):
                names.append(model)
    except Exception as exc:
        _log("智谱模型列表读取失败（%s），继续已发现的候选" % exc)
    return _dedupe([n for n in names if _zhipu_allowed(n)])[:MAX_PROBES["zhipu"]]


def discover_openrouter() -> List[str]:
    """只取 :free 且定价字段为 0 的模型；跳过 ~ 别名与新近 reasoning 噪声。"""
    try:
        key = _key("openrouter")
        headers = {"Authorization": "Bearer " + key} if key else {}
        data = json.loads(_http_get(AS.OPENROUTER_ENDPOINT + "/models", headers))
    except Exception as exc:
        _log("OpenRouter 模型列表读取失败（%s），本周跳过该通道" % exc)
        return []
    rows: List[Tuple[int, str]] = []
    for row in data.get("data", []) if isinstance(data, dict) else []:
        model = str(row.get("id", "")).strip()
        pricing = row.get("pricing") if isinstance(row.get("pricing"), dict) else {}
        if not model.endswith(":free") or model.startswith("~"):
            continue
        low = model.lower()
        if any(tok in low for tok in ("reasoning", "thinking", "openrouter/free")):
            continue
        if str(pricing.get("prompt", "0")) not in ("0", "0.0", ""):
            continue
        rows.append((int(row.get("created", 0) or 0), model))
    rows.sort(key=lambda item: (-item[0], item[1]))
    return _dedupe([name for _, name in rows])[:MAX_PROBES["openrouter"]]


def discover_pollinations() -> List[str]:
    """匿名档 name + aliases 全收；当前 openai-fast 固定 400，探测留证即可。"""
    try:
        data = json.loads(_http_get(POLLINATIONS_MODELS_URL))
    except Exception as exc:
        _log("Pollinations 模型列表读取失败（%s），用静态默认" % exc)
        return list(MR.DEFAULT_MODELS["pollinations"])
    names: List[str] = []
    for row in data if isinstance(data, list) else []:
        if not isinstance(row, dict):
            continue
        names.append(str(row.get("name", "")))
        names.extend(str(item) for item in row.get("aliases", []) or [])
    caps = MAX_PROBES["pollinations"]
    return [name for name in _dedupe(names) if name][:caps]


def discover_kilo() -> List[str]:
    """Kilo 匿名网关只有注册表明确模型，不走自动路由。"""
    return [MR.KILO_MODEL]


def _probe_params(provider: str) -> Tuple[str, Optional[Dict[str, Any]], bool, str]:
    """返回 (base, extra_body, include_system, path)，四通道的请求口径集中在这里。"""
    if provider == "zhipu":
        return AS.ZHIPU_ENDPOINT, {"thinking": {"type": "disabled"},
                                   "stream": False}, True, "/chat/completions"
    if provider == "openrouter":
        return AS.OPENROUTER_ENDPOINT, None, True, "/chat/completions"
    if provider == "kilo":
        return AS.KILO_ENDPOINT, None, True, "/chat/completions"
    return AS.POLLINATIONS_ENDPOINT, None, False, ""


def _probe_anonymous(provider: str) -> bool:
    """仅 Kilo 匿名网关不发 Authorization / HTTP-Referer / X-Title。"""
    return provider == "kilo"


def _reasoning_tokens(meta: Dict[str, Any]) -> int:
    """从 usage.completion_tokens_details 里取 reasoning_tokens，缺值返回 0。"""
    usage = meta.get("usage") if isinstance(meta.get("usage"), dict) else {}
    details = usage.get("completion_tokens_details")
    if not isinstance(details, dict):
        return 0
    try:
        return int(details.get("reasoning_tokens") or 0)
    except (TypeError, ValueError):
        return 0


def _probe_verdict(text: str, meta: Dict[str, Any]) -> Tuple[str, str]:
    """判废优先级：reasoning_tokens>0 → finish_reason=length → 空正文 → ok。"""
    if _reasoning_tokens(meta) > 0:
        return "reasoning", "reasoning_tokens > 0，推理型模型假阳性"
    if str(meta.get("finish_reason") or "") == "length":
        return "truncated", "finish_reason=length（正文可能被截断）"
    if not str(text or "").strip():
        return "empty", "content 为空"
    return "ok", ""


def _error_code(exc: Exception) -> int:
    code = getattr(exc, "code", None)
    if isinstance(code, int):
        return code
    detail = AS._error_detail(exc)
    for candidate in (400, 402, 403, 429, 500, 502, 503):
        if str(candidate) in detail:
            return candidate
    return 0


def _quota_hint(meta: Dict[str, Any]) -> Dict[str, Any]:
    """响应头里的剩余额度优先；没报告就明确标成 unreported，不假装额度相同。"""
    headers = {str(k).lower(): v for k, v in (meta.get("headers") or {}).items()}
    for key in ("x-ratelimit-remaining", "ratelimit-remaining-requests",
                "x-ratelimit-remaining-requests"):
        if key in headers:
            try:
                return {"remaining": int(headers[key]), "limit": None,
                        "source": "header"}
            except (TypeError, ValueError):
                pass
    return {"remaining": None, "limit": None, "source": "unreported"}


def _record(name: str, ok: bool, status: str, *, code: int = 0,
            latency_ms: int = 0, finish_reason: str = "",
            quota: Optional[Dict[str, Any]] = None,
            error: str = "",
            json_ok: Optional[bool] = None,
            reasoning_tokens: int = 0) -> Dict[str, Any]:
    if json_ok is False:
        ok, status = False, "json_invalid"
        error = error or "能出中文正文，但严格 JSON 探测失败"
    row: Dict[str, Any] = {
        "name": name,
        "status": status,
        "http_code": code,
        "latency_ms": latency_ms,
        "finish_reason": finish_reason,
        "quota": quota or {"remaining": None, "limit": None, "source": "unreported"},
        "checked_at": MR.now_iso(),
    }
    if json_ok is not None:
        row["json_ok"] = json_ok
    if reasoning_tokens > 0:
        row["reasoning_tokens"] = reasoning_tokens
    row["score"] = _score(ok, row["quota"], latency_ms)
    if error:
        row["error"] = error[:200]
    return row


def _score(ok: bool, quota: Dict[str, Any], latency_ms: int) -> float:
    if not ok:
        return 0.0
    bonus = 10.0 if quota.get("source") == "header" else 0.0
    remaining = quota.get("remaining")
    if isinstance(remaining, int):
        bonus += 5.0 if remaining >= 5 else -10.0
    return round(max(0.0, 70.0 + bonus - min(10.0, latency_ms / 1000.0)), 2)


def _json_probe(provider: str, model: str, base: str,
                extra: Optional[Dict[str, Any]],
                include_system: bool, path: str) -> Optional[bool]:
    """智谱/Kilo 的严格 JSON 双门：_probe_verdict + _json_ok；其余通道返回 None。"""
    if provider not in ("zhipu", "kilo"):
        return None
    if provider == "kilo":
        extra = {"response_format": {"type": "json_object"}}
    raw_json, meta = AS.call_text_openai_detailed(
        base, _key(provider), model, AS.SUMMARY_SYSTEM, JSON_PROBE_PROMPT,
        max_tokens=PROBE_MAX_TOKENS, timeout=PROBE_TIMEOUT,
        extra_body=extra, include_system=include_system, path=path,
        anonymous=_probe_anonymous(provider))
    verdict, _ = _probe_verdict(raw_json, meta)
    return verdict == "ok" and _json_ok(raw_json)


def probe_one(provider: str, model: str) -> Dict[str, Any]:
    """单模型实测：生产同语义 prompt + 判废三态 + 严格 JSON 双门，不评内容质量。"""
    base, extra, include_system, path = _probe_params(provider)
    anonymous = _probe_anonymous(provider)
    started = time.monotonic()
    try:
        text, meta = AS.call_text_openai_detailed(
            base, _key(provider), model, AS.SUMMARY_SYSTEM, PROBE_PROMPT,
            max_tokens=PROBE_MAX_TOKENS, timeout=PROBE_TIMEOUT,
            extra_body=extra, include_system=include_system, path=path,
            anonymous=anonymous)
        latency = int((time.monotonic() - started) * 1000)
        quota = _quota_hint(meta)
        finish = str(meta.get("finish_reason") or "")
        reasoning = _reasoning_tokens(meta)
        verdict, error = _probe_verdict(text, meta)
        if verdict != "ok":
            return _record(model, False, verdict, code=200, latency_ms=latency,
                           finish_reason=finish, quota=quota, error=error,
                           reasoning_tokens=reasoning)
        json_ok = _json_probe(provider, model, base, extra,
                              include_system, path)
        return _record(model, True, "ok", code=200, latency_ms=latency,
                       finish_reason=finish, quota=quota, json_ok=json_ok,
                       reasoning_tokens=reasoning)
    except Exception as exc:
        latency = int((time.monotonic() - started) * 1000)
        code = _error_code(exc)
        status = "rate_limited" if code == 429 else "error"
        return _record(model, False, status, code=code, latency_ms=latency,
                       error="%s: %s" % (type(exc).__name__, exc))


def probe_provider(provider: str, discover) -> Dict[str, Any]:
    """发现 → 逐个探测 → 按评分排序；600 秒总预算硬截止，失败不影响同批。"""
    candidates = discover()
    _log("%s：发现 %d 个候选模型" % (provider, len(candidates)))
    rows = []
    for model in candidates:
        if _DEADLINE is not None and time.monotonic() >= _DEADLINE:
            _log("%s：已达 %ds 总预算，跳过剩余候选"
                 % (provider, PROBE_TOTAL_BUDGET_SEC))
            break
        row = probe_one(provider, model)
        rows.append(row)
        _log("%s %s -> %s（%dms，score=%s）"
             % (provider, model, row["status"], row["latency_ms"], row["score"]))
    rows.sort(key=lambda row: (-float(row.get("score", 0)), row["name"]))
    active = [row["name"] for row in rows if row["status"] == "ok"][:3]
    return {"models": rows, "active": active}


def build_registry() -> Dict[str, Any]:
    """汇总四家候选探测结果（含 Kilo 匿名明确模型），生成完整的新注册表。"""
    global _DEADLINE
    _DEADLINE = time.monotonic() + PROBE_TOTAL_BUDGET_SEC
    providers = {}
    for provider, discover in (("zhipu", discover_zhipu),
                               ("openrouter", discover_openrouter),
                               ("pollinations", discover_pollinations),
                               ("kilo", discover_kilo)):
        providers[provider] = probe_provider(provider, discover)
    return {"schema": MR.SCHEMA, "generated_at": MR.now_iso(),
            "source": "weekly-probe", "providers": providers}


def summarize(data: Dict[str, Any]) -> Dict[str, Any]:
    """给自动化与巡检报告读的精简摘要：本周可用 / 不可用模型各有哪些。"""
    out: Dict[str, Any] = {"generated_at": data.get("generated_at", ""),
                           "providers": {}}
    for provider, section in (data.get("providers") or {}).items():
        rows = section.get("models", []) if isinstance(section, dict) else []
        out["providers"][provider] = {
            "active": section.get("active", []) if isinstance(section, dict) else [],
            "ok": [row["name"] for row in rows if row.get("status") == "ok"],
            "failed": [row["name"] for row in rows if row.get("status") != "ok"],
        }
    return out


def _service_alignment() -> List[str]:
    """三个生产服务必须都读同一份注册表，否则周更只在一部分链上生效。"""
    issues = []
    expected = "AI_MODEL_REGISTRY=" + MR.DEFAULT_PATH
    for name in WATCHED_SERVICES:
        try:
            with open(os.path.join(SERVICE_DIR, name), encoding="utf-8") as handle:
                text = handle.read()
        except (OSError, UnicodeError) as exc:
            issues.append("%s 读不到（%s）" % (name, exc))
            continue
        if expected not in text:
            issues.append("%s 未指向 %s" % (name, MR.DEFAULT_PATH))
    return issues


def _page_alignment() -> List[str]:
    """检查页面版本、热点模式与 CF 门闩，确认周任务没有误伤线上产物。"""
    issues = []
    try:
        with open(BRIEF_OUT, encoding="utf-8") as handle:
            if AS.AI_PAGE_VERSION not in handle.read():
                issues.append("ai-brief.html 页脚版本不是 %s" % AS.AI_PAGE_VERSION)
    except (OSError, UnicodeError) as exc:
        issues.append("ai-brief.html 读不到（%s）" % exc)
    try:
        with open(RADAR_OUT, encoding="utf-8") as handle:
            radar = json.load(handle)
        mode = radar.get("mode") if isinstance(radar, dict) else None
        if mode not in ("ai", "keyword"):
            issues.append("ai-radar.json mode 异常（%s）" % mode)
    except (OSError, UnicodeError, ValueError, TypeError) as exc:
        issues.append("ai-radar.json 读不到（%s）" % exc)
    if not os.path.exists(CF_GATE):
        issues.append("CF 门闩不存在，需确认窗口尚未使用")
    return issues


def _write_report(report: Dict[str, Any]) -> bool:
    """巡检报告原子写到 StateDirectory；失败只记日志，不改变巡检结论。"""
    target = CHECK_REPORT
    fd, tmp = -1, ""
    try:
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(target) or ".",
                                   prefix=".weekly-check-", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            json.dump(report, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, target)
        return True
    except (OSError, ValueError, TypeError):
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
        return False


def check_health() -> Dict[str, Any]:
    """代码内巡检：注册表新鲜度 + 三服务指向 + 线上产物，写报告并返回结论。"""
    data = MR.load()
    fresh = MR.is_fresh(data)
    issues = [] if fresh else ["注册表缺失/损坏/过期，生产已回退静态链"]
    issues.extend(_service_alignment())
    issues.extend(_page_alignment())
    report = {
        "checked_at": MR.now_iso(),
        "ok": not issues,
        "registry_generated_at": data.get("generated_at", ""),
        "summary": summarize(data),
        "issues": issues,
    }
    written = _write_report(report)
    report["report_written"] = written
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="每周探测并更新免费 AI 模型注册表")
    parser.add_argument("--dry-run", action="store_true", help="只打印结果，不写注册表")
    parser.add_argument("--check", action="store_true",
                        help="只做代码内巡检，写 weekly-check.json，不做模型探测")
    args = parser.parse_args()
    if args.check:
        report = check_health()
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    data = build_registry()
    if args.dry_run:
        written = True
    else:
        written = MR.save(data)
        _log("注册表写入%s -> %s" % ("成功" if written else "失败",
                                  MR._path()))
    print(json.dumps(summarize(data), ensure_ascii=False, indent=2))
    return 0 if written else 1


if __name__ == "__main__":
    raise SystemExit(main())
