# 系统设计 · MoreAIX「AI 新闻雷达」增量

> **实现状态（2026-12-06 补注）**：这是基于 v1.26.0 基线的当时设计快照。落地时 P0 已调整：
> 热点榜用 `hot-topics.timer`（每小时 :02，非本文 00/04/…/20 每 4 小时），聚类默认
> `AI_RADAR_MODE=ai`（非 keyword），脚本命名为 `hot_core/hot_ai/hot_render/hot_topics.py`
> （非 `radar_*`）；P1 的 AI 聚类已并入 P0 实现。图中的 `ai-radar.timer`、每 4 小时节拍、
> `keyword` 默认值均为当时的设计值，不是现行事实。现行行为以 `Pi/` 代码与 `OPERATIONS.md` 为准。

| 项 | 内容 |
|---|---|
| 文档类型 | 系统设计 + 任务分解（增量） |
| 语言 | 中文 |
| 上游输入 | `deliverables/prd-ai-news-radar.md`（许清楚，229 行） |
| 代码基线 | git 仓库 `rss-aggregator`，HEAD `1dff49f`（v1.26.0）；工作区已有工程师在做的 1.27.0 AI 摘要改造（未提交） |
| 技术栈 | 延续现有：树莓派 Python 脚本（stdlib only）+ 静态 HTML + systemd timer；不引入前端框架、不引入任何第三方包、不引入 Embedding |
| 本期范围（P0） | RDR-00 基础设施、RDR-01 24h 热点榜·基础版、RDR-02 首页「AI 目光」日报模块 |
| 本期不做 | RDR-03 AI 聚类 / RDR-04 趋势追踪 / RDR-05 观点对比 / RDR-06 立场光谱 —— 只留扩展点与数据结构预留，不在任务列表内实现 |

---

## 0. 范围口径与关键发现

**0.1 主理人拍板口径（不再讨论替代方向）**

1. P0 只做 RDR-00 / RDR-01 / RDR-02；其余仅扩展位。
2. 不引入 Embedding，用「关键词预筛 + AI 归并」守 `$0/月`。
3. 趋势历史默认 7 天 / 每 4h 一档 / 只存必要字段并设体积上限。
4. 「AI 目光 · HH:00」用**窗口结束时间**；跨零点当日缓存不足 4h 时按实际数据生成并标注真实窗口。
5. 原有功能零改动：RSS 抓取、轮播、Kindle、reader、每小时 ai-digest 榜单全部不动；golden 基线不变。

> **口径变更记录（team-lead 后续纠正，本文已按此更新）**：近 4 小时 AI 摘要不再改造旧 `ai_digest.py` 主路径，改为**独立新增** `Pi/ai_brief.py` + `ai-brief.service|timer` + `/dev/shm/rss-hub/ai-brief.html`；旧 `ai_digest.py` 主路径 / `ai-digest.service|timer` / `ai-digest.html` **全部恢复并保持零改动**。工程师新增的共享模块 `Pi/ai_summary.py` 承载 AI 通道与窗口原语，供 ai-brief 与本雷达共同复用，`generate_summary` 仅**追加可选第 5 参数** `openrouter_model`（默认 `None`，老调用零影响）；`CANONICAL` / `PAGE_TITLE` 改为 ai-brief.html 口径。本设计全程只读复用 `ai_summary`，不改它一行。

**0.2 代码勘察关键发现（直接影响设计，工程师必读）**

- **发现 A — 「ai-brief」是独立新增组件，本雷达只复用其共享底座。** 4h 中文简报 = `Pi/ai_brief.py`（新）+ `Pi/services/ai-brief.service|timer`（新，`00,04,08,12,16,20`，`Persistent=false`）+ 产物 `/dev/shm/rss-hub/ai-brief.html`（新）；底层 AI 通道/窗口原语在工程师新增的 `Pi/ai_summary.py`（`SGT` / `parse_pubdate` / `window_label` / `filter_recent_items` / `call_text_openai` / `OPENROUTER_*`）。本设计**只读复用 `ai_summary` 的这几项，不修改、不重定义 ai-brief**；其 `generate_summary` 在真机验证后的生产口径为**三层链**：① **Pollinations 主力**（`POST https://text.pollinations.ai/openai`，model `openai-fast`，匿名真免费；新平台 `gen.pollinations.ai` 带 `sk_` key 无平台限流但**按 token 计费、非免费**，默认关闭、`POLLINATIONS_USE_KEY=1` 才启用）→ ② **智谱 GLM-4.7-Flash 备用**（`glm-4.7-flash`，有 `zhipu.env` key 才走，须 `thinking:{"type":"disabled"}`）→ ③ **Cloudflare 兜底**（一天只调一次、日门闩，10,000 Neurons/day）；全失败保上一期。OpenRouter 免费模型（当前默认 `recursive/flint-v1.1:free`）为**实验可选、默认关闭**（`AI_BRIEF_USE_OPENROUTER=1` 才启用，Gemma 4 因持续 429 弃用），与 RDR-00 口径一致。旧 `ai_digest.py` 的每小时 top-20 主路径与 `ai-digest.*` 单元/产物一律零改动。
- **发现 B — 真正公网首页是 `Pi/site/index.html`，不是 `docs/index.html`。** `moreaix-site.service` 以 `--root /home/user/site --prefix=` 把 `Pi/site/index.html` 作为 `moreaix.com/` 根首页；PRD §5.1 线框的 header「moreaix × Applied AI, deployed」正对应它的 `<title>` 与 brand 结构。而 `docs/index.html` 是 `/rss/` 订阅页（标题「RSS 聚合头条 · 订阅」）。主理人任务书写了「docs/index.html（首页）」，但按线框与路由，露出位应以 `Pi/site/index.html` 为主。为消除歧义且不阻塞：**RDR-02 在 `Pi/site/index.html` 放完整模块 + 3 个导航项，并在 `docs/index.html` 顶部放同数据源的精简入口卡**（两者都读同一 JSON，成本极低）。此项列入第 5 节待确认，默认按上述方案执行。
- **发现 C — 静态页新增有硬约束。** 新增 `/rss/` 静态页必须同时改两处，否则线上 404：`moreaix-site.service` 的 `ExecStartPre=-/bin/cp` 行（把 docs 页写进 `/dev/shm/rss-hub`），以及 `Pi/deploy.sh` 的 docs 上传循环（当前 `for f in index.html screen.html reader.html`）。
- **发现 D — SD 持久化已有可照抄的范式。** `journal-snapshot.service` 用 `Environment=JOURNAL_SNAPSHOT_DIR=/var/log/journal-archive` + `LogsDirectory=` + `LogsDirectoryMode=0700` + `UMask=0077`；`tools/gate_contracts.py:check_journal_snapshot_dir` 强制「脚本默认值 == 单元 Environment」且「不得是 tmpfs」。雷达快照照此范式做，并新增平行门禁。
- **发现 E — 门禁会拦三类新东西**：新 `os.environ.get("X", 数字默认值)` 必须进 README/OPERATIONS 参数表且数值相等；新增 `tests/test_*.py` 必须同步 README 目录树 `# N 例` 与总数；新 timer 若要有节拍契约需新增 gate 检查并在 `tests/test_gate.py` 留正反用例。已纳入 T02/T05。**注意**：gate_contracts.py 的 4h 节拍检查由工程师改指向 `ai-brief.timer`，本雷达新增的是**另一条** `check_ai_radar_timer`（指向 `ai-radar.timer`），两条并存、互不覆盖。
- **发现 F — 版本门禁**：`check_version_sync` 核对 `version.py` 的 `__version__` 出现在 README/OPERATIONS/docs/index.html/docs/screen.html/CHANGELOG/feed.xml。工程师的 ai-brief 发版会统一升产品版本并同步四件套；本雷达**不单独升版、不写产品版本号**到新页面/数据，只用数据格式版本 `radar_schema=1.0`。README/OPERATIONS/CHANGELOG/version/docs 页脚这几处**由工程师统一改**，雷达只在参数表/目录树追加自己的行（见 T05，注意与工程师的改动合并，勿覆盖）。

**0.3 零改动清单（硬约束，本雷达与工程师共同不得修改）**

`Pi/ai_digest.py`、`Pi/ai_digest.py:main()` 每小时 top-20 主路径、`Pi/services/ai-digest.service|timer`、`/dev/shm/rss-hub/ai-digest.html`、`Pi/accum_update.py`、`build_feed.py`、`render.py`、`feeds.txt`、`rotate.py`、`arrival.py`、`title_translate.py`、`feeds_sync.py`、`Pi/serve.py`、`Pi/rotate_screen.py`、`Pi/journal_snapshot.py`、`Pi/services/{rss-build,rss-rotate,journal-snapshot}.*`、`docs/{feed.xml,feed-wrap.xml,rotate.json,reader.html,screen.html,board.html,subscribe.html}`、`kindle/*`、`tests/golden.txt`。**golden 基线不变。** 共享模块 `Pi/ai_summary.py` 由工程师维护（本雷达只读复用，不得修改）；`version.py` / `CHANGELOG.md` / README / OPERATIONS / docs 页脚由工程师随 ai-brief 发版统一升版，雷达只在参数表/目录树追加行。

---

# Part A · 系统设计

## 1. 实现方案与关键决策

### 1.1 总体架构（分层，新增链路与主链路解耦）

```
数据层（只读，零改动）        计算层（新增）              产物层（新增）            露出层（新增/轻改）
/dev/shm/rss-hub/       →  Pi/ai_radar.py  →  /dev/shm/rss-hub/     →  Pi/site/index.html
  feed.xml                  （编排/降级）       ai-radar.json            （「AI 目光」模块）
  ai-accum.json          →  Pi/radar_core.py                          →  docs/index.html
                            （去重/词频/排名）  /var/lib/ai-radar/        （入口卡）
                            Pi/radar_store.py   snapshots/*.json        docs/hot-topics.html
                            （SD 快照封装）                              （热点榜页）
                            Pi/radar_ai.py  ←→ ai_summary.call_text_openai（复用工程师新增的共享通道，仅可选结构化）
                            Pi/radar_render.py（payload + 页面数据）

旁支（工程师新增，本雷达只读复用）：Pi/ai_brief.py + ai-brief.service|timer → ai-brief.html（brief.url 入口）
旧 ai-digest 主路径/service/timer/产物：零改动，本雷达完全不碰
```

