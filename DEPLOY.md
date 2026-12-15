# 从零部署

适用环境：一块刷好系统的 TLU 板（Zynq + White Rabbit IP + PL），以及一台 Windows 电脑。
按顺序执行即可完成部署；每步附带验证方法。期望结果不符时，先看第 9 节再继续。

约定：本地路径使用 `/`；`scp` 不会创建目录，目标目录需先 `mkdir -p`。

## 0. 准备信息

| 项目 | 默认值 | 修改位置 |
|---|---|---|
| 板子 IP | `192.168.1.50` | `config.json` → `boards[].ip` |
| 电脑 IP | `192.168.1.10` | `config.json` → `pc.ip` |
| 串口 | 115200 8N1 | `config.json` → `board.serialPort` |
| 板子账号 | `root` / `root` | `config.json` → `boards[].sshUser/sshPass` |
| 电脑 Python | 3.8+，`python` 在 PATH 中 | `python --version` |

板端只需要 Python 3.5+ 标准库。

## 1. 登录板子

使用串口终端（PuTTY、MobaXterm 或 `pc/serial-read.ps1`），115200 8N1。

```sh
uname -a
```

期望：`Linux <hostname> 4.19.0-xilinx-v2019.2 ... armv7l GNU/Linux`。

## 2. 配置网络

```sh
ip addr show eth0
ping -c 3 192.168.1.10
```

若 IP 不正确，临时设置：

```sh
ifconfig eth0 192.168.1.50 netmask 255.255.255.0 up
```

永久配置取决于系统镜像（systemd 使用 `nmcli`，sysvinit 修改 `/etc/network/interfaces`）。
此时 `http://192.168.1.50:8080/` 还无法打开，因为 Web 服务尚未安装。

## 3. 更换内核（使用 2048 环时需要）

原厂内核的 DMA 描述符池为 255，`num_periods` 最大 255（6 MB 环）。仓库提供打过补丁的镜像：

```
board/kernel/image.ub-2048
md5 cc88a7929fa7cd0283dde6bc067e2b10
内核 4.19.0-xilinx-v2019.2，XILINX_DMA_NUM_DESCS=4096
```

确认启动分区：

```sh
mount | grep -E 'vfat|boot|efi'
```

启动分区在 `/efi`：

```sh
cp /efi/image.ub /efi/backup/image.ub-$(date +%Y%m%d)
scp board/kernel/image.ub-2048 root@192.168.1.50:/tmp/   # 在电脑上执行
cp /tmp/image.ub-2048 /efi/image.ub
sync
```

启动分区在 `/run/media/mmcblk0p1`：

```sh
cp /run/media/mmcblk0p1/image.ub /run/media/mmcblk0p1/backup/image.ub-$(date +%Y%m%d)
cp /tmp/image.ub-2048 /run/media/mmcblk0p1/image.ub
sync
```

重启后验证：

```sh
uname -v
```

更换内核后必须重新编译驱动模块（见第 4 节）。
不更换内核时，可将后续的 `num_periods=2048` 改为 `255`，功能相同，缓冲为 6 MB。

## 4. 编译并加载驱动

驱动需在板子上编译。

```sh
mkdir -p /root/tlu/driver
```

在电脑上传输驱动文件：

```bash
scp board/driver/tlu_dma_cyclic.c board/driver/Makefile board/tlu-dma-probe root@192.168.1.50:/root/tlu/driver/
```

在板子上编译：

```sh
cd /root/tlu/driver
make -C /lib/modules/$(uname -r)/build M=$PWD KCFLAGS='-march=armv7-a -mtune=cortex-a9'
```

期望：生成 `tlu_dma_cyclic.ko`。

加载并验证：

```sh
/sbin/insmod /root/tlu/driver/tlu_dma_cyclic.ko period_size=24576 num_periods=2048 user_cached=1
/root/tlu/driver/tlu-dma-probe ; echo "probe=$?"
dmesg | grep -a -E 'TLU cyclic DMA (ready|started)' | tail -2
cat /sys/module/tlu_dma_cyclic/parameters/num_periods
ls -l /dev/tlu_dma
```

期望：

```
TLU cyclic DMA ready: 2048 x 24576 bytes ring ... 49152 KB, userspace mmap cacheable
cyclic DMA started: 2048 periods x 24576 bytes (49152 KB)
probe=0
```

- `probe=1` 且 dmesg 出现 `prep_dma_cyclic failed`：内核仍为 255 描述符版本，需更换内核或改用 255 段。
- 没有 `/dev/tlu_dma`：设备树缺少 `compatible = "tlu,dma-cyclic"` 节点。

## 5. 安装 Web 服务

```sh
mkdir -p /opt/tlu-web /home/root/ps-tlu
```

在电脑上复制运行文件：

```bash
scp board/index.html board/tlu_web.py board/tlu_hw.py board/tlu_wr.py board/tlu_regmap.py board/regmap-tlu.json board/regmap-wr.json root@192.168.1.50:/opt/tlu-web/
scp board/net-send.py board/rate-probe.py root@192.168.1.50:/home/root/ps-tlu/
```

在板子上试运行：

```sh
cd /opt/tlu-web
python3 tlu_web.py --port 8080
```

期望：打印 `serving on 0.0.0.0:8080`，无 ImportError。

另开一个终端验证（在板子上）：

```sh
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/
curl -s http://127.0.0.1:8080/api/net | head -c 200
```

期望：返回 `200`；JSON 中 `dma.ok=true`。

