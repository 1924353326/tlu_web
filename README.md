# TLU Console

TLU 采集板的 **Web 控制台 + 以太网直传工具链**。一块 Zynq（7015/7030 + 白兔 IP + 自定义 PL）跑 Linux，
浏览器打开 `http://<板子IP>:8080/` 就能配置触发、看状态、把 24 B 事件记录实时推到电脑上。

- 板端：Python 3 标准库的 `http.server`（无第三方依赖）+ 一个 cyclic DMA 内核模块
- 电脑端：PowerShell 部署/采集脚本 + Python 接收/解包脚本（同样无第三方依赖）

```
浏览器 ──HTTP/SSE──> tlu_web.py ──/dev/mem──> AXI-Lite 寄存器（cfg 可写 / sts 只读）
                          └──mmap /dev/tlu_dma──> DDR 环 ──TCP──> net-recv.py ──> .bin
串口 UARTLite ──────────────────────────────> WR 白兔核（uart_async 壳体命令）
```

## 在这个仓库里

| 路径 | 作用 |
|---|---|
| `board/` | 要放到板子上的东西：Web 应用、寄存器表 JSON、驱动源码、启动脚本、内核镜像 |
| `pc/` | 电脑上跑的东西：部署/采集/解包脚本 |
| `tools/kernel-dma-num-descs.patch` | 把内核的 DMA 描述符池 255 → 4096（环深 2048 的前提） |
| `docs/使用手册.md` | 每个视图怎么用、每条通路的语义、故障速查 |
| `docs/DMA环深上限-255与内核补丁.md` | 环深为什么卡 255、怎么重编内核 |
| **`DEPLOY.md`** | **从零到能采集的分步部署清单（照着做即可）** |

## 30 秒上手（板子已经装好的情况）

```powershell
.\pc\tlu.ps1 doctor            # 查 python / 网络 / 板子 / 串口
.\pc\tlu.ps1 init              # 上电后必须初始化一次（cfg 全 0，触发链是关的）
.\pc\tlu.ps1 capture -Seconds 30   # 推流到本机 captures\ 并解包
```

浏览器直接开 `http://192.168.1.50:8080/`（地址改 `config.json`）。

## 从零部署

看 [`DEPLOY.md`](DEPLOY.md)。里面按「网络 → 内核 → 驱动 → Web 服务 → 开机自启 → 首次采集」
分节，每节都写了**命令**、**期望输出**和**失败时先查什么**。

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

默认 2048 段 = 48 MB，2 MHz 输入下约 1 s 的缓冲。没换内核时驱动会自动回退到 255。
