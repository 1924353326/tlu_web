# `board/` —— 板端（Zynq PS 上跑的东西）

这里的东西最终都要出现在板子上。分两类：

- **根下这些文件**：7 个运行文件 + 安装/卸载 + 辅助工具，`install.sh` 一把装完；
- **四个子目录**：`dac/`、`driver/`、`kernel/`、`system/`，是**归档位置**（源码、二进制、内核、服务脚本），由 `install.sh` 装到板上对应路径，`pc\tlu.ps1 deploy` 只推根下那 7 个运行文件 + 4 个辅助文件。

> 上层说明见 [`../README.md`](../README.md)；用法见 [`../docs/使用手册.md`](../docs/使用手册.md)。

## 文件一览

| 文件 | 作用 | 什么时候动它 |
|---|---|---|
| `index.html` | 整个前端（单文件、无构建、无外部依赖，11 个视图） | 只改界面时只推它，刷新页面即生效，**不用重启服务** |
| `tlu_web.py` | HTTP + SSE 服务（Python 3.5 标准库）：路由、写寄存器、跑壳命令、开推流 | 改完要 `py_compile` + 重启服务 |
| `tlu_hw.py` | 硬件抽象：`/dev/mem` 寄存器窗、AXI IIC（阈值 DAC）、`/dev/tlu_dma` 环、TCP 推流、`.bin` 记录解码 | 同上 |
| `tlu_wr.py` | White Rabbit 访问层：`0x80080000` 窗口 + AXI-UARTLite 9600 壳命令 + 流式终端缓冲 | 同上 |
| `tlu_regmap.py` | 寄存器表加载器：读下面两个 JSON，经 `/api/meta`、`/api/regmap` 给前端 | 改 JSON 结构时 |
| `regmap-tlu.json` | ★ TLU 侧寄存器数据源：`cfg` 40 + `sts` 64 + 逐位说明 | 只改文案时推它 + 重启 |
| `regmap-wr.json` | ★ WR 侧数据源：8 个子块基址/字数/名字/说明、可写白名单、状态码表、波特率 | 同上 |
| `install.sh` | **一键装机**：驱动、7 个运行文件、服务、DAC 工具、开机自启；幂等，重复跑不重复编译 | 换板子、重刷镜像后 |
| `uninstall.sh` | 卸载（`--keep-app` / `--keep-driver` / `--keep-aux` / `--keep-all`） | 清理板子 |
| `make-manifest.sh` | 重新生成 `manifest.md5` | 改过上面 7 个运行文件或驱动源码后 |
| `manifest.md5` | 9 条校验和（7 运行文件 + `driver/tlu_dma_cyclic.c` + `driver/Makefile`） | 由 `make-manifest.sh` 生成，别手改 |
| `net-send.py` | 命令行推流器（不依赖 Web，SSH 里直接跑） | 不想开网页时 |
| `rate-probe.py` | 事件率 / FIFO 水位探针（判断 PL 到底多快） | 排查吞吐、丢数 |
| `tlu-dma-probe` | 环启动自检：试 `START`，失败就返回非 0，让服务脚本降级 | 一般不用手动跑 |

## 能跑的命令（都在板子上）

```sh
cd /root/wr_tlu_web                # 仓库根（按你实际解压位置）

sh board/install.sh                # 装（幂等）
sh board/install.sh --check        # 只校验 board/manifest.md5，不装
sh board/install.sh --no-driver --no-autostart --no-start   # 只铺文件
sh board/install.sh --port 8080 --periods 2048 --period-size 24576
sh board/uninstall.sh              # 卸（默认全卸，可用 --keep-* 保留）

sh board/make-manifest.sh          # 改过运行文件后重算校验和

python3 board/tlu_web.py           # 前台跑 Web（调试用，默认 :8080）
python3 board/net-send.py --help   # 命令行推流
python3 board/rate-probe.py -h     # 事件率探针
```

## 注意

- 7 个运行文件**缺一不可**（`install.sh --check` 会告诉你是哪个缺）；`index.html` 与 `tlu_*.py` 要同批次更新，版本号不一致时 `/api/meta` 会显示 `tlu-web/1.0` 之外的值。
- `board/` 里的 `.py`/`.json` 会被 `install.sh` 拷到 `/opt/tlu-web/`；**不要**在板上直接改 `/opt/tlu-web/` 里的文件，改仓库再部署，否则下次部署就覆盖了。
- 子目录里放的是源码和归档，不是运行时位置，别把 `dac/tlu_regtool` 之类直接 `chmod` 到 `/etc`。
