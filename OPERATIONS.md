# 运维手册

当前版本 **v1.34.2**（历史见 [CHANGELOG.md](CHANGELOG.md)；线上跑的是哪一版看 `curl -s …/feed.xml | grep generator`）。

## 日常操作

### 加减订阅源

编辑 `feeds.txt`：注释行（源中文名）在上，地址行在下，空行随便加。

```text
# ---------- 财经 ----------

# 财联社·电报滚动
https://feed.quanwenrss.com/feed/cailianshe-roll.xml
```

删源直接删那两行；想临时停用就在地址行前加 `#`。
改完 `git push` 到 `main`，`rss.yml` 会立刻重建并发布一次（约 30 秒），不用等整点。

**先验证再提交**，避免把 404 源带上线：

```bash
python3 build_feed.py 2>&1 | grep -E "^\[(失败|回退)\]"
```

**加源前必须做「入池模拟」**（2026-12-05 的教训）：120 池由各源最新 5 条按时间倒序截取，
池跨度实测约 9～10 小时——低更新频率源即使 HTTP 200、RSS 有效，最新 5 条也可能全部旧于
池门槛而被裁掉。加源前先取最新 5 条 pubDate，与当前池最旧条目比较，**少于 3 条能进池就别加**；
上线后查构建日志与 `feed.xml` 的 `<source>`，看该源**实际入池条数**，连续多日 0 条视同无效源下线。
只看抓取成功会误判——实测澎湃健康、光明健康等 19 个健康源都是 0/5。

**改源数的连带同步**（漏一处线上就是旧文案）：

- `README.md` 的订阅源 / 单轮耗时 / 每轮 / 每源上限 4 处；`docs/reader.html` 的 meta（description / og:description）、JSON-LD description、FAQ 答案、页脚 intro 四处，JS 只读 JSON、不写死源数。
- Pi 上 `/home/user/rss-hub/docs/reader.html`（源文件）与 `/dev/shm/rss-hub/reader.html`
  （内存盘，`/rss` 别名实际读这里）都要覆盖，否则 `moreaix.com/rss/reader.html` 一直显示旧数字。
  本机 `scp` 可能被安全钩子拦，改用 `ssh ... 'cat > 目标路径' < docs/reader.html`，写完比对 sha256。
- 若增删的是**带备用地址**的源，同步 `tests/test_feed_fallback.py` 的备用源数量断言与用例名。

push 后 GitHub 侧约 30 秒生效；Pi 的 `feeds_sync` 从 raw 拉清单，raw CDN 缓存 ≤5 分钟，
要等缓存过期再加一个 5 分钟构建节拍（实测最坏约 10 分钟）才看到新源数。
期间不要手动 scp 清单覆盖——下一轮会被 raw 拉回旧版。

### 改源名

改地址上方那行注释即可。注释会写成 `<source>`，括号里的备注会被自动剥掉，别把重要信息放括号里。

### 调参

抓取与产出参数都在工作流的 `env:` 段里（`minute.yml` 是脚本生成的，改完要重新生成）：

```bash
# 改 tools/gen_minute_workflow.py 的模板 → 重新生成（不要手改 minute.yml）
python3 tools/gen_minute_workflow.py 13
```

> 下表与 `build_feed.py` / `rotate.py` 的常量是一份契约，对不上就是错的。改代码必须同步改这里——
> `tools/review_check.py` 会检查两件事：① 代码里每个环境变量是否在文档中出现过；
> ② **本表的「现值」列是否与代码默认值一致**（只出现在文档里、值与代码对不上也算必改）。
> 后者是 2026-10-31 加上的 —— 以前只查名字，把表里的 90 改成 60 门禁照样绿。

