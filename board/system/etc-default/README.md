# `board/system/etc-default/` —— 服务参数

供 `/etc/init.d/` 脚本读取。修改后需重启对应服务。

## 文件一览

| 文件 | 安装位置 | 变量 |
|---|---|---|
| `tlu-dma` | `/etc/default/tlu-dma` | `TLU_DMA_NUM_PERIODS`（默认 2048）、`TLU_DMA_PERIOD_SIZE`（24576）、`TLU_DMA_USER_CACHED`（1）、`TLU_DMA_DIR`（默认 `/root/tlu/driver`） |
| `tlu-web` | `/etc/default/tlu-web` | `TLU_WEB_PORT`（8080）、`TLU_WEB_BIND`（0.0.0.0）、`TLU_WEB_TOKEN`（可选，写操作口令） |

## 常用操作（板子上执行）

```sh
cat /etc/default/tlu-dma
cat /etc/default/tlu-web

# 修改环深后重启
sed -i 's/^TLU_DMA_NUM_PERIODS=.*/TLU_DMA_NUM_PERIODS=1024/' /etc/default/tlu-dma
/etc/init.d/tlu-dma restart
cat /sys/module/tlu_dma_cyclic/parameters/num_periods

# 修改端口
sed -i 's/^TLU_WEB_PORT=.*/TLU_WEB_PORT=9090/' /etc/default/tlu-web

# 设置写口令
echo 'TLU_WEB_TOKEN=your_password' >> /etc/default/tlu-web
/etc/init.d/tlu-web restart
```

## 说明

- 文件使用 `KEY=value` 格式，不要添加多余空格或引号。
- 设置 `TLU_WEB_TOKEN` 后，写接口需要携带 token，读取页面不受影响。
- 环深受 CMA 限制，本板 `cma=64M`，2048 段（48 MiB）可用。