**主链路隔离**：新链路只读 `feed.xml` / `ai-accum.json`，只写自己的 `ai-radar.json` 与 `/var/lib/ai-radar/*`；不写任何主链路文件，也不写 ai-brief.html。新 timer 与 5min 抓取、每小时 ai-digest、4h ai-brief 三者并存；任何失败 `return 0`，绝不拖垮主链路（对齐 `accum_update.py` 的尽力而为约定）。

### 1.2 关键决策表

| # | 决策 | 理由 |
|---|---|---|
| D1 | **不引入 Embedding / 向量库** | 见 1.3；守 `$0/月`、零新增依赖、Pi 资源有限 |
| D2 | 聚类/统计做成可替换接口 `ClusterStrategy`，P0 用 `KeywordCluster`，`AICluster`（关键词预筛 + AI 归并）只预留 | 见 1.4；为 RDR-03 与「AI 版 vs 基础版回测」留门 |
| D3 | 快照写 SD 卡 `/var/lib/ai-radar`，凡入 `ai-radar.json` 的产物写 `/dev/shm`（tmpfs） | 历史需跨重启；展示产物重启后由下一档重建即可。tmpfs 零写盘 |
| D4 | 快照只存必要字段（事件 key/hash、报道数、来源 ID、时间戳、窗口标签），top-N=20，保留 7 天（≤42 份），mkstemp 原子写 | 控制 SD 体积与写盘频率（每 4h 一次）；写坏不影响读取 |
| D5 | 24h 数据 = `feed.xml` ∪ `ai-accum.json` 去重后按 `date_raw` 过滤 `[now-24h, now]` | `ai-accum` 本地零点重置、`feed.xml` 保留跨日 pubDate，合并后才能真正覆盖跨零点 24h；按实际数据标窗口，不伪造 24h |
| D6 | 只读复用工程师新增的 `ai_summary` 通道原语与常量，不在雷达里重建第二套 AI client | 单一事实来源、不重定义 ai-brief、零成本合并降级逻辑 |
| D7 | 结构化 AI（情绪/焦点）无 key 或失败 → 字段置 `null`，页面**隐藏该行**只留入口；整体生成失败 → **保上一期** `ai-radar.json`（不覆盖） | PRD US5「不留空白区」；区分「内容降级」与「产物保期」两种语义 |
| D8 | 新 timer 与 4h ai-brief.timer 同节拍但加 `AI_RADAR_AI_DELAY=15s` 内部错峰；不加入 `Wants` 链、失败 `exit 0` | 避免同刻抢 Pi 负载/免费额度；重启后首页模块优雅降级到入口，不强制开机烧额度 |
| D9 | 雷达新页面/数据不写产品版本号，只用 `radar_schema=1.0` | 版本四件套由工程师随 ai-brief 发版统一升；雷达不碰，避免并发覆盖 |
| D10 | 首页 JS 用 `textContent` 建 DOM、`?t=Date.now()` 破缓存 | 与 `docs/index.html` 一致的安全写法：第三方标题绝不进 `innerHTML` |

### 1.3 为什么不引入 Embedding

1. **成本与依赖**：Embedding 不是现成能力，需额外接口/key；Pi 只有 stdlib，引入向量库/分词模型会打破「零新增第三方包」与 `$0/月` 的硬约束（PRD C3、Q2）。
2. **效果不确定**：当前免费模型（`recursive/flint-v1.1:free` 等，且名单可变）的中文事件聚类质量尚未验证；PRD §6 明确「AI 版不优于基础版就停在基础版」。先用词频基线做可回测对照，比先上 Embedding 更稳。
3. **可替代路径已足够**：本项目已有成熟的归一化标题去重（`ai_digest._norm_title` / `_similar_title` / `_dedup_similar`，基于 difflib，stdlib），配合中文 n-gram 词频即可产出可信的「事件 + 报道数 + 来源列表」。
4. **升级路径留好**：`ClusterStrategy` 接口 + payload 的 `mode` 字段，未来 AI 版用「关键词预筛缩小候选 → AI 二次归并」实现，全程不需要向量相似度。

### 1.4 聚类/统计的可替换接口预留

在 `radar_core.py` 定义接口（Python 3 用 `abc.ABC`）：

```python
class ClusterStrategy(abc.ABC):
    @abc.abstractmethod
    def group(self, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]: ...
    @property
    def mode(self) -> str: ...

class KeywordCluster(ClusterStrategy):   # P0 实现
    # n-gram(2,3) + 停用词 + 标题权重3/摘要权重1；同稿先按 _similar_title 合并
    # 事件标签取覆盖 ≥50% 成员的最高分词；报道数=成员数；来源=去重 source 集

class AICluster(ClusterStrategy):        # P1 预留，仅声明不入本期任务
    # 关键词预筛候选 → 调 radar_ai.analyze 做一次 JSON 归并；mode="ai"
```

`radar_core.get_clusterer(mode)` 工厂按 `AI_RADAR_MODE`（默认 `keyword`）返回实例；payload 写入 `mode`，热点榜页可显示「仅看 AI 聚类事件」筛选（P1 无数据时该筛选隐藏）。基础版先行为 AI 版提供回测基准（PRD §4 优先级理由 5）。

---

## 2. 文件清单（相对路径）

### 2.1 新增文件

| 路径 | 职责 |
|---|---|
| `Pi/ai_radar.py` | 入口/编排：读 env → 取数 → 去重统计排名 → 写快照 → 可选 AI → 生成 payload → 原子写 → 降级/保期；全程 `try/except Exception → return 0` |
| `Pi/radar_core.py` | 纯函数层：24h 取数与窗口过滤、同稿去重、`KeywordCluster`、`ClusterStrategy`、`get_clusterer`、排名（报道数→来源数→时间） |
| `Pi/radar_store.py` | SD 快照封装：`load/save/prune`、`atomic_write`（mkstemp）、体积与份数上限、按时间戳命名 |
| `Pi/radar_ai.py` | 可选结构化分析（市场情绪/科技财经焦点，P2 预留）：复用 `ai_summary.call_text_openai` + 常量做 OpenRouter→CF 路由与 JSON 解析；无 key 返回 `None` |
| `Pi/radar_render.py` | 组装 `ai-radar.json` payload；生成热点榜页所需的 JSON 片段与「AI 目光」模块数据；HTML 转义辅助 |
| `Pi/services/ai-radar.service` | oneshot 单元，env/StateDirectory/沙箱/AI 通道 env 文件注入 |
| `Pi/services/ai-radar.timer` | `OnCalendar=*-*-* 00,04,08,12,16,20:00:00`，`AccuracySec=10min`，`Persistent=false` |
| `docs/hot-topics.html` | 24h 热点榜静态页：fetch `/rss/ai-radar.json`，排名表 + 点击展开样本 + 排序控件；安全 DOM 写法 |
| `tests/test_ai_radar.py` | core/store/render/ai-degrade 正反用例（含跨零点、未来时间守卫、原子写、保上一期、无 key 降级） |

### 2.2 修改文件（均在任务中有明确落点）

| 路径 | 改动 |
|---|---|
| `Pi/site/index.html` | 顶部新增「AI 目光 · HH:00」模块 + header 新增 3 个导航项（热点榜/升温/观点，后两个 P1 先占位到 hot-topics 锚点） |
| `docs/index.html` | 顶部新增精简入口卡（三大热点 + 完整日报/热点榜链接），不动现有 header/订阅卡/列表脚本 |
| `docs/sitemap.xml` | 加入 `hot-topics.html`（<loc>） |
| `Pi/deploy.sh` | 上传脚本循环加 5 个 radar 脚本；`UNITS`/`ENABLE_UNITS` 加 `ai-radar.service|timer`；末尾 `is-active` 自检在 `ai-brief.timer` **之后追加** `ai-radar.timer`（不覆盖工程师已加的 ai-brief.timer）；docs 上传循环加 `hot-topics.html` |
| `Pi/services/moreaix-site.service` | `ExecStartPre` cp 行加 `hot-topics.html`；`Wants` 行工程师已加 `ai-brief.service`（冷启动补 ai-brief.html）—— radar **不加入 Wants**（见 D8），该行保持工程师现状不改 |
| `tools/gate_contracts.py` | 新增 `check_ai_radar_timer`（整点 4h + Persistent=false）与 `check_ai_radar_snapshot_dir`（脚本默认 == 单元 Environment、非 tmpfs） |
| `tools/review_check.py` | `main()` 中调用上述两个新检查 |
| `tests/test_gate.py` | 两个新检查的正反用例 |
| `README.md` | 目录树新增文件与 `tests/test_ai_radar.py # N 例`、用例总数与「单测：N 个用例」；参数表新增雷达 env；节拍说明 |
| `OPERATIONS.md` | 参数表新增雷达 env（数值与代码默认一致）；4h 节拍章节补雷达计时器；SD 快照目录/体积/保留说明 |

### 2.3 静态页新增的同步约束（项目硬约束，漏一处线上 404）

新增 `docs/hot-topics.html` 必须同时完成：
1. `Pi/services/moreaix-site.service` 的 `ExecStartPre=-/bin/cp .../docs/index.html .../docs/screen.html .../docs/reader.html /dev/shm/rss-hub/` → 追加 `docs/hot-topics.html`。
2. `Pi/deploy.sh` 的 `for f in index.html screen.html reader.html; do ... docs/${f}` → 追加 `hot-topics.html`。
3. `docs/sitemap.xml` 追加条目（可索引性）。

