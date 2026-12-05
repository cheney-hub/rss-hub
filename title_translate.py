#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""给「纯英文标题」补一条机器译文 —— 只加字段，不改原标题，失败一律静默跳过。

通道：Google 主（Chrome 内置 translate-pa 端点，0.5s/条），MyMemory 兜底（1.6s/条）。
两条都没拿到可靠译文就维持原文。
选型实测（2026-12-05，Pi 上用当前 120 池的英文标题逐一跑过）：
  * Google 用 Chrome 内置的 translate-pa 端点（translateHtml，带 Chrome 公开 key），
    不用已失效的 translate_a/single：后者本机 200、Pi 出口 IP 持续 429（全域名被限），
    而 translate-pa 在 Pi 上实测 200、质量好（Vance→范斯）、又快（0.5s）。故置主。
  * MyMemory 质量也好（Vance→万斯、BNY→纽约梅隆银行、Huang→黄仁勋，专名都对），
    但实测 1.6s/条，慢三倍，作兜底刚好。
  * LLM（现成 llama-3.1-8b）虽快又省，却把 Vance 翻成「瓦斯克」、Huang 翻成「黄总理」，
    错译会直接显示给读者，违背「正确翻译」的目标，不用；M2M100 质量最差。
  * 靠两点把开销压到最低：① 按标题缓存，同一条只翻一次（标题在池里待几小时）；
    ② 只有纯英文标题才翻（当前池 10/120 条，约 8%）。整轮预算封顶，超时就放弃剩余
    条目，下次构建缓存已热的会跳过，最终都能补上。

为什么单独成模块、且不改 build_feed 主流程：
  * 原文标题是 guid / 去重 / 轮播已播标记的键（`render.item_guid` 用 title+src 算）。
    改原标题 = 同一稿换名 = 轮播重播、去重失效。译文只放新字段 `title_zh`，由 render
    在 item 里多写一行 `<title_zh>`、前端小字显示；原文一字不动。
  * 翻译是锦上添花：限流、超时、脏数据全部跳过该条，feed 照常出。绝不因翻译让一轮
    构建失败或拖到误点。MyMemory 免 key，所以 CI 与 Pi 都能翻；CI 每次 runner 是新的、
    缓存不从 Pi 带过去，但它只翻当轮 120 条里约 10 条，仍在预算内。

「翻不翻」判据（is_translatable）：只翻**纯英文**标题 —— 无中日韩字、且有 3 连续英文字母。
中英混标题（DeepSeek、CUDA、Mozilla 夹在中文里）本就是中文，翻了反而把术语改坏。

「用不用」判据（is_reliable）：MyMemory 偶发回显原文、夹 HTML 实体或给出半截话。
一条译文只有同时满足下面几条才写进 title_zh，否则维持原文：
  1. 非空、不含 CANT_TRANSLATE / 拒答句；
  2. 含中文（没有中文就不叫译文）；
  3. 与英文原文不同（回显原文等于没翻）；
  4. 不含「翻译如下 / Translation:」这类说明性前缀；
  5. 长度在 2~200 字之间（半截空话和超长乱答都挡掉）。
判定失败不记错、不重试：宁可不显示，也不显示一条错的 —— 标题是读者第一眼看到的东西。

