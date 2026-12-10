# `board/system/systemd/` —— systemd 单元（systemd 板用）

两个 unit，本身很薄：真正干活的还是 `/etc/init.d/` 下的脚本，这里只负责“按依赖顺序拉起、崩了自动重启、开机自启”。

> 上层说明见 [`../README.md`](../README.md)；两套自启怎么选见那里。

## 文件一览

| 文件 | 类型 | 作用 |
|---|---|---|
| `tlu-dma.service` | `Type=oneshot` + `RemainAfterExit=yes` | `ExecStart=/etc/init.d/tlu-dma start`，装驱动并启动环；`Before=tlu-web.service` 保证先于 Web |
| `tlu-web.service` | `Type=forking` + `PIDFile=/var/run/tlu-web.pid` | `ExecStart=/etc/init.d/tlu-web start`；`Restart=on-failure`、`RestartSec=3`；`After=network.target tlu-dma.service` |

## 能跑的命令（在板子上）

```sh
# 安装
cp board/system/systemd/*.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now tlu-dma tlu-web

# 日常
systemctl status  tlu-dma tlu-web
systemctl restart tlu-web
systemctl stop    tlu-web
systemctl disable tlu-web          # 临时关掉开机自启

# 看日志（服务起不来时比 /var/log 更全）
journalctl -u tlu-web -n 50 --no-pager
journalctl -u tlu-dma  -b
```

## 注意

- **不要同时建 rc 链接**：systemd 板子上如果没有 `multi-user.target` 的 sysv 兼容层，链接会被忽略；如果有，就会起两份、抢 8080 端口。判断方法：`ps -p 1 -o comm=` 是 `systemd` 就只用这一套。
- 改过 `/etc/default/tlu-web` 或 `/etc/default/tlu-dma` 后要 `systemctl restart tlu-web`（改环深则 `restart tlu-dma`），`reload` 不会重读参数。
- `tlu-web.service` 是 `forking` 类型，依赖 `/var/run/tlu-web.pid`；如果服务起不来先确认 init 脚本能单独跑通（`/etc/init.d/tlu-web start`）。
- 卸载：`systemctl disable --now tlu-web tlu-dma && rm /etc/systemd/system/tlu-*.service && systemctl daemon-reload`。