`Pi/site/index.html` 由 `deploy.sh` 的 `site/*` 循环自动上传，无需额外改动；`ai-radar.json` 是运行产物，落在 `/dev/shm/rss-hub`，经既有 `--alias /rss` 由 `serve.py` 发出（`ALLOWED_EXT` 含 `.json`，缓存策略自动走 `CC_JSON`），**`Pi/serve.py` 零改动**。

---

## 3. 数据结构与接口

### 3.1 热点榜条目 schema（`top_topics[]` 元素）

```jsonc
{
  "rank": 1,                       // int，按报道数降序
  "key": "apple-ai-launch",        // string，稳定事件键（归一化标题 hash / 主关键词）
  "label": "苹果 AI 发布会",        // string，展示用事件名（来自主关键词或代表标题）
  "report_count": 128,             // int，同稿去重后的报道数
  "source_count": 9,               // int，去重后来源数
  "sources": ["来源A", "来源B"],    // string[]，来源名/ID（上限 12，超出记 "等 N 家"）
  "status": "→",                   // 状态字段预留；P0 固定 "→"，🔥/🆕/📉/⚡ 由 P1 RDR-04 计算
  "mode": "keyword",               // "keyword"(P0) | "ai"(P1)
  "samples": [                     // 点击展开用，每事件 ≤5 条
    {"title": "…", "source": "…", "date_raw": "…", "link": "https://…"}
  ]
}
```

### 3.2 4h 快照 schema（`/var/lib/ai-radar/snapshots/<YYYYMMDD>-<HH>.json`）

```jsonc
{
  "radar_schema": "1.0",           // 数据格式版本，非产品版本
  "slot_end": "2026-12-06T12:00:00+08:00",  // 档位结束时间（窗口右端，SGT）
  "window": "12-06 12:00 ~ 12-06 12:00 SGT", // 实际窗口文案（跨零点按实际）
  "generated_at": "2026-12-06T12:03:11+08:00",
  "source_count": 64,
  "item_count": 118,
  "topics": [                      // 仅必要字段，top-N=20，不存全文/samples
    {"key": "apple-ai-launch", "label": "苹果 AI 发布会",
     "report_count": 128, "source_ids": ["s1","s7"], "hash": "9f2c…"}
  ]
}
```

**体积与频率**：每档约 20 × 200B ≈ 4KB；7 天 × 6 档 = ≤42 份 ≈ 170KB；写盘频率 = 每 4h 一次（单次运行内 `save` 一次，`prune` 一次）。`hash` = `sha1(key)[:12]`，用于跨档对齐（P1 趋势判定用）。

### 3.3 展示 payload schema（`/dev/shm/rss-hub/ai-radar.json`）

```jsonc
{
  "radar_schema": "1.0",
  "window_end_label": "AI 目光 · 12:00",  // 窗口结束时间，PRD Q6 口径
  "window": "12-06 12:00 ~ 12-06 12:00 SGT",
  "window_hours": 24,
  "source_count": 64,
  "generated_at": "2026-12-06T12:03:11+08:00",
  "mode": "keyword",
  "degraded": false,               // true 表示整档降级（内容来自保上一期或空窗）
  "degraded_reason": "",
  "top_topics": [ /* 3.1 schema，取前 3（页面）*/ ],
  "all_topics":  [ /* 同 schema，取前 20（热点榜页）*/ ],
  "brief": {"available": true, "url": "/rss/ai-brief.html", "title": "近四小时 · AI 中文简报"},
  "sentiment": null,               // {"label":"偏乐观","note":"基于 N 条样本"}；无 key/失败为 null
  "focus": null                    // {"tech":"AI 算力","finance":"算力股"}；无 key/失败为 null
}
```

`brief.url` 指向工程师新增的 ai-brief 产物 `ai-brief.html`（由 `ai-brief.service` 生成，**非** `ai-digest.html`）；`available` 由文件是否存在/非空判定，不 trigger 生成。若该档 ai-brief 尚未产出，本模块仍显示三大热点 + 日报入口（入口 404 可接受，不留空白区）。

### 3.4 SD 持久化路径与权限

| 项 | 约定 |
|---|---|
| 路径 | `/var/lib/ai-radar`（`StateDirectory=ai-radar`，systemd 创建并 chown 给 `User=user`）；快照在 `snapshots/` 子目录 |
| 权限 | `StateDirectoryMode=0700`，服务 `UMask=0077` → 目录 0700、文件 0600 |
| 单元 Environment | `Environment=AI_RADAR_SNAPSHOT_DIR=/var/lib/ai-radar/snapshots`，与脚本默认值 `os.environ.get("AI_RADAR_SNAPSHOT_DIR", "/var/lib/ai-radar/snapshots")` 严格相等 |
| 门禁 | `check_ai_radar_snapshot_dir` 核对两者相等且不以 `/dev/shm`、`/run`、`/tmp`、`/var/run` 开头；解析失败报必改（照抄 `check_journal_snapshot_dir` 的底线） |
| 沙箱兼容 | `ProtectSystem=full` 不锁 `/var`；`StateDirectory=` 自动加可写路径；`ProtectHome=read-only` 保持（雷达不写 `/home`） |
| 原子写 | `mkstemp(dir=快照目录, prefix=basename+".", suffix=".tmp")` → `os.replace`；异常清理残骸；不复用固定 `.tmp` 名 |

### 3.5 AI 通道函数签名（模块.名 调用约定）

**复用（import，不改其文件）** —— 来自 `Pi/ai_summary.py`：

```python
ai_summary.SGT                                    # timezone(+8)，窗口对齐
ai_summary.parse_pubdate(date_raw) -> Optional[datetime]
ai_summary.window_label(now, hours) -> str        # 跨零点文案与 ai-brief 完全一致
ai_summary.filter_recent_items(items, now, hours, max_items) -> list
ai_summary.call_text_openai(base_url, api_key, model, system, prompt, max_tokens=1500, *, temperature=None, extra_body=None) -> str
# 前六个位置参数完全不变；temperature / extra_body 均为 keyword-only 可选，不传则请求体不带对应键。
# extra_body 用于透传平台特定请求体（如智谱必须传 thinking:{"type":"disabled"}）。
# 这是 P1 复用契约；P0 雷达不调用，无需改动。
ai_summary.OPENROUTER_ENDPOINT / ai_summary.OPENROUTER_MODEL   # 实验可选通道的常量；当前默认 recursive/flint-v1.1:free，可由 OPENROUTER_MODEL env 覆盖
# 通道口径（真机验证后）：生产默认 = 三层链 Pollinations（主力，匿名真免费 / 可选 sk_ 新平台按量计费、非免费、默认关）→ 智谱 GLM-4.7-Flash（有 key 才走）→ Cloudflare（日门闩，一天最多一次）；全失败保上一期。
# OpenRouter 免费模型为实验可选、默认关闭，仅 AI_BRIEF_USE_OPENROUTER=1 时启用。

# 以下两项工程师已确认签名稳定（供参考，本雷达不调用）：
ai_summary.generate_summary(prompt, retries=2, delay=2, openrouter_model=None) -> Tuple
# 签名未变：第5参数可选追加，默认 None，老调用零影响。
# 默认行为（用户拍板后）：三层链 Pollinations（主力，匿名真免费 / 可选 sk_ 新平台按量计费、非免费、默认关）→ 智谱 GLM-4.7-Flash（有 zhipu.env key 才走）→ Cloudflare（日门闩，一天最多一次）；全失败保上一期、不重试风暴。
# 智谱通道须 thinking:{"type":"disabled"}，由 call_text_openai 的 extra_body 透传。
# 原 OpenRouter 主→备→Cloudflare 链保留为实验可选，仅 AI_BRIEF_USE_OPENROUTER=1（默认 0）启用，不建议生产开。
# P1 若复用本函数并期望走 OpenRouter，须显式打开该开关；本雷达结构化分析直调 call_text_openai，不受影响。
ai_summary.CANONICAL / ai_summary.PAGE_TITLE   # 改为 ai-brief.html 口径；本雷达不引用
```

**新增（雷达侧）** —— `Pi/radar_ai.py`：

