# `board/system/etc-initd/` —— 服务脚本

两个 `/etc/init.d/` 风格脚本，支持 `start | stop | restart | status`，参数读取 `/etc/default/`。systemd 单元内部同样调用这两个脚本。

## 文件一览

| 文件 | 作用 |
|---|---|
| `tlu-dma` | 加载 DMA 模块并启动环；读取 `/etc/default/tlu-dma`；按 `2048 → 255 → 128` 自动降级；日志写入 `/var/log/tlu-dma.log` |
| `tlu-web` | 启动 Web 服务；读取 `/etc/default/tlu-web`；pid 写入 `/var/run/tlu-web.pid`，日志写入 `/var/log/tlu-web.log` |

## 命令（板子上执行）

```sh
cp board/system/etc-initd/tlu-dma /etc/init.d/ && chmod +x /etc/init.d/tlu-dma
cp board/system/etc-initd/tlu-web /etc/init.d/ && chmod +x /etc/init.d/tlu-web
cp board/system/etc-default/tlu-dma /etc/default/tlu-dma
cp board/system/etc-default/tlu-web /etc/default/tlu-web

/etc/init.d/tlu-dma  start | stop | restart | status
/etc/init.d/tlu-web  start | stop | restart | status

dmesg | grep -a "cyclic DMA"
cat /var/log/tlu-web.log
cat /var/run/tlu-web.pid && ls /proc/$(cat /var/run/tlu-web.pid)
```

## 说明

- 启动顺序：先 `tlu-dma`，后 `tlu-web`。
- `tlu-dma status` 异常时查看 `/var/log/tlu-dma.log`；若出现 `2048 segments rejected`，说明内核未打补丁。
- 脚本兼容 `sh` 与 `busybox ash`；通过 ssh 调用时确保 `/sbin` 在 PATH 中。