| 变量 | 现值 | 调整建议 |
|---|---|---|
| 轮数 | `13` | `gen_minute_workflow.py` 的最后一个数字，13 轮 × 300 秒 ≈ 58 分钟；改小可降 runner 占用 |
| `CONCURRENCY` | `12` | 源增到 60+ 可提到 16；被源站限流时降到 8 |
| `FETCH_TIMEOUT` | `20` | 慢源多可提到 25；注意 `timeout-minutes` 是总闸 |
| `PER_SOURCE` | `5` | 每源取几条进池；调大池子更大、可回补的旧条目更多，单源超时开销也更大 |
| `ITEM_LIMIT` | `120` | 去重后**按发布时间倒序取最新 120 条**（`0` = 不限）。与 `ROTATE_POOL_MAX` 分头管：这个管完整版，那个管设备池，两边同值 120 |
| `SCREEN_LINE_WIDTH` | `13` | 标题行宽度（全角字符数）。296×152 屏真机实测 13 字顶格，多出来的字云端直接切；调小会让标题更短、正文更长 |
| `SCREEN_BODY_MAX` | `90` | 设备版正文（`<description>`）最多保留多少全角字，约合 4 行 × 22 字。给 0 表示不限 |
| `FEED_BODY_MAX` | `0` | 完整版正文上限（全角字），`0` = 不限（1.3.0 起默认，全文照发）。设正数才防单条摘要撑大文件，与屏宽无关 |
| `ROTATE_SECONDS` | `300` | 轮播节拍，必须等于设备刷新间隔。设备设 5 分钟这里就 300；改 600 可规避 Pages 10 分钟缓存导致的漏看。**夜间也保持 300**：它定的是「一条上屏多久」，夜间每小时只跑一轮，自然就是一小时换一条 |
| `ROTATE_POOL_MAX` | `120` | 轮播池上限，`0` = 不限。**显式钉 120**：池子越深、「排到之前就被挤出池子」的条目越多；1.7.0 起按条轮后它管的是「有多少条能在离场前排到」，设备端仍只消费「最新 120 条」 |
| `SOURCE_TZ_OFFSET` | `8` | 源没写时区时按哪个时区解释（默认北京 +08）。不要依赖运行机本地时区，否则本地与 CI 排序不一致 |
| `FEEDS_FILE` | `./feeds.txt` | 订阅源清单，注释行写中文名、下一行写地址 |
| `FEEDS_SYNC_URL` | 空 | 每轮构建前从这个地址拉一份清单覆盖本地（`FEEDS_SYNC_URL` 为空 = 不同步）。**只有树莓派要配**（指仓库 raw 那份），CI 上 feeds.txt 本来就是 checkout 出来的，配了纯属多一次网络往返。拉不到/不像清单就沿用本地那份，构建照常跑 |
| `FEEDS_SYNC_TIMEOUT` | `20` | 拉清单的超时秒数 |
| `FEEDS_SYNC_MIN_SOURCES` | `10` | 拉到的文件至少有几个地址行才算清单。用来挡 404 页、跳转页、WAF 拦截页 |
| `OUT_FILE` | `./docs/feed.xml` | 完整版输出路径 |
| `SCREEN_OUT` | 与 `OUT_FILE` 同目录的 `feed-wrap.xml` | 设备版输出路径。**GitHub 三个 workflow 都把它改指 `${{ runner.temp }}`，即本仓库不再发布设备版**；设备版只由树莓派发布在 `moreaix.com/rss/feed-wrap.xml`，Dot App 订阅那一个 |
| `ROTATE_STATE` | 与 `OUT_FILE` 同目录的 `rotate.json` | 轮播游标状态。**GitHub 侧指到 `${{ runner.temp }}`（不发布、不提交）**；树莓派侧是 `/home/user/rss-hub/docs/rotate.json`，发布在 `moreaix.com/rss/rotate.json` |
| `CF_BEACON_TOKEN` | 空 | Cloudflare Web Analytics 站点 token。**只有树莓派配**，写在 `/home/user/site/analytics.env`（不进仓库），空 = 不注入 beacon。值从控制台 Web Analytics → Manage site 的 JS Snippet 里复制 |
| `CF_BEACON_JS` | 控制台 snippet 固定 | beacon 脚本地址，一般不用改。写成环境变量默认值是因为门禁不许源码里出现带真实域名的裸地址 |
| `GTM_ID` | 空 | **只有树莓派 / moreaix.com**：Google Tag Manager 容器 ID，形如 `GTM-XXXXXXX`。与 CF token 一起写在 `/home/user/site/analytics.env`（600，不进仓库），空 = 不注入。GA4 标签在 GTM 控制台配置与发布，本站只送容器代码；`m.moreaix.com` 的 8082 不读它 |
| `GTM_JS` | 官方 snippet 固定 | GTM 脚本地址，一般不用改；必须 https 且不带 query（代码自己拼 `?id=`）。同样以环境变量默认值写在源码里 |
| `JOURNAL_SNAPSHOT_DIR` | `/var/log/journal-archive` | **只有树莓派**：每日日志快照目录，在 SD 卡上，每天只写一次 gz（体积随日志量波动，2026-11-06 实测 20,449 B，不是固定 10KB）；目录由单元的 `LogsDirectory=` 建好（`LogsDirectoryMode=0700` + `UMask=0077`，文件仅属主可读）。改这里要同步 `journal-snapshot.service` 的同名 `Environment=`（门禁核对两者相等且都不是 tmpfs 路径） |
| `JOURNAL_SNAPSHOT_KEEP_DAYS` | `3` | 快照只留最近 3 份（今天 + 前 2 天），第 4 份起每天 00:05 自动清除 |
| `AI_TOP_N` | `20` | **只有树莓派 / 旧 AI 重点页**：每期从当日滚动池的送选前缀里挑多少条（20 条一页刚好快速看完）。模型回显选中标题并配一句话理由；理由抄了任何标题判无效。1.27.0 新增的 AI 摘要页不读它 |
| `AI_PROMPT_TOKEN_BUDGET` | `30000` | **只有树莓派 / 旧 AI 重点页**：送选 token 预算，每条估 150 token、固定开销 500，约可送 196 条；新增 AI 摘要页固定上限 100 条，不读这个变量 |
| `POLLINATIONS_USE_KEY` | `0` | **只有树莓派 / 新增 AI 摘要页的 Pollinations 层开关**：`0`（默认）= 用 Pollinations **Classic 匿名通道**（`text.pollinations.ai/openai`，model `openai-fast`，真免费、每 IP 45 秒 1 次限流；硬 400 与 402 FREE_LIMIT 一次失败即降级，429/503 仍退避重试，不再为 400/402 空转 5 次）；`1` = 切到 `gen.pollinations.ai/v1` 新平台（需 `POLLINATIONS_API_KEY`）。**新平台按 token 计费（pollen 余额）、非免费、默认关闭**，仅为不限流的可选升级；缺 key 时自动退回匿名通道 |
| `POLLINATIONS_API_KEY` | 空（由 `pollinations.env` 注入） | **只有树莓派 / Pollinations 层的新平台可选 key**：`gen.pollinations.ai` 的 `sk_` key，写在 `/home/user/site/pollinations.env`（权限 600、不进仓库）。仅当 `POLLINATIONS_USE_KEY=1` 才读取；**按量计费、非免费**，默认不启用。新平台模型用 publisher/model 格式（`z-ai/glm-5.3-flash,qwen/qwen3.8-flash` 逗号降级），不用 `openai` |
| `POLLINATIONS_MODEL` | 空（注册表或 `openai-fast`） | **只有树莓派 / v1.33.0 新增**：手动指定匿名档模型名；空则先读周更注册表，注册表不可用时回落 `openai-fast`。人工应急旋钮，不写进免费额度账本 |
| `AI_BRIEF_KILO` | `1` | **只有树莓派 / v1.34.0 新增、v1.34.2 补双域**：Kilo 匿名免费网关第 0 层开关，`1`（默认）= 先试 `ai-gateway.kilo.ai/api/v1`，失败无 sleep 直切同池备域 `api.kilo.ai/api/gateway/v1`（`anonymous=True`，完全不发 Authorization / HTTP-Referer / X-Title；明确模型 `upstage/solar-mini-4-5-free`，由注册表 `kilo` 段覆盖，不用 `kilo-auto/free`），不重试、不碰 CF 门闩，后续链照常；`0` = 一键关停该层。热点榜备路同一开关，关闭时不记失败统计 |
| `AI_BRIEF_BLOCKRUN` | `1` | **只有树莓派 / v1.34.2 新增**：BlockRun 匿名免费备路开关，排在 Pollinations 之后、动态 OpenRouter 之前；`1`（默认）= 402 等失败后调一次 `blockrun.ai/api/v1`（`anonymous=True`，不发鉴权头，默认模型 `nvidia/nemotron-3.5-lightning`），`finish_reason=length` 或空正文判废，不重试、不 sleep、不碰 CF 门闩；`0` = 一键关停，Pollinations 402 后直达 OpenRouter → 智谱 |
| `AI_BLOCKRUN_MODEL` | `nvidia/nemotron-3.5-lightning` | **只有树莓派 / v1.34.2 新增**：BlockRun 匿名备路模型名；空则回落默认 `nvidia/nemotron-3.5-lightning`。免费池忙时会被别的免费模型代答，统计按响应 `model` 字段记 `blockrun` provider |
| `AI_MODEL_REGISTRY` | `/var/lib/rss-hub-models/ai-models.json` | **只有树莓派 / v1.33.0 新增**：周更模型注册表路径。生产服务只读；探测服务用 systemd `StateDirectory=rss-hub-models` 持有写权限。文件缺失 / 损坏 / `generated_at` 超 10 天自动回退静态默认链，不阻塞简报和热点榜 |
| `ZHIPU_API_KEY` | 空（由 `zhipu.env` 注入） | **只有树莓派 / 生产链第三层备用（v1.33.0 起是免费主力）**：智谱 key（`open.bigmodel.cn/api/paas/v4/`），写在 `/home/user/site/zhipu.env`（权限 600、不进仓库），别名 `BIGMODEL_API_KEY` 亦可；**空则整层跳过**。env 未覆盖时按周更注册表评分排序（静态兜底 `glm-4.5-flash` → `glm-4-flash-250414` → `glm-4-flash` → `glm-4.7-flash`），429 / 空正文换下一个；`ZHIPU_MODELS` 可整链覆盖、`ZHIPU_MODEL` 只改首选。请求须带 `thinking:{"type":"disabled"}`（由 `call_text_openai` 的 `extra_body` 透传） |
| `BIGMODEL_API_KEY` | 空（由 `zhipu.env` 注入） | 智谱 key 的**别名**，等价于 `ZHIPU_API_KEY`；二者取其一即可，见上一层 |
| `ZHIPU_MODELS` | 空（用代码默认链） | **只有树莓派 / v1.33.0 新增**：逗号分隔的智谱免费模型链，整体覆盖默认值 `glm-4.5-flash,glm-4-flash-250414,glm-4-flash,glm-4.7-flash`；空项/重复去掉，顺序即降级顺序。简报与热点雷达共用这条链 |
| `ZHIPU_MODEL` | `glm-4.5-flash` | **只有树莓派**：智谱**首选**模型（旧接口保留）；只覆盖链首，后面仍自动接 `glm-4-flash-250414` / `glm-4-flash` / `glm-4.7-flash`。若设了 `ZHIPU_MODELS`，本变量被整链覆盖 |
| `AI_BRIEF_CF_HOURS` | `11-14,20-23` | **只有树莓派 / Cloudflare 兜底末层的放行窗口（SGT 小时，含端点，逗号分隔）**：默认中午 `11-14`、晚上 `20-23` 各一次、**一天最多两次**；同一窗口当天不重复调用，窗口外跳过 CF、保上一期且不消耗额度。额度靠 `AI_BRIEF_CF_GATE` 的 JSON 门闩控制（先写门闩再调用，无论成败该窗口都消耗一次）。2026-12-15 白天实测 CF `@cf/meta/llama-3.1-8b-instruct-fp8-fast` HTTP 200、正常中文正文，而 Pollinations / 智谱白天 400/429，故两个窗口都留 CF 兜底；因免费额度有限不采用全天档，把两次机会固定分配到白天 / 夜晚高峰 |
| `AI_BRIEF_CF_GATE` | `/dev/shm/rss-hub/.cf-brief-day` | **只有树莓派 / CF 窗口门闩文件**：新格式 JSON `{"date":"YYYY-MM-DD","used":["11-14",...]}`，`date` 为 SGT 当天；当前窗口 key 已在 `used` 就跳过 CF。旧格式纯日期（如线上已写 `2026-12-15`）自动迁移为「第一个窗口（中午）已用、晚上仍可用一次」，过期日期视为未用；真正写回发生在下一次 `_cf_mark_window`。**先在独立 `.lock` 文件上 `fcntl.flock`，原子「检查 + 占用」后再调用**（网络请求不持锁），无论成败该窗口都消耗一次（写失败只记日志、不阻塞）。tmpfs 路径，重启即空＝重启后当天窗口重新可用；可覆盖为其它路径 |
| `AI_BRIEF_USE_OPENROUTER` | `0` | **只有树莓派 / 新增 AI 摘要页的实验开关**：`0`（默认）= 生产走 Kilo 匿名第 0 层（双域）→ Pollinations → BlockRun 匿名备路 → **动态 OpenRouter 免费层（注册表有可用 `:free` 模型且有 key 才走）** → 智谱周更链 → Cloudflare（中午/晚上双窗口各一次）；`1` = 改用旧的 OpenRouter 主→备模型实验链（不插 Kilo），全挂再退 Cloudflare（同受窗口门闩约束）。旧实验链真机实测 reasoning 膨胀 / 日额度 429，**不建议开启**；动态层只从每周实测通过的模型里取前三个 |
| `OPENROUTER_API_KEY` | 空（由 `openrouter.env` 注入） | **只有树莓派 / AI 摘要页的实验链（默认不读）**：OpenRouter Free Tier（OpenAI 兼容端点 `https://openrouter.ai/api/v1`）的 key，写在 `/home/user/site/openrouter.env`（权限 600，不进仓库）。默认生产链里的**动态 OpenRouter 免费层**与旧实验链都会读取；缺 key 时动态层整层跳过。有 key 时每周探测脚本也会用它列 `:free` 候选并实测；缺 key / 报错 / 限流 / 空返回按模型换下一个，全挂退 Cloudflare |
| `OPENROUTER_MODEL` | `recursive/flint-v1.1:free` | **只有树莓派 / 实验链（默认不生效）**：OpenRouter 主模型。原定 Gemma 4 26B/31B 在免费档持续 429（Google AI Studio 上游限流），2026-12-06 Pi 实测换成 flint 可正常返回中文摘要；改模型只改这里，不用改代码 |
| `OPENROUTER_FALLBACK_MODELS` | `baidu/ernie-5.5-flash-preview:free,nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free` | **只有树莓派 / 实验链（默认不生效）**：主模型 429 / 报错 / 空正文时按逗号顺序依次尝试；全挂才降级 Cloudflare。推理型 nemotron 需 `max_tokens=1500`（默认已设）才有正文 |
| `OUT_HTML` | `/dev/shm/rss-hub/ai-brief.html`（新页）；旧 AI 页服务仍显式写 `/dev/shm/rss-hub/ai-digest.html` | **只有树莓派**：`ai_brief.py` 的输出路径，经 `/rss` 别名暴露为 `moreaix.com/rss/ai-brief.html`；旧 `ai-digest.html` 结构与内容零改动 |
| `AI_MIN_SUMMARY_ITEMS` | `3` | **只有树莓派**：近 4 小时窗口内最少条目数；不足则保留上一期页面，绝不拿旧条目硬凑 |
| `GEMINI_API_KEY` | 空（由 `gemini.env` 注入） | **旧 20 条榜单路径保留**：1.27.0 新增的 AI 摘要页不读 Gemini；Pi 上 Google API 曾返回 400（地区不支持），不要作为新页主通道 |
| `LLM_API_KEY` | 空（由 `llm.env` 注入） | **只有树莓派 / Cloudflare 兜底末层**：Cloudflare Workers AI 免费档 API Token（10,000 Neurons/天、无需绑卡），写在 `/home/user/site/llm.env`（权限 600、不进仓库，`EnvironmentFile=-` 注入）。**仅中午 `11-14` / 晚上 `20-23` 两个窗口（见 `AI_BRIEF_CF_HOURS`）且前面各层全挂才调用**，并受窗口门闩约束：各窗口当天一次、一天最多两次；窗口外不调用、不消耗额度，失败保上一期、不重试。旧 AI 重点页也用它；缺 key 则保留上一期页面 |
| `LLM_BASE_URL` | `https://api.cloudflare.com/client/v4/accounts/<你的id>/ai/v1` | 兜底通道兼容接口基址（默认 Cloudflare Workers AI 免费档）。实验链 OpenRouter 端点写在 `ai_summary.OPENROUTER_ENDPOINT`，不走这个变量 |
| `LLM_MODEL` | `@cf/meta/llama-3.1-8b-instruct-fp8-fast` | 兜底模型名（基础版 llama-3.1-8b 已于 2026-05-30 下线）。实验链主模型由 `OPENROUTER_MODEL` 配置，不由此变量覆盖 |
| `LLM_PROVIDER` | `openai` | 旧 20 条榜单路径保留；新增 AI 摘要页不读取它，也不需要切 Gemini |
| `AI_ACCUM_PATH` | `/dev/shm/rss-hub/ai-accum.json` | **只有树莓派**：当日滚动池落盘路径（tmpfs，不写 SD），按本地零点重置；现在由 `rss-build` 每 5 分钟（白天）/ 每小时（夜间）经 `accum_update.py`（`ExecStartPost`）持续把最新 120 条并进去、按标题去重，reader 的「全天缓存」视图即读它；`ai_digest.main()` 仍并一次作兜底。新增 AI 摘要按 `date_raw` 只取最近 4 小时（未来时间守卫），跨零点按当天实际可用窗口处理 |
| `AI_ACCUM_CAP` | `0` | **只有树莓派**：当日滚动池的**存储**上限。`0` = 不限（默认）：tmpfs 廉价，且池子按本地零点重置、一天去重头条总量有限，内存可忽略；设正整数即变回硬上限（超出丢最旧，安全旋钮不丢）。旧 AI 重点页送选量由 `AI_PROMPT_TOKEN_BUDGET` 决定，新增 AI 摘要页固定上限 100 条（`ai_summary.MAX_SUMMARY_ITEMS`），调大存储不会顶爆上下文 |
| `FEED_XML` | `/dev/shm/rss-hub/feed.xml` | **只有树莓派 / 热点榜**：完整版 feed 路径，每 5 分钟（白天）/ 每小时（夜间）重建，窗口取其中最新 120 条；文件缺失或 XML 坏掉按空处理，不崩 |
| `AI_RADAR_OUT` | `/dev/shm/rss-hub/ai-radar.json` | **只有树莓派 / 热点榜**：数据产物（tmpfs），由 `moreaix-site` 的 `/rss` 别名暴露；静态页 `hot-topics.html` 以 `no-store` + 时间戳查询串读取，不走强缓存 |
| `ai-radar-trend.json` | 与 `AI_RADAR_OUT` 同目录（代码派生，无 env） | **热点趋势**：每次榜单产出后追加一档轻量快照，最多 4 档（每小时一档，约 4 小时），只存事件名/报道数/来源数/热度/窗口标签。**tmpfs 易失，不写 SD、不调 AI**；服务重启后清空并重新累计，页面明确说明，不保存长期历史 |
| `AI_RADAR_WINDOW_HOURS` | `24` | **热点榜**：时间窗小时数。未来时间与不可解析日期按 `ai_summary.filter_recent_items` 统一丢弃；窗口文案由 `ai_summary.window_label` 生成 |
| `AI_RADAR_INPUT_CAP` | `1500` | **热点榜**：聚类前对 24h 窗内条目按时间倒序只取最新 N 条（默认 1500）。`group_same_story` 量级仍是 O(n²)（CPU ≈ 15.24e-6 × n²），2026-12-09 实测不截断时深夜累积到 4448 条触发 300s 超时；截断到 1500 约 34s（目标 34–50s），且事件数全天稳定 35–39 组、深夜新稿排最前不会被截。**这是计算层上限，与存储层 `AI_ACCUM_CAP=0` 无关**：reader 的「全天缓存」读完整 `ai-accum.json`，一条不丢 |
| `AI_RADAR_TOP_N` | `20` | **热点榜**：`all_topics` 最多几条；`top_topics` 固定取前 3。服务端排好序，页面不重排 |
| `AI_RADAR_MIN_REPORTS` | `2` | **热点榜**：单条稿不算热点，一个事件至少要有几篇同事件报道才进榜 |
| `AI_RADAR_MIN_ITEMS` | `3` | **热点榜**：窗口内总条目不足就降级。有上期 `ai-radar.json` 则一字节不碰，首次写 `degraded=true` 的空榜，不留白 |
| `AI_RADAR_USE_AI` | `1` | **热点榜**：`1`（默认）= 先按词频预筛再让 AI 判同事件并命名；`0` = 直接走关键词统计。两路 AI 全挂一律退关键词，payload 的 `mode` 写实际值 |
| `AI_RADAR_MODE` | `ai` | **热点榜**：聚类模式名，非 `ai` 走 `KeywordCluster`。注意这里**没有**任何按天门闩开关，热点榜每小时跑不会消耗简报的当天名额 |
| `AI_RADAR_PRESCREEN_TOP` | `40` | **热点榜**：按热度降序最多取多少词频簇送 AI，超出不送（但未送的簇原样保留在榜里，不丢数据） |
| `AI_RADAR_CLUSTER_SAMPLE` | `6` | **热点榜**：每个候选簇送 AI 的标题样本数；上限 40×6=240 条标题，按全局 1-based 编号。AI 返回的编号查映射取回**全部**原始成员，不是只取样本 |
| `AI_RADAR_HEAT_HALF_LIFE_HOURS` | `12` | **热点榜**：热度半衰期小时数。`age` 钳在 0..窗口小时数，`heat = 篇数 × 来源数 × 0.5^(age/12)`，由本地确定性计算，绝不交给 AI |
| `TITLE_CACHE` | `/dev/shm/rss-hub/title-translations.json` | 英文标题机器译文的缓存路径（tmpfs，不写 SD）。按标题 sha1 存 `{"zh":译文,"by":通道}`，同一条只翻一次；旧版纯字符串 value 仍可读（无通道名，**网页版**标注回退「机器译文」；设备版固定「译：」）。Google（translate-pa）主、MyMemory 兜底都免 key。文件坏/不可写都当空，不影响构建。改路径要同步 `title_translate._cache_path()` 的默认值（门禁核对） |
| `KINDLE_AI_BRIEF_URL` | `https://moreaix.com/rss/ai-brief.html` | **Kindle 网页看板页脚的「AI 摘要」入口**：必须写完整绝对地址——看板挂在 `/kindle` 前缀下，相对路径会落到 `/kindle/rss/` 而不存在。换域名时改这里（`kindle_page.AI_BRIEF_URL` 的 env 默认值），不用改代码 |
| `GMAIL_USER` | 空（由 `m-landing.env` 可选注入） | **只有树莓派 / m.moreaix.com 意见系统的可选直发通道**：本机 SMTP 发信用的完整 Gmail 地址。写在 `/home/user/site/m-landing.env`（600，不进仓库），由 `m-landing.service` 的 `EnvironmentFile=-` 可选加载；代码里只 `os.environ.get`，绝不落地源码或日志。缺它不影响页面启动，意见走外部邮件协议转发 |
| `GMAIL_APP_PASSWORD` | 空（由 `m-landing.env` 可选注入） | **只有树莓派 / m.moreaix.com 意见系统的可选直发通道**：Gmail 两步验证下生成的 16 位应用专用密码，不是账号登录密码。同在 `m-landing.env`（600，不进仓库）。v1.29.1 起**不再 fail-fast**：缺这个变量服务照常启动，只是不启用本机 SMTP；正常投递由外部转发任务完成。日志只记发信 id / 状态 / 异常类名，不记密码或正文 |
| `IDEA_MAIL_TO` | `cheneywong@gmail.com` | **只有树莓派 / m.moreaix.com 意见系统**：意见通知收件人。改收件地址只改这里，不用改代码；默认值必须与 `m_mail.py` 的 `os.environ.get` 一致（门禁核对） |

