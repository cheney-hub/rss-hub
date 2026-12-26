#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI 模型注册表：让「哪些模型现在能用」变成可热更新的运行数据。

为什么不放代码常量：免费模型的名字、额度、限流每周都在变，硬编码成默认链
会让 2026-12-15 那种「4.7 免费档持续 429、4.5-flash 也 429、4-flash 正常」
的事故只能靠人工改代码发现。这里把探测结果写进一个 JSON，生产链每次调用
都读它；探测脚本挂周任务更新，代码里的静态链只作为注册表缺失/过期时的兜底。

约定：
  * 文件默认 `/var/lib/rss-hub-models/ai-models.json`（systemd StateDirectory，
    重启不丢），可用 `AI_MODEL_REGISTRY` 覆盖；
  * `generated_at` 超过 MAX_AGE_HOURS 视为过期，生产链退回静态默认，
    避免某周探测挂了还拿旧榜单当作「实测可用」；
  * 并发写用文件锁 + 同目录 mkstemp + os.replace，简报与热点榜可能同时落结果；
  * 所有读写失败都吞掉并回退默认值 —— 注册表是加速器，不是单点故障。
"""
import json
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

try:
    import fcntl                      # Linux/Pi：真文件锁
except ImportError:                   # Windows 单测：没有 fcntl，用线程锁兜底
    fcntl = None

SGT = timezone(timedelta(hours=8))
SCHEMA = 1
DEFAULT_PATH = "/var/lib/rss-hub-models/ai-models.json"
MAX_AGE_HOURS = 24 * 10              # 周更 + 3 天容错；超过就当没有实测数据
COOLDOWN_MINUTES = 120               # 429 / 额度耗尽的模型先歇两小时

# 唯一模型名真源：Kilo 匿名网关明确模型（绝不使用 kilo-auto/free 自动路由）。
KILO_MODEL = "upstage/solar-mini-4-5-free"

# 静态兜底链：只有在注册表缺失、损坏或过期时才用。顺序按 2026-12-15 实测。
DEFAULT_MODELS = {
    "zhipu": ["glm-4.5-flash", "glm-4-flash-250414", "glm-4-flash",
              "glm-4.7-flash"],
    "openrouter": [],
    "pollinations": ["openai-fast"],
    "kilo": [KILO_MODEL],
}
_USABLE = {"ok", "degraded"}
_LOCK = threading.RLock()


def now_iso() -> str:
    """当前 SGT 时间的 ISO 串，作为 generated_at / checked_at 的统一格式。"""
    return datetime.now(SGT).replace(microsecond=0).isoformat()


def _path(path: Optional[str] = None) -> str:
    custom = (path or os.environ.get("AI_MODEL_REGISTRY", "")).strip()
    return custom or DEFAULT_PATH


def empty_registry() -> Dict[str, Any]:
    """返回「没有实测数据」的空壳：generated_at 为空必然判过期，触发静态兜底。"""
    return {
        "schema": SCHEMA,
        "generated_at": "",
        "source": "default",
        "providers": {
            name: {"models": [], "active": list(models)}
            for name, models in DEFAULT_MODELS.items()
        },
    }


@contextmanager
def _exclusive(path: str):
    """跨进程串行写注册表；Windows 无 fcntl 时退化成进程内线程锁。"""
    # 不代建目录：生产路径由 deploy.sh 建好；单测里若目录不存在就自然失败回退，
    # 避免无关用例在跑测试时偷偷往开发机上造 /home/user/pi-pipeline。
    handle = open(path + ".lock", "a+")
    try:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        with _LOCK:
            yield
    finally:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def _parse_time(value: Any) -> Optional[datetime]:
    """解析 ISO 时间；缺时区按 SGT，坏值返回 None（宁可当作没有时间）。"""
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(raw)
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=SGT)
    return dt.astimezone(SGT)


def load(path: Optional[str] = None) -> Dict[str, Any]:
    """读注册表；任何异常都返回空壳，绝不让生产链因为旁路数据崩掉。"""
    try:
        with open(_path(path), "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if (not isinstance(data, dict) or data.get("schema") != SCHEMA
                or not isinstance(data.get("providers"), dict)):
            return empty_registry()
        return data
    except (OSError, ValueError, TypeError, UnicodeError):
        return empty_registry()


def _write_unlocked(data: Dict[str, Any], target: str) -> bool:
    """调用方已持锁时的原子写；独立拆出，避免 note_result 里嵌套 flock 自锁。"""
    payload = dict(data)
    payload["schema"] = SCHEMA
    payload["updated_at"] = now_iso()
    handle_fd = -1
    tmp = ""
    try:
        directory = os.path.dirname(target) or "."
        handle_fd, tmp = tempfile.mkstemp(
            dir=directory, prefix=".ai-models-", suffix=".tmp")
        with os.fdopen(handle_fd, "w", encoding="utf-8") as handle:
            handle_fd = -1
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, target)
        return True
    except (OSError, ValueError, TypeError):
        if handle_fd >= 0:
            try:
                os.close(handle_fd)
            except OSError:
                pass
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return False


def save(data: Dict[str, Any], path: Optional[str] = None) -> bool:
    """原子写注册表；成功 True，失败 False（调用方只记日志，不改变主流程）。"""
    target = _path(path)
    try:
        with _exclusive(target):
            return _write_unlocked(data, target)
    except (OSError, ValueError, TypeError):
        return False


def is_fresh(data: Dict[str, Any], now: Optional[datetime] = None) -> bool:
    """generated_at 在容差窗口内才算实测数据；未来时间也视为新鲜（时钟漂移友好）。"""
    stamp = _parse_time(data.get("generated_at"))
    if stamp is None:
        return False
    current = now or datetime.now(SGT)
    if current.tzinfo is None:
        current = current.replace(tzinfo=SGT)
    return current - stamp <= timedelta(hours=MAX_AGE_HOURS)


def _model_rows(data: Dict[str, Any], provider: str) -> List[Dict[str, Any]]:
    section = data.get("providers", {}).get(provider, {})
    if not isinstance(section, dict):
        return []
    rows = section.get("models", [])
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _usable(row: Dict[str, Any], now: datetime) -> bool:
    name = str(row.get("name", "")).strip()
    status = row.get("status")
    if not name or (status not in _USABLE and status != "rate_limited"):
        return False
    until = _parse_time(row.get("cooldown_until"))
    return not (until is not None and until > now)


def ordered_models(provider: str, default: Optional[List[str]] = None,
                   path: Optional[str] = None) -> List[str]:
    """按实测评分返回可用模型名；注册表过期/无可用项时回退静态默认链。"""
    fallback = list(default if default is not None else DEFAULT_MODELS.get(provider, []))
    data = load(path)
    if not is_fresh(data):
        return fallback
    current = datetime.now(SGT)
    ranked = []
    for row in _model_rows(data, provider):
        if _usable(row, current):
            try:
                score = float(row.get("score", 0))
            except (TypeError, ValueError):
                score = 0.0
            ranked.append((score, str(row["name"]).strip()))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    selected = [name for _, name in ranked]
    # 动态链只列了一个模型时，运行时 429 就无路可退；始终补上静态默认做末端兜底，
    # 顺序是「本周实测可用的排前面，老默认殿后」，既不浪费新模型也不锁死单点。
    for name in fallback:
        if name not in selected:
            selected.append(name)
    return selected


def _score(row: Dict[str, Any]) -> float:
    """评分：可用 + 成功率 + 未报告额度的保守分 + 延迟加分；不可用直接 0。"""
    if row.get("status") not in _USABLE:
        return 0.0
    good = int(row.get("successes", 0))
    bad = int(row.get("failures", 0))
    rate = good / float(good + bad) if good + bad else 0.5
    quota = row.get("quota") if isinstance(row.get("quota"), dict) else {}
    bonus = 10.0 if quota.get("source") == "header" else 0.0
    try:
        latency_penalty = min(10.0, float(row.get("latency_ms", 0)) / 1000.0)
    except (TypeError, ValueError):
        latency_penalty = 0.0
    return round(max(0.0, 60.0 + 30.0 * rate + bonus - latency_penalty), 2)


def _refresh_active(entry: Dict[str, Any]) -> None:
    """重算某项 provider 的 active 列表，供人工排障与自动化报告直接读。"""
    current = datetime.now(SGT)
    ranked = []
    for row in entry.get("models", []):
        if _usable(row, current):
            try:
                score = float(row.get("score", 0))
            except (TypeError, ValueError):
                score = 0.0
            ranked.append((score, str(row["name"]).strip()))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    entry["active"] = [name for _, name in ranked]


def note_result(provider: str, model: str, ok: bool, *, reason: str = "",
                latency_ms: int = 0, quota: Optional[Dict[str, Any]] = None,
                path: Optional[str] = None) -> bool:
    """记录一次生产调用的实测结果；失败会更新状态与冷却，不改 generated_at。"""
    target = _path(path)
    try:
        with _exclusive(target):
            data = load(target)
            if not data.get("generated_at"):
                data = empty_registry()
            providers = data.setdefault("providers", {})
            entry = providers.setdefault(provider, {"models": [], "active": []})
            rows = entry.setdefault("models", [])
            row = next((r for r in rows if r.get("name") == model), None)
            if row is None:
                row = {"name": model, "successes": 0, "failures": 0}
                rows.append(row)
            stamp = now_iso()
            _apply_result(row, ok, reason, latency_ms, quota, stamp)
            _refresh_active(entry)
            return _write_unlocked(data, target)
    except (OSError, ValueError, TypeError):
        return False


def _apply_result(row: Dict[str, Any], ok: bool, reason: str,
                  latency_ms: int, quota: Optional[Dict[str, Any]], stamp: str) -> None:
    """把单次结果合并进模型行，函数保持短小以过 60 行门禁。"""
    row["last_checked"] = stamp
    if latency_ms:
        row["latency_ms"] = int(latency_ms)
    if quota:
        row["quota"] = quota
    if ok:
        row["status"] = "ok"
        row["successes"] = int(row.get("successes", 0)) + 1
        row["last_ok"] = stamp
        row.pop("cooldown_until", None)
        row.pop("last_error", None)
    else:
        row["failures"] = int(row.get("failures", 0)) + 1
        row["last_error"] = str(reason)[:300]
        limited = "429" in str(reason) or "rate" in str(reason).lower()
        row["status"] = "rate_limited" if limited else "error"
        if limited:
            row["cooldown_until"] = (
                datetime.now(SGT) + timedelta(minutes=COOLDOWN_MINUTES)
            ).replace(microsecond=0).isoformat()
    row["score"] = _score(row)
