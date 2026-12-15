# 融合White Rabbit协议的通用触发逻辑单元Web控制台软件

TLU 采集板的 Web 控制台与以太网直传工具链。板端为 Zynq Linux，浏览器访问 `http://<板子IP>:8080/` 即可配置触发、查看状态，并将 24 B 事件记录实时传输到电脑。

- 板端：Python 3 标准库 `http.server` + cyclic DMA 内核模块。
- 电脑端：PowerShell 部署/采集脚本 + Python 接收/解包脚本。
- 全链路无第三方依赖。

```
浏览器 ──HTTP/SSE──> tlu_web.py ──/dev/mem──> AXI-Lite 寄存器（cfg 可写 / sts 只读）
                          └──mmap /dev/tlu_dma──> DDR 环 ──TCP──> net-recv.py ──> .bin
串口 UARTLite ──────────────────────────────> WR 白兔核（uart_async 壳体命令）
```

## 快速开始

**板端安装（Web + 驱动 + 自启）**

```bash
cd /root/tlu-web
bash board/install.sh
```

安装参数与步骤见 [`docs/一键安装说明.md`](docs/一键安装说明.md)，卸载使用 `bash board/uninstall.sh`。

**电脑端（诊断 / 部署 / 提交）**

```powershell
.\pc\doctor.ps1
.\pc\deploy.ps1
.\pc\push.ps1 -Message "更新说明"
```

## 目录结构

| 路径 | 作用 |
|---|---|
| `board/install.sh`、`board/uninstall.sh` | 板端安装与卸载 |
| `board/` | 板端运行文件：Web 应用、寄存器表 JSON、驱动源码、启动脚本、内核镜像 |
| `pc/doctor.ps1`、`pc/deploy.ps1`、`pc/push.ps1` | 电脑端脚本入口（逻辑位于 `pc/tlu.ps1`） |
| `pc/` | 部署、采集、解包脚本 |
| `tools/kernel-dma-num-descs.patch` | 将内核 DMA 描述符池从 255 改为 4096 |
| `docs/一键安装说明.md` | 安装脚本流程与参数 |
| `docs/使用手册.md` | 页面功能、操作步骤、故障排查 |
| `docs/DMA环深上限-255与内核补丁.md` | DMA 环深限制与内核补丁 |
| `DEPLOY.md` | 手动分步部署清单 |

每个目录下都有 `README.md`，说明目录用途、文件作用与可直接执行的命令。

## 安装后使用

```powershell
.\pc\tlu.ps1 doctor
.\pc\tlu.ps1 init
.\pc\tlu.ps1 capture -Seconds 30
```

浏览器打开 `http://192.168.1.50:8080/`。板子 IP 变化时，修改 `config.json` 的 `boards` 对应条目（见 `docs/使用手册.md` §8.1）。

**多板管理**：在 `config.json` 的 `boards` 中添加条目。`deploy`、`doctor` 默认针对清单中的每一块板执行；只操作一块时使用 `-Board 2`。

## 使用须知

1. **上电后 cfg 全 0**：触发链未开启，需要先执行「一键初始化」或 `tlu.ps1 init`。
2. **时间戳需区分时基**：White Rabbit 锁定后为 TAI；否则为板载晶振的本地时基，页面会标注「本地时基（非 UTC）」。

事件记录固定 24 B（3×u64）：`[evttype:4][var:12][sec:22][subsec:26] | [evt_no:32][t0..t3] | [t4..t7][status:6][anchor:26]`。
DMA 每 24576 B（1024 条）为一个周期，`period_size` 不可更改。

## DMA 环深

| 内核 | 最大段数 | 缓冲 |
|---|---|---|
| 原厂（`XILINX_DMA_NUM_DESCS=255`） | 255 | 6 MB |
| 打补丁后（4096，`board/kernel/image.ub-2048`） | 4095 | 96 MB |

默认 2048 段 = 48 MB，2 MHz 输入下约 1 s 缓冲。未更换内核时使用 `--periods 255`（或由驱动自动回退）。

## 许可

内部项目。