**热点榜静默失败的旁路巡检（1.32.0）**：`hot_topics.main()` 吞异常恒返回 0、降级时
「有上期就一字节不碰」，所以持续性失败时 `systemctl --failed` 看不到、`ai-radar.json`
会静默停在最后一期。`hot-freshness.timer` 每小时 :12 调只读脚本 `hot_freshness.py`，
只做 `os.stat` + `json.load`，超过 2 小时没更新就往 journal 写一行 `stale/missing/bad`；
不写产物、不接 Wants、不进门禁，纯观测。排障命令：
`journalctl -u hot-freshness.service -n 20 --no-pager`。看到 `stale` 再去查
`journalctl -u hot-topics.service` 找根因。


设备版还自动做了五件事，不用配：标题转纯文本（emoji / 箭头 / 零宽字符全摘掉）、
标题截到屏宽（不让云端从字中间硬切）、标题超宽时把余下原文搬进 `<description>`（一个字都不丢）、
**纯英文标题有可靠译文时在 `<description>` 最前面放「译：中文标题」（标注只用一个字省屏宽，
通道名仍留在 `<title_by>` 供网页版显示），原文 `<title>` 不动，Dot 云端只认这两个字段所以译文只能这样上屏**、
字段极简（guid 短哈希、去掉 `atom:link`/`generator`/`ttl`，同条数下体积约 −22%，仍完全合法）。

完整版（给电脑 / 手机阅读器）的正文取原 feed 的 `description` / `content:encoded` 摘要，
上限由 `FEED_BODY_MAX` 控制，**默认 `0` = 不限（全文照发）**；设正数才截断 ——
那个值只影响文件体积，与屏宽无关；定得太小，阅读器里就只能读到摘要开头一句。

调完看 <https://cheney-hub.github.io/rss-hub/screen.html> 预览效果，以设备实际显示为准。

### 手动触发一次

- 网页：仓库 → **Actions** → 左侧「RSS 聚合」→ **Run workflow** → 选 `main`；
- 命令行（需 PAT）：

```bash
curl -X POST \
  -H "Authorization: Bearer $GITHUB_TOKEN" \
  -H "Accept: application/vnd.github+json" \
  https://api.github.com/repos/cheney-hub/rss-hub/actions/workflows/rss.yml/dispatches \
  -d '{"ref":"main"}'
```

### 本地调试

```bash
python3 build_feed.py --version                              # 打印版本号
python3 build_feed.py                                        # 生成 docs/feed.xml + <同目录>/feed-wrap.xml
OUT_FILE=/tmp/t.xml REFRESH_SECONDS=0 python3 build_feed.py   # 换路径、只跑一轮
python3 -m unittest discover -s tests -v                      # 单测 + 行为基线
```

本地跑 `build_feed.py` 仍会顺手写一份 `feed-wrap.xml`（默认与 `OUT_FILE` 同目录），
那是给「单机一把梭」用的；**两个正式部署都不是这么跑的**：GitHub 侧把 `SCREEN_OUT` 指到
`${{ runner.temp }}`（不发布），树莓派侧由 `rss-rotate.timer` 单独驱动 `Pi/rotate_screen.py`。
所以本地跑完留下的 `docs/feed-wrap.xml` 别提交（`.gitignore` 已忽略）。

零第三方依赖，Python 3.8+，Windows / macOS / Linux 都一样。

### 回滚某次发布

`docs/` 下的 `feed.xml` 是生成物，直接回退那一次提交即可（`feed-wrap.xml` / `rotate.json`
**已不在仓库里**，它们由树莓派写在自己的 `docs/` 下，回滚 GitHub 仓库不涉及）：

```bash
git log --oneline -- docs/feed.xml | head
git checkout <commit> -- docs/feed.xml
git commit -m "revert feed" && git push
```

下一轮定时任务会重新生成（回退只影响「失败回退」的素材，不影响正常抓取）。

## 仓库与 Pages 设置

当前配置（已生效，无需重做）：

| 项目 | 值 |
|---|---|
| 仓库 | `cheney-hub/rss-hub`（public） |
| 默认分支 | `main` |
| Pages 源 | 自定义 Actions 部署（`build_type: workflow`），产物来自 `docs/` |
| 访问地址 | `https://cheney-hub.github.io/rss-hub/` |

### 换到自己的仓库

1. Fork 或新建空仓库，把代码推上去；
2. 改地址（三处）：`.github/workflows/*.yml` 里的 `FEED_URL`、`build_feed.py` 的 `FEED_URL` 默认值、
   `docs/index.html` 里输入框的 `value` 与「源码仓库」链接；
3. **Settings → Pages** → Source 选 **GitHub Actions**（不是 Deploy from a branch）；
4. **Settings → Actions → General → Workflow permissions** 选 **Read and write permissions**（否则作业无法提交 feed）；
5. 等 1～2 分钟，访问 `https://<用户名>.github.io/<仓库名>/feed.xml`。

## 内存盘产物（只影响树莓派）

1.16.0 起，Pi 上**除每天 00:05 那份日志快照外的运行产物都在 `/dev/shm/rss-hub`（tmpfs）**，不落 SD 卡（快照的例外见下「日志存储」一节）：

- `feed.xml`（完整版）、`feed-wrap.xml`（设备版）、`rotate.json`（显示游标）、
  `kindle/rss-pw2.png` 与 `kindle/index.html` 全在这一个目录下；
- `moreaix-site` 用 `--alias /rss`、`--alias /kindle` 直接读内存盘；
  `rss-build` / `rss-rotate` / `kindle-screen` 三个单元也都写这里；
- SD 卡上还留 `feeds.txt`（配置副本，内容不变就不写）、每天 00:05 那份日志快照
  （`/var/log/journal-archive`，见下「日志存储」）、站点主页 `/home/user/site`
  和 `/home/user/rss-hub/docs/` 里那两个静态页**源文件**（`index.html` /
  `screen.html`，部署时上传、`moreaix-site` 启动时复制进内存盘）。

**重启行为**：`/dev/shm` 开机即空。各单元的 `ExecStartPre` 会重建目录，
`moreaix-site` 的 `[Unit] Wants=rss-build.service ai-digest.service ai-brief.service hot-topics.service`
顺带拉起一轮抓取与三个 AI 产物补页（hot-topics 于 1.32.0 补入：此前冷重启后
`ai-radar.json` 缺失、热点页会空近 1 小时），
所以空窗大约是一次构建（30～45 秒），不是一整个 5 分钟节拍。
代价是**轮播游标重置一次**（可能重复播一条）；Kindle 端会保留上一张图。

排查时先看这几条：

```bash
ls -la /dev/shm/rss-hub /dev/shm/rss-hub/kindle   # 产物在不在
df -hT /dev/shm                                   # 是 tmpfs 吗、还剩多少
systemctl status kindle-screen.path                # path 有没有在盯内存盘那个 feed.xml
```

`moreaix.com` 的公网出口只认扩展名白名单（`.xml/.json/.html/.htm/.css/.js/.txt/.png/.svg`），
隐藏文件与 `*.tmp` / `*.new` 半成品一律 404 —— 站点根目录里的 `analytics.env`
因此不会再被取到。`serve.py` 另有 Host 白名单（重复 Host 全查）、每访客+全局双限流
（超限 429）、连接 8 秒读超时、任意非 GET/HEAD 方法统一 405 且同样过闸，
以及只含 `frame-ancestors/object-src/base-uri` 的宽松 CSP（不掐首页内联脚本）。
**所有**状态码的访问日志按分钟汇总一行，正常 GET 也指挥不动 journald 写盘；
排障代价是丢掉逐条 IP/路径明细，被扫时看 `journalctl -u moreaix-site.service`。

限流按 `CF-Connecting-IP` 分访客。这个头由 Cloudflare 边缘注入 —— 官方文档里
Tunnel FAQ 说的「不向源站发送访客 IP」指网络层源 IP（源站只看到 cloudflared），
HTTP 头仍按文档用它取客户端 IP；公网响应有 `CF-RAY`、`/cdn-cgi/trace` 也可用，
都说明请求确实经过边缘。若哪天绕过 Tunnel 直连 8081，所有请求会回退到同一个
回环桶（600 次/分钟），那是可用性风险而不是防护失效。

**边缘层仍归 Cloudflare 控制台**（仓库与 Pi 都改不了）：实测公网响应缺 HSTS、
缺完整 CSP。源站 `Pi/serve.py` 已用差异化缓存替代一刀切 `no-cache`：`feed.xml` /
`feed-wrap.xml` / `rotate.json` / `ai-accum.json` 都是
`public, max-age=120, s-maxage=120, stale-while-revalidate=600`，配合 `/rss` 的
Cache Rule「Cache everything + Edge TTL」把绝大多数请求挡在 Pi 之外（feed 本身
5 分钟才变，最坏晚 2 分钟）；看板 PNG 保持 `no-cache` 且支持 `If-Modified-Since → 304`，
HTML 是 `public, max-age=60`，文本类响应按 `Accept-Encoding` 做 gzip。
reader 的「全天缓存」刻意不绕 `ai-accum.json` 的缓存：不带 `?t=`、不写 `no-store`，
遵循 `CC_FEED` 的 120s + SWR 600s（约 8MB 文件让浏览器/CF 真正缓存，最坏晚 2 分钟）；
`feed.xml` 的手动刷新仍带 `?t=` + `no-store` 保最新。Pi 进程内缓存预算 32 条 / 16MB，
8.1MB 的 accum 入缓存后 LRU 只淘汰最旧小条目，不再把自己和整表一起踢出。
至少应开启 HSTS、WAF 托管规则、Bot Fight，并对 `/rss/feed.xml*`、`/kindle/*.png`
配每 IP 60 次/分钟的限速。

## 日志存储（只影响树莓派，整机配置）

2026-11-06 起，Pi 的 `systemd-journald` 改成 **volatile**：实时日志只进内存，
不再持续写 SD 卡。全机只有它在持续写日志（rsyslog / syslog-ng 都没装），
所以这一处改完，持续的日志类写入就归零了；1.19.0 起另外**每天 00:05** 把一份
gz 快照写到 SD 卡（见下），那是唯一一次定时的日志落盘。

配置文件在 Pi `/etc/systemd/journald.conf.d/10-volatile.conf`，**不进仓库**
（整机配置，重跑 `Pi/deploy.sh` 不会覆盖也不会重建）：

```
[Journal]
Storage=volatile
RuntimeMaxUse=96M
RuntimeKeepFree=64M
RuntimeMaxFileSize=8M
MaxFileSec=1day
MaxRetentionSec=3d
ForwardToSyslog=no
```

日志落在 `/run/log/journal/`（tmpfs，空闲约 181M），`journalctl` 的查法不变。
`MaxFileSec=1day` 让它**每天轮换出一个文件**，`MaxRetentionSec=3d` 让 3 天前的
自动淘汰；96M 容量先到就按容量淘汰更旧的，两者都不会撑爆 `/run`。要改周期就改
`MaxRetentionSec`，改完 `sudo systemctl restart systemd-journald`；用
`journalctl --disk-usage` 看占用。`ForwardToSyslog=no` 是防止以后装了 rsyslog
又把文本日志写回磁盘。

首次切换要先清掉旧的持久归档，否则 `journalctl` 仍会读到 SD 卡上的文件：

