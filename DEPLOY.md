# 从零部署：一步一条命令，每步都有判据

这份文档假设你手上是**一块刷好系统的 TLU 板**（Zynq + 白兔 IP + 自定义 PL）和**一台 Windows 电脑**。
按顺序做完 1→7，就能在浏览器里看到实时状态、并把 24 B 事件记录推到电脑上。

> 每一步都写了「期望」。**期望不对就别往下走**，先看 §9 故障速查——后面的步骤会掩盖前面的错。

> **两条通用约定**（踩过）：① 本地路径一律用 `/`，如 `scp board/driver/tlu_dma_cyclic.c ...`——PowerShell 和 WSL/bash 都认；写成 `board\driver\...` 在 bash 里反斜杠是转义符，会被吃成 `boarddrivertlu_dma_cyclic.c`。② `scp` 不会建目录，目标目录要先 `mkdir -p`。

---

## 0. 先确认你有哪些东西

| 东西 | 说明 | 在哪里改 |
|---|---|---|
| 板子 IP | 默认 `192.168.1.50` | `config.json` → `boards[].ip`（**唯一要改的地方**，见手册 §8.1） |
| 几块板子 | 默认清单里只有一块 | `config.json` → `boards` 加一条；`deploy`/`doctor` 会对每一条都做（见手册 §8.3） |
| 电脑 IP | 默认 `192.168.1.10`（和板子同网段） | `config.json` → `pc.ip`（板子回连用，不是板子 IP） |
| 串口 | 板子的调试串口（115200 8N1） | `config.json` → `board.serialPort` |
| 板子账号 | 默认 `root` / `root` | `config.json` → `board.sshUser/sshPass`；每块板可单独写 `boards[].sshUser/sshPass` |
| 电脑 Python | 3.8+，且 `python` 在 PATH 里 | `python --version` |

板端只需要 **Python 3.5+ 标准库**，不需要 pip 装任何东西。

---

## 1. 板子开机，先进串口

用串口终端（PuTTY / MobaXterm / `pc\serial-read.ps1`）连板子，115200 8N1。

```sh
# 登录后
uname -a
```

**期望**：`Linux <hostname> 4.19.0-xilinx-v2019.2 ... armv7l GNU/Linux`

---

## 2. 网络：板子能 ping 通电脑

```sh
ip addr show eth0            # 看有没有 192.168.1.50
ip route                     # 看默认网关
ping -c 3 192.168.1.10       # 电脑 IP
```

如果 IP 不对，临时设一个（重启失效）：

```sh
ifconfig eth0 192.168.1.50 netmask 255.255.255.0 up
```

永久改法取决于你的系统镜像（systemd 用 `nmcli`，sysvinit 改 `/etc/network/interfaces`），这里不展开。

**期望**：`ping` 三个包都回。此时 `http://192.168.1.50:8080/` **还打不开**——Web 服务还没装，正常。

---

## 3. （可选，但要 2048 环就必须做）换内核

原厂内核的 DMA 描述符池只有 255 个，`num_periods` 最多 255（6 MB 环）。仓库带了打好的镜像：

```
board/kernel/image.ub-2048   md5 cc88a7929fa7cd0283dde6bc067e2b10
内核 4.19.0-xilinx-v2019.2, XILINX_DMA_NUM_DESCS=4096, 构建于 2026-11-12
```

先找到启动分区挂在哪：

```sh
mount | grep -E 'vfat|boot|efi'
```

**A. 启动分区在 `/efi`（systemd 镜像常见）**

```sh
cp /efi/image.ub /efi/backup/image.ub-$(date +%Y%m%d)   # 备份，务必先做
ls -l /efi                                                # 应有 image.ub / BOOT.BIN / system.dtb
# 把 image.ub-2048 传上去（在电脑上：scp board/kernel/image.ub-2048 root@192.168.1.50:/tmp/）
cp /tmp/image.ub-2048 /efi/image.ub
sync
```

**B. 启动分区在 `/run/media/mmcblk0p1`（sysvinit 镜像常见）**

```sh
cp /run/media/mmcblk0p1/image.ub /run/media/mmcblk0p1/backup/image.ub-$(date +%Y%m%d)
cp /tmp/image.ub-2048 /run/media/mmcblk0p1/image.ub
sync
```

重启后：

```sh
uname -v      # 期望: #1 SMP PREEMPT Thu Nov 12 07:11:42 UTC 2026
```

**换内核后必须重编驱动**（见 §4）——旧 `.ko` 是为旧内核编的，`insmod` 会报 `invalid module format`。

> 不想换内核也行：后面所有 `num_periods=2048` 都改成 `255`，驱动会自动回退，功能一样只是缓冲浅。