```python
RADAR_SYSTEM: str                    # 本地定义：只依据条目输出 JSON {"sentiment":...,"focus":...}，禁止编造
def analyze(items: List[Dict]) -> Tuple[Optional[dict], str, str]:
    """返回 (结构化dict 或 None, 模型名, 通道名)。
    路由（用户拍板后）：生产默认 = 三层链 Pollinations（主力）→ 智谱 GLM-4.7-Flash（有 key 才走）→ Cloudflare（日门闩，一天最多一次）；
    仅实验开关 AI_BRIEF_USE_OPENROUTER=1 时走 OpenRouter → Cloudflare → 保上一期；
    全失败 → (None, "", "")。key 从 env 读，端点/模型从 ai_summary 常量读。
    """
def parse_radar_json(text: Any) -> Optional[dict]:   # 去 ```json 围栏 + json.loads + 字段校验
```

> 说明：不直接调 `ai_summary.generate_summary`，因为其 `SUMMARY_SYSTEM` 明确要求「不要 JSON」（且其第 5 参数 `openrouter_model` 是给 ai-brief 用的，本雷达不使用）；结构化分析用雷达自己的 `RADAR_SYSTEM` 配 `call_text_openai` 原语。两者共用**同一套 env、端点与失败路由**，不构成第二套 AI client，也未修改 `ai_summary.py` / ai-brief。

### 3.6 与 ai-brief 的复用边界

| 复用 | 不复用 / 不触碰 |
|---|---|
| `SGT` / `parse_pubdate` / `window_label` / `filter_recent_items`：保证跨零点、未来时间守卫、去重口径与 ai-brief 一致 | 不改 `ai_summary.py` 一行；不调用其 `generate_summary` 做正文摘要，也不追加其 `openrouter_model` 参数 |
| `call_text_openai` + `OPENROUTER_*` 常量 + 3 组 env：AI 通道单一事实来源 | 不重建 AI client、不新增 key、不直连 Gemini、不接 Groq |
| `ai-brief.html` 作为 `brief.url` 入口（只读文件存在性） | 不生成/覆盖 `ai-brief.html`、不碰 ai-brief 的 sig、不改 `ai-brief.timer`；也不碰零改动的 `ai-digest.html` |
| 同稿去重复用 `ai_digest._norm_title` / `_similar_title` / `_dedup_similar`（只读 import） | 不改 `ai_digest.py` 主路径；不写 `ai-accum.json` |

### 3.7 类图（Mermaid classDiagram）

见 `deliverables/class-diagram-ai-news-radar.mermaid`（内容与下文一致）。

```mermaid
classDiagram
    class RadarConfig {
        +FEED_XML: str
        +ACCUM_PATH: str
        +OUT_JSON: str
        +SNAPSHOT_DIR: str
        +KEEP_DAYS: int = 7
        +TOP_N: int = 20
        +WINDOW_HOURS: int = 24
        +MIN_ITEMS: int = 3
        +MODE: str = "keyword"
        +AI_DELAY: int = 15
    }
    class RadarMain {
        -cfg: RadarConfig
        +main() int
        +run_once(now: datetime) bool
        -degrade(reason: str) str
    }
    class StatsEngine {
        +load_window_items(feed, accum, hours, now) List~dict~
        +dedupe(items) List~dict~
        +build_topics(items, strategy) List~Topic~
        +rank(topics) List~Topic~
        +get_clusterer(mode) ClusterStrategy
    }
    class ClusterStrategy {
        <<abstract>>
        +mode: str
        +group(items: List~dict~) List~dict~
    }
    class KeywordCluster {
        +mode: str = "keyword"
        +group(items) List~dict~
        -ngram(text, n) Counter
        -label_for(members) str
    }
    class AICluster {
        +mode: str = "ai"
        +group(items) List~dict~
        note "P1 预留：关键词预筛+AI归并，本期不实现"
    }
    class SnapshotStore {
        -dir: str
        +save(snap: Snapshot) bool
        +load_all() List~Snapshot~
        +prune(days: int) int
        +atomic_write(path, text) bool
    }
    class RadarAI {
        +RADAR_SYSTEM: str
        +analyze(items) Tuple
        +parse_radar_json(text) Optional~dict~
    }
    class PayloadRenderer {
        +build_payload(topics, brief, ai, window, degraded, reason) dict
        +topic_view(t: Topic, limit: int) dict
        +escape(s: str) str
    }
    class Topic {
        +key: str
        +label: str
        +report_count: int
        +source_count: int
        +sources: List~str~
        +status: str
        +mode: str
        +samples: List~dict~
    }
    class Snapshot {
        +radar_schema: str
        +slot_end: str
        +window: str
        +generated_at: str
        +source_count: int
        +item_count: int
        +topics: List~dict~
    }
    class RadarPayload {
        +window_end_label: str
        +top_topics: List~Topic~
        +all_topics: List~Topic~
        +brief: dict
        +sentiment: Optional~dict~
        +focus: Optional~dict~
        +degraded: bool
    }
    class ai_summary {
        <<external reused>>
        +SGT: timezone
        +filter_recent_items(...) List~dict~
        +window_label(...) str
        +call_text_openai(...) str
        +OPENROUTER_ENDPOINT: str
        +OPENROUTER_MODEL: str
    }

    RadarMain --> RadarConfig : reads
    RadarMain --> StatsEngine : uses
    RadarMain --> SnapshotStore : uses
    RadarMain --> RadarAI : optional (if key)
    RadarMain --> PayloadRenderer : uses
    StatsEngine --> ClusterStrategy : get_clusterer()
    ClusterStrategy <|-- KeywordCluster
    ClusterStrategy <|-- AICluster
    StatsEngine ..> Topic : builds
    SnapshotStore ..> Snapshot : persists
    PayloadRenderer ..> RadarPayload : builds
    RadarPayload o-- Topic
    RadarAI ..> ai_summary : reuses channel primitives
    StatsEngine ..> ai_summary : reuses window/SGT/dedup
```

---

## 4. 程序调用流程

### 4.1 一次 4h 运行（含降级分支）时序图

> **口径提示（2026-12-06 拍板后）**：**P0 雷达全程零 key、不调用任何 AI** —— 下图中 `opt 有 OPENROUTER_API_KEY / LLM_API_KEY → analyze()` 分支是 **P1 扩展位**，P0 执行时该分支不存在（ radar_ai.py 不 import、不读 key）。同时若不启用 AI，`build_payload` 的 `sentiment`/`focus` 恒 `null`。最终以第 10 节为准。

见 `deliverables/sequence-diagram-ai-news-radar.mermaid`（内容与下文一致；下图的 AI opt 分支按上述提示理解为 P1）。

```mermaid
sequenceDiagram
    autonumber
    participant T as ai-radar.timer
    participant S as ai-radar.service
    participant M as RadarMain
    participant C as StatsEngine
    participant AS as ai_summary (复用)
    participant ST as SnapshotStore
    participant AI as RadarAI
    participant R as PayloadRenderer
    participant FS as /dev/shm + SD

    T->>S: OnCalendar 00/04/08/12/16/20 触发
    S->>M: python3 ai_radar.py (env 注入)
    M->>M: 读 env；sleep AI_DELAY 错峰
    M->>C: load_window_items(feed, accum, 24h, now)
    C->>AS: filter_recent_items / parse_pubdate / window_label
    AS-->>C: 24h 窗口条目 + 真实窗口文案
    C->>C: dedupe(_norm_title/_similar_title) → KeywordCluster.group → rank
    C-->>M: topics(top 20) + source_count
    alt 条目数 >= AI_RADAR_MIN_ITEMS
        M->>ST: save(Snapshot slot_end=窗口结束, prune(7d))
        ST->>FS: mkstemp → os.replace (SD)，删过期
        ST-->>M: ok
        opt 【P1 扩展位，P0 不执行】启用 AI 增强
            M->>AI: analyze(top_topics)  [RADAR_SYSTEM]
            AI->>AS: call_text_openai(默认三层链 Pollinations→智谱→CF日门闩；实验可选 OpenRouter→CF→保上一期)
            AS-->>AI: text / None
            AI-->>M: (dict|null, model, route)
        end
        M->>R: build_payload(topics, brief, sentiment/focus, window, degraded=false)
        R-->>M: payload
        M->>FS: 原子写 /dev/shm/rss-hub/ai-radar.json
    else 空窗 / 条目不足 / 任一环节异常
        M->>M: degrade(reason)
        alt 已有上一期 ai-radar.json
            M->>FS: 保留上一期文件（不覆盖），仅日志标 degraded
        else 首次运行且空窗
            M->>R: build_payload([], brief, null, null, degraded=true, reason)
            R-->>M: 空榜 payload（含入口，不留白）
            M->>FS: 原子写 ai-radar.json
        end
    end
    M-->>S: return 0（任何失败都 0，绝不影响主链路）
    Note over R,FS: 首页/热点榜页 fetch /rss/ai-radar.json?t=... 渲染