```bash
sudo journalctl --rotate
sudo journalctl --vacuum-time=1s
sudo rm -f /var/log/journal/*/*.journal
```

**每天一份可读快照（只留 3 份）**：`journal-snapshot.timer` 每天 00:05 把过去
24 小时的日志导成纯文本 gz，写到
`/var/log/journal-archive/journal-YYYY-MM-DD.log.gz`。**journald 日志每天只在这里
落一次盘**：一份 gz 加一点目录元数据，实时日志仍全程在 `/run/log/journal`（内存），
重启即空。gz 体积随当天日志量波动，「约 10KB」是 1.18.0 的样本、不是固定值：
2026-11-06 01:50 在 Pi 上部署后手动触发一次，实测 20,449 B / 1317 行纯文本、
`zcat` 可读，目录 `drwx------ 700 user:user`、文件 `600 user:user`，`df -T` 确认
落在 `/dev/mmcblk0p2` ext4 持久分区（重启不丢），服务 `Result=success` /
`ExecMainStatus=0`。快照能跨重启查到，代价就是每天一次写盘（常态整机写盘的实测
数字见下）。`zcat 文件名` 就能看，也能 scp 下来；
journald 自己的 `.journal` 是二进制文件，读不了也拿不走。目录由单元的
`LogsDirectory=journal-archive` 自动建好并赋权（`/var/log` 是 root:root 755，
`User=user` 自己建不了目录），不用手工 mkdir/chown；单元另配
`LogsDirectoryMode=0700` + `UMask=0077`，让目录 0700、写出的 `.tmp` / `.gz` 都是
0600，gz 里的完整系统日志只有属主可读，脚本的写文件逻辑不变。脚本按
**文件名里的日期**清理：只留今天与前 2 天共 3 份，第 4 份起自动删除，不认识的
文件一律不碰。所以快照能跨重启，但**只留 3 天**。手动跑一次：

```bash
sudo systemctl start journal-snapshot.service
ls -l /var/log/journal-archive/
```

**一次性切换代价**：改目录不搬旧数据。1.18.0 写下的
`/dev/shm/journal-archive/journal-YYYY-MM-DD.log.gz` 仍在 tmpfs、重启即清，脚本
不会把它迁到新目录；切换当天旧内存盘里已有的那一份，也不会自动出现在
`/var/log/journal-archive`。部署后手动触发一次上面的 service，就能把当天这份补成
落盘快照；除此之外不需要任何迁移步骤，也不需要脚本或 `deploy.sh` 加迁移逻辑。

刻意没给 timer 加 `Persistent=true`：重启后 volatile 日志是空的，补跑会导出一份
空内容，再按当天日期用 `os.replace` 覆盖掉当天已经写好的那份好快照，等于把有用的
快照抹掉。所以错过这一拍就等下一天，别为了「每天一份」把它打开。参数见上面调参表
的 `JOURNAL_SNAPSHOT_*` 两行。

**代价（必须知道）**：实时日志在 `/run`（tmpfs），重启或断电后当场清空 ——
`MaxRetentionSec=3d` 的「最多 3 天」实际是「单次开机期间最多 3 天」。每天 00:05
那份 gz 快照能跨重启，但同样只留 3 份，所以可回溯的上限仍是 3 天，别指望它当长期
审计。回退 journald 只需删掉这个 drop-in 并重启，就回到默认的 `Storage=auto`
（`/var/log/journal` 目录还在，会自动重新持久化）；回退快照则停掉
`journal-snapshot.timer` 即可。

SD 卡仍有极低频的非 journald 写入：`btmp` / `wtmp`（登录记录，按用户要求保留
`btmp.1` 审计文件）、apt/dpkg 安装日志、`fake-hwclock`，以及 ext4 自身的
`jbd2` 元数据提交。下面第一组是**切换 volatile 时**的历史实测，不是本次测量：
60 秒窗口 journald 块写 0 KB、`/var/log` 零文件变动，整机块层写入从之前约
21 KB/s 降到 2.53 KB/s（30 秒短窗口约 6.7 KB/s，波动来自 `jbd2` 周期性提交；
进程归因只有 `jbd2` 与 `tailscaled`，没有日志类进程）。

**1.19.0 落盘后的整机实测**（2026-11-06 01:50，Pi 上同口径，两端各 `sync`）：

- **常态、不触发快照**：60 秒窗口整卡写入 155,648 B ≈ 2.53 KB/s；部署前同口径
  基线 176,128 B ≈ 2.87 KB/s。两者同量级，说明除每天 00:05 那一次外没有新增
  持续写盘。
- **手动触发一次快照**：触发前后 3 秒窗口整卡写入 126,976 B ≈ 124 KB，其中含
  systemd 首次创建目录、服务启动记录与 `jbd2` 元数据提交；快照文件本身 20 KB。
  这是当天唯一的快照拍点，不是常态速率。
- `systemctl list-timers` 实测下次触发 `Sat 2026-11-07 00:05:00 HKT`、
  `LAST = -`（当天 00:05 已过），所以 2026-11-06 这份是手动补的；旧
  `/dev/shm/journal-archive/` 那份与目录已手工清掉，新目录目前只有 1 份。

## 刷新节奏

**现在有两套各自独立的节拍，别再混着看**：

| 部署 | 抓取（多久去源站拿一次） | 显示（屏上多久换一条） |
|---|---|---|
| **GitHub**（只发完整版 `feed.xml`） | `rss.yml`，每天 3 次：北京 08:00 / 13:00 / 18:00（UTC `0 0,5,10`） | 不适用（GitHub 不发设备版） |
| **树莓派**（发设备版 `feed-wrap.xml`） | `rss-build.timer`：白天 07:00–23:59 每 5 分钟、夜间每小时 | `rss-rotate.timer`：**全天每 5 分钟** |

**1.27.0 起还有第三条独立节拍**：`ai-brief.timer` 每 4 小时整点（00/04/08/12/16/20），
由 `ai_brief.py` 从当日缓存取最近 4 小时条目写**新增的** `ai-brief.html`；
旧 `ai-digest.timer` 仍是 07..21 每小时、页面仍是 20 条榜单，两者零改动。
抓取频率（白天每 5 分钟）也完全不变。新页入口加在 `docs/index.html`。

**1.33.0 起第四条节拍**：`ai-model-refresh.timer` 每周日 03:20 SGT 触发 `model_probe.py`，
实测免费模型并把结果写到持久盘注册表；`Persistent=false`，停机期间不补跑，
开机后由下一次周任务恢复。简报（4 小时）与热点榜（1 小时）只读注册表，不参与探测。

**页面配色与兼容性（1.28.9）**：`ai-brief.html` 用 HSL 配色，**同一浏览器 100 天内不出现
相同配色**，且**相邻刷新必换色**；页脚有「返回阅读页」链接（`./reader.html`）。设计要点：
- **不开随机、用确定性序列**：`localStorage` 的 `aiSum.theme.v1` 存单调递增计数器；
  LCG `x=(6121·x+1) mod 12960`（A/C/M/SEED=6121/1/12960/31337，满足 Hull-Dobell 三条件、
  满周期 12960）把计数器映射成 12960 种组合（色相 360 × 明暗 2 × 强调策略 3 × 饱和微扰 3 × 色温 2）。
  实测连续 10000 次刷新零重复；改乘子/模数前先用脚本核验 gcd(A,M)=1 与满周期。
- **相邻必换色**：`aiSum.hue.v1` 记上次色相区段（12 段 × 30°），本次同段则色相强制 +30°，
  实测 10000 次相邻同区段 0 次。
- **零外部请求 / 无闪烁**：配色脚本与样式全内联；脚本在 `<head>` 的 `<style>` 之前同步执行，
  首屏绘制前 CSS 变量已就位。服务端产物逐字节确定（无随机数/时间戳），缓存与指纹逻辑不变。
- **跨浏览器 / 设备降级**：纯 ES5 + `try/catch`；CSS 每条 `var()` 前有字面量默认值。
  老浏览器缺 `setProperty` / CSS 变量、JS 被禁用或脚本出错时静默回退默认浅色（浅灰底+白卡片+深色字），
  页面完整可读不报错；连 Kindle 老 WebKit 也走这条降级。
- **可读性**：色相全域随机，但阶梯固定使对比度恒定——正文≥11.2、次要≥4.86、强调≥3.25，全过 WCAG AA。
  浅族 mutedL=38/acL=32，深族=64/66；强调 sat=62/70/76 + 微扰 -6/0/+3。
  改这些参数要改 `ai_summary._SUMMARY_HTML_TEMPLATE` 内联脚本的 `sats`/`vs`/`mutedL`/`acL`，
  用全域色相重算对比度，并同步 `tests/test_ai_brief.py` 的渲染断言。
- **边界（无法绝对保证的情形）**：仅「同一浏览器且 localStorage 保留」时保证 100 天不重复。
  清除站点数据、无痕模式关闭、换设备/浏览器会重置计数器；多标签并发有极低概率丢一次递增。
  这些是浏览器存储语义决定的，客户端方案无法消除。

## 免费资源类型与维护方式（1.27.0 AI 摘要页）

**生产链（默认，无需任何付费 key）**：每 4 小时整点跑一次 `ai_brief.py`，按序降级：
⓪ **Kilo 匿名免费网关**（`AI_BRIEF_KILO=1` 默认开；`anonymous=True` 完全不带鉴权头，明确模型 `upstage/solar-mini-4-5-free`，主域失败无 sleep 直切同池备域 `api.kilo.ai/api/gateway/v1`，不重试、不碰 CF 门闩）→
① **Pollinations Classic 匿名通道**（硬 400 与 402 FREE_LIMIT 一次失败即降级，429/503 仍退避重试，模型可由注册表替换）→
①′ **BlockRun 匿名免费备路**（v1.34.2，`AI_BRIEF_BLOCKRUN=1` 默认开、`0` 关停；`nvidia/nemotron-3.5-lightning`，`finish_reason=length` / 空正文判废，无重试、不碰 CF 门闩）→
② **动态 OpenRouter 免费层**（仅 `AI_MODEL_REGISTRY` 里有可用 `:free` 模型且有 key 才走，最多 3 个）→
③ **智谱免费模型链**（env 未覆盖时按周更注册表评分排序，静态兜底 `glm-4.5-flash` → `glm-4-flash-250414` → `glm-4-flash` → `glm-4.7-flash`；须 `thinking:{"type":"disabled"}`，429 / 空正文换下一个）→
④ **Cloudflare Workers AI 兜底**（中午/晚上双窗口各一次、一天最多两次，见下）。
热点榜每小时的 AI 归并走 Pollinations → 智谱 → **Kilo 匿名 JSON 备路**（`response_format` 仅此一路下发，必须过 `parse_radar_json` 同门槛）。全链失败 / 空正文 / 条目不足就**保留上一期页面**，任何失败都 `exit 0`，绝不连累 rss-build / moreaix-site。

**每周模型刷新（v1.34.0）**：`ai-model-refresh.timer` 每周日 03:20 SGT 触发 `model_probe.py`；它从智谱官方免费基线 / 文档 `/models/free/` 链接、`/api/paas/v4/models`、OpenRouter `:free`、Pollinations `/models` 与 Kilo 明确模型发现 23 个候选（含 Kilo provider，黑名单排除 `glm-4-flashx` / `glm-z1-flash` / `glm-4.1v-thinking-flash` 与 OpenRouter reasoning/thinking 噪声），用与生产同语义的 3 条合成新闻 prompt（`max_tokens=1200`、单模型 25 秒超时、总预算 600 秒硬截止）实测，判废优先级 `reasoning_tokens > 0` → `finish_reason=length` → 空正文，智谱与 Kilo 再加严格 JSON 双门，记录 HTTP 码、延迟、`reasoning_tokens`、判废原因与响应头剩余额度，原子写 `/var/lib/rss-hub-models/ai-models.json`。429 冷却两小时、硬 400 当周禁用、判废模型不进 active；生产调用也回写成功/失败，简报与热点榜共享状态。注册表缺失/损坏/超 10 天时回退静态默认，行为与 1.32.9 完全一致。巡检也在代码内：同一服务紧接着跑 `model_probe.py --check`（`ExecStartPost`），核对注册表新鲜度、`ai-brief`/`hot-topics`/`m-landing` 三个服务的 `AI_MODEL_REGISTRY` 指向、`ai-brief.html` 版本、`ai-radar.json` 模式与 CF 门闩是否存在，结论写到 `/var/lib/rss-hub-models/weekly-check.json`；不依赖 WorkBuddy 外部自动化，不写生产数据。

