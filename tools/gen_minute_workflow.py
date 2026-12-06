#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成 .github/workflows/minute.yml（5 分钟节拍发布工作流）。

为什么不用 cron 直接每 5 分钟触发：
  GitHub Actions 的 schedule 最小间隔虽是 5 分钟，但官方明确「高负载时会延迟甚至丢档」，
  实测新仓库 50 分钟内 0 次触发。所以改成「每小时触发一次，作业内自己循环 CYCLES 轮
  （默认 13 轮）」，每轮：采集 → 打包 docs/ → 部署 Pages → 对齐到下一个 5 分钟整点。
  **注意**：产物的 `on:` 现在只有 workflow_dispatch（定时已停用，日常更新由 rss.yml
  每天 3 次负责），作业内循环只在手动 dispatch 时跑一次，别拿它当线上节奏。

为什么用 artifact 部署而不是 commit：
  Pages 传统构建（从分支发布）有 10 次/小时软限制，5 分钟一次虽然不会超，
  但官方文档明确「用自定义 GitHub Actions 工作流构建并发布时不受该限制」，artifact 更稳。

节拍与轮播的关系：
  设备 5 分钟刷新一次（Pi 的 rss-rotate.timer），轮播游标只在 Pi 的 rotate.json，用「时间窗」判断；
  GitHub 侧（rss.yml / nightly.yml 的 ROTATE_STATE）都指向 runner.temp，游标不发布，
  同一窗内重复构建不推进，所以重跑、手动触发、作业重叠都不会让屏幕跳条。

用法：python tools/gen_minute_workflow.py            # 按模块常量 CYCLES（默认 13 轮）生成
      python tools/gen_minute_workflow.py 6          # 临时改轮数（生成物会与门禁默认值不一致，仅供试验）
"""

import io
import os
import sys

PERIOD = 300                                   # 每轮节拍（秒）= 设备刷新周期
# 轮数可用 argv 覆盖，但**门禁（tools/review_check.py）按默认值重生成并逐字节比对**，
# 所以真正改轮数请改这里的默认值，别只在命令行传参——传参会生出一份门禁判成「手改」的文件。
# 只认纯数字：`python -m unittest` 之类的命令行里 argv[1] 可能是 "discover"，直接 int() 会崩。
_ARG = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].strip().isdigit() else None
CYCLES = int(_ARG) if _ARG else 13
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, ".github", "workflows", "minute.yml")

HEAD = """name: RSS 五分钟节拍发布

# 本文件由 tools/gen_minute_workflow.py 生成，改结构请改脚本后重新生成。
#
# **当前定时已停用**：`on:` 只剩 workflow_dispatch。下面描述的是「触发之后怎么跑」，
#   不代表线上节奏 —— 日常更新由 rss.yml（每天 3 次）与 Pi 上的 rss-build / rss-rotate
#   timer 负责；这里保留作业内循环，是为了手动 dispatch 一次就能连续补一轮（约一小时）。
# 节奏（手动触发时）：作业内连续跑 {cycles} 轮，每轮 5 分钟；
#   :07 起跑 → 各轮对齐到 :10 :15 … :55 :00 :05，跑完约 63 分钟
#   （{cycles} × 5 分钟 = 65 分钟上限，扣掉最后一轮对齐的余量）。
#   每轮 = 抓 feeds.txt 里全部源 × PER_SOURCE 条 → 打包 docs/ → 部署到 Pages → 对齐到下一个 5 分钟整点
#   （源数不写死：加减源只改 feeds.txt，这里跟注释无关，写个数字反而会过期）
# 为什么这么绕：GitHub 的 cron 最短 5 分钟且会丢档，只能「小时级 cron + 作业内循环」——
#   这样只要 cron 兑现一次，就能连续覆盖约一小时。Pages 部署量也从 990 次/天降到 234 次/天
#   （{cycles} 轮 × 18 小时）。
# 轮播：设备版只在树莓派上发（moreaix.com/rss/feed-wrap.xml），GitHub 这份只发布完整版
# feed.xml 给阅读器订阅；游标只在 Pi 的 rotate.json，GitHub 侧不发布
#   （rss.yml / nightly.yml 的 ROTATE_STATE 都指向 runner.temp）；同一时间窗内重复构建不推进，
#   所以多跑几轮也不会跳条。
# 备份：每天第一次运行提交一次（判断依据是 docs/feed.xml 最后一次提交的日期，不是"UTC 00 点"）。
#   仓库里的 feed 只是镜像，权威副本是 Pages 上那份；备份只为「Pages 挂了还能从 git 取回」。
#   为什么不再钉 00 点那一轮：GitHub 常把 00:07 档整档跳过，钉死等于当天不备份（2026-10-30 实测）。
# 拉代码：每小时首轮 git pull 一次（不是每天），推送的代码最长 60 分钟生效。
#
# 兑现率（2026-10-30 实测，当时 schedule 还开着，别拿设计值当承诺）：
#   GitHub 的 cron 在这台仓库 12 小时只兑现 4 档（预期 ~144 档），开始时间偏移 15~46 分钟，
#   真实节奏变成「约每 1~3 小时一版」，5 分钟节拍只是作业内部的循环粒度。
#   这是定时最终被停用、日常节奏交给 rss.yml（每天 3 次）的直接原因。