```

### 4.2 步骤要点

1. **取数**：`feed.xml ∪ ai-accum.json`，按归一化标题去重，按 `date_raw` 过滤 `[now-24h, now]`（未来时间丢弃，与 ai-brief 一致）；窗口文案来自 `ai_summary.window_label`，`window_end_label` 取结束时间。
2. **统计**：`KeywordCluster` 先同稿合并，n-gram 词频（标题权重 3）选主关键词作事件名，报道数 = 成员数，来源 = 去重集；按报道数 → 来源数 → 时间排名。
3. **落盘**：先写 SD 快照（原子 + prune），再写展示 payload（原子）。顺序保证「有展示就有历史」。
4. **可选 AI（P1 扩展位，P0 不执行）**：P0 完全跳过此步；P1 若启用，仅当条目 ≥ `AI_RADAR_MIN_ITEMS` 且有 key 才调用，失败字段置 `null`，不重试风暴；通道口径见 11.3（生产默认三层链 Pollinations→智谱→Cloudflare 日门闩、OpenRouter 仅实验可选）。
5. **降级**：整档失败保上一期；首次空窗生成「空榜 + 入口」payload，绝不 404/空白。
6. **收尾**：`finally` 中日志写清「条目数/来源数/通道/窗口/是否降级/耗时」，`return 0`。

---

## 5. 待明确事项（仅列真正阻塞实现的问题）

| # | 问题 | 本设计的默认执行口径（未回复即按此实现，不阻塞） |
|---|---|---|
| Q-A | 露出位到底是 `Pi/site/index.html`（公网根首页，匹配线框）还是 `docs/index.html`（`/rss/` 订阅页）？任务书写后者、线框像前者。 | 两者都加：`Pi/site/index.html` 完整模块 + 导航，`docs/index.html` 精简入口卡；同一 JSON 数据源，成本可忽略 |
| ~~Q-B~~（已由 team-lead 拍板，不再待定） | 4h 摘要改造路径：任务书称 `ai-brief.service/timer`，初勘仓库只见 `ai-digest.service/timer`。 | **独立新增** `Pi/ai_brief.py` + `ai-brief.service|timer` + `ai-brief.html`；旧 `ai_digest.*` 恢复零改动。本雷达只读复用 `ai_summary`，不碰两边 |
| Q-C | OpenRouter key 到位时间未定。 | 无 key 时 RDR-00/01/02 全部走基础版/降级路径，照常上线；key 到位后仅开启 T03 的情绪/焦点结构化调用（RDR-03 另立） |
| Q-D | 首页「市场情绪/科技财经焦点」是否必须用 AI？ | 按 PRD US5：AI 可用时展示，不可用整行隐藏为入口；不单独为它阻塞发版 |

> 除以上四项外，其余设计口径均已由主理人拍板或由代码契约确定，不列为阻塞。

---

# Part B · 任务分解

## 6. 依赖包列表

**预期零新增第三方包。** 全部使用 Python 3 stdlib：

```
os, sys, json, re, html, time, datetime, email.utils, urllib.request,
hashlib, difflib, collections.Counter, tempfile, abc, typing
```

前端：原生 JS + CSS，无框架、无 CDN、无构建步骤。systemd 为现有组件。

## 7. 有序任务列表（按实现顺序）

> **口径提示**：本节已按用户拍板更新为最终 P0 范围 = RDR-00 + RDR-01 + **RDR-04 趋势（P1 提前）** + RDR-02′ 首页热点趋势模块（无 AI 文字）。P0 全程零 key、零 AI 成本；观点/立场/AI 聚类/AI 情绪焦点在 P1/P2。详见第 10 节。
>
> 优先级说明：P0 = 本期必做。全部 5 个任务均为 P0。依赖列为空表示可与其他任务并行起步。

### T01 · 项目基础设施：timer / service / 入口骨架 / 部署接线

- **Source Files**：`Pi/services/ai-radar.service`、`Pi/services/ai-radar.timer`、`Pi/ai_radar.py`（骨架：`main()` 返回 0 + `RadarConfig` env 常量 + `_log`）、`Pi/deploy.sh`、`Pi/services/moreaix-site.service`
- **Dependencies**：无
- **Priority**：P0
- **函数级要点**：
  - `ai-radar.timer`：`OnCalendar=*-*-* 00,04,08,12,16,20:00:00`、`AccuracySec=10min`、`Persistent=false`、`[Install] WantedBy=timers.target`。
  - `ai-radar.service`：`Type=oneshot`、`User=user`、`TZ=Asia/Shanghai`、`PYTHONUNBUFFERED=1`、`PYTHONDONTWRITEBYTECODE=1`；`Environment=FEED_XML=/dev/shm/rss-hub/feed.xml`、`AI_ACCUM_PATH=.../ai-accum.json`、`AI_RADAR_OUT=.../ai-radar.json`、`AI_RADAR_SNAPSHOT_DIR=/var/lib/ai-radar/snapshots`、`AI_RADAR_KEEP_DAYS=7`、`AI_RADAR_TOP_N=20`、`AI_RADAR_WINDOW_HOURS=24`、`AI_RADAR_MIN_ITEMS=3`、`AI_RADAR_MODE=keyword`、`AI_RADAR_AI_DELAY=15`；`EnvironmentFile=-/home/user/site/openrouter.env` 与 `llm.env`；`StateDirectory=ai-radar`、`StateDirectoryMode=0700`、`UMask=0077`、`ExecStartPre=/usr/bin/install -d -m 700 /dev/shm/rss-hub`、`ExecStart=/usr/bin/python3 /home/user/pi-pipeline/ai_radar.py`；沙箱照抄 `ai-digest.service`（含 `RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6`）。
  - `deploy.sh`：脚本循环加 P0 的 5 个脚本 `ai_radar.py radar_core.py radar_store.py radar_trend.py radar_render.py`（`radar_ai.py` 属 P1 扩展位，**P0 不上传**）；`UNITS`/`ENABLE_UNITS` 加 `ai-radar.service ai-radar.timer`；末尾 `is-active` 自检**在工程师已加的 `ai-brief.timer` 之后追加** `ai-radar.timer`；docs 循环加 `hot-topics.html`。**并发注意**：工程师已在该文件加 `ai_summary.py`/`ai_brief.py`、`ai-brief.service|timer` 与 `is-active` 里的 `ai-brief.timer` —— 只**追加**本雷达的行，绝不覆盖/重排工程师的行（尤其 `is-active` 那行已含 ai-brief.timer，须在其后追加）。
  - `moreaix-site.service`：`ExecStartPre` cp 行加 `docs/hot-topics.html`（**发现 C**）；`Wants` 行工程师已加 `ai-brief.service`（冷启动补 ai-brief.html）—— radar **不加入 Wants**（见 D8），该行保持工程师现状、不改。

### T02 · 数据层：24h 统计 + SD 快照读写 + 4h 趋势判定 + 门禁契约（RDR-04 并入）

- **Source Files**：`Pi/radar_core.py`、`Pi/radar_store.py`、`Pi/radar_trend.py`（**新增，趋势数据基础**）、`tests/test_ai_radar.py`（core/store/trend 部分）、`tools/gate_contracts.py`、`tools/review_check.py`、`tests/test_gate.py`
- **Dependencies**：T01
- **Priority**：P0（**不依赖 OpenRouter key / 零 AI 成本**）
- **函数级要点**：
  - `radar_core.py`：`load_window_items(feed, accum, hours=24, now=None)`（`ai_summary.filter_recent_items(..., max_items=0)`）、`dedupe(items)`（复用 `ai_digest._norm_title/_similar_title`）、`ClusterStrategy`/`KeywordCluster`/`get_clusterer(mode)`、`build_topics(items, strategy)`、`rank(topics)`。
  - `radar_store.py`：`atomic_write(path, text)`（mkstemp+replace）、`save(snapshot)`（文件名 `YYYYMMDD-HH.json`，**每 4h 写入一次 = 趋势数据基础**）、`load_all()`（**供趋势档位对比读取**）、`prune(days=7)`（按时间保留 ≤42 份）。
  - `radar_trend.py`（新增）：`classify(current, prev)` → 🔥/📉/🆕/⚡ 四标签（阈值为新增 env `AI_RADAR_RISE_RATE=0.5` / `AI_RADAR_FALL_RATE=0.3`，快照不足 2 档按 🆕）；`build_series(hash, snapshots, slots=AI_RADAR_TREND_SLOTS)` → 最近 4 档 `{slot_end, report_count}`；事件跨档身份用 `sha1(key)[:12]`。
  - `gate_contracts.py`：`check_ai_radar_timer`（复用 `_RE_AI_CAL_HOURS` / `_AI_EXPECTED_HOURS` 思路，指向 `Pi/services/ai-radar.timer`，核对 `00,04,...,20` 与 `Persistent=false`）；`check_ai_radar_snapshot_dir`（照抄 `check_journal_snapshot_dir`，路径改 `AI_RADAR_SNAPSHOT_DIR` / `Pi/ai_radar.py` / `Pi/services/ai-radar.service`，tmpfs 黑名单同 `_SNAPSHOT_TMPFS`）—— **趋势提前 P0 后该门禁不弱化，是持久化保障**。**并发注意**：工程师会把原 `check_ai_digest_timer` 改指向 `ai-brief.timer`（可能改名 check_ai_brief_timer）—— 本任务是**新增独立函数**，不改工程师的函数、不复用其函数被改后的路径常量。
  - `review_check.py:main()` 追加两行调用本雷达检查；`test_gate.py` 加本雷达检查的正反用例（同原 ai-digest timer 用例风格），不覆盖工程师的用例。

### T03 · 编排与降级 + payload 渲染（P0 不调用 AI；AI 仅扩展位）

- **Source Files**：`Pi/ai_radar.py`（完整实现）、`Pi/radar_render.py`、`tests/test_ai_radar.py`（编排/降级/render 部分）
- **Dependencies**：T01、T02
- **Priority**：P0（**零 key / 零 AI 成本**；`radar_ai.py` 不属 P0，仅作 P1 扩展位预留）
- **函数级要点**：
  - `ai_radar.py:main()`：全程 `try/except Exception → _log + return 0`；`run_once(now)` 串起「取数 → 去重 → 统计 → **趋势判定（T02.radar_trend）** → 写 SD 快照 → payload → 原子写 → 降级」；`degrade(reason)` 实现「保上一期 / 首次空空榜」两分支（D7）；日志格式 `[ai-radar YYYY-MM-DD HH:MM:SS] ...`。**P0 代码路径不 import、不调用 `radar_ai`，不读任何 AI env / key。**
  - `radar_render.py`：`build_payload(...)`（3.3 + 10.4 schema，`window_end_label` 取窗口结束；注入 T02 算出的 `status` 与 `trend_series`；`sentiment`/`focus` 恒 `null`、`brief` 保留但 P0 不渲染）、`topic_view(t, limit=5|12)`、`escape(s)`（html.escape）。
  - `tests/test_ai_radar.py`：编排/降级/render 用例（含 status 注入、无 AI 字段断言）。

### T04 · 首页「热点 + 趋势」模块 + 热点榜静态页（无 AI 文字）

- **Source Files**：`Pi/site/index.html`、`docs/index.html`、`docs/hot-topics.html`、`docs/sitemap.xml`
- **Dependencies**：T01、**T02（强依赖：趋势标签与 mini 走势来自 SD 快照对比，数据层未就绪不得先做首页模块）**
- **Priority**：P0（零 key；页面无 AI 文字字段）
- **函数级要点**：
  - `Pi/site/index.html`：header 追加 3 个导航项（热点榜→`/rss/hot-topics.html`，升温/观点 P1 占位同锚点）；hero 顶部插入 `<section id="ai-radar">`，JS `fetch('/rss/ai-radar.json?t='+Date.now(), {cache:'no-store'})`；渲染 `window_end_label`、前 3 热点（排名 / 事件名 / 报道数 / 来源数 / **趋势标签 🔥📉🆕⚡**）+ 每个热点最近 4 档 `trend_series` 迷你走势 + 「查看完整热点榜」入口（→`/rss/hot-topics.html`）；**不渲染** `sentiment` / `focus` / 市场情绪 / 科技财经焦点 / ai-brief 日报入口；`degraded=true` 时显示「数据更新中」+ 入口；DOM 全部 `textContent`，链接仅 `http(s)` 放行 `target=_blank rel=noopener noreferrer`。
  - `docs/index.html`：顶部精简卡（三大热点 + 趋势标签 + 完整热点榜入口），不改现有 `<script>` 与订阅卡。
  - `docs/hot-topics.html`：独立静态页，fetch 同一 JSON，取 `all_topics`（≤20），排序控件（报道数/来源数）+ 趋势标签图例（10.3 口径），点击展开 `samples` 与 `trend_series`；样式沿用现有 CSS 变量风格（浅/深色）。
  - `docs/sitemap.xml`：新增 `hot-topics.html` 的 `<url>` 条目。

### T05 · 文档/门禁/参数表收口 + 端到端验证

- **Source Files**：`README.md`、`OPERATIONS.md`、`tests/test_ai_radar.py`（补齐趋势判定/降级/渲染用例）、`tests/test_gate.py`（回归）
- **Dependencies**：T02、T03、T04
- **Priority**：P0
- **函数级要点**：
  - README 目录树新增全部新文件与 `tests/test_ai_radar.py # N 例`，更新 `tests/ # 总数` 与「单测：N 个用例」（**发现 E**）；OPERATIONS 参数表补齐雷达 env（含 3 个趋势阈值 `AI_RADAR_RISE_RATE=0.5` / `FALL_RATE=0.3` / `TREND_SLOTS=4`），数值与代码默认严格相等；补 4h 计时器说明、SD 快照章节与趋势标签图例（10.3 口径）。**并发注意**：README/OPERATIONS/CHANGELOG/version/docs 页脚由工程师随 ai-brief 升版；本任务只**追加**雷达参数行/目录树行/用例数，合并工程师最终 diff 后再定总数，绝不覆盖其版本行。
  - 验证清单：`python tools/review_check.py` 全绿（含两个新 gate，且工程师的 ai-brief timer 检查也绿）；`python -m unittest discover -s tests` 全过（含趋势正反用例：升温/回落/新增/持续/快照不足）；`tests/golden.txt` 与改动前逐字节一致；手动跑一次 `AI_RADAR_OUT=<tmp> python Pi/ai_radar.py` 检查 payload schema、`status` 与 `trend_series` 注入、`sentiment`/`focus` 恒 null、第二次跑保上一期；确认 `deploy.sh` 两处追加（新增脚本/单元 + docs 循环）与 `moreaix-site` ExecStartPre 行（发现 C），且与工程师的 ai-brief 上传清单并存；**确认 P0 运行全程无 key、无 AI 调用日志**。

