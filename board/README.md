# `board/` —— 板端文件

这里存放部署到板子上的文件：根目录下的运行文件与安装脚本，以及 `dac/`、`driver/`、`kernel/`、`system/` 子目录中的驱动源码、内核镜像、辅助工具和服务脚本。

## 文件一览

| 文件 | 作用 | 修改后 |
|---|---|---|
| `index.html` | 前端页面（单文件，11 个视图） | 推送后刷新浏览器即可，无需重启服务 |
| `tlu_web.py` | HTTP/SSE 服务：路由、寄存器写、命令、推流 | 需 `py_compile` 并重启服务 |
| `tlu_hw.py` | 硬件访问：寄存器映射、阈值 DAC、DMA 环、TCP 推流、记录解析 | 同上 |
| `tlu_wr.py` | White Rabbit 访问：寄存器窗口、UARTLite 终端 | 同上 |
| `tlu_regmap.py` | 寄存器表加载器 | 同上 |
| `regmap-tlu.json` | TLU 寄存器数据（cfg 40 + sts 64） | 推送并重启 |
| `regmap-wr.json` | WR 寄存器数据（子块、白名单、状态码） | 同上 |
| `install.sh` | 一键安装：驱动、运行文件、服务、DAC 工具、自启 | 更换板子或重刷镜像后使用 |
| `uninstall.sh` | 卸载（支持 `--keep-app`、`--keep-driver`、`--keep-aux`、`--keep-all`） | — |
| `make-manifest.sh` | 重新生成 `manifest.md5` | 修改运行文件或驱动源码后运行 |
| `manifest.md5` | 校验和清单（9 项） | 由 `make-manifest.sh` 生成 |
| `net-send.py` | 命令行推流工具 | 不使用网页时 |
| `rate-probe.py` | 事件率 / FIFO 水位探针 | 检查吞吐 |
| `tlu-dma-probe` | DMA 环启动自检 | 由服务脚本调用 |

## 常用命令（板子上执行）

```sh
cd /root/tlu-web                       # 仓库根目录
sh board/install.sh                    # 安装（幂等）
sh board/install.sh --check            # 只校验 manifest.md5
sh board/install.sh --no-driver --no-autostart --no-start
sh board/uninstall.sh                  # 卸载
sh board/make-manifest.sh              # 重新生成校验和
python3 board/tlu_web.py               # 前台运行 Web（默认端口 8080）
python3 board/net-send.py --help
python3 board/rate-probe.py -h
```

## 说明

- 7 个运行文件需同时更新；`install.sh --check` 会报告缺失或不匹配的文件。
- 修改板端数据时请修改仓库文件后重新部署，不要直接修改 `/opt/tlu-web/`。
- 子目录为源码与资源归档，安装脚本会负责复制到板端对应位置。