---

## 4. 装驱动（板端编译）

仓库里只有驱动源码，`.ko` 必须在板子上编（内核版本要对上）。

先在板子上建目录（`scp` 不会自动建目录）：

```sh
# 板子上
mkdir -p /root/tlu/driver
```

传三个文件。**路径一律用正斜杠 `/`**——`scp` 在 Windows PowerShell 和 WSL/Linux bash 里都认；写成 `board\driver\...` 在 bash 里反斜杠是转义符，会被吃成 `boarddrivertlu_dma_cyclic.c`。

```bash
# 电脑上（仓库根目录；PowerShell 与 WSL/Linux 通用）
scp board/driver/tlu_dma_cyclic.c board/driver/Makefile board/tlu-dma-probe root@192.168.1.50:/root/tlu/driver/
```

要连续输三次密码太烦，可以一条通道传完（bash）：

```bash
tar czf - -C board driver/tlu_dma_cyclic.c driver/Makefile tlu-dma-probe \
  | ssh root@192.168.1.50 'mkdir -p /root/tlu/driver && tar xzf - -C /root/tlu/driver'
```

想彻底免密：`ssh-copy-id root@192.168.1.50`（输一次密码，之后 scp/ssh 都不再问）。

传完核对（下面三个 md5 与本仓库一致才对）：

```sh
ssh root@192.168.1.50 'cd /root/tlu/driver && ls -l && md5sum *'
# 3fe6cba3685a469caabf6ddcdf6b1b8d  tlu_dma_cyclic.c
# 968ff173e7d33059828c69f68b31343c  Makefile
# bc6918a7d87de03af6b1e9f4a67bb04f  tlu-dma-probe
```

```sh
# 板子上
cd /root/tlu/driver
make -C /lib/modules/$(uname -r)/build M=$PWD KCFLAGS='-march=armv7-a -mtune=cortex-a9'
```

**期望**：最后一行 `LD [M]  /root/tlu/driver/tlu_dma_cyclic.ko`

> 报 `isb` / `dmb` 不支持 = `KCFLAGS` 没带上；报 `No such file or directory` = 板子上没有内核头文件（`/lib/modules/$(uname -r)/build` 不存在），要换带 headers 的镜像。

加载并验证环：

```sh
/sbin/insmod /root/tlu/driver/tlu_dma_cyclic.ko period_size=24576 num_periods=2048 user_cached=1
/root/tlu/driver/tlu-dma-probe ; echo "probe=$?"        # 期望 probe=0
dmesg | grep -a -E 'TLU cyclic DMA (ready|started)' | tail -2
cat /sys/module/tlu_dma_cyclic/parameters/num_periods   # 期望 2048
ls -l /dev/tlu_dma                                      # 期望字符设备存在
```

**期望**：

```
TLU cyclic DMA ready: 2048 x 24576 bytes ring @ 0x... (dma), 49152 KB, userspace mmap cacheable
cyclic DMA started: 2048 periods x 24576 bytes (49152 KB)
```

如果 `probe=1` 且 dmesg 有 `prep_dma_cyclic failed` → 说明内核还是 255 描述符池，回 §3 或改用 255。

> 设备节点不存在（`insmod` 成功但没有 `/dev/tlu_dma`）= 设备树里没有 `compatible = "tlu,dma-cyclic"` 节点。
> 用 `dmesg | grep -i tlu` 和 `ls /proc/device-tree | grep -i tlu` 确认；这属于 PL/设备树问题，不是本仓库能修的。

---

## 5. 装 Web 服务

```sh
# 板子上：先建目录（scp 不会自己建）
mkdir -p /opt/tlu-web /home/root/ps-tlu
```

```bash
# 电脑上（仓库根目录；PowerShell 与 bash 通用，路径用 /）
scp board/index.html board/tlu_web.py board/tlu_hw.py board/tlu_wr.py board/tlu_regmap.py board/regmap-tlu.json board/regmap-wr.json root@192.168.1.50:/opt/tlu-web/

# 板端辅助脚本（页面里「以太网直传」的自检/限速会用到）
scp board/net-send.py board/rate-probe.py root@192.168.1.50:/home/root/ps-tlu/
```

先手工试跑一次（占前台，Ctrl+C 退出）：

```sh
cd /opt/tlu-web
python3 tlu_web.py --port 8080
```

**期望**：打印 `serving on 0.0.0.0:8080`，且不报 `ImportError`。

```sh
# ★ 这一段在【板子上】跑（串口里，或 ssh 进去）。127.0.0.1 指的是板子自己。
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/     # 期望 200
curl -s http://127.0.0.1:8080/api/net | head -c 200                 # 期望 JSON，dma.ok=true
```

