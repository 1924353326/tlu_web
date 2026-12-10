#!/bin/sh
# TLU console - 一键卸载（在板子上跑，需要 root）
#
# 用法：
#   bash board/uninstall.sh              # 全清：服务、自启、驱动、目录
#   bash board/uninstall.sh --keep-app   # 保留 /opt/tlu-web（只停服务）
#   bash board/uninstall.sh --keep-all   # 只停服务 + 去自启，文件都留着
#
# 清完后板子回到「没装过 TLU console」的状态：
#   8080 无监听、tlu_dma_cyclic 未加载、/dev/tlu_dma 不存在、systemd 无 tlu-* 单元。

set -u

APP_DIR=/opt/tlu-web
DRV_DIR=/root/tlu/driver
AUX_DIR=/home/root/ps-tlu
KEEP_APP=0
KEEP_DRIVER=0
KEEP_AUX=0

say()  { printf '\n== %s\n' "$*"; }
ok()   { printf '   [OK] %s\n' "$*"; }
warn() { printf '   [WARN] %s\n' "$*"; }
die()  { printf '   [ERR] %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
    case "$1" in
        --keep-app)    KEEP_APP=1; shift ;;
        --keep-driver) KEEP_DRIVER=1; shift ;;
        --keep-aux)    KEEP_AUX=1; shift ;;
        --keep-all)    KEEP_APP=1; KEEP_DRIVER=1; KEEP_AUX=1; shift ;;
        -h|--help)     sed -n '2,14p' "$0"; exit 0 ;;
        *)             die "未知参数: $1" ;;
    esac
done

[ "$(id -u)" = "0" ] || die "必须以 root 运行"

# ---------------------------------------------------------------- 1. 停服务
say "1. 停止服务并去自启"
if [ -d /run/systemd/system ]; then
    systemctl disable --now tlu-web >/dev/null 2>&1 || true
    systemctl disable --now tlu-dma >/dev/null 2>&1 || true
    rm -f /etc/systemd/system/tlu-web.service /etc/systemd/system/tlu-dma.service
    systemctl daemon-reload
    systemctl reset-failed >/dev/null 2>&1 || true
    ok "systemd 单元已删（daemon-reload 后 list-unit-files 里查不到）"
else
    [ -x /etc/init.d/tlu-web ] && /etc/init.d/tlu-web stop >/dev/null 2>&1 || true
    [ -x /etc/init.d/tlu-dma ] && /etc/init.d/tlu-dma stop >/dev/null 2>&1 || true
    rm -f /etc/rc2.d/S98tlu-dma /etc/rc3.d/S98tlu-dma /etc/rc4.d/S98tlu-dma /etc/rc5.d/S98tlu-dma
    rm -f /etc/rc2.d/S99tlu-web /etc/rc3.d/S99tlu-web /etc/rc4.d/S99tlu-web /etc/rc5.d/S99tlu-web
    rm -f /etc/rc0.d/K01tlu-web /etc/rc1.d/K01tlu-web /etc/rc6.d/K01tlu-web
    ok "sysvinit 启动链接已删"
fi

# 手工起过（nohup）的进程也要收掉
pkill -f "tlu_web.py" >/dev/null 2>&1 && ok "已结束 nohup 起的 tlu_web.py"
rm -f /var/run/tlu-web.pid

# ---------------------------------------------------------------- 2. 卸驱动
say "2. 卸载内核驱动"
if lsmod 2>/dev/null | grep -q '^tlu_dma_cyclic '; then
    rmmod tlu_dma_cyclic >/dev/null 2>&1 || warn "rmmod 失败（还有进程占着？先 pkill -f tlu_web.py）"
fi
if lsmod 2>/dev/null | grep -q '^tlu_dma_cyclic '; then
    warn "驱动仍在内存里"
else
    ok "驱动已卸载，/dev/tlu_dma 已消失"
fi

# ---------------------------------------------------------------- 3. 删文件
say "3. 删除安装文件"
rm -f /etc/init.d/tlu-dma /etc/init.d/tlu-web
rm -f /etc/default/tlu-dma /etc/default/tlu-web
rm -f /var/log/tlu-web.log
rm -f /tmp/tlu-dma.init /tmp/tlu-web.init /tmp/tlu-dma.default /tmp/tlu-web.default
rm -f /tmp/tlu-dma /tmp/tlu-web
ok "自启脚本、默认参数、日志已删"

if [ "$KEEP_APP" = "1" ]; then
    warn "保留 $APP_DIR（--keep-app）"
else
    rm -rf "$APP_DIR" && ok "$APP_DIR 已删"
fi
if [ "$KEEP_AUX" = "1" ]; then
    warn "保留 $AUX_DIR"
else
    rm -rf "$AUX_DIR" && ok "$AUX_DIR 已删"
fi
if [ "$KEEP_DRIVER" = "1" ]; then
    warn "保留 $DRV_DIR"
else
    rm -rf "$(dirname "$DRV_DIR")" && ok "$DRV_DIR 已删"
fi

# ---------------------------------------------------------------- 4. 验证
say "4. 验证"
CODE=$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 http://127.0.0.1:8080/ 2>/dev/null)
[ -n "$CODE" ] || CODE=000
[ "$CODE" = "000" ] && ok "8080 已关闭（000）" || warn "8080 还有响应（$CODE）"
if lsmod 2>/dev/null | grep -q '^tlu_dma_cyclic '; then
    warn "驱动仍加载"
else
    ok "驱动未加载"
fi
[ -c /dev/tlu_dma ] && warn "/dev/tlu_dma 还在" || ok "/dev/tlu_dma 已消失"
if [ -d /run/systemd/system ]; then
    N=$(systemctl list-unit-files 2>/dev/null | grep -c 'tlu-' || true)
    [ "$N" = "0" ] && ok "systemd 里没有 tlu-* 单元" || warn "systemd 里还有 $N 个 tlu-* 单元"
fi

printf '\nUNINSTALL_OK\n'
