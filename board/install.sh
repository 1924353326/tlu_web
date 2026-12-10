#!/bin/sh
# TLU console - 一键安装（在板子上跑，需要 root）
#
# 用法（板子上，仓库根目录）：
#   bash board/install.sh                 # 装到默认位置并启动
#   bash board/install.sh --no-driver     # 不编译/加载 DMA 驱动（只装 Web）
#   bash board/install.sh --no-autostart  # 不装开机自启
#   bash board/install.sh --no-start      # 装完不启动（手工起）
#   bash board/install.sh --force         # 已装过也重装（默认幂等，不重复编驱动）
#   bash board/install.sh --port 8080 --periods 2048 --period-size 24576
#   bash board/install.sh --uninstall     # 等价于 bash board/uninstall.sh
#
# 每一步做什么、跑了哪些命令，见 docs/一键安装说明.md。

set -u

APP_DIR=/opt/tlu-web
DRV_DIR=/root/tlu/driver
AUX_DIR=/home/root/ps-tlu
PORT=8080
PERIODS=2048
PERIOD_SIZE=24576
DO_DRIVER=1
DO_AUTOSTART=1
DO_START=1
FORCE=0

SRC=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$SRC/.." && pwd)

say()  { printf '\n== %s\n' "$*"; }
info() { printf '   %s\n' "$*"; }
ok()   { printf '   [OK] %s\n' "$*"; }
warn() { printf '   [WARN] %s\n' "$*"; }
die()  { printf '   [ERR] %s\n' "$*" >&2; exit 1; }

# ---------------------------------------------------------------- 参数
while [ $# -gt 0 ]; do
    case "$1" in
        --port)        PORT="$2"; shift 2 ;;
        --periods)     PERIODS="$2"; shift 2 ;;
        --period-size) PERIOD_SIZE="$2"; shift 2 ;;
        --app-dir)     APP_DIR="$2"; shift 2 ;;
        --drv-dir)     DRV_DIR="$2"; shift 2 ;;
        --no-driver)   DO_DRIVER=0; shift ;;
        --no-autostart) DO_AUTOSTART=0; shift ;;
        --no-start)    DO_START=0; shift ;;
        --force)       FORCE=1; shift ;;
        --uninstall)   exec sh "$SRC/uninstall.sh" "$@" ;;
        -h|--help)     sed -n '2,16p' "$0"; exit 0 ;;
        *)             die "未知参数: $1（--help 看用法）" ;;
    esac
done

# ---------------------------------------------------------------- 0. 前置
say "0. 前置检查"
[ "$(id -u)" = "0" ] || die "必须以 root 运行（su - 或 sudo bash board/install.sh）"
ok "root"