on:
  # 定时已停用：日常更新改由 rss.yml 每天 3 次（北京时间 08/13/18）负责。
  # 保留本文件与作业内 5 分钟节拍逻辑，需要临时高频时用 workflow_dispatch 手动触发。
  workflow_dispatch:

concurrency:
  # 与 nightly.yml 同组：Pages 同一时刻只允许一个部署。
  # cancel-in-progress: true 保证每个整点都重新对齐——万一上一次被排过队、拖过了整点，
  # 这一次直接接管，触发时刻不会一路后移累积。
  group: rss-pages
  cancel-in-progress: true

permissions:
  contents: write
  pages: write
  id-token: write

jobs:
  publish:
    runs-on: ubuntu-latest
    timeout-minutes: 80
    environment:
      name: github-pages
      url: ${{{{ steps.d01.outputs.page_url }}}}
    steps:
      - name: 检出仓库
        uses: actions/checkout@v4

      - name: 准备 Python
        uses: actions/setup-python@v5
        with:
          python-version: "3.12"
"""

CYCLE_TPL = """
      # ------------------------- 第 {n:02d} 轮 -------------------------
      - name: 轮 {n:02d} 采集
        env:
          REFRESH_SECONDS: "0"
          FEED_URL: "https://cheney-hub.github.io/rss-hub/feed.xml"
          CONCURRENCY: "12"
          FETCH_TIMEOUT: "20"
          SCREEN_LINE_WIDTH: "13"
          SCREEN_BODY_MAX: "90"
          FEED_BODY_MAX: "0"
          PER_SOURCE: "5"
          ITEM_LIMIT: "120"
          ROTATE_SECONDS: "{period}"
          ROTATE_POOL_MAX: "120"
          # 设备版只在树莓派上发（moreaix.com/rss/feed-wrap.xml）。GitHub 这份只供阅读器
          # 订阅完整版 feed.xml，所以把设备版输出丢到 runner 临时目录，不进 docs/、不发布。
          SCREEN_OUT: "${{{{ runner.temp }}}}/feed-wrap.xml"
          CYCLE: "{n}"

        run: |
          # 每小时首轮先拉代码：作业是整点 checkout 的，不拉就会整小时跑旧代码。
          # 顺手丢弃上一轮留下的未提交产物（feed.xml），本轮马上重建。
          if [ "$CYCLE" -eq 1 ]; then
            git config user.name  "rss-hub-bot"
            git config user.email "rss-hub-bot@users.noreply.github.com"
            git checkout -q -- docs 2>/dev/null || true
            git pull --rebase -q origin main || true
          fi

          python build_feed.py || echo "本轮采集异常，沿用上一轮 feed"

          # 备份：每天一次，看「docs/feed.xml 最后一次提交是不是今天（UTC）」而不是看钟点。
          # 原来钉的是「UTC 00 点的首轮」，可 GitHub 经常把 00:07 整档跳过，那天就一次都不备份；
          # 改成按日期判断后，当天第一档跑起来的那轮负责提交，之后各轮自动跳过。
          LAST=$(git log -1 --format=%cd --date=format:%F -- docs/feed.xml 2>/dev/null || true)
          if [ "$CYCLE" -eq 1 ] && [ "$LAST" != "$(date -u +%F)" ]; then
            git add docs/feed.xml
            if git diff --cached --quiet; then
              echo "内容无变化，跳过备份提交"
            else
              git commit -q -m "feed: $(date -u '+%Y-%m-%d %H:%M UTC') 备份"
              git pull --rebase --autostash -q origin main || true
              git push -q origin HEAD:main || echo "备份推送失败，不影响发布"
            fi
          fi

      # 6 个静态页 + sitemap.xml + robots.txt 始终取远端最新版本：
      # 作业是整点 checkout 的，这期间推送的新页面/站点地图进不来，
      # 不拉一下就会被这份旧产物覆盖，表现为新页面 404 / sitemap 缺条目。
      - name: 轮 {n:02d} 同步静态页
        run: |
          git fetch -q origin main || true
          git checkout -q origin/main -- \\
            docs/index.html docs/reader.html docs/screen.html \\
            docs/board.html docs/subscribe.html docs/hot-topics.html \\
            docs/sitemap.xml docs/robots.txt 2>/dev/null || true

      - uses: actions/upload-pages-artifact@v3
        with:
          name: site-{n:02d}
          path: docs
          retention-days: 1

      - id: d{n:02d}
        uses: actions/deploy-pages@v4
        with:
          artifact_name: site-{n:02d}

      - name: 轮 {n:02d} 对齐到下一个 5 分钟整点
        run: sleep $(( {period} - $(date +%s) % {period} ))
"""


def main():
    """把 HEAD + CYCLES 段 CYCLE_TPL 拼起来写进 .github/workflows/minute.yml。

    无条件覆盖写、统一 LF：产物是生成物，手改会在门禁里被判成漂移。
    轮数取自模块常量（可用 argv 临时覆盖，但门禁按默认值重生成，别靠命令行定稿）。
    """
    parts = [HEAD.format(cycles=CYCLES)]
    for n in range(1, CYCLES + 1):
        parts.append(CYCLE_TPL.format(n=n, period=PERIOD))
    text = "".join(parts)

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with io.open(OUT, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    print("已生成 %s：%d 轮 × %d 秒 / %d 行 / %.1f KB"
          % (OUT, CYCLES, PERIOD, text.count("\n") + 1, len(text.encode()) / 1024))


if __name__ == "__main__":
    main()
