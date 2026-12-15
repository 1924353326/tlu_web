# `docs/img/` —— 文档截图

| 文件 | 内容 | 引用位置 |
|---|---|---|
| `dash-reset.png` | 仪表盘：时钟源切换、KPI、曲线、8 路计数、两个复位按钮 | 使用手册 §4.1 |
| `net-bin-csv.png` | 以太网直传：`.bin` 解包、断号检查、CSV 导出 | 使用手册 §4.7 |
| `wr-term.png` | WR 同步：命令与流式终端 | 使用手册 §4.11 |
| `trig-edge.png` | 触发逻辑：8 路边沿、脉冲展宽/延迟、内部触发间隔 | 使用手册 §4.4 |

文档校验（仓库根目录）：

```powershell
python dev\check_doc.py
```

说明：手册以相对路径 `img/xxx.png` 引用这些图片，文件名不要修改。