command -v python3 >/dev/null 2>&1 || die "板子上没有 python3，先装 python3（CentOS: yum install -y python3）"
PYVER=$(python3 -c 'import sys;print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo "?")
python3 -c 'import sys;sys.exit(0 if sys.version_info >= (3,5) else 1)' \
    || die "python3 版本过低（$PYVER），需要 3.5+"
ok "python3 $PYVER"

[ -f "$SRC/tlu_web.py" ] || die "在 $SRC 里找不到 tlu_web.py —— 请在仓库根目录执行 bash board/install.sh"
[ -f "$SRC/index.html" ] || die "在 $SRC 里找不到 index.html"
KREL=$(uname -r)
KDIR="/lib/modules/$KREL/build"
info "内核 $KREL / 源码目录 $KDIR"
if [ -d "$KDIR" ]; then ok "内核源码在（可以编驱动）"; else warn "内核源码不在，驱动编不了"; DO_DRIVER=0; fi
info "仓库目录 $REPO"

# ---------------------------------------------------------------- 1. 校验源码
if [ -f "$SRC/manifest.md5" ]; then
    say "1. 校验仓库文件（md5sum -c manifest.md5）"
    if ( cd "$SRC" && md5sum -c manifest.md5 >/dev/null 2>&1 ); then
        ok "所有文件完整"
    else
        ( cd "$SRC" && md5sum -c manifest.md5 2>&1 | grep -v ': OK$' ) || true
        if [ "$FORCE" = "1" ]; then
            warn "文件与 manifest 不一致，--force 继续"
        else
            die "文件不完整（上面列出的就是坏的）—— 重新 clone / 重新 scp；自己改过文件就先 bash board/make-manifest.sh，或加 --force"
        fi
    fi
else
    say "1. 校验仓库文件"
    warn "没有 manifest.md5，跳过校验"
fi

# ---------------------------------------------------------------- 2. 目录
say "2. 建目录"
mkdir -p "$APP_DIR" || die "建不了 $APP_DIR"
[ "$DO_DRIVER" = "1" ] && mkdir -p "$DRV_DIR"
mkdir -p "$AUX_DIR"
ok "$APP_DIR $AUX_DIR ${DRV_DIR}"

# ---------------------------------------------------------------- 3. Web 应用
say "3. 安装 Web 应用（7 个文件）"
for f in index.html tlu_web.py tlu_hw.py tlu_wr.py tlu_regmap.py regmap-tlu.json regmap-wr.json; do
    [ -f "$SRC/$f" ] || die "缺文件 board/$f"
    [ -f "$APP_DIR/$f" ] && cp -f "$APP_DIR/$f" "$APP_DIR/$f.bak-install" 2>/dev/null
    cp -f "$SRC/$f" "$APP_DIR/$f" || die "拷 $f 失败"
    chmod 644 "$APP_DIR/$f"
    ok "$f"
done

say "3b. 安装板端小工具"
for f in net-send.py rate-probe.py; do
    [ -f "$SRC/$f" ] || { warn "缺 board/$f"; continue; }
    cp -f "$SRC/$f" "$AUX_DIR/$f" || die "拷 $f 失败"
    chmod 755 "$AUX_DIR/$f"
    ok "$AUX_DIR/$f"
done
# 阈值 DAC 工具：网页写阈值优先走它（native 逐字节写 AXI IIC 会 TX underrun）
if [ -f "$SRC/dac/tlu_regtool" ]; then
    DAC_DIR="$AUX_DIR/tlu_reg_demo"
    mkdir -p "$DAC_DIR"
    cp -f "$SRC/dac/tlu_regtool" "$DAC_DIR/tlu_regtool" || die "拷 tlu_regtool 失败"
    chmod 755 "$DAC_DIR/tlu_regtool"
    if [ -f "$SRC/dac/tlu_regtool.c" ]; then
        cp -f "$SRC/dac/tlu_regtool.c" "$DAC_DIR/tlu_regtool.c"
        chmod 644 "$DAC_DIR/tlu_regtool.c"
    fi
    if [ -f "$SRC/dac/iic_dac_linux.h" ]; then
        cp -f "$SRC/dac/iic_dac_linux.h" "$DAC_DIR/iic_dac_linux.h"
        chmod 644 "$DAC_DIR/iic_dac_linux.h"
    fi
    ok "$DAC_DIR/tlu_regtool（阈值 DAC）"
else
    warn "缺 board/dac/tlu_regtool：网页写阈值会退化到 native，会失败"
fi
if [ "$DO_DRIVER" = "1" ] && [ -f "$SRC/tlu-dma-probe" ]; then
    cp -f "$SRC/tlu-dma-probe" "$DRV_DIR/tlu-dma-probe"
    chmod 755 "$DRV_DIR/tlu-dma-probe"
    ok "$DRV_DIR/tlu-dma-probe"
fi

# ---------------------------------------------------------------- 4. 驱动
KO="$DRV_DIR/tlu_dma_cyclic.ko"
if [ "$DO_DRIVER" = "1" ]; then
    say "4. 编译 DMA 驱动（板端编译，内核版本必须对上）"
    cp -f "$SRC/driver/tlu_dma_cyclic.c" "$DRV_DIR/" || die "拷驱动源码失败"
    cp -f "$SRC/driver/Makefile" "$DRV_DIR/" || die "拷 Makefile 失败"
    chmod 644 "$DRV_DIR/tlu_dma_cyclic.c" "$DRV_DIR/Makefile"

    if [ -f "$KO" ] && [ "$FORCE" = "0" ]; then
        info "$KO 已存在，跳过编译（要重编加 --force）"
    else
        ( cd "$DRV_DIR" && make -C "$KDIR" M="$DRV_DIR" \
            KCFLAGS='-march=armv7-a -mtune=cortex-a9' modules ) || die "驱动编译失败（看上面的 make 输出）"
    fi
    [ -f "$KO" ] || die "没有生成 $KO"
    ok "$KO ($(wc -c < "$KO") B)"
else
    say "4. 编译 DMA 驱动 —— 跳过"
    warn "不装 DMA：页面上「以太网直传」会显示 dma.ok=false，其余功能正常"
fi

# ---------------------------------------------------------------- 5. 加载驱动
if [ "$DO_DRIVER" = "1" ]; then
    say "5. 加载驱动并自检（period $PERIOD_SIZE x $PERIODS）"
    MOD=tlu_dma_cyclic
    if lsmod 2>/dev/null | grep -q "^$MOD "; then
        CUR=$(cat /sys/module/$MOD/parameters/num_periods 2>/dev/null || echo "?")
        CURP=$(cat /sys/module/$MOD/parameters/period_size 2>/dev/null || echo "?")
        if [ "$CUR" = "$PERIODS" ] && [ "$CURP" = "$PERIOD_SIZE" ]; then
            ok "已加载：$CUR x $CURP"
        else
            warn "已加载但参数不同（$CUR x $CURP），卸载重装"
            rmmod $MOD || die "rmmod 失败（设备可能被占用：ps | grep tlu_web.py）"
        fi
    fi

    if ! lsmod 2>/dev/null | grep -q "^$MOD "; then
        /sbin/insmod "$KO" period_size="$PERIOD_SIZE" num_periods="$PERIODS" user_cached=1 \
            || die "insmod 失败（dmesg | tail 看原因；环深超过描述符池会报 prep_dma_cyclic failed）"
        sleep 1
    fi

    [ -c /dev/tlu_dma ] || die "/dev/tlu_dma 不存在：设备树里缺 compatible = \"tlu,dma-cyclic\" 节点"
    ok "/dev/tlu_dma"

    if [ -x "$DRV_DIR/tlu-dma-probe" ]; then
        "$DRV_DIR/tlu-dma-probe" >/dev/null 2>&1; PR=$?
        if [ "$PR" = "0" ]; then ok "tlu-dma-probe 通过"; else warn "tlu-dma-probe 返回 $PR（采集可能不通）"; fi
    fi

    if dmesg 2>/dev/null | grep -a 'TLU cyclic DMA ready' | tail -1 | grep -q "$PERIODS x $PERIOD_SIZE"; then
        ok "$(dmesg | grep -a 'TLU cyclic DMA ready' | tail -1 | sed 's/.*TLU/TLU/')"
    fi
else
    say "5. 加载驱动 —— 跳过"
fi

# ---------------------------------------------------------------- 6. 自启
if [ "$DO_AUTOSTART" = "1" ]; then
    say "6. 安装开机自启"
    printf '# generated by board/install.sh\nTLU_DMA_DIR=%s\nTLU_DMA_PERIODS=%s\nTLU_DMA_PERIOD_SIZE=%s\nTLU_DMA_USER_CACHED=1\n' \
        "$DRV_DIR" "$PERIODS" "$PERIOD_SIZE" > /etc/default/tlu-dma
    printf '# generated by board/install.sh\nTLU_WEB_DIR=%s\nTLU_WEB_PORT=%s\n' \
        "$APP_DIR" "$PORT" > /etc/default/tlu-web
    ok "/etc/default/tlu-dma, /etc/default/tlu-web"

    cp -f "$SRC/system/etc-initd/tlu-dma" /etc/init.d/tlu-dma
    cp -f "$SRC/system/etc-initd/tlu-web" /etc/init.d/tlu-web
    chmod 755 /etc/init.d/tlu-dma /etc/init.d/tlu-web
    ok "/etc/init.d/tlu-dma, /etc/init.d/tlu-web"

    if [ -d /run/systemd/system ]; then
        cp -f "$SRC/system/systemd/tlu-dma.service" /etc/systemd/system/tlu-dma.service
        cp -f "$SRC/system/systemd/tlu-web.service" /etc/systemd/system/tlu-web.service
        systemctl daemon-reload
        systemctl enable tlu-dma tlu-web >/dev/null 2>&1
        ok "systemd: tlu-dma.service / tlu-web.service 已 enable"
        SVC_TYPE=systemd
    else
        for r in 2 3 4 5; do
            ln -sf ../init.d/tlu-dma /etc/rc$r.d/S98tlu-dma
            ln -sf ../init.d/tlu-web /etc/rc$r.d/S99tlu-web
        done
        for r in 0 1 6; do ln -sf ../init.d/tlu-web /etc/rc$r.d/K01tlu-web; done
        ok "sysvinit: /etc/rc2-5.d/S98tlu-dma, S99tlu-web"
        SVC_TYPE=sysv
    fi
else
    say "6. 安装开机自启 —— 跳过"
    SVC_TYPE=none
fi

# ---------------------------------------------------------------- 7. 起服务
if [ "$DO_START" = "1" ]; then
    say "7. 启动 Web 服务（端口 $PORT）"
    if [ -x /etc/init.d/tlu-web ]; then
        /etc/init.d/tlu-web restart >/dev/null 2>&1 || /etc/init.d/tlu-web start >/dev/null 2>&1 || true
    else
        cd "$APP_DIR" && nohup python3 tlu_web.py --port "$PORT" >/var/log/tlu-web.log 2>&1 &
        sleep 1
    fi

    i=0
    CODE=000
    while [ "$i" -lt 20 ]; do
        CODE=$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 "http://127.0.0.1:$PORT/" 2>/dev/null)
