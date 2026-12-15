# 融合White Rabbit 协议的通用触发逻辑单元Web控制台软件

TLU 采集板的 **Web 控制台 + 以太网直传工具链**。一块 Zynq（7015/7030 + 白兔 IP + 自定义 PL）跑 Linux，
浏览器打开 `http://<板子IP>:8080/` 就能配置触发、看状态、把 24 B 事件记录实时推到电脑上。

- 板端：Python 3 标准库的 `http.server`（无第三方依赖）+ 一个 cyclic DMA 内核模块
- 电脑端：PowerShell 部署/采集脚本 + Python 接收/解包脚本（同样无第三方依赖）

```
浏览器 ──HTTP/SSE──> tlu_web.py ──/dev/mem──> AXI-Lite 寄存器（cfg 可写 / sts 只读）
                          └──mmap /dev/tlu_dma──> DDR 环 ──TCP──> net-recv.py ──> .bin
串口 UARTLite ──────────────────────────────> WR 白兔核（uart_async 壳体命令）
```

## 两个一键入口

**板子上（装 Web + 驱动 + 自启，一条命令）**

```bash
cd /root/tlu-web            # 仓库根目录（git clone 或 scp 上来都行）
bash board/install.sh       # 可选：--no-driver / --no-autostart / --force / --periods 255
```

它做了什么、跑了哪些命令，逐条写在 [`docs/一键安装说明.md`](docs/一键安装说明.md)。
卸载是 `bash board/uninstall.sh`。

**电脑上（诊断 / 推代码 / 推 GitHub）**

```powershell
.\pc\doctor.ps1                  # 一键诊断：python、网卡、板子连通、服务、DMA、串口
.\pc\deploy.ps1                  # 一键推送：board\ 的代码推到板子并重启服务
.\pc\push.ps1 -Message "改了什么"   # 一键提交并推到 GitHub
```

## 在这个仓库里

| 路径 | 作用 |
|---|---|
| `board/install.sh` / `board/uninstall.sh` | **板端一键安装 / 卸载** |
| `board/` | 要放到板子上的东西：Web 应用、寄存器表 JSON、驱动源码、启动脚本、内核镜像 |
| `pc/doctor.ps1` `deploy.ps1` `push.ps1` | **电脑端三个一键脚本**（薄包装，逻辑在 `pc/tlu.ps1`） |
| `pc/` | 电脑上跑的东西：部署/采集/解包脚本 |
| `tools/kernel-dma-num-descs.patch` | 把内核的 DMA 描述符池 255 → 4096（环深 2048 的前提） |
| `docs/一键安装说明.md` | **一键脚本每一步在干什么、跑了哪些命令** |
| `docs/使用手册.md` | 每个视图怎么用、每条通路的语义、故障速查 |
| `docs/DMA环深上限-255与内核补丁.md` | 环深为什么卡 255、怎么重编内核 |
| `DEPLOY.md` | 手动分步部署清单（想一步步来、或一键脚本报错时对照） |

> **每个目录下都有一份 `README.md`**：这个目录是干什么的、每个文件的作用、以及在那个目录里能直接复制执行的命令。
> 从 `board/README.md` 开始看，顺着往下点就到对应的子目录（`board/dac`、`board/driver`、`board/kernel`、`board/system/*`、`pc`、`tools`、`docs`）。

## 装好之后（板子已运行）

```powershell
.\pc\tlu.ps1 doctor             # 查 python / 网络 / 板子 / 串口
.\pc\tlu.ps1 init               # 上电后必须初始化一次（cfg 全 0，触发链是关的）
.\pc\tlu.ps1 capture -Seconds 30   # 推流到本机 captures\ 并解包
```

浏览器直接开 `http://192.168.1.50:8080/`（板子 IP 变了改 `config.json` 的 `boards` 里对应那条，详见 `docs/使用手册.md` §8.1）。

**两块板子一起推**：`config.json` 的 `boards` 里列两条就行 —— `deploy` / `doctor` 默认对清单里每一块都做，
每块单独回 `DEPLOY_OK` + 核对 md5 才算成功（详见手册 §8.3）。只推一块：`-Board 2`。

## 两条必须知道的语义

1. **上电后 cfg 全 0**：触发链是关的，输入沿计数还会涨，但推流会得到 0 周期。第一次用一定要
   「一键初始化」（页面仪表盘，或 `tlu.ps1 init`）。
2. **时间戳是「时基」不是 UTC**：白兔锁上（`STS` 的 `wr_locked`）才是 TAI；否则是板载晶振的
   本地时基，从 0 或上次复位开始数。页面会标黄写「本地时基（非 UTC）」。

事件记录固定 **24 B**（3×u64）：`[evttype:4][var:12][sec:22][subsec:26] | [evt_no:32][t0..t3] | [t4..t7][status:6][anchor:26]`，
DMA 每 **24576 B**（1024 条）一个周期，`period_size` 不能改。

## 环深（DDR 缓冲）

| 内核 | 最大段数 | 缓冲 |
|---|---|---|
| 原厂（`XILINX_DMA_NUM_DESCS=255`） | 255 | 6 MB |
| 打补丁后（4096，`board/kernel/image.ub-2048`） | 4095 | 96 MB |

默认 2048 段 = 48 MB，2 MHz 输入下约 1 s 的缓冲。没换内核时用 `--periods 255`（或驱动自动回退）。

## 许可

内部项目，未附许可证；如需开源请先确认板端驱动与 WR 核的授权。
