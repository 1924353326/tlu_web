# `pc/` —— 电脑端脚本（Windows PowerShell）

负责连接板子、部署文件、接收数据与离线解码。`tlu.ps1` 为总控脚本，配置文件位于仓库根 `config.json`（`boards[]` 为多板清单）。

## 文件一览

| 文件 | 作用 |
|---|---|
| `tlu.ps1` | 总控：`doctor` / `info` / `deploy` / `capture` / `decode` / `serve` / `init` / `switch`，支持 `-Board n`、`-All` |
| `_tlu-common.ps1` | 公共函数（读取配置、SSH/串口、md5、`Get-TluTargets`） |
| `doctor.ps1` | 环境检查（等价于 `tlu.ps1 doctor`），支持 `-Board n` |
| `deploy.ps1` | 上传 7 个运行文件与辅助文件并校验 md5（等价于 `tlu.ps1 deploy`） |
| `push.ps1` | 提交并推送仓库到 GitHub（`-Message` 指定提交说明） |
| `net-recv.py` | 接收端：监听 TCP、接收 24 B 记录并写入 `.bin`，可选 `--csv` |
| `decode-bin.py` | 离线解码 `.bin` → CSV / 摘要 |
| `bin2csv.py` | 解包 `.bin` → CSV，支持 `--limit`、`--gaps-only` |
| `board-init.py` | 通过串口配置板子网络 |
| `serial-login-run.ps1` | 串口登录并执行命令 |
| `serial-read.ps1` | 查看串口输出 |

## 常用命令（仓库根目录）

```powershell
.\pc\tlu.ps1 doctor
.\pc\tlu.ps1 doctor -Board 2
.\pc\tlu.ps1 info

.\pc\tlu.ps1 deploy
.\pc\tlu.ps1 deploy -Board 1

.\pc\tlu.ps1 capture -Seconds 10
python pc\net-recv.py --port 5001 --out captures\run1.bin --seconds 30 --arm

.\pc\tlu.ps1 decode captures\run1.bin captures\run1.csv
python pc\bin2csv.py captures\run1.bin -o run1.csv --limit 10000
python pc\bin2csv.py captures\run1.bin --gaps-only

.\pc\tlu.ps1 serve

.\pc\serial-read.ps1 -Port COM7 -Seconds 10
.\pc\serial-login-run.ps1 -Port COM7 -Command "ifconfig eth0"
```

## 说明

- `net-recv.py` 的 `--out` 为文件路径，目录不存在会自动创建；`--seconds` 到时退出。
- 推流前接收端需先启动（板子连接超时约 5 s），`capture` 会自动先启动接收端。
- `config.json` 中每块板可配置独立的 SSH 账号口令。
- 所有 IP 和端口均来自 `config.json`。
