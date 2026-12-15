# `board/system/` —— 开机自启配置

提供 sysvinit 与 systemd 两套启动配置，同一块板只需启用其中一套。

## 目录

| 目录 | 内容 | 安装位置 |
|---|---|---|
| `etc-initd/` | `tlu-dma`（加载驱动）、`tlu-web`（启动 Web） | `/etc/init.d/` |
| `etc-default/` | 两个服务的参数 | `/etc/default/` |
| `systemd/` | `tlu-dma.service`、`tlu-web.service` | `/etc/systemd/system/` |

## 判断启动方式

```sh
ps -p 1 -o comm=          # systemd 或 init
ls /run/systemd/system    # 存在则为 systemd
```

## 安装

一键安装：

```sh
bash board/install.sh
```

手工安装：

```sh
cp board/system/etc-initd/tlu-dma   /etc/init.d/ && chmod +x /etc/init.d/tlu-dma
cp board/system/etc-initd/tlu-web   /etc/init.d/ && chmod +x /etc/init.d/tlu-web
cp board/system/etc-default/tlu-dma /etc/default/tlu-dma
cp board/system/etc-default/tlu-web /etc/default/tlu-web

# systemd
cp board/system/systemd/*.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now tlu-dma tlu-web

# sysvinit
for r in 2 3 4 5; do
  ln -sf ../init.d/tlu-dma  /etc/rc$r.d/S98tlu-dma
  ln -sf ../init.d/tlu-web  /etc/rc$r.d/S99tlu-web
done
```

启动顺序为先 `tlu-dma` 后 `tlu-web`。

## 说明

- 修改 `/etc/default/*` 后需重启对应服务。
- 如需临时禁用开机自启，使用 `systemctl disable tlu-web` 或删除 rc 链接。
- 日志：`/var/log/tlu-web.log`，pid：`/var/run/tlu-web.pid`。
