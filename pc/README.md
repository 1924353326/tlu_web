# `pc/` —— 在电脑上跑的东西（Windows PowerShell 为主）

负责“连板子、推文件、收数据、离线解码”。`tlu.ps1` 是总控，其它脚本要么被它调用，要么是独立小工具。配置全在仓库根的 `config.json`（`boards[]` 多板清单）。

> 上层说明见 [`../README.md`](../README.md)；完整用法见 [`../docs/使用手册.md`](../docs/使用手册.md)。

## 文件一览

| 文件 | 作用 | 什么时候用 |
|---|---|---|
| `tlu.ps1` | **总控**：`doctor` / `info` / `deploy` / `capture` / `decode` / `serve` / `init` / `switch`；支持 `-Board n`、`-All` | 日常都用它 |
| `_tlu-common.ps1` | 公共函数（读 config、SSH/串口、md5、`Get-TluTargets`），被其它脚本 dot-source | 不直接跑 |
| `doctor.ps1` | 一键体检（= `tlu.ps1 doctor`），可 `-Board n` | 换电脑/换板子后 |
| `deploy.ps1` | 一键部署（= `tlu.ps1 deploy`），7 个运行文件 + 4 个辅助，逐个校验 md5 | 改完板端文件 |
| `push.ps1` | 推单个文件到板上（带备份与 md5 校验） | 只改了一个文件时 |
| `net-recv.py` | PC 端接收器：监听 TCP、收 24 B 记录流、写 `.bin`（可 `--csv` 直接出 CSV） | 「以太网直传」页的接收端 |
| `decode-bin.py` | 离线解码 `.bin` → CSV / 摘要（触发号连续性、时间） | 抓完数据后 |
| `bin2csv.py` | 解包 `.bin` → CSV（支持 `--limit`、`--gaps-only`） | 同上，更专注导出 |
| `board-init.py` | 串口初始化板子的 IP/网络（网页打不开、SSH 又不通时） | 板子网络被改乱 |
| `serial-login-run.ps1` | 串口登录并执行一条命令（SSH 完全不通时兜底） | 板子没网 |
| `serial-read.ps1` | 只读串口输出（看 U-Boot / 内核启动日志） | 板子起不来 |

## 能跑的命令（在仓库根，Windows PowerShell）

```powershell
# 体检 / 看板子清单
.\pc\tlu.ps1 doctor                 # 默认检查 config.json 里的每一块板
.\pc\tlu.ps1 doctor -Board 2        # 只查第 2 块
.\pc\tlu.ps1 info

# 部署（7 个运行文件 + 4 个辅助，md5 逐个核对）
.\pc\tlu.ps1 deploy
.\pc\tlu.ps1 deploy -Board 1

# 采集：先在电脑上起接收器，再让板子推
.\pc\tlu.ps1 capture -Seconds 10    # 会自动起 net-recv.py 并通知板子
python pc\net-recv.py --port 5001 --out captures\run1.bin --seconds 30 --arm

# 离线解码
.\pc\tlu.ps1 decode captures\run1.bin captures\run1.csv
python pc\bin2csv.py captures\run1.bin -o run1.csv --limit 10000
python pc\bin2csv.py captures\run1.bin --gaps-only      # 只看触发号不连续的行

# 仿真模式（没板子也能开页面）
.\pc\tlu.ps1 serve                  # http://127.0.0.1:8080

# 串口兜底
.\pc\serial-read.ps1 -Port COM7 -Seconds 10
.\pc\serial-login-run.ps1 -Port COM7 -Command "ifconfig eth0"
```

## 注意

- `net-recv.py` 的 `--out` 必须是**文件路径**（不是目录），目录不存在会自动建；`--seconds` 到点自动退出。
- 板子推流前接收器必须已经在等（板子连接超时约 5 s），所以 `capture` 会先起接收器再触发推流。
- `config.json` 里每块板可以有**不同的 SSH 口令**（老镜像 `root/root`，重刷后常见 `root/centos`），`doctor` 会告诉你是哪块连不上。
- 所有脚本都从 `config.json` 取 IP/端口/串口，别在命令行里硬编码地址。
