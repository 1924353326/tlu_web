# `board/system/etc-initd/` —— sysvinit 服务脚本

两个 `/etc/init.d/` 风格的脚本，`start|stop|restart|status` 四件套，参数从 `/etc/default/` 读。**systemd 板子也会用到它们**：那两个 `.service` 单元内部执行的就是这两个脚本。

> 上层说明见 [`../README.md`](../README.md)；装法见 [`../../README.md`](../../README.md)。

## 文件一览

| 文件 | 作用 | 关键行为 |
|---|---|---|
| `tlu-dma` | 开机装 DMA 驱动并启动环 | 读 `/etc/default/tlu-dma`；按 `TLU_DMA_NUM_PERIODS` 试装，失败自动降级 `2048 → 255 → 128`；用 `tlu-dma-probe` 验证能不能 `START`；状态写 `/var/log/tlu-dma.log` |
| `tlu-web` | 起停 Web 服务 | 读 `/etc/default/tlu-web`；用 `python3 /opt/tlu-web/tlu_web.py` 起；pid 写 `/var/run/tlu-web.pid`；日志写 `/var/log/tlu-web.log` |

## 能跑的命令（在板子上）

```sh
# 安装（连同参数文件）
cp board/system/etc-initd/tlu-dma /etc/init.d/ && chmod +x /etc/init.d/tlu-dma
cp board/system/etc-initd/tlu-web /etc/init.d/ && chmod +x /etc/init.d/tlu-web
cp board/system/etc-default/tlu-dma /etc/default/tlu-dma
cp board/system/etc-default/tlu-web /etc/default/tlu-web

# 日常
/etc/init.d/tlu-dma  start | stop | restart | status
/etc/init.d/tlu-web  start | stop | restart | status

# 看结果
dmesg | grep -a "cyclic DMA"          # 驱动装没装、环多大
cat /var/log/tlu-web.log              # Web 起没起
cat /var/run/tlu-web.pid && ls /proc/$(cat /var/run/tlu-web.pid)
```

## 注意

- 顺序不能反：**先 dma 后 web**。Web 启动时会打开 `/dev/tlu_dma`，先起 Web 会报「DMA 不可用」。
- `tlu-dma status` 返回非 0 时先看 `/var/log/tlu-dma.log` 里的 `2048 segments rejected`（说明内核没打补丁，见 `board/kernel/`）。
- 这两个脚本用 `sh` 兼容写法，`busybox ash` 也能跑；通过 ssh 一条命令调用时记得带上 `/sbin` 的路径（`insmod` 在那）。