在电脑上验证时使用板子 IP。浏览器打开 `http://192.168.1.50:8080/`，仪表盘应每秒刷新。

## 6. 配置开机自启

先停掉第 5 节的前台进程。将启动文件复制到板子：

```bash
scp board/system/etc-initd/tlu-dma      root@192.168.1.50:/tmp/tlu-dma.init
scp board/system/etc-initd/tlu-web      root@192.168.1.50:/tmp/tlu-web.init
scp board/system/etc-default/tlu-dma    root@192.168.1.50:/tmp/tlu-dma.default
scp board/system/etc-default/tlu-web    root@192.168.1.50:/tmp/tlu-web.default
```

在板子上安装：

```sh
cp /tmp/tlu-dma.init    /etc/init.d/tlu-dma
cp /tmp/tlu-web.init    /etc/init.d/tlu-web
cp /tmp/tlu-dma.default /etc/default/tlu-dma
cp /tmp/tlu-web.default /etc/default/tlu-web
chmod +x /etc/init.d/tlu-dma /etc/init.d/tlu-web
```

`/etc/default/tlu-dma` 需设置模块目录：

```sh
TLU_DMA_DIR=/root/tlu/driver
TLU_DMA_NUM_PERIODS=2048
TLU_DMA_PERIOD_SIZE=24576
TLU_DMA_USER_CACHED=1
```

手工测试：

```sh
/etc/init.d/tlu-dma start
/etc/init.d/tlu-web start
```

### A. systemd 镜像（`ls /run/systemd/system` 存在）

```sh
cp board/system/systemd/tlu-dma.service board/system/systemd/tlu-web.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now tlu-dma tlu-web
systemctl is-enabled tlu-dma tlu-web
systemctl is-active tlu-dma tlu-web
```

### B. sysvinit 镜像

```sh
for r in 2 3 4 5; do
  ln -sf ../init.d/tlu-dma /etc/rc$r.d/S98tlu-dma
  ln -sf ../init.d/tlu-web /etc/rc$r.d/S99tlu-web
done
for r in 0 1 6; do ln -sf ../init.d/tlu-web /etc/rc$r.d/K01tlu-web; done
```

重启后验证：

```sh
cat /sys/module/tlu_dma_cyclic/parameters/num_periods
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/
```

期望：`2048`，`200`。

## 7. 第一次采集

先启动电脑端接收端，再在页面上开始推流。

```powershell
.\pc\tlu.ps1 init
python .\pc\net-recv.py --port 5001 --out captures\first.bin --seconds 30
```

看到 `[recv] listening 0.0.0.0:5001` 后，在浏览器打开「以太网直传」，填写电脑 IP、端口 5001、时长 30，点击「开始直传」。

期望：接收端打印速率并在结束后输出 `DONE`；文件大小为周期数 × 24576。

解码验证：

```powershell
python .\pc\decode-bin.py captures\first.bin captures\first.csv
```

判据：`evt_no` 是否逐条加 1。

## 8. 电脑端工具

```powershell
.\pc\tlu.ps1 doctor
.\pc\tlu.ps1 info
.\pc\tlu.ps1 deploy
.\pc\tlu.ps1 init
.\pc\tlu.ps1 capture -Seconds 30 -Decode
.\pc\tlu.ps1 decode <file.bin> [out.csv]
.\pc\tlu.ps1 serve
```

地址只修改 `config.json`。

## 9. 故障速查

| 症状 | 检查 | 处理 |
|---|---|---|
| 页面打不开 | 板上 `curl http://127.0.0.1:8080/` | 启动服务，查看 `/var/log/tlu-web.log` |
| `dma.ok=false` | `ls /dev/tlu_dma`、`lsmod \| grep tlu` | 加载驱动模块 |
| `prep_dma_cyclic failed` | `uname -v` | 更换补丁内核或改用 255 段 |
| `insmod: invalid module format` | 内核是否更换 | 重新编译驱动 |
| 无 `/dev/tlu_dma` | `dmesg \| grep -i tlu` | 设备树缺少 `tlu,dma-cyclic` 节点 |
| 采集 0 周期 | 输入计数是否增长 | 未增长：前端无信号；增长：执行初始化 |
| 电脑收不到数据 | 板子和电脑互 ping、端口 5001 | 检查网络与防火墙 |
| 页面显示本地时基 | WR 是否锁定 | 正常现象，非 UTC |
| 重启后服务未启动 | 自启配置 | 重新执行第 6 节 |

## 10. 彻底卸载

```sh
systemctl disable --now tlu-web tlu-dma 2>/dev/null
/etc/init.d/tlu-web stop 2>/dev/null
/etc/init.d/tlu-dma stop 2>/dev/null
rm -f /etc/systemd/system/tlu-dma.service /etc/systemd/system/tlu-web.service
rm -f /etc/rc?.d/S98tlu-dma /etc/rc?.d/S99tlu-web /etc/rc?.d/K01tlu-web
/sbin/rmmod tlu_dma_cyclic 2>/dev/null
rm -f /etc/init.d/tlu-dma /etc/init.d/tlu-web /etc/default/tlu-dma /etc/default/tlu-web
rm -rf /opt/tlu-web /root/tlu /home/root/ps-tlu
rm -f /var/log/tlu-dma.log /var/log/tlu-web.log /var/run/tlu-web.pid
```

验证：`curl http://127.0.0.1:8080/` 无法连接，`lsmod | grep tlu` 为空，`/dev/tlu_dma` 不存在。
恢复内核：将第 3 节的 `image.ub-<日期>` 放回启动分区，`sync` 后重启。