[ -n "$CODE" ] || CODE=000
        [ "$CODE" = "200" ] && break
        i=$((i + 1))
        sleep 0.5
    done
    [ "$CODE" = "200" ] || die "服务没起来（$CODE）。看 /var/log/tlu-web.log 和 ps | grep tlu_web"
    ok "http://127.0.0.1:$PORT/ -> 200"

    say "7b. 抓一次状态自检"
    if command -v curl >/dev/null 2>&1; then
        curl -s --max-time 3 "http://127.0.0.1:$PORT/api/meta" 2>/dev/null | head -c 160; echo
        NET=$(curl -s --max-time 3 "http://127.0.0.1:$PORT/api/net" 2>/dev/null || echo '{}')
        case "$NET" in
            *'"ok": true'*|*'"ok":true'*) ok "DMA 已就绪（dma.ok=true）" ;;
            *) warn "dma.ok 不是 true —— 驱动没装或没加载（Web 其余功能正常）" ;;
        esac
    fi
else
    say "7. 启动 Web 服务 —— 跳过（手工：cd $APP_DIR && python3 tlu_web.py --port $PORT）"
fi

# ---------------------------------------------------------------- 8. 汇总
IP=$(ip -4 addr show eth0 2>/dev/null | sed -n 's/.*inet \([0-9.]*\).*/\1/p' | head -1)
say "完成"
info "Web 目录   : $APP_DIR"
[ "$DO_DRIVER" = "1" ] && info "驱动目录   : $DRV_DIR ($PERIODS x $PERIOD_SIZE = $((PERIODS * PERIOD_SIZE / 1024)) KB)"
info "自启方式   : $SVC_TYPE"
info "浏览器打开 : http://${IP:-<板子IP>}:$PORT/"
info "卸载       : bash $SRC/uninstall.sh"
printf 'INSTALL_OK app=%s port=%s periods=%s dma=%s autostart=%s\n' \
    "$APP_DIR" "$PORT" "$PERIODS" "$DO_DRIVER" "$SVC_TYPE"