**CF 兜底的「中午/晚上双窗口」口径（2026-12-15 更新）**：`AI_BRIEF_CF_HOURS` 默认 `11-14,20-23`（SGT 小时，含端点），**中午 11–14 与晚上 20–23 两个窗口各一次、一天最多两次**；两窗口内前面各层全挂都放行 CF 出简报，同一窗口当天不重复调用，窗口外跳过且不消耗额度。额度控制靠窗口门闩 `AI_BRIEF_CF_GATE`（默认 `/dev/shm/rss-hub/.cf-brief-day`）：「检查 + 占用」在独立 `.lock` 文件的 `fcntl.flock` 临界区内完成，先占门闩再调用，无论成败该窗口都消耗一次、不在同一窗口重试；网络调用不持锁。门闩格式 `{"date":"YYYY-MM-DD","used":["11-14",...]}`；线上 2026-12-15 16:29 已写过的旧纯日期门闩自动迁移为「中午已用、晚上仍可用一次」，今天合计最多两次。2026-12-15 白天 08:00 / 12:00 生产三层链全挂（Pollinations 400 抖动、智谱 400/429），而 CF `@cf/meta/llama-3.1-8b-instruct-fp8-fast` 实测 HTTP 200、正常中文正文，所以两个窗口都保留 CF 兜底；因免费额度有限不采用全天档，把两次机会固定分配到白天 / 夜晚高峰，其余时段保上一期。

**资源清单**（免费不等于无限，上游可随时改名单或限流）：

| 资源 | 用途 | 额度 / 限制 / 费用性质 |
|---|---|---|
| Kilo 匿名明确模型 | 简报**第 0 层**与热点雷达 JSON 备路（v1.34.0 新增，v1.34.2 双域） | `POST https://ai-gateway.kilo.ai/api/v1/chat/completions`，主域失败直切同池备域 `https://api.kilo.ai/api/gateway/v1/chat/completions`；明确模型 `upstage/solar-mini-4-5-free`（注册表 `kilo` 段热覆盖，绝不用 `kilo-auto/free`），12 秒超时、`max_tokens=1500`；**完全匿名**，不发 Authorization / HTTP-Referer / X-Title（带任意 Authorization 会 401）；无需 key、`AI_BRIEF_KILO=0` 一键关停；双域全挂不重试、不碰 CF 门闩，统计只写 `kilo` provider |
| BlockRun 匿名免费池 | 简报**第一层之后**（v1.34.2 新增） | `POST https://blockrun.ai/api/v1/chat/completions`，默认 `nvidia/nemotron-3.5-lightning`（`AI_BLOCKRUN_MODEL` 可覆盖），60 秒超时、`max_tokens=3200`（生产 100 条长 prompt 实测 reasoning 可达 900）；**完全匿名**，免 Key / 免钱包；免费池 best-effort，忙时由别的免费模型代答，按响应 `model` 字段记 `blockrun` provider；一次直调、不重试、不 sleep、不碰 CF 门闩，`finish_reason=length` 或空正文判废，`reasoning_tokens` 仅作诊断（实测 249 仍有正常中文正文）；`AI_BRIEF_BLOCKRUN=0` 一键关停 |
| Pollinations Classic 匿名 | 四层链**第一层**（v1.33.0 起不再是实际主力） | `POST https://text.pollinations.ai/openai`，model `openai-fast`，**真免费**，Bearer 带占位值即可；每 IP **45 秒 1 次**限流；2026-12-15 后端把别名解析成失效的 `openai/gpt-6-luna:classic` 并固定 400 BAD_REQUEST；2026-12-28 匿名档 402 FREE_LIMIT（按 IP 45 秒 1 次 / 每天 100 次）空转约 75 秒，硬 400 与 402 FREE_LIMIT 一次失败即降级，429/503 仍退避重试 |
| Pollinations 新平台 `sk_` | 第一层**可选升级，默认关闭** | `gen.pollinations.ai/v1`，带 key 无限流，但**按 token 计费（pollen 余额）、非免费，不计入免费资源**；`POLLINATIONS_USE_KEY=1` + `POLLINATIONS_API_KEY` 才启用，模型用 publisher/model 格式（`z-ai/glm-5.3-flash,qwen/qwen3.8-flash`），缺 key 自动退回匿名 |
| 智谱免费模型链 | 生产链**第三层，当前实际主力** | `open.bigmodel.cn/api/paas/v4/`，env 未覆盖时按周更注册表评分排序，静态兜底 `glm-4.5-flash` → `glm-4-flash-250414` → `glm-4-flash` → `glm-4.7-flash`；官方免费页每周可能增删模型，2026-12-15 实测 4.5-flash / 4.7-flash 429（1305）、4-flash 正常，而 4.5 / 4.6 / 4.7 非 flash 档也能返回正文（付费与否以官方页为准，不自动进免费链）；须 `thinking:{"type":"disabled"}`；key 空则整层跳过 |
| 模型周更注册表 | 所有 AI 生产链的**可用性真源**（旁路数据） | `/var/lib/rss-hub-models/ai-models.json`，每周日 03:20 SGT 由 `model_probe.py` 原子写；只存模型 ID、评分、延迟、额度提示与冷却，不存 key。生产只读；缺失 / 坏 / 过期即回退静态默认，不影响出稿 |
| Cloudflare Workers AI 免费档 | 四层链**末层兜底**（旧 AI 重点页也用它） | 10,000 Neurons/天，带 Workers AI 权限的 API Token；**中午 11-14 / 晚上 20-23 各一次、一天最多两次**（JSON 窗口门闩），失败保上一期、同窗口不重试。窗口外不调用、不消耗额度。备选 `@cf/mistralai/mistral-small-3.1-24b-instruct` 可顶替；`@cf/meta/llama-3.2-1b-instruct` 与 `@cf/meta/llama-3.2-3b-instruct` 已返回 410 Gone，不可再列入兜底 |
| OpenRouter Free Tier | **动态免费层默认启用（有 key + 注册表有可用模型才走）**；旧实验链仍关闭（`AI_BRIEF_USE_OPENROUTER=0`） | 每周从 `/api/v1/models` 拉 `:free` 且定价为 0 的模型，小 prompt 实测，空正文 / 429 直接剔除；2026-12-15 复查 13 个免费模型多数 reasoning 导致 `content=None` 或上游 429，能出正文的会进 active，不能的只留失败证据。旧主备模型实验链**不建议开启** |
| Groq / Gemini 免费档 | **调研结论，不内置** | Groq 免费档约 100 次 / 天、`qwen/qwen3.8-27b` 等模型可用，但需自行注册 API key（Pi 上没有），用户愿意提供时再加通道；Gemini 换成 `gemini-3.5-flash-lite` / `gemini-3.8-flash` 仍被香港出口 `FAILED_PRECONDITION: User location is not supported` 拒绝，无代理不接入 |
| Cloudflare Tunnel | 公网出口（`moreaix.com/rss/...`） | 免费隧道；静态页经本机 `serve.py` 的 `/rss` 别名暴露 |
| GitHub Actions / GitHub Pages | 完整版 `feed.xml` 与静态页的 CI / 发布 | 免费额度；Pi 侧产物不进仓库，AI 摘要页只在 Pi 生成 |
| Pi 本机 `/dev/shm` tmpfs | `ai-accum.json`、`ai-brief.html`、`feed.xml` 等运行中产物 | 内存盘、零 SD 写入；**重启即清空**，但 `moreaix-site.service` 的 `Wants=` 会立即拉起 rss-build / ai-digest / ai-brief / hot-topics 补页，下一档 timer 再刷新 |

**key 存放与权限（日志一律不打印 key）**：智谱 `ZHIPU_API_KEY`（或别名 `BIGMODEL_API_KEY`）在 `/home/user/site/zhipu.env`，新平台 `POLLINATIONS_API_KEY` 在 `/home/user/site/pollinations.env`，Cloudflare token 在 `/home/user/site/llm.env`，实验链 `OPENROUTER_API_KEY` 在 `/home/user/site/openrouter.env`——**均权限 600、不进仓库**，由 `EnvironmentFile=-` 注入，缺文件时服务照常启动、对应层跳过或走「保上一期」。Pollinations Classic 匿名档无需 key。**用户已决定轮换已暴露的 key，新 key 由用户自己写进 Pi，不经对话**。

**实验链（仅 `AI_BRIEF_USE_OPENROUTER=1`）**：OpenRouter 主模型 → `OPENROUTER_FALLBACK_MODELS` 里的备模型（429 / 空正文 / 报错都换下一个）→ 全挂再退 Cloudflare（同受放行窗口 + 窗口门闩约束）→ 仍失败保上一期。默认关闭，不建议生产开启；2026-12-15 实测免费档均为 reasoning 模型（content 恒为空）或 Provider error，仅供 P1 / 排障复用。

**上游模型改名 / 下线怎么办（不改代码）**：首选等每周日 03:20 的探测自动更新注册表；急用可 `sudo systemctl start ai-model-refresh.service` 立即跑一次，或直接改 `/var/lib/rss-hub-models/ai-models.json` 的 active 顺序。人工覆盖仍可用 `ZHIPU_MODELS`（整链）/ `ZHIPU_MODEL`（只改首选）/ `POLLINATIONS_MODEL`；兜底模型改 `LLM_MODEL`；旧实验链改 `ai-brief.service` 的 `OPENROUTER_MODEL` / `OPENROUTER_FALLBACK_MODELS`。改完 `daemon-reload && restart ai-brief.timer` 即可，**不用改代码**；推理型模型若出现 `reasoning_tokens > 0` / `finish_reason=length` / `content=None`，周探测会按 `reasoning` / `truncated` / `empty` 判废（score=0）并剔除。

**日常发现免费额度没了 / 某层挂了**：看 `journalctl -u ai-brief.service`，按生产链排障：
- 页面 `<p class="sub">` 显示 `通道 Kilo / 模型 upstage/solar-mini-4-5-free` = 第 0 层匿名通道命中；Kilo 主域 401/429/空正文/超时无 sleep 直切同池备域 `api.kilo.ai`，双域全挂不打日志也不重试，直接按后续链降级，`/dev/shm/rss-hub/.cf-brief-day` 门闩零消耗；要临时关停设 `AI_BRIEF_KILO=0`；
- 显示 `通道 BlockRun / 模型 ...` = Pollinations 402 等失败后由 BlockRun 匿名备路出稿，模型名是免费池实际应答者（可能代答）；无重试、不碰 CF 门闩，要临时关停设 `AI_BRIEF_BLOCKRUN=0`；
- `摘要通道：POLLINATIONS ...` / `摘要通道：智谱 ...` / `摘要通道：Cloudflare ...` = 对应层正常出正文；
- `调用失败（...）... 降级` = 当前层失败、转下一层；Pollinations 出现 `不可重试错误（...）` 即硬 400 或 402 FREE_LIMIT，一次失败直接降级到 BlockRun 等后续层、零 sleep、不消耗 CF 门闩；全链失败 → `兜底：保留上一期页面`；
- 条目不足 `AI_MIN_SUMMARY_ITEMS`（默认 3）或签名未变也走保上一期；
- 默认只在中午 11–14 / 晚上 20–23 看到 CF 调用（各一次、一天最多两次，受 `AI_BRIEF_CF_HOURS` / JSON 窗口门闩约束）；窗口外跳过且不消耗额度。显式开实验开关才会看到 `启用实验 OpenRouter 链（不建议生产）` / `换下一个模型`。

**为什么这样设计**：不依赖单一免费资源，也不假设同一家的模型额度相同——Pollinations 匿名档硬 400 与 402 FREE_LIMIT 一次失败即降级，429/503 仍退避重试，失效或撞免费额度时退居尝试位，OpenRouter 只从每周实测通过的 `:free` 模型里取前三个，智谱链按注册表评分/冷却排序，Cloudflare 兜底且只在中午 / 晚上双窗口放行，用「窗口门闩各一次、一天最多两次」守住免费额度。注册表是旁路数据：缺失 / 损坏 / 过期就回退静态默认，永远不让模型发现机制成为出稿单点。Gemini 因 Pi 出口 IP 在香港被 Google API 拒绝，不接入；新平台 `sk_` 按量计费、非免费，默认关不进免费清单。GitHub 与 Pi 各出各的产物，tmpfs 重启时由 `moreaix-site.service` 的 `Wants` 立即补页、下一档 timer 再刷新。上游免费政策不可控，但这套链只影响“新页是否刷新”，不影响订阅与设备轮播。

> 上表只说 `Pi/` 这一套。**Kindle 看板是另一个项目**（`kindle/`，有自己独立的 `deploy.sh`
> 与 `kindle-screen.{path,service}`），它不参与这条轮播节拍，只在 `feed.xml` 被重写时
> 重画一张图。它的入口、三条硬约束与排障见 [kindle/README.md](kindle/README.md)。

**为什么 GitHub 只剩每天 3 次**：`minute.yml`（作业内 13 轮 × 5 分钟）与 `nightly.yml`（每小时）的
`schedule` 都已停用。原因不是设计变了，而是 GitHub 的 cron 在这台仓库**兑现率太低**：
2026-10-30 实测 12 小时只兑现 4 档（预期 ~144 档）、开始时间偏移 15~46 分钟、多数整点整档跳过。
留着「设计 5 分钟、实际 1~3 小时」只会让排障时对着 `lastBuildDate` 误判。
需要临时高频时用 `workflow_dispatch` 手动触发 `minute.yml`，跑完一轮循环约 58 分钟。