**在电脑上验证要用板子 IP，不是 127.0.0.1**（否则问的是你自己电脑的 8080 端口）：

```bat
:: Windows cmd.exe：用双引号，-o 写 NUL
curl -s -o NUL -w "%{http_code}\n" http://192.168.1.50:8080/
```

```bash
# WSL / Linux
curl -s -o /dev/null -w '%{http_code}\n' http://192.168.1.50:8080/
```

浏览器打开 `http://192.168.1.50:8080/`：仪表盘应当每秒刷新，顶部有 `HM / PLL / CLK / TAI` 四个胶囊。

---

## 6. 装开机自启（二选一，别两边都装）

先把 4 个启动文件送到板子（注意 `etc-initd/tlu-dma` 与 `etc-default/tlu-dma` **同名**，
传上去时必须改成本地不同的名字，否则会互相覆盖）：

```bash
# 电脑上（仓库根目录；路径用 /）
scp board/system/etc-initd/tlu-dma      root@192.168.1.50:/tmp/tlu-dma.init
scp board/system/etc-initd/tlu-web      root@192.168.1.50:/tmp/tlu-web.init
scp board/system/etc-default/tlu-dma    root@192.168.1.50:/tmp/tlu-dma.default
scp board/system/etc-default/tlu-web    root@192.168.1.50:/tmp/tlu-web.default
```

```sh
# 板子上：放到最终位置
cp /tmp/tlu-dma.init    /etc/init.d/tlu-dma
cp /tmp/tlu-web.init    /etc/init.d/tlu-web
cp /tmp/tlu-dma.default /etc/default/tlu-dma
cp /tmp/tlu-web.default /etc/default/tlu-web
chmod +x /etc/init.d/tlu-dma /etc/init.d/tlu-web
```

> 只改前端也可以用电脑端一键脚本 `pc/tlu.ps1 deploy`（PowerShell 写 `.\pc\tlu.ps1 deploy`，WSL/Linux 写 `pwsh -File pc/tlu.ps1 deploy`）——
> 它会把 `board/` 的 7 个运行文件同步到 `/opt/tlu-web` 并逐个校验 md5，但**启动脚本不归它管**，仍要按上面手工放。

`/etc/default/tlu-dma` 里必须把 **`TLU_DMA_DIR`** 改成本例的 `/root/tlu/driver`（放 `.ko` 的地方）：

```sh
# /etc/default/tlu-dma
TLU_DMA_DIR=/root/tlu/driver
TLU_DMA_NUM_PERIODS=2048
TLU_DMA_PERIOD_SIZE=24576
TLU_DMA_USER_CACHED=1
```

手工试一次（先停掉 §5 的前台进程）：

```sh
/etc/init.d/tlu-dma start     # 期望: tlu-dma: ok (2048 segments, 49152 KB ring)
/etc/init.d/tlu-web  start    # 期望: Starting tlu-web (port 8080): ok
```

### A. 有 systemd 的镜像（`ls /run/systemd/system` 存在）

```sh
cp board/system/systemd/tlu-dma.service board/system/systemd/tlu-web.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now tlu-dma tlu-web
systemctl is-enabled tlu-dma tlu-web      # 期望 enabled enabled
systemctl is-active  tlu-dma tlu-web      # 期望 active active
```

### B. 纯 sysvinit 的镜像（BusyBox，没有 systemd）

```sh
for r in 2 3 4 5; do
  ln -sf ../init.d/tlu-dma /etc/rc$r.d/S98tlu-dma
  ln -sf ../init.d/tlu-web /etc/rc$r.d/S99tlu-web
done
for r in 0 1 6; do ln -sf ../init.d/tlu-web /etc/rc$r.d/K01tlu-web; done
ls -l /etc/rc5.d/S98tlu-dma /etc/rc5.d/S99tlu-web
```

**最后一定重启验证一次**：

```sh
reboot
# 起来之后
cat /sys/module/tlu_dma_cyclic/parameters/num_periods     # 期望 2048
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/   # 期望 200
```

自启没生效的典型症状：`/dev/tlu_dma` 不存在、`/api/net` 里 `dma.ok=false`、页面采集按钮报错。

---

## 7. 第一次采集（PC ← 板子）

**顺序很重要：先开电脑端接收（它要监听端口），再去页面点开始。**

```powershell
# 电脑上，仓库根目录
.\pc\tlu.ps1 init                                  # 上电后必须做一次（cfg 全 0）
python .\pc\net-recv.py --port 5001 --out captures\first.bin --seconds 30
```

