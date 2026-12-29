# rss-hub · RSS 聚合头条

> 当前版本 **v1.34.1**（版本历史见 [CHANGELOG.md](CHANGELOG.md)）
>
> **专为 [Dot (Quote/0)](https://dot.mindreset.tech/docs/quote_0) 墨水屏设备开发**——
> 一款基于 ESP32-C3 的 2.13 寸黑白墨水屏桌面设备。输出按它的真实显示链路做过专门适配：
> 标题转纯文本（摘掉 emoji / 装饰符号，避免墨水屏豆腐块）、标题只留屏上显示得下的 13 全角字、
> 余下原文接进 `<description>` 正文、字段极简化。完整版 `feed.xml` 同时兼容任意标准 RSS 阅读器。

把几十个 RSS 源的**最新 5 条**抓下来，跨源去重、按发布时间倒序**取最新 120 条**（正文全文不截断），
合成一个新的 RSS，
由 **GitHub Actions** 定时重建、**GitHub Pages** 对外发布。全程免费、无需服务器、无需本机常开，
**不调用任何需要密钥的接口**。

```
feeds.txt ──► build_feed.py ──► docs/feed.xml ──► GitHub Pages ──► RSS 阅读器（完整版）
（源清单）    （Actions 里跑）        │
                                    ├──────────► 树莓派（Pi/）  ──► moreaix.com ──► Dot 设备（设备版，一条一轮播）
                                    └──────────► 树莓派（kindle/）──► Kindle      （看板，一屏一张图）
```

**两份产物、两条发布链路**：GitHub Actions 只发**完整版** `feed.xml`；
**设备版** `feed-wrap.xml` 由树莓派上的 `Pi/rotate_screen.py` 每 5 分钟选一条写出来，发布在
`moreaix.com/rss/`（GitHub 不再发这一份，旧地址已 404）。抓取与显示是**两条独立时间线**，
细节见 [Pi/README.md](Pi/README.md)。

> `Pi/` 与 `kindle/` 是**两个相互独立的项目**，各自有自己的 `deploy.sh` 与 systemd 单元，
> 互不引用。它们只是恰好都在同一台树莓派上运行 —— 改 Kindle 不需要跑 Pi 的部署，反之亦然。
> 看板那一路见 [kindle/README.md](kindle/README.md)。

## 订阅地址

| 用途 | 地址 |
|---|---|
| **设备版**（Dot App 里填这个，由树莓派发布） | `https://moreaix.com/rss/feed-wrap.xml` |
| 完整版（电脑 / 手机阅读器） | `https://cheney-hub.github.io/rss-hub/feed.xml` |
| 说明页 | https://cheney-hub.github.io/rss-hub/ |
| 屏幕效果预览 | https://cheney-hub.github.io/rss-hub/screen.html |
| 英文介绍 / 意见墙 | https://m.moreaix.com/ |
| 镜像 1（raw） | `https://raw.githubusercontent.com/cheney-hub/rss-hub/main/docs/feed.xml` |
| 镜像 2（jsDelivr） | `https://cdn.jsdelivr.net/gh/cheney-hub/rss-hub@main/docs/feed.xml` |

> 设备版**不在 GitHub 上**：仓库已不再生成 `docs/feed-wrap.xml`，旧地址
> `cheney-hub.github.io/rss-hub/feed-wrap.xml` 会 404。设备版与轮播游标都在树莓派上，
> 由 `Pi/rotate_screen.py` 每 5 分钟写一次（见 [Pi/README.md](Pi/README.md)）。

站点地图有两份，各管各的主机：`https://moreaix.com/sitemap.xml` 收 **10 条**根域页面
（含 `https://moreaix.com/kindle/`），源文件 `docs/sitemap.xml` 与 `Pi/site/sitemap.xml`
保持一致；`https://m.moreaix.com/sitemap.xml` 只收英文页自己，源文件 `Pi/site-m/sitemap.xml`。
两份 `robots.txt` 各指向自己主机的 sitemap，不要合并或互相抄。

完整版粘进 FreshRSS / Feedly / Inoreader / NetNewsWire / 阅读 等任意阅读器即可。
设备版填进 Dot App 的「循环内容」列表——**页首小字显示「RSS 头条 · 小屏」才说明用对了源**。

## 当前实况

| 项目 | 数值 |
|---|---|
| 订阅源 | 64 个（**国际中文媒体优先**：中国台湾、中国香港、海外；另有央媒党媒、中文综合、财经快讯、科技、生活健康、门户） |
| 每源抓取 | 取最新 5 条 → 按时间倒序 → 跨源去重后约 280~310 条（2026-11-06 Pi 单轮实测 287 条），**取最新 120 条**（`ITEM_LIMIT`，设 0 = 不限） |
| 抓取频率（GitHub） | **每天 3 次**（北京 08:00 / 13:00 / 18:00，`rss.yml`）。`minute.yml` 的 5 分钟节拍与 `nightly.yml` 的每小时节拍**定时都已停用**（cron 兑现率实测 12 小时只给 4 档），需要高频时手动 `workflow_dispatch` |
| 抓取频度（树莓派） | **独立时间线**：白天 07:00–23:59 每 5 分钟、夜间每小时（`rss-build.timer`）；显示轮播全天每 5 分钟（`rss-rotate.timer`）；AI 摘要新页每 4 小时整点（`ai-brief.timer`，抓取节奏不变）；旧 AI 重点页仍是 `ai-digest.timer` 07..21 每小时 |
| 发布频率 | 每天 3 版（GitHub Pages，自定义 Actions 部署，不受 Pages 10 次/小时限制）；设备版由树莓派每 5 分钟一版 |
| 单轮耗时 | 本机 15～40 秒（取决于当天各源响应）；GitHub runner 上 25～45 秒（64 源 × 5 条，并发 12 路）；Pi 上约 30 秒（并发 10 路） |
| 设备版标题 | 前 13 全角进标题 |
| 设备版正文 | 标题余文 + 原 feed 的摘要原文，最多 90 全角（屏上正文区约 4 行） |
| 设备版条目 | **每版只发 1 条**，5 分钟换一条；优先播「还没播过里最新的一条」，`back`（落后最新几条）稳态 0~1 |
| 全链路验收（历史验收快照 v1.19.0） | 2026-11-06 02:10 全部通过（[验收记录](OPERATIONS.md#上线验收记录)；历史快照，不代表当前版本） |

## 快速开始

| 你想做的事 | 看哪里 |
|---|---|
| 直接订阅 | 上面的地址，无需任何操作 |
| 加减订阅源 | 改 `feeds.txt` 提交即可，Actions 自动重建（[OPERATIONS.md](OPERATIONS.md#加减订阅源)） |
| 本地跑一遍 | `python3 build_feed.py`（零依赖，Python 3.8+） |
| 调刷新节奏 / 排版参数 | [OPERATIONS.md](OPERATIONS.md#调参) |
| 出问题了 | [OPERATIONS.md 故障排查](OPERATIONS.md#故障排查) |

## 目录结构

```
.
├── arrival.py               # 时间戳失真源的排序修正：同一份 feed 共用时间戳时改用首次见到时间
├── feeds_sync.py            # 清单同步：Pi 上那份 feeds.txt 每轮对齐仓库，失败一律保留旧清单
├── feeds.txt                # 订阅源清单：注释行 = 中文源名，下一行 = 地址
├── version.py               # 版本号唯一真源（RSS 的 generator、页面页脚都取这里）
├── build_feed.py            # 抓取与编排：拉源、解析、失败回退、写文件
├── rotate.py                # 轮播：逐条推进、这一窗该播哪一条、游标状态（选条是纯函数）
├── render.py                # 渲染层（纯函数）：纯文本化、宽度折算、标题切分、正文合成、去重键、RSS 生成
├── docs/                    # ← GitHub Pages 发布的目录（站点根：6 个静态页 + feed.xml + sitemap/robots）
│   ├── index.html           #   订阅说明页（页脚带版本）
│   ├── reader.html          #   网页阅读版（页脚带版本）
│   ├── screen.html          #   屏幕效果预览（页脚带版本，跨域读树莓派那份 feed-wrap.xml）
│   ├── board.html           #   看板实时图
│   ├── subscribe.html       #   iPhone 订阅说明
│   ├── hot-topics.html      #   近期热点榜（页脚带版本）
│   ├── feed.xml             #   完整版（每天备份提交一次；Pages 上那份才是权威）
│   ├── sitemap.xml          #   站点地图（10 条，含 Kindle；与 Pi/site/sitemap.xml 逐字节一致）
│   └── robots.txt           #   指向 https://moreaix.com/sitemap.xml（根域唯一权威）
│                            #   ⚠ 设备版 feed-wrap.xml 与轮播游标 rotate.json 已不在本仓库：
│                            #     它们由树莓派写到 /home/user/rss-hub/docs/ 并发布在 moreaix.com
├── Pi/                      # 树莓派部署（设备版 + 静态服务）。**与 kindle/ 是两个独立项目**，各自有 deploy.sh
│   ├── rotate_screen.py     #   显示时间线：读 feed.xml → 选一条 → 写 feed-wrap.xml（不联网、不抓源）
│   ├── ai_digest.py         #   旧 AI 重点页：每小时从当日池挑 20 条 + 一句话理由（1.27.0 零改动）
│   ├── ai_brief.py          #   1.27.0 独立新增：近 4 小时中文简报页 → ai-brief.html（不碰旧页）
│   ├── ai_summary.py        #   共享组件：窗口过滤 / 中文简报提示词 / 生产链 Pollinations（硬 400 与 402 FREE_LIMIT 一次失败即降级，429/503 仍退避重试）→动态 OpenRouter 免费档→智谱周更链→CF（中午/晚上双窗口各一次）/ 清洗渲染
│   ├── ai_model_registry.py #   1.33.0 模型注册表：原子读写、10 天新鲜度、评分排序与逐模型冷却；缺失/损坏/过期一律回退静态默认
│   ├── model_probe.py       #   1.33.0 每周探测：智谱官方免费页/模型列表 + OpenRouter :free + Pollinations aliases，小 prompt 实测并写注册表
│   ├── hot_topics.py        #   1.28.0 新增：每小时热点榜入口，恒返回 0，原子写 ai-radar.json
│   ├── hot_core.py          #   纯函数：同稿聚类（保留全部成员）/ n-gram / 热度公式 / 关键词与 AI 两种策略
│   ├── hot_ai.py            #   事件归并：两路文本通道 + 严格 JSON 解析，零按天门闩
│   ├── hot_render.py        #   热点榜 payload 组装与 JSON 序列化
│   ├── serve.py             #   静态服务：一份实例（8081）走 Tunnel，--alias 分流 / /rss /kindle
│   ├── m_landing.py         #   8082 英文页 + 意见 API（独立服务，不复用 8081）
│   ├── m_filter.py          #   意见过滤：Pollinations → 智谱，fail-closed
│   ├── m_store.py           #   意见 JSONL 存储（tmpfs）、latest(5) 与点评回写
│   ├── m_backup.py          #   快照 / 收到即发队列 / outbox / 复核 / AI 点评维护入口
│   ├── m_mail.py            #   可选 Gmail SMTP 直发；无凭据时走外部邮件协议转发
│   ├── deploy.sh            #   只装本目录的脚本与单元，不碰 Kindle
│   ├── services/            #   systemd 单元（抓取 / 轮播 / 静态服务 / m-landing）
│   ├── site/                #   主页产物（index.html + logo）
│   ├── site-m/              #   m.moreaix.com 英文页 + robots + sitemap（零外部资源）
│   ├── README.md            #   端口归属、两条时间线、部署与排障
│   └── TUNNEL.md            #   Cloudflare Tunnel 接入指引
├── kindle/                  # Kindle 看板（**独立项目**：设备端跑在 Kindle 上，渲染端跑在树莓派上）
│   ├── board.sh             #   设备端客户端：定时 wget 看图 → eips 画屏（跑在 Kindle 上，不上传树莓派）
│   ├── kindle_screen.py     #   feed.xml → 758×1024 灰度看板 PNG（Pillow）
│   ├── kindle_page.py       #   feed.xml → index.html 网页看板（能滚动、能点原文；英文标题译文前置在正文首行）
│   ├── build-extension-zip.sh   # 打 KUAL 扩展安装包：解压到 Kindle 根目录即可用
│   ├── build-mrpackage.sh   #   打成 MRPI 的 .bin（要先在树莓派上编 kindletool）
│   ├── extension/rssboard/  #   KUAL 扩展本体：menu.json + config.xml + bin/*.sh
│   ├── services/            #   kindle-screen.{path,service}：feed 一变就重画（不轮询）
│   ├── deploy.sh            #   与 Pi/deploy.sh 平级互不引用：只装看板的渲染器与单元
│   ├── README.md            #   看板链路、上屏步骤、三条硬约束、排障
│   └── JAILBREAK.md         #   KPW2（90D4 / 5.12.2.2）完整越狱流程（WatchThis）
├── .github/workflows/
│   ├── minute.yml           #   白天 13 轮 × 5 分钟（脚本生成；定时已停用，只手动触发）
│   ├── nightly.yml          #   夜间每小时一轮（定时已停用，只手动触发）
│   ├── rss.yml              #   改源即时发布
│   └── review.yml           #   质量门禁：凭据 + 语法 + 单测 + 审查规则
├── tools/
│   ├── gen_minute_workflow.py   # 生成 minute.yml（改轮数就是改这里）
│   ├── review_check.py          # 审查门禁：把 CODE_REVIEW.md 的硬规则做成可执行检查
│   ├── check_secrets.py         # 凭据扫描（本地与 CI 共用）
│   ├── golden_snapshot.py       # 生成/更新行为基线
│   ├── audit_source_dates.py   # 源时间戳体检：逐个源量它的发布时间能不能信
│   ├── gate_contracts.py        # 跨文件契约：版本 / workflow 调参 / timer 节拍 / 用例数 ↔ 文档 / 快照目录
│   └── sim_rotate.py            # 24 小时轮播仿真（新鲜度 / 覆盖率 / 名次 / 落后片数）
├── tests/                   # 910 个用例，零依赖、不联网（数量由门禁核对，别手改）
│   ├── test_arrival.py      #   27 例：时间不可信的排序修正（失真源 + 无源时间 + 未来时间三类，谁算「首次见到」、记忆链不断、污染首见丢弃）
│   ├── test_audit_source_dates.py # 14 例：源时间戳体检判据（共用时钟 / 逐条改时间 / 未来时间 / 时钟偏差容忍）
│   ├── test_core.py         #   59 例：抓取与序列化的核心行为（清洗、去重、解析、轮播稳态、workflow 参数契约）
│   ├── test_feed_fallback.py #    5 例：公共源备用实例（feeds.txt 连续地址解析、主挂切备、src 统一主地址）
│   ├── test_feeds_sync.py   #   14 例：清单同步容错（拉不到/不是清单/写不进/写后权限不能被收窄）
│   ├── test_title_layout.py #   11 例：屏幕宽度折算与标题切点（数字不分家、不留行尾逗号）
│   ├── test_title_translate.py # 19 例：英文标题机器译文（纯英文判定、可靠性五判据、Google→MyMemory 双通道降级、缓存含旧格式兼容、title_by 通道透出、完整版独立字段、设备版正文前置/余文顺序、译文实体清洗）
│   ├── test_rotate_edge.py  #   39 例：轮播边界（时钟错乱、池子挤兑、参数极值、屏显串防连播）
│   ├── test_gate.py         #   81 例：门禁自身的正反用例（检查项必须能红，否则等于没有；含 AI 摘要 4 小时节拍、热点榜每小时 :02 节拍、页脚版本契约、CF 放行档与密钥门禁规则）
│   ├── test_gate_contracts_1320.py # 16 例：1.32.0 新增契约的反例（security.txt 到期、冷启动 Wants、AI 重点页错峰；从 test_gate.py 拆出以守 1000 行硬上限）
│   ├── test_hot_topics.py   #   72 例：每小时热点榜（feed+当日池按 link 去重与单边空、24h 窗含未来/坏日期/跨零点、同稿聚类保留全部成员并反证旧折叠只留一条、n-gram 2/3+停用词、label_for 共有短语/词频回退、热度 0/12/24h 半衰期与排序主键、TOP_N/MIN_REPORTS、输入上限 1500 取最新且不动存储层、原子写前缀与异常清理、main 恒 0 的空窗/保上期/取数异常、payload 字段、AI 预筛 40×6 与成员全量映射、未覆盖簇保留、JSON 围栏/截断/越界索引、主路匿名参数、智谱备路、两路失败降级、新鲜度旁路巡检四态、源码零按天门闩）
│   ├── test_hot_label_phrase.py # 23 例：事件名完整短语（三条线上真实样本、6-16 字、数字整体保护、虚词首尾、16 字硬切半截词、G20 欢迎晚宴词尾、截断标签省略号与完整/回退不加、长度/量词/严格前缀边界、单成员/无公串/空标题回退、100 条性能哨兵）
│   ├── test_hardening.py #   14 例：加固点回归（编码声明不可信、环境变量空串不崩、极端时间戳、清单超限不截断）
│   ├── test_state_hygiene.py#   10 例：状态字段被写坏时的容错（列表与数值字段都不许把这一轮跑崩）
│   ├── test_dedupe.py       #    4 例：跨源同题去重（标题身份、数字是否参与、字数门槛上下界）
│   ├── test_golden.py       #    1 例：渲染输出与 golden.txt 按行比对（换行已归一）
│   ├── test_pi_serve.py     #   82 例：静态服务（穿越、白名单、Host、限流、响应缓存、304、CORS、beacon、GTM 注入、差异化缓存、gzip 压缩与结果缓存、HSTS、security.txt）
│   ├── test_journal_snapshot.py # 16 例：每日日志快照（落盘位置、只留 3 份、按文件名清理、原子写、24h 窗口）
│   ├── test_ai_brief.py    #  71 例：独立新增的近 4 小时中文简报页（date_raw 窗口过滤含跨零点/未来时间/过期/坏日期/100 条上限、摘要提示词只给编号+来源+短摘要且不要求 JSON、生产链 Kilo 匿名第 0 层（关停用例保留原四层断言）→Pollinations Classic 匿名→智谱 GLM（有 key 才走）→Cloudflare 兜底（中午/晚上双窗口各一次、JSON 门闩兼容旧格式，显式单窗口回归用例保留）、402 直接降级且零 sleep 与 CF 门闩零消耗、429/502/503 仍退避重试、新平台 POLLINATIONS_USE_KEY=1 + POLLINATIONS_API_KEY 开关与缺 key 退回匿名、智谱 thinking:{"type":"disabled"} 请求体、CF 失败保上一期、正文清洗去围栏与 Markdown 标记、HTML 转义与段落渲染、页面元信息含窗口/条目数/通道/模型/版本与新 canonical、全挂或空摘要保留上一期、条目不足不硬凑、指纹未变跳过/陈旧重算、占位页、跨零点日志、temperature 默认不传/显式可选且 CF 保留）
│   ├── test_ai_brief_cf_windows.py # 20 例：CF 双窗口兜底（中午 11-14 / 晚上 20-23 命中与窗口外、同窗口当天一次/一天最多两次、JSON 门闩写回与旧纯日期迁移、过期门闩重置、缺 key/调用失败不重试、跨零点 22-02 回归、兼容包装；自带 setUpModule）
│   ├── test_ai_brief_openrouter.py # 11 例：从 test_ai_brief.py 拆出的 OpenRouter 实验链（请求体与模型/Referer 头、主备模型切换、429/空 content 换备、主备全挂退 Cloudflare、main 实验开关降级；自带 setUpModule 放开 CF 单窗口门闩，单跑不依赖时钟）
│   ├── test_kilo_anonymous.py # 22 例：Kilo 匿名第 0 层与周探测修正（anonymous 不带鉴权头、第 0 层成功三元组、401/429/空/超时/AI_BRIEF_KILO=0 时原四层顺序与次数不变且 CF 门闩零消耗、推广残留清洗、provider 统计隔离、热点雷达 JSON 模式与 parse_radar_json 同门槛、PROBE_MAX_TOKENS/600s 预算/reasoning/truncated 判废优先级、黑名单与噪声过滤、注册表模型名真源一致）
│   ├── test_qa_kilo_boundaries.py # 11 例：QA 独立边界回归（签名前六位置参数与 keyword-only anonymous、H3 行数与 ai_kilo 无循环导入/重试/sleep/CF 门闩、关停完全静默含统计、实验链不插 Kilo、第 0 层五类失败与原四层逐项等价及 CF 门闩一致、无 key/脏 JSON 热点备路、response_format 通道隔离、周探测 _DEADLINE 多次 build_registry 不残留）
│   ├── test_qa_pollinations_402_boundaries.py # 10 例：QA 独立边界回归（402 各变体不重试、1402/4020ms/40200 数字边界不误伤、429/502/503 的 code 守卫压过响应体 402、HTTPError.read() 未被耗尽与失败统计只写一次、Kilo 成功不触达 Pollinations、实验链隔离、退避参数零改动）
│   ├── test_qa_kilo_blockrun_342.py # 12 例：QA 独立边界回归（v1.34.2 Kilo 主域 401/429 切同池备域、双域全挂降级、热点 JSON 备域匿名头、Pollinations 402 后 BlockRun 命中且零 sleep 与 CF 门闩零消耗、reasoning_tokens 诊断不误杀、length/空正文判废、代答模型统计、AI_BRIEF_BLOCKRUN=0 静默、版本锚点）
│   ├── test_free_ai_capacity.py #  9 例：免费算力通道（智谱 4.5→4-flash-250414→4-flash→4.7 默认顺序与 env 整链/首选覆盖、429 换下一模型、全链失败才降级、成功不碰 CF 门闩、Pollinations 硬 400 与 402 FREE_LIMIT 一次失败即降级而 429/503 仍退避重试、热点榜第二免费模型恢复 AI 模式）
│   ├── test_ai_model_registry.py # 12 例：模型周更注册表（缺失/损坏/schema 不符/过期回退静态链、评分排序、冷却跳过与到期恢复、成功回写不改 generated_at、429 冷却、新模型创建、缺目录安全失败）
│   ├── test_model_probe.py # 15 例：每周模型探测（智谱免费基线/黑名单与 OpenRouter :free 噪声过滤、reasoning/truncated/空正文/429/严格 JSON 判废、额度响应头、请求口径、注册表汇总、代码内巡检报告与 dry-run 不落盘）
│   ├── test_ai_radar_trend.py #  2 例：热点趋势快照（最近 4 档轻量快照、tmpfs 不写 SD、上限截断、写失败不影响榜单）
│   ├── test_ai_digest.py   #  66 例：AI 重点页（feed 解析、提示词按后端区分对象/数组且要求回显选中标题、模型按标题回显映射（简繁归一/空格漂移容错/相似度兜底救轻微改写/idx 兜底/同条去重/改写过线即丢）、理由抄任何标题即判无效、≤10字精华渲染端硬截断、简繁对照表格式自检、时间统一新加坡时间、_keep_top 截断、当日滚动池 token 预算送选（预算内全收/超预算只留最新前缀/预算极小至少 1 条/main 按 550 预算只送 1 条且页面候选数同步）、语义近似去重（精确折叠/保留最新/阈值可调/main 集成折叠后送 AI）、JSON 截断容错（raw_decode 救回完整对象/围栏截断/无完整对象仍抛错/_extract 截断改走抢救/parse_response 直接容错原始串）、坏数值 env 不崩 import（subprocess 走真实启动路径）、渲染（文案报候选池尺寸而非结果数）、候选池指纹跳过未变源、自 canonical、无交叉链接、Gemini/OpenAI 请求构造、JSON 抠取健壮化含模型自选键名兜底、Gemini/OpenAI 两后端兜底、调用重试（一次失败二次成功真生成/两次都失败保上一期/key 预判日志如实）、AI 返回空仍保留上一期且 rc=0）
│   ├── test_accum_update.py #    7 例：当日滚动池持续维护（首次合并装全量/幂等无重复/上限截断/零点重置丢弃旧池/空 feed 不写不崩/上限=0 即不限/不限时跨节拍持续增长）
│   ├── test_pi_rotate_screen.py # 22 例：显示时间线（按需落盘、坏状态自愈、地址不写死、译文先于英文余文）
│   ├── test_kindle_screen.py # 31 例：Kindle 排版（折行硬上限、只画一遍列表、PNG 原子替换、时间归一到东八区）
│   ├── test_kindle_page.py   # 21 例：网页看板（伪协议过滤、HTML 转义、译文前置与截断、空池子不砸旧页、时间归一）
│   ├── test_m_landing.py     # 32 例：m.moreaix.com 英文页与意见 API（输入边界、蜜罐、限流、AI fail-closed、存储 latest(5)、邮件重试、SEO、发信队列快照、outbox 转发队列、收到即发队列、AI 不可用复核、AI 点评读写、手机适配）
│   ├── test_m_landing_security.py # 15 例：意见系统安全反例（恶意 Host、405/404、body 边界、XSS textContent、注入回显、env 头注入、deploy/systemd 契约）
│   ├── test_seo_keywords.py #  14 例：SEO 关键词契约（一页一主词、组合词与独立词各自出现、reader 静态+JS H1、FAQ/JSON-LD 一致、模板占位符、隐藏版本锚点、Kindle 新闻归属）
│   └── golden.txt           #   行为基线（脚本生成，不手改）
├── CHANGELOG.md             # 版本历史与行为变更记录
├── CODE_REVIEW.md           # 代码审查标准与流程（提交前必读）
└── OPERATIONS.md            # 运维手册 + 故障排查
```

## 工作方式

1. **日常抓取**由 `rss.yml` 负责：每天 **3 次**（北京 08:00 / 13:00 / 18:00，UTC `0 0,5,10`）。
   `minute.yml`（作业内连跑 13 轮 × 5 分钟）与 `nightly.yml` 的**定时都已停用**——
   GitHub 的 cron 在这台仓库兑现率太低（实测 12 小时只给 4 档），留着反而制造「设计 5 分钟、实际 3 小时」的错觉；
   需要临时高频时用 `workflow_dispatch` 手动触发 `minute.yml`（跑完一轮循环约 58 分钟）。
2. 每轮：并发抓 64 源 × 5 条（约 40 秒）→ 生成**完整版** `docs/feed.xml` → 打包 `docs/` → 部署到 Pages。
   设备版不在这里生成（见文首「两条发布链路」）。
3. 每源取**最新 5 条**（64 × 5 = 320 条上限，源可用性与去重后实测约 287 条）→ **按发布时间倒序** → 跨源去重（同题保留最靠前的那条，
   也就是**最新**的一条）→ 截取最新 120 条进完整版（`ITEM_LIMIT`）。
   设备端轮播池同样是最新 120 条（`ROTATE_POOL_MAX`）：两个参数各管一头、现取同值 ——
   只调 `ITEM_LIMIT` 不会改变上屏节奏。
4. 跨源两道去重，命中任一条即丢弃：
   - **链接**：去掉 `#` 锚点与 `utm_*` / `from` / `spm` 这类**追踪参数**后比对，参数顺序也不影响身份
     （`?a=1&b=2` 与 `?b=2&a=1` 是同一条）；**有意义的查询参数必须保留** ——
     整段砍掉会把 `…?uid=3&pid=741` 这种「id 写在查询串里」的整站条目折叠成一条（RTI 实测从 5 条掉到 1 条）；
   - **标题**：去电头、去标点空白（**保留数字与字母**）取前 40 字，且**须 ≥ 8 字**（`DEDUP_TITLE_MIN`）才参与比较
     （否则「港股收盘」「主力资金流向」这类栏目型短标题会被误杀 —— 门槛降到 6 实测一条都没多丢，
     只多出一类误并，所以维持 8）。数字必须留着：「30日上涨」和「31日上涨」是两条新闻。
5. 某源这轮抓不到：立即重试一次 → 仍失败就用上一份 `feed.xml` 里该源的条目顶上（保留原 `pubDate`，
   排序位置不变），单源抖动不会让整份 feed 少一条。
6. **纯英文标题**（当前约 10/120 条）补一条机器译文，放 `<title_zh>` 字段、reader 小字显示；
   `<title_by>` 记录实际来源（Google / MyMemory），标注显示「Google译文」/「MyMemory译文」，
   老产物无来源时回退「机器译文」。原文标题一字不动。Google（translate-pa）主、MyMemory 兜底，
   都免 key；译文不可靠（拒答、回显、无中文、超长）就只显示原文。按标题缓存到 tmpfs，同标题只翻一次。
   Dot Quote/0 的云端只认 `<title>` / `<description>`，所以设备版把「译：中文标题」放在正文最前面
   （墨水屏标注只用一个「译」字，通道名仍留在 `<title_by>` 供网页版显示），
   英文原题保持不动（guid / 去重 / 已播标记都靠它）。
7. 仓库里的 `docs/feed.xml` 是一份**静态兜底快照，目前没有自动 git 备份**：
   `minute.yml` 那套每日提交逻辑随其定时停用已不再执行，`rss.yml` 是 `contents: read` 且无
   commit 步骤。权威副本是 Pages 上那份 artifact，判断线上是否最新要看 Pages，不要看仓库文件。

`guid` 用「文章链接|源地址」：同一篇文章被两个源同时收录时 guid 仍不同，阅读器不会吞条目。
设备版则把 guid 换成该串的 12 位 md5——它同时是轮播判断「这条是否已展示」的键。

## 轮播：屏幕怎么决定下一条播什么

云端只渲染 feed 里的**第一条**。如果照时间倒序整份发出去，屏幕就永远停在最新那条，
其余 100 多条一辈子轮不到。所以设备版 `feed-wrap.xml` 每版只发一条，选谁由 `rotate.json` 的标注决定
（这一条规则不承诺「每条都轮到」—— 覆盖率的上限来自「每窗只播 1 条」，见下面的「代价」）。

> **谁在跑这套规则**：`Pi/rotate_screen.py`，由树莓派上的 `rss-rotate.timer` 全天每 5 分钟拉起一次。
> 它**不联网、不抓源**，只读 `feed.xml`（池子）+ `rotate.json`（游标），选一条写 `feed-wrap.xml`。
> 抓取（`rss-build.timer`）与显示（`rss-rotate.timer`）是两条时间线 —— 以前选条写在抓取里，
> 于是「夜里抓取一小时一次」直接变成「屏幕一小时才换一条」。规则本身在 `rotate.py`，两处共用同一份实现。

```
每窗锚定当前时间窗：播「全池还没标注过的最新一条」，并把它的 guid 记进 shown
    —— 有新内容就播新的；没有才往旧里找（不设年龄上限）
全池都播过 → 清掉所有标注，从池子最新的一条重新开始一轮（cycle + 1）
w = now // 300  同一时间窗内重复构建不推进（幂等，多跑几轮也不跳条）
```

| 诉求 | 实现 |
|---|---|
| 最新先播 | 每窗都从「现在」往回找，而不是沿着一张开轮时拍好的清单往下走 |
| 每条都有一次机会 | 按**条**轮：同一时间窗里到达的多条各有一票，不再抢「代表位」 |
| 标记不会错位 | `shown` 存的是 **guid**，不是片号、也不是「池子里第几条」—— 池子每窗都在滚动，只有身份稳定 |
| 延迟不随时长增长 | 锚定当前窗，`back`（落后最新几条）稳态 0~1 条；新条目下一窗就能上屏 |
| 不重播 | 每条一轮只播一次；同一窗内重跑不推进；重开一轮时跳过刚上屏那条 |
| 不设年龄上限（**刻意**） | 没有新内容就播池子里最新的未播条，多旧都播 —— 墨水屏上「停住不动」和「坏了」分不出来（代价见下） |
| 全部播完才回头 | 全池都进过 `shown` 才清标记、从最新一条重来 |
| 未来时间戳不霸屏 | 发布时间晚于当前窗的条目不参与选条（源时钟错乱时屏不会被它独吞，见下） |
| 后台多跑几轮不跳条 | 用「时间窗」而不是「第几轮」做幂等键；重跑、手动触发、作业重叠都不推进 |
| 同前缀不连播（1.7.1 起） | 最近 3 窗出现过的**屏显串**（标题前 13 字）会被避开 —— 不同新闻截到 13 字可能一模一样。被跳过的仍是「未标注」，往后挪最多 3 窗（15 分钟），内容不丢（见下） |

**一句话说清规则**：已显示的标注起来，每窗重新播「最新的、还没标注的那一条」。
屏幕因此总跟着「现在」走 —— 有新内容就播新的；没有才往旧里找；池子全播完才清标注重来。

**还有一层观感约束（1.7.1）**：云端只渲染第一行，两条毫无关系的新闻截到屏上那 13 个字可能
一模一样（线上实测：同一栏目稿四连发、「CFTC：截至…」三连发）。所以选条时会避开最近 3 窗
（`RECENT_MAX`）出现过的屏显串 —— **这不是内容去重**，被跳过的条目不写 `shown`，仍是未标注，
稍后照常上屏，最多往后挪 3 窗（15 分钟；同一个显示串之间的实际最小间隔是 4 窗 = 20 分钟）。
候选全被挡住时退回最新那条，宁可连播也不空屏。

**为什么标记录 guid、而不是片号（1.7.0 的规则变更，理由写清楚）**：
1.4.0 ~ 1.6.x 把池子按 `ROTATE_SECONDS` 切成时间片、**片内只取最新一条当代表**、`shown` 记片号。
缺陷是同一片里后到的条目既拿不到代表位、也永远不会被标注，等于进池即弃 ——
实测池子 120 条只切出 26~44 片，一天里大半条目从未获得上屏机会，与「防止老条目轮不到」的
初衷正好相反。而无论记「片号」还是「池子里第几条」，池子一滚动都会错位：屏上第 3 条这一窗
是 A、下一窗就变成 B，等于把 B 的票记到 A 账上。guid 跟着条目身份走，滚到哪都不会错。
代价这条保持不变：产能是消费的十几倍，按条「取最新未播」依然偏向新内容 —— 但每条入池即进
候选队列，只要在被挤出池子之前排到，就一定会上屏一次。

**`ROTATE_MAX_LAG` 已经删掉了（它从来没生效过）**：曾经有个参数想把选择拆成「先看最近 6 片里
没播过的，取不到才放宽到全池」。但第二级是更大的集合、又同样取最新的那一个 —— 只要第一级非空，
两级必然挑中同一条；第一级为空时第二级给的就是第一级本该给的那条。所以它从未改变过任何结果：
`0` / `1` / `6` / `24` 跑同一条 24 小时仿真，指标逐项相同；直接调选择函数穷举 5 万组状态，
零反例。留着它只会让排障的人对着一个假旋钮调半天，所以连环境变量一起删了。

**代价（实测，不是估计）**：规则里**没有年龄上限**，低产能时就真的会播很旧的条目 ——
连续几个窗没有新内容时，`back` 会一路涨到把池子走空为止；好在按条轮之后存货不用排队，
同一份仿真里最差延迟从按片轮的 **4.4 小时**降到 **0.7 小时**（6 种子均值，见下）。

**覆盖率的物理上限（不是 bug）**：设备池 120 条（`ROTATE_POOL_MAX`）、每 5 分钟只播 1 条，
而各源每 5 分钟产出十几条 —— 消费能力只有产出的三分之一左右。所以设备版**只看最新**，
队尾那批会在排到之前被挤出池子（仿真覆盖率 **34%**，与按片轮时代的 32% 同水位）。
这是墨水屏「5 分钟一条」的物理上限，不是遗漏；想让旧条目也轮到，需要「按比例插播旧内容」
这类新机制 —— 调参数没用。

日常节律下的实测（`python tools/sim_rotate.py` 默认跑 6 个种子取均值：白天每窗 2.35 条按泊松抽样、
发布延迟摊满整窗、夜间积压摊满一小时）：中位 **2 分** · p90 **5 分** · 最差 **0.7 小时** ·
命中最新 **91%** · 覆盖率 **34%** · 播的是池子存货（落后 ≥2 条）占 **2%**。

和按片轮那阵的同一份仿真对比，换来的是双赢而不是「新鲜度换覆盖率」：

- 最差延迟 **4.4 小时 → 0.7 小时**，「播的是存货」的窗 **10% → 2%**，
  覆盖率 **32% → 34%**（同一水位）、中位延迟不变；
- 变的是「存货要不要排队」：以前同窗涌入的多条只有一条能出屏，其余要在下一轮重新争代表位，
  于是它们被反复往后推，尾巴就是这么堆到几小时的。

单种子方差仍然很大（最差在 20~70 分之间跳，取决于泊松的空窗簇落在哪），所以工具默认报
6 个种子的均值、**不要拿 p90 描述这条尾巴**：延迟分布里 6~60 分这一段几乎是空的，
多几个尾部窗就把 90 分位从 5 分推到几十分钟。可靠的是这两条：

- **92% 的上屏在 6 分内**；超过 30 分的几乎没有（6 种子均值约 0%）；
- 尾部来自**「本窗一条都没来」**：`--verbose` 打出的延迟最大 10 个窗全是这种时刻
  （泊松到达会成簇出现空窗，这个 5 分钟里各源都没发东西，屏幕要换内容就只能吃存货）。
  按条轮之后这条尾巴不再被片层放大 —— 存货不需要等同一片里的伙伴先播完。

**尾部不是夜间造成的**：夜间每小时灌 28 条、只播 1 条，所以早上池子是满的 —— 但白天它本来也一直是满的。
而且**夜间上屏本身是全天最健康的**（一小时才构建一次、每次抓回一小时的产出，「最新的未播条」总是刚发布的）。

想彻底压住尾部，唯一的办法是让空窗保持不动，但那样「屏幕停住」和「设备坏了」就分不出来了（见上面）。
调小 `ROTATE_POOL_MAX` 会缩短「可能被排挤掉的队尾」，代价是池子里的历史更少。

复盘工具：`python tools/sim_rotate.py`（24 小时仿真，输出新鲜度 / 覆盖率 / 上屏名次 / 落后条数四张表，
默认 6 个种子取均值；`--verbose` 打延迟最大的 10 个窗，`--seed=N` 固定种子复现别人的数）。

**未来时间戳的处理**：源把 `pubDate` 写到 2030 年（时区配错、服务器时钟漂移、模板拼错年份都会发生）时，
它永远排在队首，「取全池没播过里最新的一条」每窗都会选中它 —— 屏幕就被这一条霸占了。
现在改成「时间还没到就先不播」：发布时间晚于当前窗的条目不参与选条。代价是这种源的条目
**在设备版上一直不出现**（完整版 `feed.xml` 里仍照常列出），换来的是屏幕不被它独吞；
源把时间改对之后自然恢复。也不能改成「按抓取时刻算」—— 那样它的时间每窗重算、永远是最新的，
等于每窗都重播一次，比不钳更糟。

> **缓存口径（按 `Pi/serve.py` 当前策略）**：设备版发布在 `moreaix.com/rss/`，由 Pi 的
> `serve.py` 给差异化 `Cache-Control`：`feed.xml` / `feed-wrap.xml` / `rotate.json` /
> `ai-accum.json` 都是 `public, max-age=120, s-maxage=120, stale-while-revalidate=600` ——
> feed 本就 5 分钟一变，Cloudflare 边缘短 TTL 抗压，最坏只晚 2 分钟；
> 看板 PNG 保持 `no-cache` 并支持 `If-Modified-Since → 304`，不让 Kindle 每次都下整张图；
> HTML 为 `public, max-age=60`，XML / JSON / HTML 等文本在客户端支持时 gzip 压缩。
> reader 的「全天缓存」请求 `ai-accum.json` 时不加时间戳、不写 `no-store`，遵循上面的
> `CC_FEED`（最坏折损 2 分钟，换浏览器与边缘真正缓存这份约 8MB 文件）；`feed.xml`
> 的手动刷新仍带 `?t=` + `no-store`。Pi 内存缓存预算为 32 条 / 16MB，给 8.1MB 的
> accum 留一倍余量，LRU 只淘汰最旧条目，不会因单条过大把整表清空。
> 早先「CF `DYNAMIC` 不缓存 / PNG `max-age=14400` / 400KB feed 每次回源」的说法已经过期；
> 只有把设备版搬回 Pages 时才需要重新评估缓存吃条（届时把 `ROTATE_SECONDS` 改成 600 兜底）。

## 设备适配（Dot Quote/0）

**先看机制**（官方文档：[内容模式](https://dot.mindreset.tech/docs/quote_0/start/content_mode)、
[刷新时间](https://dot.mindreset.tech/docs/quote_0/faq/refresh_timing)、
[RSS](https://dot.mindreset.tech/docs/service/studio/rss_feed)）：

设备端（ESP32-C3，400 KB 内存）**不解析 RSS XML**。在 Dot App 里把 RSS 地址加进「循环内容」后，
由 **Dot 云端**抓取解析、按自家模板渲染成位图，设备按刷新间隔（App 里 1 分钟～12 小时可调）拉图显示。
**显示几条、字号多大、怎么排版全由云端决定**，订阅方控制不了；云端多久抓一次本源也由它调度，
但本源每 5 分钟重建一次，随时来抓都是当前该显示的那一条。

我们唯一能控制的，是「喂给云端的原料」：

| 项目 | 完整版 `feed.xml` | 设备版 `feed-wrap.xml` |
|---|---|---|
| 标题字符 | 原样（可含 emoji） | **纯文本**：emoji、箭头、几何图形、零宽字符、变体选择符全部摘除（黑白屏上是豆腐块或占位） |
| 标题长度 | 原样 | **只放屏上显示得下的 13 全角**，超出的字一个不丢，全部移入正文 |
| 正文 | 原 feed 的 `description` / `content:encoded` 摘要（默认不限，全文照发；设 `FEED_BODY_MAX` 可截断，尾端补 `…`） | `<description>` = 标题余文 + 原 feed 摘要（最多 90 全角，再长尾端补 `…`） |
| 条目数 | **最新 120 条**（按发布时间倒序后截取，`ITEM_LIMIT`=120；设 0 = 不限） | **只发 1 条**：轮播到的那条（云端只会渲染第一条，多给也用不上） |
| 字段 | title / link / pubDate / guid / source，channel 含 `atom:link`、`copyright`、`generator`、`ttl` | 同上 + description；guid 用 12 位短哈希，channel 去掉 `atom:link` / `generator` / `ttl` 三项，`copyright` 保留 |

**实测依据（2026-10-29，296×152 屏，真机截图）**

1. RSS 卡片的标题是**一行大字号**，13 个全角字正好顶格——「卡特彼勒第三季度电力与能源」占满整行，
   后面的字被云端直接切掉，并补上它自己的省略号；
2. 标题里塞换行符试过三种写法（`&#10;` / `<br>` / U+2028），云端**一律不认**，屏上永远只有一行。

宽度抢不回来，就往下要空间：标题只管放得下的 13 个字，余下原文写进 `<description>`，
让云端的正文区域接着排——一屏能读到的字数从 13 涨到 13 + 最多 90。

```xml
<title>卡特彼勒第三季度电力与能源</title>        <!-- 标题行：13 全角顶格，云端不会再切 -->
<description>业务营收同比增长12%</description>     <!-- 正文：标题装不下的原文，字不丢 -->
```

排版细节：

- 标题行**末尾不加 `…`**：正文紧接着就是原文，省略号只会白挤掉一个字；
- 正文**不以标点开头**（`，、；：。` 会被剥掉）——行首标点是中文排版大忌；
- 半角词不会被切一半：切点落在词中间时退到上一个空格（`Fed officials signal`，而不是 `…signal patie`）；
- 正文（标题余文 + 摘要原文）超过 `SCREEN_BODY_MAX`（默认 90 全角）才在尾端补 `…`。

**如果云端不渲染 `<description>`**，屏上仍然只有那 13 字标题，和改之前完全一样，不会更差。

**来源与版权**：每条都带 `<source url="源地址">源名</source>`（RSS 2.0 标准字段，Inoreader /
Feedly / NetNewsWire 都会读，多数还会在标题旁显示源名），`<link>` 直通原文，完整版的 `<guid>`
里另存「原文链接 | 源地址」。channel 一级还有一条 `<copyright>`：「内容版权归各来源媒体，
本站仅聚合标题与摘要，原文以各条 link 为准」——聚合别人的标题与摘要，这句得写明白。
设备屏上不显示源名（152 px 高、正文只有 4 行，挤不出位置），要看来源点开条目即可。
判断是否生效很简单：看标题后面有没有接着出现正文那句。
`SCREEN_LINE_WIDTH` / `SCREEN_BODY_MAX` 改工作流 `env:` 才能长期生效，参数说明见 [OPERATIONS.md#调参](OPERATIONS.md#调参)。

## 为什么不用 Dot 文本 API

Dot 还有一个文本 API（`POST /api/authV2/open/device/{id}/text`），版面固定「标题 1 行 + 正文 3 行 + 落款」，
字号行高可调，理论上能一屏 4 条。早期版本接入过，之后**主动下线**，原因只有一个：

- 它要求在 Dot App 里新建 API 密钥（`dot_app_…` 开头），并把**设备序列号**一起交给调用方；
- 之后每一轮采集都要带着这个密钥向设备发起一次写请求。

这个密钥等同于设备写权限。一旦落到仓库、CI 日志或第三方 runner 上，就等于把设备控制权交了出去。
本项目的立身之本是**零凭证**，多一屏几条的收益不值得长期背一个能直接控制设备的口令。
现在只走 RSS 这一条只读通路：不发起任何写请求，仓库里没有任何密钥；
`tools/check_secrets.py` 把 `dot_app_…` 形态也列进了拦截规则。

## 加一个源

```text
# 财联社·电报滚动
https://feed.quanwenrss.com/feed/cailianshe-roll.xml
```

注释行成为条目里的 `<source>` 源名，建议写成「媒体名·栏目」；括号里的备注会被剥掉。
改完 push 就自动重建。批量验证新源能否抓通，本地跑一遍只看 `[失败]` 行：

```bash
python3 build_feed.py
```

## 已知限制

- **GitHub 的 cron 会延迟和丢档，这台仓库尤其低频**：实测 12 小时只兑现 **4 档**（预期 ~144 档）、
  开始时间偏移 15~46 分钟、多数整点直接跳过。所以 5 分钟/每小时的节拍**已经停用**，
  日常改成 `rss.yml` 每天 3 次（北京 08/13/18）——这是「设计值 ≈ 承诺值」的折中。
  真要做到 5 分钟一版只有两条路：挂外部定时器 dispatch（见
  [OPERATIONS.md#10-定时任务完全不触发](OPERATIONS.md#10-定时任务完全不触发)），
  或者像树莓派那样用自己的 timer 抓（`Pi/services/rss-build.timer`，已这么做）；
- **Pages 传统构建有 10 次/小时软限制**，每分钟一次会被限流；本项目改用自定义 Actions 部署
  （`build_type: workflow`），官方文档明确该限制不适用于这种构建方式；
- **runner 占用**：现在每天 3 次、每次约 40 秒，可忽略；若手动 dispatch `minute.yml` 会跑满约 58 分钟；
- 设备端「5 分钟换一条」说的是**轮播节拍**（树莓派 `rss-rotate.timer`），不是产出入库速度：
  池子里 120 条可播，池子换血靠上面抓到的新条目；
- `github.io` 在部分网络环境访问偏慢，可用上面两个镜像（跟随仓库备份，每天更新一次）；
- 正文能否显示取决于 Dot 云端是否渲染 `<description>`，不受本项目控制；不渲染时退化为 13 字标题。

## 免费资源类型与维护方式（简述）

1.27.0 新增的 AI 摘要页（`moreaix.com/rss/ai-brief.html`，每 4 小时整点）走**周更注册表驱动的生产链**（v1.34.0）：
⓪ **Kilo 匿名免费网关**（`AI_BRIEF_KILO=1` 默认开、设 `0` 一键关停；完全不带 Authorization / HTTP-Referer / X-Title，明确模型 `upstage/solar-mini-4-5-free` 由注册表 `kilo` 段覆盖；主域失败无 sleep 直切同池备域 `api.kilo.ai/api/gateway/v1`，不碰 CF 门闩）→
① **Pollinations Classic 匿名**（硬 400 与 402 FREE_LIMIT 一次失败即降级，429/503 仍退避重试；模型可由注册表顶替）→
①′ **BlockRun 匿名免费备路**（v1.34.2，`AI_BRIEF_BLOCKRUN=1` 默认开、`0` 关停；`nvidia/nemotron-3.5-lightning`，`finish_reason=length` / 空正文判废、无重试、不碰 CF 门闩）→
② **动态 OpenRouter 免费档**（仅注册表有可用 `:free` 模型且有 key 才走，最多 3 个，不碰 CF 额度）→
③ **智谱免费模型链**（env 未覆盖时按注册表评分排序，静态兜底 `glm-4.5-flash` → `glm-4-flash-250414` → `glm-4-flash` → `glm-4.7-flash`；429 / 空正文换下一个）→
④ **Cloudflare Workers AI 兜底**（10,000 Neurons/天，中午 / 晚上双窗口各一次、一天最多两次）。
热点榜每小时的 AI 归并走 Pollinations → 智谱 → **Kilo 匿名 JSON 备路**（`response_format` 仅此一路下发，与 `parse_radar_json` 同门槛）；简报第 0 层与热点备路共享 `ai_kilo.py`，统计按 provider 隔离。全挂 / 空正文 / 条目不足则**保留上一期页面、退出码 0**。
- **模型周更**：`ai-model-refresh.timer` 每周日 03:20 SGT 跑 `Pi/model_probe.py`，从智谱官方免费基线 / 文档 / 模型列表、OpenRouter `:free`、Pollinations `/models` 与 Kilo 明确模型发现候选，用生产同语义 3 条新闻 prompt（`max_tokens=1200`、单模型 25 秒、总预算 600 秒）实测，`reasoning_tokens > 0` / `finish_reason=length` / 空正文一律判废并写 `/var/lib/rss-hub-models/ai-models.json`（StateDirectory 持久盘）。生产只读该文件；缺失 / 损坏 / 超过 10 天未更新就回退静态默认，与 v1.32.9 行为逐字节一致。巡检同样在代码内：`model_probe.py --check` 作为周任务的 `ExecStartPost` 运行，核对注册表新鲜度、三个生产服务的 `AI_MODEL_REGISTRY` 指向、页面版本 / 热点模式 / CF 门闩，结论写进 `weekly-check.json`，不依赖外部自动化。
- **额度不假设相同**：每条模型记录 HTTP 码、延迟、`finish_reason` 与响应头剩余额度；429 标 `rate_limited` 并冷却两小时，硬 400 标 `disabled`，空正文不进 active。生产调用结果也回写注册表，简报与热点榜共享冷却状态。
- **CF 双窗口兜底**：`AI_BRIEF_CF_HOURS` 默认 `11-14,20-23`（SGT，含端点），由 `AI_BRIEF_CF_GATE` 窗口门闩守住（同一窗口当天一次，旧纯日期门闩自动迁移；检查+占用在独立 `.lock` 文件的 flock 临界区内，并发不会双花）。窗口外跳过 CF、保上一期且不消耗额度。简报页内嵌生成时间，超过 8 小时由浏览器提示可能已过期。
- **新平台非免费 / 实验链**：Pollinations 新平台按量计费、`POLLINATIONS_USE_KEY=0` 默认关闭；`AI_BRIEF_USE_OPENROUTER=1` 是保留的旧实验链，默认关闭，不要与动态免费层混为一谈。
key 只在 `/home/user/site/zhipu.env`、`/home/user/site/pollinations.env`、`/home/user/site/llm.env`、`/home/user/site/openrouter.env`，均权限 600、不进仓库；日志不打印 key。
排障看 `journalctl -u ai-brief.service -u hot-topics.service -u ai-model-refresh.service`；上游改名直接改注册表或跑一次探测，不必改代码。
完整额度、权限、降级链与不可控性说明见 [OPERATIONS.md](OPERATIONS.md#免费资源类型与维护方式127-ai-简报页)。

### 热点榜可调参数（v1.28.0）

`hot-topics.timer` 每小时 `:02` 触发一次；下表是 `hot_core.load_config()` 读取的全部
环境变量，默认值与 `hot-topics.service` 的 `Environment=` 一一对应（门禁核对数字相等）。
数值型坏值（空串 / 非数字 / 非正数）一律回退下表默认值。

| 变量 | 现值 | 说明 |
| --- | --- | --- |
| `FEED_XML` | `/dev/shm/rss-hub/feed.xml` | 完整版 feed，每 5 分钟重建，取其中 120 条 |
| `AI_ACCUM_PATH` | `/dev/shm/rss-hub/ai-accum.json` | 当日滚动池，与阅读页共用 |
| `AI_RADAR_OUT` | `/dev/shm/rss-hub/ai-radar.json` | 热点榜数据产物（tmpfs，不进仓库） |
| `AI_RADAR_WINDOW_HOURS` | `24` | 时间窗小时数；未来时间与坏日期丢弃 |
| `AI_RADAR_INPUT_CAP` | `1500` | 聚类前只取窗口内最新 1500 条（计算层上限，不动 reader 全天缓存） |
| `AI_RADAR_TOP_N` | `20` | all_topics 最多几条；top_topics 固定前 3 |
| `AI_RADAR_MIN_REPORTS` | `2` | 单条稿不算热点，至少要几篇同事件报道 |
| `AI_RADAR_MIN_ITEMS` | `3` | 窗口内总条目不足就保留上期 / 首次写空榜 |
| `AI_RADAR_USE_AI` | `1` | `1` 走 AI 整理，`0` 直接用关键词统计 |
| `AI_RADAR_MODE` | `ai` | 实际聚类模式名；非 `ai` 走关键词路径 |
| `AI_RADAR_PRESCREEN_TOP` | `40` | 送 AI 判断的候选簇上限（按热度降序） |
| `AI_RADAR_CLUSTER_SAMPLE` | `6` | 每簇送 AI 的标题样本数，最多 40×6=240 条 |
| `AI_RADAR_HEAT_HALF_LIFE_HOURS` | `12` | 热度半衰期小时数：`篇数 × 来源数 × 0.5^(age/12)` |
| `ZHIPU_API_KEY` | 空（由 `zhipu.env` 注入） | 可选备用通道，缺 key 只走匿名通道，再失败退关键词 |

**趋势与首页露出（v1.33.2）**：每次榜单额外写 `ai-radar-trend.json`（同目录 tmpfs，最多 4 档、不写 SD、不调 AI），热点页显示「新增 / 升温 / 回落 / 持续」与近档报道数；重启即清空重新累计，页面已注明不保存长期历史。首页首屏「AI 新闻摘要」卡片取 `top_topics` 前 3 并统一指向 `ai-brief.html`，旧 `ai-digest.html`（AI 目光）保留 URL 但不再露出。

**导航露出（v1.33.3）**：`ai-digest.html`（AI 目光）入口重新加回 `reader.html` 顶部导航与首页卡片链接行，与 AI 新闻摘要、热点榜并列；卡片标题「AI 新闻摘要 · 近 4 小时」保持不变。

热点榜**不读任何按天计次的一次性门闩**，也零 Cloudflare：每小时跑的任务若吃掉
简报的当天名额，夜间版就没得用了。产物 `ai-radar.json` 由静态页
`moreaix.com/rss/hot-topics.html` 以 `no-store` 读取；`mode` 写的是**实际执行模式**
（AI 两路全挂会如实写 `keyword`）。keyword 模式的事件名取簇内 6-16 字共有短语；
短语达到 15 字、是标题严格前缀且后接实词（非虚词/量词收尾）时视为语义未完结，
末尾附三个半角点 `...`（不计入正文 16 字上限，展示最多 19 字符）；
完整短语与回退标签不加，AI 模式的事件名由 AI 直接给出，不受影响。更多排障细节见 [OPERATIONS.md](OPERATIONS.md)。

## 开发与审查

改动代码前后跑这三条，全绿再提交（完整标准见 [CODE_REVIEW.md](CODE_REVIEW.md)）：

```bash
python3 -m unittest discover -s tests -v    # 单测：910 个用例（含分层契约、行为基线、轮播边界、清洗边界、门禁自检、Kilo 匿名通道、QA 独立边界回归、免费算力通道、模型周更注册表、热点榜、英文落地页意见系统、SEO 关键词契约）
python3 tools/review_check.py               # 审查门禁：文件/函数超限、裸 except、生成物漂移、文档脱节、版本号
python3 tools/check_secrets.py              # 凭据扫描
```

行为基线是这套流程的核心：`tests/golden.txt` 存着渲染层在固定输入上的逐字节输出，
任何「顺手改了排版」的改动都会被 `test_golden` 抓住。确实要改排版时：

```bash
python3 tools/golden_snapshot.py --write    # 更新基线
# 并在 CHANGELOG.md 写清改了什么、为什么 —— 否则下次没人知道这条 baseline 是被谁动了
```

四条铁律（都是踩过坑换来的）：

1. **不手改生成文件**：`minute.yml` 由脚本生成、`tests/golden.txt` 由快照脚本生成，
   改结构请改脚本后重新生成（门禁会比对，手改必红）；
2. **手动 dispatch 了 `minute.yml`（58 分钟循环）时，改代码前先取消它**，再重新 dispatch——
   作业只在每小时首轮 `git pull` 一次，所以整点内推送的代码最长要等 60 分钟才被它用上，
   这期间每一轮都拿旧代码重新构建并覆盖 Pages（线上版本串被写回旧值就是这么来的）。
   **日常的 `rss.yml` 是一次性作业（约 40 秒），不存在这个问题**，不用取消；
   取消方式（网页按钮 / `gh run cancel` / 一次 API 调用）见 `OPERATIONS.md` §16；
3. **改参数必须同步 `OPERATIONS.md` 的参数表**，门禁会检查代码里的每个环境变量是否在文档中出现过；
4. **发版必须四件套 + AI 页版本常量**：`version.py` 加版本号 → `CHANGELOG.md` 记一条 →
   页面页脚跟上（index / reader / screen / hot-topics）→ 重跑构建更新 `docs/feed.xml` 的 `<generator>`；
   另外 `Pi/ai_summary.py` 的 `AI_PAGE_VERSION` 也要同步（Pi 上不拷 `version.py`）。
   `Pi/hot_render.py:PAGE_VERSION` 于 1.32.0 退休：热点页版本由 `docs/hot-topics.html`
   页脚承担，radar payload 不写产品版本（架构决策 D9）。
   门禁会核对 README / OPERATIONS / 四个 HTML 页脚（index / reader / screen / hot-topics）
   上的当前版本号、CHANGELOG 与 feed 的 generator。

## 凭证与安全

**仓库里不含任何 token、口令或私钥**，克隆下来直接跑，不需要填任何东西。

- `.gitignore` 屏蔽 `*.env` / `.env*` / `*.pem` / `*.key` / `id_rsa*` 等；
- `tools/check_secrets.py` 可随时自查：`python3 tools/check_secrets.py`；
- `.github/workflows/review.yml` 每次推送 / PR 自动跑「凭据 + 语法 + 单测 + 审查规则」四道关卡，
  混进真 token 或违反 CODE_REVIEW.md 的硬规则都会让构建失败。

## 监控

本项目**不跑常驻监控进程**（没有定时巡检任务，也不需要额外账号）：GitHub 的状态页与 Actions
运行记录就是权威信息源，需要时手动看一眼即可。

- Actions 运行历史：https://github.com/cheney-hub/rss-hub/actions
- 线上自检：`curl -s https://cheney-hub.github.io/rss-hub/feed.xml | grep lastBuildDate`

## 版本

| 位置 | 怎么看 |
|---|---|
| 当前版本 | [version.py](version.py) 的 `__version__`，本页顶部与 index / reader / screen / hot-topics 四个页面页脚同步显示 |
| 命令行 | `python3 build_feed.py --version` → `rss-hub 1.32.9` |
| 线上 | `curl -s https://cheney-hub.github.io/rss-hub/feed.xml \| grep generator` |
| 历史 | [CHANGELOG.md](CHANGELOG.md) |

版本号语义：主版本 = 输出格式变化（订阅端要跟着改）；次版本 = 新增能力或排版规则调整；
修订号 = 只修 bug，输出应逐字节不变（可用行为基线验证）。

## 说明

`feeds.txt` 里的源都是各媒体公开提供的 RSS 地址。本项目只做「合并 + 排序 + 去重」，
不缓存正文、不转载内容，条目一律链接回原站。
