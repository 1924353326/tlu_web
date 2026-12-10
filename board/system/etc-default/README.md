# `board/system/etc-default/` —— 两个服务的参数文件

`/etc/default/` 下的两个纯文本文件，被 `etc-initd/` 里的脚本 `source` 进去。改完 `restart` 才生效。

> 上层说明见 [`../README.md`](../README.md)。

## 文件一览

| 文件 | 装到板上 | 变量 |
|---|---|---|
| `tlu-dma` | `/etc/default/tlu-dma` | `TLU_DMA_NUM_PERIODS`（环深，默认 2048）、`TLU_DMA_PERIOD_SIZE`（每段字节，24576）、`TLU_DMA_USER_CACHED`（1 = cacheable mmap）、`TLU_DMA_DIR`（驱动源码/模块目录，默认 `/root/tlu/driver`） |
| `tlu-web` | `/etc/default/tlu-web` | `TLU_WEB_PORT`（默认 8080）、`TLU_WEB_BIND`（默认 `0.0.0.0`）、`TLU_WEB_TOKEN`（给写操作加口令，留空 = 不校验） |

## 能跑的命令（在板子上）

```sh
cat /etc/default/tlu-dma            # 看当前值
cat /etc/default/tlu-web

# 改环深（加载后不能热改，要 restart）
sed -i 's/^TLU_DMA_NUM_PERIODS=.*/TLU_DMA_NUM_PERIODS=1024/' /etc/default/tlu-dma
/etc/init.d/tlu-dma restart
cat /sys/module/tlu_dma_cyclic/parameters/num_periods

# 改端口
sed -i 's/^TLU_WEB_PORT=.*/TLU_WEB_PORT=9090/' /etc/default/tlu-web

# 打开写口令（前端要跟着配，或直接用 curl 带 Authorization）
echo 'TLU_WEB_TOKEN=你的口令' >> /etc/default/tlu-web
/etc/init.d/tlu-web restart
```

## 注意

- 这些文件是 `sh` 语法（`KEY=value`，**不要**写空格和引号包裹整行），写错了脚本会直接起不来。
- `TLU_WEB_TOKEN` 一旦设置，所有写接口都要带 token；只是看页面不受影响。
- 环深不是越大越好：这块板 `cma=64M`，2048 段（48 MB）是实测能稳的上限，4095 段（96 MB）会申请失败。