## 8. 共享知识 / 跨文件约定

1. **变量归属**：`FEED_XML` / `AI_ACCUM_PATH` 只读输入；`AI_RADAR_OUT`（tmpfs 展示）、`AI_RADAR_SNAPSHOT_DIR`（SD 历史）为雷达独占输出；任何 radar 脚本不得写 `ai-accum.json`、`ai-digest.html`、`ai-brief.html`、`feed.xml`、`rotate.json`。
2. **模块 import**：`Pi/` 下脚本互 import 用 `sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))`（同 `accum_update.py`）；对 `ai_summary` / `ai_digest` / `ai_brief` 只做只读 import，绝不修改其文件；`ai_summary` 由工程师维护，其签名变化（如 `generate_summary` 追加第 5 参数）不影响本雷达（只用 `call_text_openai` 等稳定原语）。
3. **tmp 文件命名**：一律 `mkstemp(prefix=<目标basename> + ".", suffix=".tmp", dir=<目标同目录>)`；不得使用固定 `.tmp` / `.new` 名，避免与 ai-digest / ai-brief / accum_update 并发踩踏；异常时 `os.unlink` 残骸。
4. **日志格式**：`[ai-radar YYYY-MM-DD HH:MM:SS] <msg>`，systemd journal 一眼可辨；每档必记「条目数/来源数/通道/窗口/降级原因/耗时」。
5. **失败退出码 0 的语义**：表示「本次尽力而为、未污染主链路与上一期产物」，**不是**「成功生成」。可观测性靠日志 `degraded` 与 payload 的 `degraded/degraded_reason` 字段；不得用非 0 退出码表达降级（会被 systemd 记失败、误导告警）。
6. **时间与窗口**：全链路 SGT（UTC+8），窗口右端 = 触发整点；`window_end_label` 用结束时间；跨零点按实际可用数据标注真实窗口，不取昨日缓存凑数（与 ai-brief 一致）。
7. **env 数字默认必须进文档**：`7 / 20 / 24 / 3 / 15` 等默认值在 `OPERATIONS.md` 参数表要与代码 `os.environ.get("X", "默认值")` 严格一致（门禁逐值比对）。
8. **安全**：页面 JS 只认 `http(s)` 链接；第三方标题/来源/摘要一律 `textContent`；禁止 `eval(` / `document.write(`（门禁硬查）；AI 返回文本进 payload 前 `html.escape`。
9. **成本**：观点/立场（P1/P2）必须与情绪/焦点共用**同一次** `analyze()` 调用，不重复烧额度；两路失败不重试风暴；保持 `$0/月`（免费档 + key）。
10. **零改动/零升版**：按 0.3 清单执行；本雷达不改 `version.py` / `CHANGELOG.md` / docs 页脚（由工程师随 ai-brief 发版统一升）、不改 golden；新数据用 `radar_schema=1.0`。与工程师共用文件（deploy.sh / gate_contracts.py / test_gate.py / README / OPERATIONS）一律**只追加雷达行、不覆盖对方行**。

## 9. 任务依赖图（Mermaid）

> 本节已按用户拍板更新（趋势 RDR-04 从 P1 提到 P0）。最终 P0 任务顺序见第 10.5 节 Task 表；下图为对应的依赖图。

```mermaid
graph LR
    T01[T01 基础设施<br/>service/timer/入口骨架/部署接线] --> T02[T02 数据层<br/>统计+SD快照读写+4h趋势判定+门禁契约]
    T01 --> T03[T03 编排+降级+payload渲染<br/>P0不调用AI]
    T01 --> T04[T04 首页热点+趋势模块<br/>热点榜页，无AI文字]
    T02 --> T03
    T02 --> T04
    T02 --> T05[T05 文档/门禁/参数表<br/>收口+端到端验证]
    T03 --> T05
    T04 --> T05
```

- **关键路径**：`T01 → T02 → {T03, T04} → T05`。**T02 数据层（含 SD 快照读写与 4h 趋势判定）是 T03/T04 的共同前置，T04 首页模块强依赖 T02**。
- **P0 全程零 OpenRouter key、零 AI 成本**：依赖图已无 key 节点；`radar_ai.py` 与任何 AI 通道调用留作 P1/P2 扩展位，不在本期任务内。观点/立场/AI 聚类/AI 情绪焦点全部 P1/P2。

---

## 10. 用户拍板后的 P0 调整（2026-12-06，覆盖第 3/7/9 节旧口径）

> **本章节为最终口径，与前文（第 0–9 节）冲突处一律以本章节为准。** 第 3 节（数据结构）、第 7 节（任务列表）、第 9 节（依赖图）已就地同步为本口径；本章节为集中说明。本说明不新增源码，仅调整范围、判定口径与任务归属。

### 10.1 范围变更摘要（三处）

| # | 变更 | 影响 |
|---|---|---|
| C-1 | **首页顶部只做「热点 + 趋势」**：热点榜 + 升温/回落标签（🔥快速升温 / 📉热度回落 / 🆕新增 / ⚡持续）；**移除** AI 情绪、市场情绪、科技/财经焦点等一切 AI 文字 | RDR-02 收敛为 **RDR-02'**；`sentiment` / `focus` 从 P0 产物与页面移除，降为可选扩展位 |
| C-2 | **RDR-04 趋势追踪从 P1 提前到 P0** | SD 快照（`/var/lib/ai-radar/snapshots`、7 天 ≤42 份、原子写、门禁 `check_ai_radar_snapshot_dir`）**原方案不变，整体纳入 P0**；新增 4h 档位对比与趋势判定 |
| C-3 | **P0 完全不依赖 OpenRouter key，零成本可上线** | `Pi/radar_ai.py` 移出 P0，仅作 P1/P2 扩展位预留；观点对比 / 立场光谱 / AI 情绪焦点全部留 P1/P2 |

**调整后 P0 = RDR-00 基础设施 + RDR-01 热点榜基础版 + RDR-04 趋势 + RDR-02′ 首页热点趋势模块（无 AI 文字）。**

### 10.2 首页模块最终定义（RDR-02′）

- 渲染内容（P0 全部、且仅有）：`window_end_label`（「AI 目光 · HH:00」，窗口结束时间）+ 前 3 热点（排名 / 事件名 / 报道数 / 来源数 / **趋势状态标签**）+ 每个热点的最近 4 档报道数迷你走势 + 指向 `hot-topics.html` 的「查看完整热点榜」入口。
- **不渲染**：`sentiment`、`focus`、市场情绪行、科技/财经焦点行、ai-brief 日报正文入口（ai-brief 产物入口降为 P1 可选扩展）。payload 中 `sentiment` / `focus` 恒为 `null`、`brief` 字段保留但 P0 页面不读取 —— 字段保留仅为前向兼容，不构成 key 依赖。
- 跨零点、未来时间守卫、真实窗口标注沿用 `ai_summary.window_label` / `filter_recent_items`（纯函数，无 key）。
- 零改动约束不变：`Pi/site/index.html` / `docs/index.html` 只加模块与入口，不动现有 header / 订阅卡 / 轮播脚本；静态页同步硬约束（发现 C）不变。

### 10.3 趋势判定口径（RDR-04，新增于 P0）

在 `Pi/radar_trend.py` 实现，基于 SD 快照最近 N 档（默认 4 档 / 16h）按事件 `hash` 对齐（跨档身份用 `sha1(key)[:12]`，已在快照 schema 中）：

