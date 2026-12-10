# `board/system/` —— 开机自启（sysvinit 与 systemd 两套，二选一）

板子可能是 PetaLinux 老的 sysvinit，也可能是带 systemd 的新 rootfs，所以这里两套都留。**同一块板只启用一套**，混用会出现两个进程抢 8080 端口。

> 上层说明见 [`../README.md`](../README.md)；装机流程见 [`../../docs/一键安装说明.md`](../../docs/一键安装说明.md)。

## 三个子目录

| 子目录 | 内容 | 装到板上 |
|---|---|---|
| `etc-initd/` | 两个 sysvinit 服务脚本：`tlu-dma`（装驱动）、`tlu-web`（起 Web） | `/etc/init.d/` |
| `etc-default/` | 两个脚本的参数文件 | `/etc/default/` |
| `systemd/` | 两个 unit：`tlu-dma.service`、`tlu-web.service`（内部仍是调 init.d 脚本） | `/etc/systemd/system/` |

## 先判断这块板用哪套

```sh
ps -p 1 -o comm=          # 输出 systemd → 用 systemd/；输出 init → 用 etc-initd/ + rc 链接
ls /run/systemd/system    # 存在 → systemd
```

## 一键装（推荐）

```sh
bash board/install.sh                 # 会自动判断：systemd 就装 unit 并 enable，否则建 rc2-5 链接
```

## 手工装（install.sh 之外的复盘用法）

```sh
# 公共：脚本 + 参数
cp board/system/etc-initd/tlu-dma   /etc/init.d/ && chmod +x /etc/init.d/tlu-dma
cp board/system/etc-initd/tlu-web   /etc/init.d/ && chmod +x /etc/init.d/tlu-web
cp board/system/etc-default/tlu-dma /etc/default/tlu-dma
cp board/system/etc-default/tlu-web /etc/default/tlu-web

# A) systemd 板
cp board/system/systemd/*.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now tlu-dma tlu-web

# B) sysvinit 板（rc2-5 都要建，否则换运行级就不启动）
for r in 2 3 4 5; do
  ln -sf ../init.d/tlu-dma  /etc/rc$r.d/S98tlu-dma
  ln -sf ../init.d/tlu-web  /etc/rc$r.d/S99tlu-web
done
```

启动顺序是 `tlu-dma` 先、`tlu-web` 后（`S98` < `S99`；systemd 里 `Before=tlu-web.service`），因为 Web 启动时会去读 `/dev/tlu_dma`。

## 注意

- 改过 `/etc/default/*` 之后要 `restart` 才生效（`systemctl restart tlu-web` 或 `/etc/init.d/tlu-web restart`）。
- 想临时关掉开机自启：`systemctl disable tlu-web`，别直接删脚本。
- 日志：`/var/log/tlu-web.log`（服务起不来先看它）；pid：`/var/run/tlu-web.pid`。