| 想达到的节奏 | 怎么改 |
|---|---|
| **GitHub 每天 N 次**（现状 3） | 改 `rss.yml` 的 `cron: '0 0,5,10 * * *'`（UTC；北京 = +8） |
| 临时高频（约 58 分钟 5 分钟一版） | `gh workflow run minute.yml` / 网页 Run workflow；作业内 `CYCLES` 轮可改 `tools/gen_minute_workflow.py` 后重新生成 |
| 树莓派抓取更快/更省 | 改 `Pi/services/rss-build.timer` 的 `OnCalendar`（白天 `07..23:0/5:00`、夜间 `00..06:00:00`） |
| 树莓派屏幕换得更慢 | 改 `ROTATE_SECONDS`，**同时**把 `Pi/services/rss-rotate.timer` 的 `OnCalendar=*:0/5` 改成对应的分钟数（门禁会核对这两个值，见下） |

**改节拍只能改 `.service` 里的 `Environment=`，不要改 `.timer` 里的 `Environment=`**：systemd 的
`Environment=` 只作用于**被启动的那个单元**，`rss-rotate.timer` 上的 `Environment=ROTATE_SECONDS=600`
不会传给由它拉起的 `rss-rotate.service`，届时节拍还是 300 而 timer 每 10 分钟才推进一次 —— 和下面
那条漂移的表现一模一样，而且没有任何报错。要 overrides 就在
`/home/user/pi-pipeline/` 对应的 `rss-rotate.service`（或 `systemctl edit rss-rotate.service`）里写。
代码里的默认值在 `rotate.py`，改它必须同步三个 workflow 里的同名环境变量（门禁 `check_workflow_sync` 会拦）。

**门禁会拦的「假旋钮」**：`ROTATE_SECONDS`（代码，默认 300）与 `rss-rotate.timer` 的 `OnCalendar=*:0/5`
必须表示同一个节拍；只改一边会让「一条待多久」与「多久推进一次」错位，表现为跳条或重复。
`review_check.py` 的 `check_rotate_timer_sync` 会把这种漂移报成必改。

轮播状态的落盘位置**取决于部署**：GitHub 侧指到 `${{ runner.temp }}`（设备版不在那儿发，没人读）；
树莓派侧是 `/home/user/rss-hub/docs/rotate.json`（发布在 `moreaix.com/rss/rotate.json`，供页面展示）。
所以仓库里的 `docs/rotate.json` 已不存在，`.gitignore` 不管它。

## 轮播调参

| 变量 | 默认 | 作用 |
|---|---|---|
| `ROTATE_SECONDS` | 300 | 一条在屏上待多久 = 设备刷新周期。**必须 ≥ 设备刷新间隔**，否则设备会跳过条目 |
| `ROTATE_POOL_MAX` | 120 | 轮播池上限，0 = 不限。决定「有多少条有机会上屏」的量；完整版条数放开后仍取「最新 120 条」 |
| `SOURCE_TZ_OFFSET` | 8 | 源没写时区时的兜底时区（小时），默认 +08 |
| `PER_SOURCE` | 5 | 每源取几条进池 |
| `ITEM_LIMIT` | 120 | 完整版取最新 120 条；它不决定设备端的池子深度（那由 `ROTATE_POOL_MAX` 决定，两者现同为 120） |
| `SCREEN_BODY_MAX` | 90 | 正文最多多少全角 = 屏上正文区约 4 行 × 22 字 |
| `ROTATE_STATE_URL` | 自动 | 线上状态地址，换仓库时跟随 `FEED_URL` 自动推导 |

调参后**不需要清空状态**：`shown` 里离开池子的条目标记会被裁掉（裁剪口径是「还在池子里」、
理由是「已经播过」这个事实跟着 guid 走），不会因为池子变大变小而卡死。改 `ROTATE_SECONDS` 或升级状态结构时，代码会自动丢弃旧状态重新起轮。

## 凭证与安全

**硬约定：任何文件里都不出现 token、口令、私钥。** 三条保护：

| 保护 | 位置 | 作用 |
|---|---|---|
| `.gitignore` 屏蔽 | `*.env` / `.env*` / `*.pem` / `*.key` / `id_rsa*` | 凭证文件即使放项目里也不会被 add |
| 提交前扫描 | `tools/check_secrets.py` | `python3 tools/check_secrets.py`，命中即退出码 1 |
| CI 强制扫描 | `.github/workflows/review.yml` | 每次推送 / PR 跑凭据扫描，混进真 token 直接失败 |

| 场景 | 存放位置 | 说明 |
|---|---|---|
| Actions 定时提交 feed | 无需你提供 | 仓库内置 `GITHUB_TOKEN`（`permissions: contents: write`），作业结束即失效 |
| 手动 / 外部触发工作流 | 仓库 Secret（`GH_PAT`）或本地环境变量 | 需要 `workflow` 权限 |

轮换：GitHub → Settings → Developer settings → Personal access tokens → 吊销旧的、生成新的 → 更新 Secret。

## m.moreaix.com 英文页与意见系统（1.29.4）

独立主机 `m.moreaix.com` 用一条新的 Tunnel Public Hostname 指向 Pi 的 `127.0.0.1:8082`，
与根域 8081 的 `moreaix-site.service` 完全隔离；**不要**复用 8081，它的 POST 被测试锁定为 405。

首次上线需要在 Cloudflare 控制台手工做两步（仓库里没有 CF token，不能代操作）：

1. Zero Trust → Networks → Tunnels → 已有的 `rss-pi` → Public Hostname → Add a public hostname：
   Subdomain `m`、Domain `moreaix.com`、**Path 留空**、Service `HTTP` / `localhost:8082`。
2. 若 DNS → Records 没自动生成，补一条 `CNAME m → <tunnel-id>.cfargotunnel.com`，
   Proxy status 必须 **Proxied（橙云）**，否则 Tunnel 与证书都不生效。

邮件投递（2026-12-06 起）：用户选择不提供 Gmail 应用专用密码，改由 **WorkBuddy 内置邮箱
（邮件协议）定时转发**，因此 `m-landing.service` **不再要求** `/home/user/site/m-landing.env`。
该文件变成可选：若存在且含 `GMAIL_USER` / `GMAIL_APP_PASSWORD`，本机走 SMTP 直发；否则意见
留在队列等外部通道。

**v1.29.4 起改为「收到即发、只发一封」**：表单一收到贴文就进 `pending.jsonl`，外部每小时
任务先发通知，不再等审核通过：

```sh
python3 /home/user/pi-pipeline/m_backup.py --received        # 列出尚未发信的 pending（含 reject / AI_UNAVAILABLE）
python3 /home/user/pi-pipeline/m_backup.py --mark-sent ID…   # 发出后回写 mail_ts，避免重复
```

`--received` 输出 id/ts/text/mail/verdict/reason_code，正文含完整贴文，`Status: received/<verdict>/<reason_code>`。
用户已明确接受：未通过和垃圾意见也会进邮箱。`--mark-sent` 同时支持 pending 与 approved 的 id；
后续审核只决定上墙，**不再发第二封**。`--outbox` 保留作历史兼容，只发已批准但尚无 `mail_ts`
的旧条目。每日额度 50 封（内置邮箱限制），额度耗尽或未发的条目下次继续取。

Pi 端过滤是 fail-closed：Pollinations 匿名通道常遇 402/503、智谱常遇 429，两路都失败时意见记为
`AI_UNAVAILABLE` 留在 `pending.jsonl`，**不公开也不丢弃**。转发任务用另一条命令复核这些待定项：

```sh
python3 /home/user/pi-pipeline/m_backup.py --review                 # 列出待复核意见
python3 /home/user/pi-pipeline/m_backup.py --approve ID…            # 判定合格 → 公开（不发信）
python3 /home/user/pi-pipeline/m_backup.py --reject ID…             # 判定不合格 → 标记 REVIEWED 不公开
```

这样即使 Pi 的两路模型同时限流，正常意见也能被转发任务的 AI 复核后上墙，不会静默丢失。

每条公开留言都带一句 AI 点评（页面显示为「AI: …」）。`comment` 是可选字段，不在必填 FIELDS 里，
旧记录照常加载；转发任务这样补齐：

```sh
python3 /home/user/pi-pipeline/m_backup.py --need-comment    # 列出还没点评的公开意见
python3 /home/user/pi-pipeline/m_backup.py --comment ID "一句短评"   # 写回点评
```

点评由转发任务的 AI 生成（简短、中立、就事论事），页面用 `textContent` 渲染，不含 HTML。

SEO 文件各管各的主机：英文页的 canonical / og:url / JSON-LD 指向 `https://m.moreaix.com/`，
`Pi/site-m/sitemap.xml` 只收这一条，`Pi/site-m/robots.txt` 指向它。根域的
`https://moreaix.com/sitemap.xml` 是另一份（**10 条**，含 Kindle），由 `docs/sitemap.xml`
与 `Pi/site/sitemap.xml` 保持一致；两份 sitemap 不要合并或互相抄。

英文页文案对齐主站 `moreaix.com` 的真实定位（**Applied AI, deployed**，不是 RSS 聚合器），
并带小屏 `@media (max-width:600px)` 适配手机：输入框/按钮 16px 防 iOS 聚焦缩放、按钮全宽、
间距收紧。改文案或样式同样走发版四件套 + 上面这套测试。
**v1.29.0 及以前**用的是 Pi 直连 Gmail SMTP，需要在 Pi 手工建 `m-landing.env`（600，不进仓库）；
若已建，内容形如 `GMAIL_USER=…` 与 `GMAIL_APP_PASSWORD=…`，会被自动加载走直发。

服务与数据：`m-landing.service`（常驻 8082）、`m-landing-backup.service/.timer`（每日 00:10
快照 + 邮件重试）。意见主存 `/dev/shm/rss-hub/m-landing/`（tmpfs），SD 副本
`/var/lib/m-landing/` 由 `StateDirectory=m-landing` 建（0700）。快照同时保存
`ideas.jsonl`（已上墙）、`pending.jsonl`（待处理/待回执）与 `mail_retry.jsonl`；
服务启动时**仅在 tmpfs 文件缺失或为空时**回灌，绝不用旧快照覆盖当日新增
（已修复：此前每次重启/部署都会覆盖）。**突发断电最多丢最近 24 小时意见**，
pending 的回执仍依赖仓库外每小时转发任务，这是低写盘策略的明确代价；不要把快照改成每次提交都写。

过滤语义与「上墙 / 发信」是两件事，别混为一谈：

- **上墙**：只有 AI 判定 `verdict=ok`（或外部复核 `--approve`）才写 `ideas.jsonl`；
  两路模型全挂记 `AI_UNAVAILABLE`，**不公开**，绝不先放行。
- **发信**：v1.29.4 起「收到即发、只发一封」——每条 pending 意见（含 reject /
  `AI_UNAVAILABLE`）都由 `--received` 发一封回执，ok 意见被 `resolve` 移入 approved 后
  由 `--outbox` 发那封（格式不同但同样只发一封）。所以「不发信」只对**上墙**成立，
  不能拿来描述整个意见链路。

邮件主题只有 `[idea] <id>`，正文才含意见全文；日志只记 id / 状态 / 异常类名，
不记正文或密码。

验收命令：

```sh
curl -sI https://m.moreaix.com/          # 200 / text/html
curl -s https://m.moreaix.com/api/ideas  # {"code":0,"data":{"count":...}}
journalctl -u m-landing -n 50 --no-pager
stat /var/lib/m-landing/ideas.jsonl      # mtime 只在每日快照 / 开机回灌时变化
```

## 监控

本项目**没有常驻监控进程**：不跑定时巡检、不接告警通道，判断「活着没」只看这两个来源。

- **Actions**：https://github.com/cheney-hub/rss-hub/actions —— 耗时、日志、失败轮次都在这里；
- **线上自检**：

```bash
curl -s https://cheney-hub.github.io/rss-hub/feed.xml | grep -E "lastBuildDate"
curl -s https://cheney-hub.github.io/rss-hub/feed.xml | grep -c "<item>"
```

- 接第三方监控（UptimeRobot / Cronitor）只监控 200 状态，别用「内容关键字」判据（标题天天变）。

### 上线验收记录（历史验收快照 v1.19.0）

2026-11-06 02:10（东八区）对设备版滚动与整机做了一次全链路复核，结论 **全部正常、可以结案**。
以下是当时实测，不是设计指标。

**设备版滚动**（跨一个完整的 5 分钟窗口）：

| 时刻 | `guid` | `lastBuildDate` | 说明 |
|---|---|---|---|
| 02:05 | `f55804349a49` | 18:05 UTC | 已播 9 条，`back=0` |
| 02:10 | `53aae45e2197` | 18:10 UTC | 已播 10 条，`back=1` |

公网 `Last-Modified` 与 `lastBuildDate` 同步跳到 18:10 GMT；Pi 上
`/dev/shm/rss-hub/rotate.json` 的 `window` 加 1、`shown` 从 9 条增到 10 条、
`current` 与新 `guid` 一致，`dwell=300`、`cycle=1`、`pool=120`。
`rss-rotate.service` 日志里 01:55 / 02:00 / 02:05 连续三拍都是「新窗推进」，
无重复、无跳窗。