| 标签 | 判定（互斥，按序命中即停） |
|---|---|
| 🆕 新增 | 上一档快照中无此事件 `hash` |
| 🔥 快速升温 | 有上一档且 `report_count ≥ prev × (1 + AI_RADAR_RISE_RATE)` |
| 📉 热度回落 | 有上一档且 `report_count ≤ prev × (1 − AI_RADAR_FALL_RATE)` |
| ⚡ 持续 | 其余（连续在榜、变化未达升/降阈值）—— 表示「持续在榜」 |

- 阈值 env（默认）：`AI_RADAR_RISE_RATE=0.5`、`AI_RADAR_FALL_RATE=0.3`、`AI_RADAR_TREND_SLOTS=4`；**均为新增 env，T05 必须同步进 OPERATIONS 参数表**（数值与代码默认严格相等，否则 `check_doc_sync` 报红）。
- 快照不足 2 档（如首次上线 / 跨零点）：全部按「上档无此事件」判 🆕，页面注明「趋势数据积累中」，不空白。
- **口径覆盖说明**：PRD §5.5 图例中的「→平稳」「⚡一次性事件」在本调整后不再使用；P0 统一为上表 4 个标签，⚡ 含义由「一次性」改为「持续在榜」。页面图例按本表文案。
- 每热点 `trend_series`：从快照取最近 `AI_RADAR_TREND_SLOTS` 档的 `{slot_end, report_count}`，供迷你走势；由 `radar_trend.build_series(hash, snapshots)` 产出。

### 10.4 数据结构增量（在 3.1 / 3.3 基础上，仅增改下列字段）

```jsonc
// top_topics[] / all_topics[] 元素：status 由 P0 占位升级为实算，新增 trend_series
{
  "status": "🔥",                 // P0 起实算：🆕 / 🔥 / 📉 / ⚡（见 10.3）
  "trend_series": [               // 最近 4 档，用于迷你走势
    {"slot_end": "12-06 08:00", "report_count": 48},
    {"slot_end": "12-06 12:00", "report_count": 128}
  ]
}

// payload 顶层：AI 文字字段在 P0 固定为空，不渲染
{
  "sentiment": null, "focus": null,   // P0 恒 null（扩展位）
  "brief": {"available": false, "url": "/rss/ai-brief.html", "title": "近四小时 · AI 中文简报"} // P0 不渲染
}
```

`radar_schema` 保持 `1.0`（新增字段为向后兼容的可选字段，不构成破坏性变更）；快照 schema（3.2）不改。

### 10.5 任务列表修订（仍为 5 个任务，趋势并入 P0）

| 任务 | 名称 | Source Files | 依赖 | 优先级 |
|---|---|---|---|---|
| **T01** | 项目基础设施：timer/service/入口骨架/部署接线（**不变**） | `Pi/services/ai-radar.service`、`Pi/services/ai-radar.timer`、`Pi/ai_radar.py`(骨架)、`Pi/deploy.sh`、`Pi/services/moreaix-site.service` | 无 | P0 |
| **T02** | 数据层：24h 统计 + **SD 快照 + 4h 趋势判定** + 门禁契约 | `Pi/radar_core.py`、`Pi/radar_store.py`、**`Pi/radar_trend.py`(新)**、`tests/test_ai_radar.py`(core/store/trend)、`tools/gate_contracts.py`、`tools/review_check.py`、`tests/test_gate.py` | T01 | P0 |
| **T03** | 编排与降级 + payload 渲染（**去掉 AI 接线**） | `Pi/ai_radar.py`(完整实现)、`Pi/radar_render.py`、`tests/test_ai_radar.py`(编排/降级/render) | T01、T02 | P0 |
| **T04** | 首页「热点 + 趋势」模块 + 热点榜静态页（**去掉 AI 文字**） | `Pi/site/index.html`、`docs/index.html`、`docs/hot-topics.html`、`docs/sitemap.xml` | **T01、T02（数据层快照必须先于首页模块）** | P0 |
| **T05** | 文档/门禁/参数表收口 + 端到端验证 | `README.md`、`OPERATIONS.md`、`tests/test_ai_radar.py`(补齐)、`tests/test_gate.py` | T02、T03、T04 | P0 |

**要点变化（相对第 7 节）**：
- `Pi/radar_trend.py` 为 P0 新增文件（趋势判定 + series 构建）；`Pi/radar_ai.py` **移出 P0**，仅作 P1/P2 扩展位预留（观点/立场/AI 情绪共用一次调用）。
- T03 不再有 AI 通道接线，`main()` 串接「取数→去重→统计→**趋势判定**→快照→payload→原子写→降级」；`degrade()` 语义不变。
- T04 渲染 `status` + `trend_series`，`sentiment`/`focus` 分支整段删除；显式依赖 T02（趋势数据就绪）。
- T05 参数表新增 3 个趋势 env（10.3），并补趋势正反用例（升温/回落/新增/持续/快照不足）。
- `gate_contracts.py` 两项检查（`check_ai_radar_timer`、`check_ai_radar_snapshot_dir`）**照旧纳入 T02**，snapshot 门禁是 RDR-04 的持久化保障，不因提前而弱化。

**修订后依赖图（P0 全程零 key 依赖）**：

```mermaid
graph LR
    T01[T01 基础设施] --> T02[T02 数据层<br/>统计+SD快照+趋势判定+门禁]
    T01 --> T03[T03 编排+降级+payload渲染]
    T01 --> T04[T04 首页热点趋势模块+热点榜页]
    T02 --> T03
    T02 --> T04
    T02 --> T05[T05 文档/门禁/参数表<br/>收口+端到端验证]
    T03 --> T05
    T04 --> T05
```

- 关键路径：`T01 → T02 → {T03, T04} → T05`；**T04 强依赖 T02**（趋势标签与 mini 走势来自快照对比，数据层未就绪不得先做首页模块）。
- 已无 OpenRouter key 依赖节点：P0 不调用任何 AI 通道，零成本即可上线。

### 10.6 待明确事项 B 关闭 / 工程师事实核对

- **Q-B 已关闭**：ai-brief 现为**独立单元**，不再是「按仓库实名 ai-digest.service/timer」。工程师已确认并落地：`ai_digest.py` / `ai-digest.service` / `ai-digest.timer` 已回退 HEAD（diff=0，零改动）；新增 `Pi/ai_brief.py` + `Pi/services/ai-brief.service` + `ai-brief.timer`，产物 `ai-brief.html`；`ai_summary.py` 保留为共享组件。本雷达只读复用 `ai_summary` 的纯函数与通道原语，不碰 ai-brief 与 ai-digest 任一产物。第 5 节 Q-B 的划线条目以本条为准。

### 10.7 P1/P2 范围（本期不实现，仅扩展位）

观点对比 / 立场光谱 / AI 情绪焦点 / AI 聚类增强（`AICluster`）/ 完整 ai-brief 日报入口 —— 全部留 P1/P2。预留点不变：`ClusterStrategy` 接口、payload 的 `status` / `trend_series` / `samples` / `radar_schema`、`Pi/radar_ai.py` 扩展位。其中 P1 若启用 AI 情绪焦点，须与观点/立场共用一次 `radar_ai.analyze()` 调用以守 `$0/月`。

### 10.8 AI 通道依赖降级为「P1 才需要」（解除 P0 阻塞）

- 此前汇报曾把「`ai_summary.call_text_openai` / `OPENROUTER_*` 签名稳定」列为新增协同依赖。**P0 现在完全不调用 AI**（`radar_ai.py` 不在 P0、不读任何 AI env/key），故这条**对 P0 不再构成阻塞**。
- 仅当 **P1** 启用 AI 情绪/观点/立场/聚类时，才需要 `ai_summary` 的 `call_text_openai` 与 `OPENROUTER_ENDPOINT` / `OPENROUTER_MODEL` 保持稳定；届时再与工程师核对即可。P0 可立即开工、零成本上线。

---

## 11. 免费资源与维护方式

### 11.1 依赖的免费/本地资源清单（并标注「永久免费」与「当前免费但政策可变」）

| 资源 | 用途 / 归属 | 费用性质 |
|---|---|---|
| **本地硬件树莓派 Pi** | 跑 radar / ai-brief / 5min 抓取；一次性硬件投入，无持续服务费 | **永久免费（自有硬件，无持续费用）** |
| **tmpfs `/dev/shm`** | 运行中产物：`ai-radar.json`、`ai-brief.html`、`feed.xml`、`ai-accum.json`；内存盘、零 SD 写盘、**重启即清空** | **永久免费（本地内存资源）** |
| **本地 SD 卡 `/var/lib/ai-radar/snapshots`** | RDR-04 趋势历史快照；非 tmpfs（`StateDirectory=ai-radar`，门禁 `check_ai_radar_snapshot_dir` 强校验），重启后仍可查 | **永久免费（本地存储，写盘频率极低：每 4h 一次）** |
| **P0 雷达自身** | 关键词/n-gram 词频统计 + 同稿去重 + SD 快照 + 静态页渲染，全部本地 stdlib 完成；**零外部 AI 调用、零 key、零第三方包** | **永久免费（不依赖任何外部服务/额度）** |
| **Pollinations（Classic 匿名 = 真免费；`sk_` 新平台 = 可选、非免费）** | **仅 P1/P2 的 AI 功能**：三层链**主力**。Classic `POST https://text.pollinations.ai/openai`，model `openai-fast`，**匿名可用**（非空占位 Bearer 不影响），每 IP **45 秒 1 次**限流，长 prompt 约 9 秒返回 500–600 字中文；新平台 `gen.pollinations.ai` 带 `sk_` key 虽无平台限流，但**按 token 计费（pollen 余额），非永久免费、仅低成本**，默认关闭（`POLLINATIONS_USE_KEY=1` 才启用，模型用 `z-ai/glm-5.3-flash,qwen/qwen3.8-flash` 逗号降级）；Classic 匿名档无需 key 文件 | **Classic 当前免费但政策可变**（限流阈值/匿名策略上游可改）；**新平台按量计费，不计入免费资源** |
| **智谱 GLM-4.7-Flash** | **仅 P1/P2 的 AI 功能**：三层链**备用**（有 key 才走）。`https://open.bigmodel.cn/api/paas/v4/`，model `glm-4.7-flash`，200K 上下文；官方定价页注明**输入/输出/缓存免费**；必须 `thinking:{"type":"disabled"}`（经 `call_text_openai` 的 `extra_body` 透传）；key 文件 `/home/user/site/zhipu.env`（600，不进仓库） | **当前免费但政策可变**（官方标注免费，政策可变） |
| **Cloudflare Workers AI 免费档** | **仅 P1/P2 的 AI 功能**：三层链**兜底**（日门闩，一天最多调用一次）。`LLM_*`，model `@cf/meta/llama-3.1-8b-instruct-fp8-fast`，10,000 Neurons/day；失败保上一期；用户拍板「一天只调用一次」 | **当前免费但政策可变** |
| **OpenRouter Free Tier** | **仅 P1/P2，实验可选、默认关闭**（`AI_BRIEF_USE_OPENROUTER=1` 才启用）：免费模型（`recursive/flint-v1.1:free`，可由 `OPENROUTER_MODEL` 覆盖）。**真机实测不适合长 prompt**：reasoning 无限膨胀吃光 token 出空正文、flint 强制思考无法关闭、免费日额度耗尽；Gemma 4 亦因持续 429 弃用。免费模型名单可变 | **当前免费但政策可变** |
| **Cloudflare Tunnel / GitHub Actions / GitHub Pages** | 现有对外入口与发布链路（如适用），沿用现状、本期不改 | **当前免费但政策可变** |

