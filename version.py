#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""版本号的唯一真源。

为什么单独一个文件：版本号会被多处读取——`build_feed.py` 的命令行输出、
RSS 里的 `<generator>`、四个 `docs/*.html` 页脚、README/OPERATIONS 正文，
另有 `Pi/ai_summary.py:AI_PAGE_VERSION` 一个隐藏锚点（Pi 上不拷 version.py）。
散落在各处必然漂移，
统一放这里之后，`tools/review_check.py` 会校验文档里出现的版本号与它一致。

语义化版本：主版本.次版本.修订号
  主版本  输出格式变化，订阅端 / 设备需要跟着改（比如状态结构升级）
  次版本  新增能力或排版规则调整，旧订阅端仍可用
  修订号  只修 bug；除排版切点类修复外，输出应逐字节不变（用 tests/golden.txt 验证）
"""

__version__ = "1.32.3"