看到 `[recv] listening 0.0.0.0:5001` 之后，浏览器里：

1. 打开「以太网直传」
2. 填「电脑 IP」= 你电脑的 IP，「端口」= 5001，「时长」= 30
3. 点「开始直传」

**期望**：接收端每秒打印一行速率，30 秒后 `DONE`；文件大小 = 周期数 × 24576。

```powershell
python .\pc\decode-bin.py captures\first.bin captures\first.csv
```

**期望**：打印 `records=N, 断号=0 (缺 0 条), 重号=0`，CSV 每行一条 24 B 记录。
判据只有一条：**`evt_no` 是否逐条 +1**。

---

## 8. 电脑端工具速查

```powershell
.\pc\tlu.ps1 doctor                       # python / 网络 / 板子 / 串口 全查一遍
.\pc\tlu.ps1 info                         # 打印 config.json 解析结果
.\pc\tlu.ps1 deploy                       # 把 board\ 的 7 个文件推到 /opt/tlu-web（会校 md5）
.\pc\tlu.ps1 init                         # 一键初始化触发链（等同上电后点页面按钮）
.\pc\tlu.ps1 capture -Seconds 30 -Decode  # 起接收 + 起推流 + 自动解包
.\pc\tlu.ps1 decode <file.bin> [out.csv]  # 单独解包
.\pc\tlu.ps1 serve                        # 本地 --sim 模式看界面（不需要板子）
```

改地址只改 `config.json` 一个文件，脚本里没有硬编码 IP。

---

## 9. 故障速查

| 症状 | 先查什么 | 处置 |
|---|---|---|
| 页面打不开 | `curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/` | 非 200 → `/etc/init.d/tlu-web start`，看 `/var/log/tlu-web.log` |
| 页面能开，DMA 卡片红 | `/api/net` 里 `dma.ok`、`ls /dev/tlu_dma` | `dma.ok=false` → 模块没加载，`/etc/init.d/tlu-dma start` |
| `prep_dma_cyclic failed` | `uname -v` 是不是打过补丁的内核 | 换内核（§3）或把 `num_periods` 降到 255 |
| `insmod: invalid module format` | 换内核后有没有重编 | 重跑 §4 的 `make` |
| `insmod` 成功但没 `/dev/tlu_dma` | `dmesg \| grep -i tlu` | 设备树缺 `tlu,dma-cyclic` 节点（PL/BOOT.BIN 问题） |
| 采集 0 周期 | 页面「仪表盘」的 `sts(12)` 输入计数涨不涨 | 不涨 = 前端没信号；涨 = 忘记初始化，`tlu.ps1 init` |
| 采集能跑但电脑没数据 | 板上 `netstat -an \| grep 5001` | 电脑防火墙/网段错；先 `ping` 通 |
| 页面时间标黄「本地时基」 | 白兔 `STS` 的 `wr_locked` | 正常的，WR 没锁定就是本地时基；别当 UTC 用 |
| 时间戳看起来差 1 s | 记录的 `subsec` 是 40 MHz 本地计数 | 见 `docs/使用手册.md` §1.3 |
| 重启后一切失效 | `ls /etc/rc5.d/S98tlu-dma` 或 `systemctl is-enabled tlu-dma` | 回 §6 重做自启 |

---

## 10. 彻底卸载（把板子清回干净状态）

```sh
# 1) 停服务、关自启
systemctl disable --now tlu-web tlu-dma 2>/dev/null
/etc/init.d/tlu-web stop 2>/dev/null
/etc/init.d/tlu-dma stop 2>/dev/null
rm -f /etc/systemd/system/tlu-dma.service /etc/systemd/system/tlu-web.service
rm -f /etc/rc?.d/S98tlu-dma /etc/rc?.d/S99tlu-web /etc/rc?.d/K01tlu-web

# 2) 卸模块
/sbin/rmmod tlu_dma_cyclic 2>/dev/null

# 3) 删文件（保留内核镜像，那是系统级的，要用 §3 的另一份备份回滚）
rm -f /etc/init.d/tlu-dma /etc/init.d/tlu-web /etc/default/tlu-dma /etc/default/tlu-web
rm -rf /opt/tlu-web /root/tlu /home/root/ps-tlu
rm -f /var/log/tlu-dma.log /var/log/tlu-web.log /var/run/tlu-web.pid

# 4) 验证
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/   # 期望 000/连接被拒
lsmod | grep tlu                                                  # 期望空
ls /dev/tlu_dma                                                   # 期望 No such file
```

想连内核一起回滚：把 §3 备份的 `image.ub-<日期>` 拷回启动分区、`sync`、重启。