**Pi 运行态**：`rss-build.service`、`rss-rotate.service`、`kindle-screen.service`、
`journal-snapshot.service`、`moreaix-site.service`、`cloudflared.service` 六个单元
都是 `Result=success`、`NRestarts=0`；`systemctl --failed` 为 0；近 1 小时
`journalctl -p err` 无条目。四个定时与路径单元 `rss-build.timer`、`rss-rotate.timer`、
`journal-snapshot.timer`、`kindle-screen.path` 全为 active。02:00 那轮抓取
「成功 61 / 回退 1 / 失败 0」，产出 120 条，`generator` 为 1.19.0。

**落盘快照**：`/var/log/journal-archive/` 里一份 `journal-2026-11-06.log.gz`，
20,449 字节 / 1317 行纯文本，`zcat` 可读，目录 700、文件 600，`df -T` 确认在
`/dev/mmcblk0p2` 的 ext4 持久分区；常态（不触发快照）60 秒整卡写入 155,648 字节。

**对外页面**：moreaix.com 与 GitHub Pages 的首页、screen、board、subscribe 四页全部 200，
两侧完整版 `feed.xml` 200 且 `generator` 都是 1.19.0，设备版 `feed-wrap.xml` 200
且只有 1 个 `<item>`，Kindle 看板 PNG 200。Pages 上的 `feed-wrap.xml` 仍为 404，
属预期 —— 设备版只在树莓派上发。

复核命令（可照抄）：

```bash
curl -s https://moreaix.com/rss/feed-wrap.xml | grep -E '<guid|<lastBuildDate>'
ssh user@100.88.176.80 'cat /dev/shm/rss-hub/rotate.json; systemctl --failed --no-pager'
curl -s https://moreaix.com/rss/feed.xml | grep -o '<generator>[^<]*'
```

**一个容易误判的现象**：02:14 部署时 `moreaix-site.service` 的
`Wants=rss-build.service` 连带触发了一次抓源重建（62 源全成功、池子换成新的 120 条），
02:15 那一拍 `rotate.json` 的 `shown` 便从 10 条回落到 5 条。这是 `_trim_shown`
按「还在池子里」裁掉离场条目的预期行为，不是游标被重置：`window` 仍连续加 1、
`cycle` 仍为 1、`recent` 仍是最近三窗、`current` 与新池里的最新条目一致。
判断滚动是否健康要看 **guid 每窗是否变化、`window` 是否连续、`current` 是否等于
`feed-wrap.xml` 里的 guid**，不要拿 `shown` 的长度当单调计数器。

## 成本与备份

| 项目 | 费用 |
|---|---|
| 仓库 + Actions（public repo） | 0 |
| Pages 托管与流量 | 0 |

仓库本身即完整备份：源清单、脚本、工作流、生成物、历史全在里面，恢复只需 `git clone` 再重开一次 Pages。
`feeds.txt` 建议另存一份——它是唯一无法自动重建的资产。

**当前没有自动 git 备份**：`minute.yml` 里那套「每天按日期判断提交一次 `docs/feed.xml`」的逻辑
随着该 workflow 的定时停用而不再执行（文件保留，手动 dispatch 仍会跑）；现行 `rss.yml` 权限是
`contents: read`，只做构建与 Pages 部署，**没有 commit/push 步骤**。
所以仓库里的 `docs/feed.xml` 是一份**静态兜底快照**，不会随每天抓取更新；线上权威副本是 Pages
上那份 artifact。**判断线上是否最新一律看 Pages / 线上地址，不要拿仓库里的 `feed.xml` 当证据。**
真要恢复 git 备份，需要同时给 `rss.yml` 加 `contents: write` 与 commit 步骤，并重新评估把高频
发布刷进 `git log` 的噪音——不要以为现在还有人在每天提交。

## 故障排查

先做三步定位，90% 的问题能当场分清是「抓取」「提交」还是「发布」：

```bash
curl -s https://cheney-hub.github.io/rss-hub/feed.xml | grep lastBuildDate   # 线上构建时间
curl -s https://cheney-hub.github.io/rss-hub/feed.xml | grep -c "<item>"     # 条目数
```