> 结论：**P0 完全由「永久免费」的本地资源构成**（Pi + tmpfs + SD + stdlib），不受任何上游免费政策影响；只有 P1/P2 的 AI 增强才引入「当前免费但政策可变」的外部资源，且均可通过降级回到 P0 基础版。

### 11.2 P0 日常维护（可操作项）

1. **快照目录权限**：`/var/lib/ai-radar/snapshots` 由 `StateDirectory=ai-radar` + `StateDirectoryMode=0700` + `UMask=0077` 建立，目录 0700、文件 0600；不得改回 `/dev/shm` / `/run` / `/tmp`（门禁 `check_ai_radar_snapshot_dir` 会报必改）。核验：`ls -ld /var/lib/ai-radar/snapshots`。
2. **体积上限**：每档只存必要字段（事件 key/hash、报道数、来源 ID、时间戳、窗口文案），top-N=20；`prune(days=7)` 每档执行，**保留 7 天 ≤42 份**（约 4KB/份、合计 ≈170KB）。核验：`find /var/lib/ai-radar/snapshots -type f | wc -l` 应 ≤42；超出说明 prune 失效。`AI_RADAR_KEEP_DAYS` 可调，改后同步 OPERATIONS 参数表。
3. **tmpfs 重启后重建**：`/dev/shm` 重启即空 → `ai-radar.json` 由下一档 4h timer 重建；重启后到下一档之间，首页 JS `fetch` 失败应显示「数据更新中」+ 入口、不留空白（不依赖开机补跑，见 D8）；ai-brief 同理。
4. **失败退出码 0 与日志关键词**：radar 任何失败都 `return 0`（尽力而为、不拖垮主链路），**不能靠退出码判断健康**；看 journal 关键词 `grep 'ai-radar'`，日志格式 `[ai-radar YYYY-MM-DD HH:MM:SS] ...`，必含条目数/来源数/窗口/是否降级/耗时；产物 `degraded` / `degraded_reason` 字段是第二观测点。
5. **门禁与测试**：改代码后跑 `python tools/review_check.py`（含 `check_ai_radar_timer`、`check_ai_radar_snapshot_dir`）与 `python -m unittest discover -s tests`（含趋势正反用例）；确认 golden 基线不变。

### 11.3 key / 额度与降级链（**P1 起才需要，P0 无需任何 key**）

1. **存放路径与权限**：智谱 `ZHIPU_API_KEY` 写 `/home/user/site/zhipu.env`，Cloudflare `LLM_API_KEY` 写 `/home/user/site/llm.env`，OpenRouter `OPENROUTER_API_KEY` 写 `/home/user/site/openrouter.env`，均 **600 权限、不进仓库**；由 service 的 `EnvironmentFile=-...` 注入（前面的 `-` 表示缺文件也照常启动）。Pollinations Classic 匿名档**无需 key**；新平台 `sk_` key 若启用同样只从 env 读、600、不进仓库。**所有 key 只从环境变量读、日志不打印 key**；用户已决定轮换已暴露的 key，**新 key 由用户自己写进 Pi，不经对话**。
2. **降级链（三层链，用户拍板后确定）**：
   - **① 主力 Pollinations**：`POST https://text.pollinations.ai/openai`（/openai 已是完整 chat completions 端点，不拼子路径），model `openai-fast`，匿名可用（**非空**占位 Bearer 如 `pollinations` 不影响，空 key 未实测不用），每 IP 45 秒 1 次限流，长 prompt 约 9 秒返回 500–600 字中文。新平台 `gen.pollinations.ai` 带 `sk_` key 无平台限流但**按 token 计费、非免费**，默认关闭，`POLLINATIONS_USE_KEY=1` 才启用（模型 `z-ai/glm-5.3-flash,qwen/qwen3.8-flash`）。
   - **② 备用 智谱 GLM-4.7-Flash**（有 `zhipu.env` key 才走）：`https://open.bigmodel.cn/api/paas/v4/`，model `glm-4.7-flash`，200K 上下文，输入/输出/缓存免费；必须 `thinking:{"type":"disabled"}`，经 `call_text_openai` 的 keyword-only `extra_body` 透传。
   - **③ 兜底 Cloudflare Workers AI**（**日门闩，一天最多一次**）：`LLM_*`，model `@cf/meta/llama-3.1-8b-instruct-fp8-fast`，10,000 Neurons/day；当日门闩已占用则跳过、直接 **保上一期**。
   - **实验可选**（`AI_BRIEF_USE_OPENROUTER=1` 才启用，默认关闭、不建议生产开）：OpenRouter 主模型（当前 `recursive/flint-v1.1:free`，可选参数 `openrouter_model` 覆盖）→ 429/报错/空正文时按 `OPENROUTER_FALLBACK_MODELS` 依次换备模型（`baidu/ernie-5.5-flash-preview:free`、`nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free`）→ Cloudflare（日门闩）→ **保上一期**。
   - 全失败/空返回不覆盖上一期产物，不重试风暴；OpenRouter 实测不适合长 prompt（reasoning 吃光 token / flint 强制思考 / 免费日额度耗尽），故默认关闭、仅作实验。
3. **通过环境变量改模型而不改代码**：**主力** Pollinations 匿名档端点与 `openai-fast` 模型固定、无需改 env；新平台按量计费档用 `POLLINATIONS_USE_KEY=1` + `POLLINATIONS_API_KEY`（模型 `z-ai/glm-5.3-flash,qwen/qwen3.8-flash`，非免费、按需启用）；**备用** 智谱走 `ZHIPU_API_KEY` + `extra_body` 关 thinking（模型 `glm-4.7-flash`）；**兜底** Cloudflare 用 `LLM_MODEL` / `LLM_BASE_URL`；**实验通道**主模型用 `OPENROUTER_MODEL` / 可选参数 `openrouter_model`，备模型用 `OPENROUTER_FALLBACK_MODELS`；新增/更换免费模型上线时只改 env（或 service 的 Environment 行），不动 Python 源码。
4. **额度观测**：429 限流、空返回、降级均写 journal；发现频繁降级时先查额度/限流，再考虑错峰（`AI_RADAR_AI_DELAY`）或更换免费模型。

### 11.4 免费政策的不可控性与本方案的抵御设计

- 上游可随时**限流、调整免费模型名单、收紧免费额度或终止免费档**；「当前免费」不等于「永久可用」。
- 本方案**不依赖单一免费资源**：P0 全部计算/存储/展示都在本地 Pi + tmpfs + SD 完成，**零外部调用、零 key**，这是最强的抗政策变动保障——即便所有外部免费服务同时消失，P0 的热点榜 + 趋势 + 首页模块仍正常工作。
- P1/P2 的 AI 增强均是**可选增量**：`ai_summary` 的失败路由 + 保上一期让外部不可用时自动回落到 P0 基础版，不留空白、不影响主链路；因此「上游变卦」的最坏结果只是失去 AI 增强，而非站点不可用。

> 标注口径：**永久免费** = 自有本地硬件/内存/存储 + stdlib，无外部服务与额度依赖；**当前免费但政策可变** = 一切第三方免费层（Pollinations **Classic 匿名档** / 智谱 GLM / Cloudflare / OpenRouter / GitHub），仅 P1/P2 使用且可降级。Pollinations **新平台 `sk_` 档按量计费、非免费**，不计入上述免费资源。

*（结语，已按 2026-12-06 用户拍板更新）本文档为增量系统设计。本期 P0 = RDR-00 基础设施 + RDR-01 热点榜基础版 + **RDR-04 趋势追踪（已从 P1 提前）** + RDR-02′ 首页「热点 + 趋势」模块（无 AI 文字），全程零 AI 成本、不依赖 OpenRouter key。**趋势不在 P1/P2，已纳入本期 P0。** 仍留 P1/P2 的是：观点对比 / 立场光谱 / AI 聚类增强（`AICluster`）/ AI 情绪与科技财经焦点 / 完整 ai-brief 日报入口，仅在 `ClusterStrategy`、`radar_ai`（扩展位）、`samples`、`radar_schema` 等处预留接口与字段，不在本期 P0 任务列表内实现。*