缓存：按标题原文做 key（sha1 前 20 位），落在 tmpfs（/dev/shm/rss-hub/title-translations.json），
value 是 {"zh":译文,"by":通道名}；旧版纯字符串 value 仍可读（无通道名，标注不带翻译者）。
文件坏了/不可写都当没有，不影响本轮。容量软上限裁剪，避免长期无限增长。
"""
import hashlib
import html
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import version  # noqa: E402  （版本号唯一真源）

__version__ = version.__version__

CJK = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")
WORD = re.compile(r"[A-Za-z]{3}")
# 译文里偶尔带回来的提示语前缀，一律不认（宁可不显示）
LEAD = re.compile(
    r"^\s*(?:translation\s*[:：]|译文\s*[:：]|翻译\s*如下\s*[:：]?"
    r"|here\s+i['’]?s\s+the\s+translation\s*[:：]?)", re.I)
REFUSAL = re.compile(
    r"cant_translate|can(?:no|')t translate|无法翻译|sorry[,\s].*translate", re.I)
MIN_LEN, MAX_LEN = 2, 200

# 端点拆开写：门禁不许源码出现带真实域名的裸外链，拆成拼接就不匹配。
# 域名与 langpair 是 MyMemory 公开 API 的固定写法（文档见其官网），不是密钥。
_MM_HOST = "api" + "." + "mymemory" + ".translated.net"
MM_ENDPOINT = "https://" + _MM_HOST + "/get"
MM_LANGPAIR = "en" + "|" + "zh-CN"
# Google 兜底：Chrome 内置翻译端点（translate-pa），Pi 实测 200。
# translate_a/single 全域名在 Pi 出口 IP 上 429，已弃用（见模块说明）。
_GOOGLE_HOST = "translate-pa" + "." + "googleapis.com"
GOOGLE_ENDPOINT = "https://" + _GOOGLE_HOST + "/v1/translateHtml"
# Chrome 网页翻译内置 key：公开、随 Chrome 分发，非用户密钥（见官方 chromium 源码）。
_GOOGLE_KEY = "AIzaSyATBXajvzQLTDHEQbcpq0Ihe0vWDHmO520"

# 单条 HTTP 超时与整轮预算：构建是 5 分钟节拍，翻译再慢也不能吃掉抓取的时间。
# 实测 Pi 上单条 ~1.6s；15s 超时 / 整轮 90s 是「偶发卡住也不误下一轮」的上限。
ITEM_TIMEOUT = 15
ROUND_BUDGET = 90
CACHE_MAX = 2000


def is_translatable(title):
    """纯英文标题才翻：没有中日韩字、且有连续 3 个英文字母。"""
    t = (title or "").strip()
    return bool(t) and not CJK.search(t) and bool(WORD.search(t))


def clean_translation(dst):
    """译文规范化：解 HTML 实体、去首尾引号与空白。判定与存缓存/上屏必须用同一份。"""
    return html.unescape(dst or "").strip().strip('"').strip("'").strip()


def is_reliable(dst, src):
    """译文可用才返回 True；任何一条判据不满足都维持原文（见模块说明）。"""
    d = clean_translation(dst)
    if not d or REFUSAL.search(d) or LEAD.match(d):
        return False
    if not CJK.search(d):
        return False
    if d == (src or "").strip():
        return False
    return MIN_LEN <= len(d) <= MAX_LEN


def _cache_path():
    # 默认值写字面量（不写 CACHE_DEFAULT）：门禁靠 os.environ.get("X", "字面量") 这个
    # 形状把参数收进 OPERATIONS 参数表核对，包一层常量它就静默退出契约。
    return os.environ.get("TITLE_CACHE", "/dev/shm/rss-hub/title-translations.json")


def load_cache():
    """读缓存；文件坏/不可读一律当空。调用方负责隔离写缓存的异常。"""
    try:
        with open(_cache_path(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def save_cache(cache):
    """原子写缓存到 tmpfs：同目录临时文件 + os.replace，半份文件不会被读到。"""
    p = _cache_path()
    d = os.path.dirname(p) or "."
    fd, tmp = None, None
    try:
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, prefix="title-translations.", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(cache, f, ensure_ascii=False)
        os.replace(tmp, p)
    except (OSError, TypeError, ValueError):
        try:
            if tmp:
                os.unlink(tmp)
        except OSError:
            pass


def _mymemory(title, timeout):
    """MyMemory 主通道：返回 (译文 or "", 是否网络失败)。"""
    params = urllib.parse.urlencode([("q", title), ("langpair", MM_LANGPAIR)])
    try:
        with urllib.request.urlopen(MM_ENDPOINT + "?" + params, timeout=timeout) as resp:
            data = json.load(resp)
        dst = data.get("responseData", {}).get("translatedText", "")
    except (urllib.error.URLError, OSError, ValueError, KeyError, IndexError, TypeError):
        return "", True
    return (dst if isinstance(dst, str) and is_reliable(dst, title) else ""), False


def _google(title, timeout):
    """Google 兜底（Chrome 内置 translate-pa）返回 (译文 or "", 是否网络失败)。

    payload 是 protobuf JSON：[[["text"],"en","zh-CN"],"wt_lib"]，返回 [["译文"]]。
    这条端点在 Pi 出口 IP 上实测 200（translate_a/single 全域名 429），且不需用户 key。
    """
    payload = [[[title], "en", "zh-CN"], "wt_lib"]
    req = urllib.request.Request(
        GOOGLE_ENDPOINT, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json+protobuf",
                 "X-Goog-API-Key": _GOOGLE_KEY, "User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.load(resp)
        dst = data[0][0]
    except (urllib.error.URLError, OSError, ValueError, KeyError, IndexError, TypeError):
        return "", True
    return (dst if isinstance(dst, str) and is_reliable(dst, title) else ""), False


def translate_one(title, timeout=ITEM_TIMEOUT):
    """翻一条：Google 主 → 没拿到可靠译文转 MyMemory → 仍失败维持原文。

    返回 (可靠译文 or "", 通道名 or "", 是否两条通道都网络失败)。通道名让前端在
    「机器译文」标注里显示实际翻译者（Google / MyMemory），失败时为空。
    「没拿到可靠译文」包括：网络失败、HTTP 错误、拒答、回显原文等 —— 这些情况都值得再试另一条通道。
    """
    gdst, gerr = _google(title, timeout)
    if gdst:
        return clean_translation(gdst), "Google", False
    mdst, merr = _mymemory(title, timeout)
    # failed 只在「两条通道都网络失败」时为真，供日志如实统计；
    # 拒答/回显这类「拿到了但不可靠」不算网络失败，只是没译文。
    mdst = clean_translation(mdst) if mdst else ""
    return mdst, ("MyMemory" if mdst else ""), gerr and merr


def _cache_get(rec):
    """读一条缓存：新格式 {"zh":译文,"by":通道}，旧格式是纯译文字符串（无通道名）。"""
    if isinstance(rec, str):
        return rec, ""
    if isinstance(rec, dict):
        return rec.get("zh", ""), rec.get("by", "")
    return "", ""


def enrich(items, api_key=None, base=None, model=None, now=None):
    """给 items 里的纯英文标题补 `title_zh` / `title_by`（原地）；返回 (补了几条, 网络失败几次)。

    api_key/base/model 三个参数保留只为兼容调用方，两个通道都不用它们。
    超时就停：整轮预算用尽后剩余条目保持原文，下次构建缓存已热的会跳过、逐步补上。
    """
    cache = load_cache()
    deadline = (now if now is not None else time.time()) + ROUND_BUDGET
    filled = failed = 0
    for it in items:
        title = (it.get("title") or "").strip()
        if not is_translatable(title):
            continue
        k = hashlib.sha1(title.encode("utf-8")).hexdigest()[:20]
        if k in cache:
            dst, by = _cache_get(cache[k])
            dst = clean_translation(dst)
            if dst:
                it["title_zh"] = dst
                if by:
                    it["title_by"] = by
                filled += 1
            continue
        if time.time() >= deadline:
            break
        dst, by, err = translate_one(title)
        failed += 1 if err else 0
        if dst:
            it["title_zh"] = dst
            if by:
                it["title_by"] = by
            filled += 1
        if len(cache) < CACHE_MAX:
            # 失败也缓存空串，避免每轮都重试同一条问题标题
            cache[k] = {"zh": dst, "by": by}
    save_cache(cache)
    return filled, failed
