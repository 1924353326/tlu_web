# `board/system/systemd/` —— systemd 单元

两个单元调用 `/etc/init.d/` 下的脚本，负责依赖顺序、自动重启与开机自启。

## 文件一览

| 文件 | 作用 |
|---|---|
| `tlu-dma.service` | `Type=oneshot`、`RemainAfterExit=yes`；调用 `/etc/init.d/tlu-dma start`；`Before=tlu-web.service` |
| `tlu-web.service` | `Type=forking`、`PIDFile=/var/run/tlu-web.pid`；调用 `/etc/init.d/tlu-web start`；`Restart=on-failure`、`RestartSec=3`、`After=network.target tlu-dma.service` |

## 命令（板子上执行）

```sh
cp board/system/systemd/*.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now tlu-dma tlu-web

systemctl status tlu-dma tlu-web
systemctl restart tlu-web
systemctl stop tlu-web
systemctl disable tlu-web

journalctl -u tlu-web -n 50 --no-pager
journalctl -u tlu-dma -b
```

## 说明

- 不要同时配置 rc 链接，以免重复启动。
- 修改 `/etc/default/` 中的参数后需要 `systemctl restart tlu-web`（或 `tlu-dma`）。
- 服务无法启动时，可先单独执行 `/etc/init.d/tlu-web start` 检查脚本本身。
- 卸载：`systemctl disable --now tlu-web tlu-dma && rm /etc/systemd/system/tlu-*.service && systemctl daemon-reload`。