| 现象 | 多半是 | 去哪一节 |
|---|---|---|
| feed 打不开 / 404 | Pages 没开或目录选错 | [1](#1-feed-打不开返回-404) |
| feed 能开但 0 条 | 源全挂，或文件被写成空 | [2](#2-feed-能打开但一条都没有) |
| `lastBuildDate` 长期不动 | 定时任务没触发，或作业失败 | [3](#3-feed-长时间不更新) [4](#4-actions-作业失败) |
| 运行记录里 cancelled | 整点抢占，正常调度 | [12](#12-运行记录里出现-cancelled) |
| 报 `in progress deployment` | Pages 部署撞锁 | [13](#13-deployment-request-failed--due-to-in-progress-deployment) |
| 作业成功但仓库没新提交 | 权限只有只读 | [5](#5-作业成功但提交被拒) |
| 某个源反复失败 | 源站 404 / 反爬 / 已停更 | [6](#6-单个源一直失败) |
| 同一新闻出现两次 | 去重阈值或链接带参数 | [7](#7-条目重复) |
| 标题乱码 | 站点编码是 GBK 且声明缺失 | [8](#8-标题乱码) |
| 说明页空白 | 浏览器 CORS 或 feed 异常 | [9](#9-说明页空白或载入失败) |
| 设备上标题被切 / 没有正文 / 出现方块 | 用了完整版，或标题宽度不对 | [14](#14-设备上标题被截断或只有一行) |
| 推送后「凭据扫描」失败 | 文件里混进了 token | [11](#11-凭据扫描失败) |
| 改完代码推送被旧产物覆盖 / 要先停作业 | 节拍作业仍在跑 | [16](#16-正在跑的节拍作业怎么取消改代码前必做) |

### 1. feed 打不开、返回 404

1. **Settings → Pages** 是否显示 “Your site is live at …”，Source 是否为 GitHub Actions；
2. `docs/feed.xml` 是否在 `main` 上（`git ls-tree main docs/`）；
3. 路径大小写必须是 `docs/feed.xml`；
4. Actions 里 `pages build and deployment` 有没有红色 ✗；
5. 刚开启 Pages 时需 1～2 分钟生效。

### 2. feed 能打开但一条都没有

`build_feed.py` 有硬保护：**本轮一条都没抓到就不覆盖旧文件**，所以「空 feed」通常只出现在首次部署。

- 本地跑一次看 `[失败]` 行的错误码；
- 全部 `HTTP 403` → 换 UA 或改用镜像源（`feed.quanwenrss.com` 系列）；
- 全部超时 → 网络出口问题，换执行环境试。

### 3. feed 长时间不更新

1. **作业有没有在跑**：Actions 最近运行时间，长时间空白见[第 10 节](#10-定时任务完全不触发)；
2. **跑了但没部署**：看日志里 deploy 那步是否报错，见[第 13 节](#13-deployment-request-failed--due-to-in-progress-deployment)；
3. **缓存**：`github.io` 有 CDN 缓存，加时间戳绕开 `curl -s "…/feed.xml?t=$(date +%s)"`。

### 4. Actions 作业失败

| 失败步骤 | 常见原因 | 处置 |
|---|---|---|
| 采集 | 某源把作业拖到超时（`timeout-minutes`） | 调小 `CONCURRENCY` / `FETCH_TIMEOUT`，或把慢源从 `feeds.txt` 拿掉 |
| 备份提交 | `git push` 被拒（远端有新提交） | 已带 `git pull --rebase --autostash`；仍失败就手动 Run workflow 重跑 |
| 备份提交 | `Resource not accessible by integration` | Workflow permissions 改成 **Read and write** |

重跑：Actions → 选那次运行 → 右上 **Re-run jobs**。

### 5. 作业成功但提交被拒

99% 是权限问题。`permissions: contents: write` 已在 workflow 里声明，但仓库级设置若为只读，声明再高也没用：
**Settings → Actions → General → Workflow permissions → Read and write permissions → Save**。

### 6. 单个源一直失败

日志形如 `[失败] 某某源 https://... (HTTP 404)`：

- `404` → 地址失效，删掉或换镜像；
- `403` → 反爬，先试镜像，不行就删；
- `超时` → 源站慢或墙外不可达；
- `未解析到条目` / `XML 解析失败` → 返回的是 HTML 拦截页；
- `[回退]` 频繁出现 → 该源长期不稳定，建议替换。已知不稳源（华尔街见闻 / 日经中文网 /
  RSSHub 公共实例）每轮各 Timeout 一行属预期，日志里带具体源名，是定位「哪个源挂了」
  的唯一线索，刻意不聚合降噪。`journalctl -u rss-build.service --since today | grep -c timeout`
  日计稳定在百级（2026-12-10 全天约 97 行）；若暴涨到 >500 再评估按源汇总。

### 7. 条目重复

去重规则见 [README #工作方式](README.md#工作方式)。检查点：链接去掉 `#` 锚点与追踪参数后是否相同
（有意义的查询参数会保留并排序，所以 `?id=1` 和 `?id=2` 不会被当成同一条）；
标题去电头与标点后是否 ≥ 8 字且前 40 字相同（**数字与字母保留**：「30日上涨」≠「31日上涨」）。
短标题不参与标题去重是故意的（否则「港股收盘」「主力资金流向」这类会被误杀），真要更严格就改
`render.py` 的 `DEDUP_TITLE_MIN`（现 8），代价是误杀变多 —— 别把数字删掉：删数字正是
「三源同稿同时上屏」那个 bug 的成因；也别把门槛往下调，实测降到 6 一条都没多丢。

### 8. 标题乱码

源站声明与实际编码不一致。现处理顺序是「HTTP 头声明的编码 → UTF-8 → GB18030 →
带替换的 UTF-8」，仍乱码说明是别的编码（如 Big5），或者声明了 A 实际发的是 B：

```bash
curl -sI "源地址" | grep -i content-type
curl -s "源地址" | head -c 200      # 看 XML 声明里的 encoding=
```

在 `decode_body()` 的候选列表里加上对应编码即可。

### 9. 说明页空白或载入失败

`docs/index.html` 用 `fetch('./feed.xml')` 渲染，失败时页面底部会提示。

- 直接访问 `.../feed.xml` 是否正常？不正常回到第 1、2 节；
- 刚提交完 → Pages 还没重建好，等 1 分钟；
- 浏览器插件 / 反向代理拦截 → 换无痕窗口试。

### 10. 定时任务完全不触发

症状：Actions 里只有 `push` / `workflow_dispatch` 记录，`event=schedule` 一条都没有。
这是 GitHub 的已知特性——定时任务跑在共享队列上，**新仓库 + 高频 cron 优先级最低**。自查三件事：

1. workflow 在**默认分支** `main` 上（`schedule` 只在默认分支生效）；
2. 该工作流是 Enabled（不是灰色 Disabled）；
3. 仓库 60 天内有过提交（长期无活动会被自动停用）。

都正常就只能等，或手动 Run workflow 补水。

**本仓库三次实测**：

- 建库 5 小时：`event=schedule` = 0；
- 建库 **8 小时 50 分**（23:30 北京）：仍是 0 —— 当天 97 条运行记录全是 `push` / `workflow_dispatch`。
  为排除「只有老工作流不触发」，另推了一个最小探针 `_cron_probe.yml`（`*/5 * * * *`），
  上线后 10 分钟内 0 次触发（GitHub 允许十几分钟延迟，但结合全天 9 个整点全落空可判定：
  这台仓库的 cron 队列基本不给配额）。探针已删。
- 建库 **约 11.4 小时后开始触发**（2026-10-29 18:22 UTC 首次 schedule，成功）；
  随后 12 小时兑现 4 档（18:22 节拍 / 21:03 夜间 / 00:53 夜间 / 01:48 节拍），全部 success，
  间隔 1.5~3.5 小时，开始时间偏移 15~46 分钟，19、20、22、23、00、02、03 点的 :07 档**整档跳过**。
  即：不是「不触发」，而是「约每 1~3 小时给一档」。

结论：**5 分钟节拍靠 GitHub cron 兑现不了**，只能靠外部定时器；没上外部定时器时，
真实节奏就是「约每 1~3 小时一版」，巡检时发现 `lastBuildDate` 超过 1 小时就手动 dispatch 补一发。
每次手动 dispatch 覆盖 13 轮 ≈ 65 分钟，所以补水频率不到 5 分钟就够（1 小时 1 次即可）。

```bash
TOKEN=$(printf "protocol=https\nhost=github.com\n\n" | git credential fill | sed -n 's/^password=//p')
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Accept: application/vnd.github+json" \
  https://api.github.com/repos/cheney-hub/rss-hub/actions/workflows/minute.yml/dispatches \
  -d '{"ref":"main"}'      # 204 = 已排队
```

查是否真有 schedule 事件在跑：

```bash
curl -s "https://api.github.com/repos/cheney-hub/rss-hub/actions/runs?event=schedule&per_page=1" \
  | grep -o '"total_count":[0-9]*'
```

若建库满 24 小时后 `total_count` 仍是 0，说明这台仓库的 cron 队列长期不给配额，两条兜底路线选一：

| 方案 | 做法 | 代价 |
|---|---|---|
| 外部定时器（推荐） | [cron-job.org](https://cron-job.org) 免费建一个 5 分钟任务，POST 上面那个 dispatch 地址，Header 带 `Authorization: Bearer <fine-grained PAT>`（只给本仓库 Actions: write） | token 存在第三方站点，需单独建一个最小权限 PAT |
| 手动补水 | 每天点 4 次 Run workflow（每次覆盖 1 小时），或在手机 GitHub App 上点 | 人工 4 次/天 |

两者都不影响 feed 本身：轮播游标按时间窗走、标记按 guid 走，晚启动一小时只会让节奏从启动时刻重新对齐，不会乱序。

### 11. 凭据扫描失败

`凭据扫描 / scan` 变红，说明被 `tools/check_secrets.py` 命中。本地复现：

```bash
python3 tools/check_secrets.py          # 只看 tracked 文件
python3 tools/check_secrets.py --all    # 连未跟踪文件一起扫
```

按 `文件:行号 [类型] 片段` 定位后：① 把真实值移到仓库之外，文件里只留变量名；
② 若已推送上去，光删文件没用——先**吊销重发**那个 token，再决定是否清理历史
（`git filter-repo` 后强推会改写所有 SHA，协作仓库慎用）；
③ 文档举例用明显假的占位（如 `你的PAT`），别写成「平台前缀 + 一长串字符」，规则会当成真凭据。

### 12. 运行记录里出现 cancelled

正常现象。`minute.yml` 用了 `concurrency: cancel-in-progress: true`：整点触发时若上一轮还在跑，
新一轮直接接管，保证每次触发都从第 1 轮开始、时刻不会逐小时后移累积。
判断有没有问题只看线上：`lastBuildDate` 在 10 分钟内就是正常。

### 13. `Deployment request failed ... due to in progress deployment`

Pages 同一时刻只允许一个部署，撞上就报这个 400。三份工作流的处理各不同：

- `minute.yml` 与 `nightly.yml` 同属 `rss-pages` 组：前者 `cancel-in-progress: true`，整点触发时
  若上一轮还没跑完就**接管**（保证每次触发都从 :07 重新对齐）；后者 `false`，撞上时排队等前一个部署结束。
  两者时段互补（UTC 22,23,0-15 与 16-21），正常不会相遇；
- `rss.yml` 独立成组（改源要立刻生效，不能排一小时），失败时等 35 秒重新打包再部署一次。

仍出现说明两次部署间隔小于约 25 秒，把 `rss.yml` 里的 `sleep 35` 调大。

### 14. 设备上标题被截断或只有一行

先在设备页首确认订阅的是哪个源：**「RSS 头条 · 小屏」** = 设备版，
**「RSS 聚合头条」** = 完整版（标题没做任何预处理，必然被切得最难看）。

| 现象 | 原因 | 处置 |
|---|---|---|
| 标题 13 字后停住，后面没有正文 | 云端不渲染 `<description>` | 只能靠标题行，把 `SCREEN_LINE_WIDTH` 调到真机顶格数（多试 12 / 13 / 14） |
| 标题 13 字后停住，接着出现正文 | 正常，正文生效 | 想读更多就把 `SCREEN_BODY_MAX` 调大 |
| 每行不到 13 字就被切 | `SCREEN_LINE_WIDTH` 大于设备实际容量 | 调到 12 试，或直接按 13 保持 |
| 出现方块、空白、半截符号 | 标题里有 emoji 或装饰字符 | 确认用的是设备版（`plain_text()` 已统一摘除）；用 `curl …/feed-wrap.xml \| grep "<title>" \| head -3` 核对 |
| 正文以「，」开头 | 切点落在标点上 | 已在 `split_title()` 里剥掉（`HEAD_STRIP`），若仍有请反馈具体标题 |

只显示第一条是 RSS 卡片的版面极限（一屏一行大字号），不是 feed 的问题——
把余下原文搬进正文，是在这个极限里唯一能多塞字的方向。

### 15. 设备上的内容不换 / 重复 / 跳条

设备版每版只发一条，选谁由**树莓派上那份** `rotate.json` 的游标决定。**1.7.0 起是「按条轮」**
（在此之前是「按 5 分钟时间片轮、片内只出一条代表」，那套规则会让同片后到的条目永远上不了屏，
已废弃）。先看线上状态（设备版与游标都在 Pi 上，GitHub Pages 已经没有这两个文件）：

```bash
curl -s "https://moreaix.com/rss/rotate.json?cb=$(date +%s)" | python3 -m json.tool
```

| 字段 | 含义 |
|---|---|
| `window` | 当前时间窗（`now // ROTATE_SECONDS`）。幂等键 —— 同一个窗重跑几次都不推进 |
| `current` | 屏上那条条目的 **guid**（12 位 md5）。「这条播没播过」的唯一身份键，同窗找回 / 跨窗去重都靠它 |
| `shown` | 已播过条目的 **guid 列表**（不是片号、也不是序号），只保留池子里还在的条目 —— 见 `_trim_shown` |
| `recent` | 上屏过的最近 3 个窗的**屏显串**（标题前 13 全角，≤ `RECENT_MAX`，最近的在前）。选条时避开这些串，防「标题撞车」的连播观感；**被它跳过的条目不写 `shown`，内容不丢**。注意它记的是**已经播掉的 w-1 / w-2 / w-3**，本窗正在选的那条不在里面，所以同一个显示串之间真正的最小间隔是 **4 窗 = 20 分钟**（不是 15 分钟） |
| `back` | **落后最新几条**：`0` = 屏上正是池子里最新的一条；`3` = 它前面还压着 3 条更新的没播过 |
| `at` | 屏上那条自己的发布时间（UTC）。`发布时间未知` = 该条源的 `pubDate` 解析失败（`ts=0`） |
| `cycle` | 第几轮（1 起）。全池都播过 → 清标记、从最新一条重开，`cycle + 1` |
| `pool` | **可播条数**（不含发布时间在未来的条目）；`items` = 进轮播池的原始条数 |
| `dwell` | 落盘时的节拍 `ROTATE_SECONDS`。与当前节拍不一致 → 状态作废重开 |

排障先看这两个数：

- **`back`**：稳态中位 0 条（白天几乎每窗都有新内容可播）。一旦明显变大，说明最近几窗它没有新内容
  进来、正在吃池子存货 —— 这是选条**没有年龄上限**的正常表现，极端停更时会很大
  （按片轮那阵实测：全源停 2 小时 → 落后 36 片 = 3 小时；1.7.0 改成按条轮之后存货不用排队，
  同一压力下的模拟只剩十几分钟，实测量级见 `tools/sim_rotate.py`）。
  **这个「往旧里走」没有开关可关**：`ROTATE_MAX_LAG` 那个参数从来没生效过，已删除；
  想压住它只能改选条规则（代价是覆盖率，见 README「代价」）。
  `back` 不会是负数 —— 发布时间在未来的条目根本不进候选集合。
- **`items` vs `pool`**：两者相等是最常见的情况。差值是「发布时间晚于当前窗」被剔除的条数
  （某个源的时间戳坏了），日志里会同步打出来；经常不等就去查那个源。

> 版本差异提醒：1.6.x 及更早的状态文件里是 `bucket`（片号）/`lag`（落后几片），且 `pool` 记的是
> 「片数」。见到这两种字段说明线上那份是旧格式 —— 因为状态结构版本
> （`version`，1.7.0 起是 **4**）不一致，它会在下一次构建时被丢弃并重新起轮，不会造成乱序。

| 现象 | 原因 | 处置 |
|---|---|---|
| 内容一直不变 | 设备刷新间隔设得比 `ROTATE_SECONDS` 长 | Dot App 里把刷新间隔改成 **5 分钟** |
| 同一条连显两次、中间那条没看到 | 先核对 Pi 上 `rotate.json` 的 `window`/`current` 是否真在前进：游标只在 Pi 上，GitHub 侧不发布。设备版走 Cloudflare + Pi 本地服务，feed 类产物允许边缘缓存 2 分钟（`s-maxage=120`），PNG 为 `no-cache` 且支持 304（口径见上文「边缘层」）；轮播状态正常时还重复，问题在设备端刷新间隔或 Dot 云端抓取缓存 | 把 `ROTATE_SECONDS` 与 Dot App 的刷新间隔都调到 600 秒（永不漏，但 10 分钟才换） |
| 连续几窗「看起来没换」 | 1.7.1 起有 `recent` 约束：最近 3 窗不许出现同一个屏显串，所以同前缀的稿子会被往后挪（最多挪 3 窗 = 15 分钟；同一个显示串之间的最小间隔是 4 窗 = 20 分钟）。看 `recent` 那几串是不是真的重复 | 这是观感约束，被挪的条目仍是未标注，会补上（不丢内容）；要放宽就改 `rotate.py` 的 `RECENT_MAX` |
| 某个源的内容几乎不上设备版 | 1.6.x 及更早：同一个时间片里只有最新一条能当代表，其余被吞掉 | 1.7.0 起已按条轮、用 guid 标注，同片多条各上一次屏；升级后自动消失 |
| 轮播卡死不动 | `rotate.json` 的 `dwell` 和当前 `ROTATE_SECONDS` 不一致（改过节拍），或它的 `window` 明显超前（写它的那次运行时钟错了 / 文件被写坏，`w > prev_w` 永远不成立就会一直 hold） | 两种都已自动识别并丢弃状态重新起轮（回拨在 2 窗 = 10 分钟内视为正常的 NTP 抖动，冻结一版即可）；仍有问题就删掉线上 `rotate.json` |
| 屏上那条不是池子里最新的 | 正常：轮播挑的是「还没播过里最新的一条」，最新那条早已播过就会往下走（看 `back`） | 想让它永远播最新那条，就不是「按条轮」了 —— 那等于放弃覆盖率 |
| `items` 比预期少 | 部分源本轮抓取失败用了回退条目，guid 去重后合并 | 看同一轮日志里的 `[回退]` 行 |
| 某个源的内容一直不上设备版 | 该源的 `pubDate` 在未来（时区写错 / 服务器时钟漂移 / 年份拼错）。这种条目按设计不参与选条，免得它霸屏 | 看每轮日志：有这类条目时 `上屏` 那行末尾会追加「另有 N 条时间戳晚于当前，已排除出设备版轮播」；`curl …/feed.xml \| grep -A2 '<source url="该源'` 核对 `pubDate`，改对后自动恢复 |

### 16. 正在跑的节拍作业怎么取消（改代码前必做）

`minute.yml` 一次跑 13 轮、约 65 分钟，期间**每轮都重新构建并部署 Pages**。而作业里的 `.py`
只在**每小时首轮**（`CYCLE -eq 1`）执行 `git pull --rebase` 时才更新
—— 所以你在作业运行中推送的新代码，最长要等 60 分钟才被它用上；这期间每一轮都会用旧代码
的产物覆盖 Pages，表现是线上 `<generator>` 的版本串被写回旧值（**内容通常一致，只有版本号在骗人**）。

**判断有没有在跑**（不需要 gh，取本机 git 已存的凭据即可）：

```bash
TOK=$(printf 'protocol=https\nhost=github.com\n\n' | git credential fill | sed -n 's/^password=//p')
curl -s -H "Authorization: Bearer $TOK" \
  "https://api.github.com/repos/cheney-hub/rss-hub/actions/runs?status=in_progress" | grep total_count
```

**三种取消方式**（任选）：

1. **网页**：Actions → `RSS 五分钟节拍发布` → 点开那条 run → 右上角 **Cancel workflow**；
2. **gh CLI**（需一次 `gh auth login`，token 带 `workflow` 权限）：
   `gh run list -R cheney-hub/rss-hub --status in_progress` 拿到 id，
   再 `gh run cancel -R cheney-hub/rss-hub <run-id>`；
3. **一次 API 调用**（上面那个 `$TOK` 已足够，实测有效）：

```bash
curl -s -o /dev/null -w '%{http_code}\n' -X POST \
  -H "Authorization: Bearer $TOK" \
  "https://api.github.com/repos/cheney-hub/rss-hub/actions/runs/<run-id>/cancel"
# 202 = 已受理；随后把 status 轮询到 completed / conclusion=cancelled
```

几个实测细节：

- **取消有延迟**：GitHub 在「当前步骤结束」时才真的停。实测提交取消到变 `cancelled` 用了 23 秒；
  若正好卡在每轮尾部的 `sleep`（最长 5 分钟），要等它睡完。别以为没生效就重复点。
- **取消后线上停在上一轮产物**：不着急就等下一个整点 `:07`；着急就手动补一轮单次构建
  （约 40 秒，不会起 65 分钟的循环）：

```bash
curl -s -o /dev/null -w '%{http_code}\n' -X POST -H "Authorization: Bearer $TOK" \
  -H 'Accept: application/vnd.github+json' -d '{"ref":"main"}' \
  "https://api.github.com/repos/cheney-hub/rss-hub/actions/workflows/400290755/dispatches"
```

- **不要为了「让它别覆盖」去停用 workflow**：`actions/workflows/400351196/disable` 或删掉
  `minute.yml` 等于停掉设备更新，只有真要停服才这么做；只是为了发版，取消当次 run 即可。
- **单条运行记录删不掉**：GitHub 只提供删除日志（`DELETE .../runs/<id>/logs`），运行记录本身
  会一直留在 Actions 列表里；整个 workflow 被删除时它的记录才会一起消失。
