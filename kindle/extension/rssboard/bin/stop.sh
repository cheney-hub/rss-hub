#!/bin/sh
# 停掉常驻循环。看板图留在屏幕上不会被抹掉，只是不再更新。
#
# **必须顺手把 preventScreenSaver 关掉**：board.sh 启动时把它设成了 1（不让屏保
# 来抢屏），如果 stop 不还原，设备就再也不会自动休眠 —— 你以为停掉了，其实一直在
# 耗电（2026-11-01 发现）。这里用 0 还原，和 board.sh 那边一一对应。
. /mnt/us/extensions/rssboard/bin/common.sh

# 只杀「确实是本循环」的 PID：锁文件跨重启残留、PID 又被别的进程复用时，
# 直接 kill 文件里的数字会误杀无关进程。loop_pid 会查 /proc/$pid/cmdline。
PID=$(loop_pid)
if [ -n "$PID" ]; then
    kill "$PID" 2>/dev/null
fi
rm -f "$LOCK"

lipc-set-prop com.lab126.powerd preventScreenSaver 0 2>/dev/null
diag "stop: loop stopped, preventScreenSaver released"
exit 0
