# `board/driver/` —— 环形 DMA 驱动

将 PL 每周期输出的 24576 B 记录（1024 条 × 24 B）通过 AXI DMA cyclic 模式搬入 DDR 环形缓冲，用户态通过 `mmap` 访问 `/dev/tlu_dma`。

## 文件一览

| 文件 | 作用 |
|---|---|
| `tlu_dma_cyclic.c` | 驱动源码：申请环、描述符、`START/STOP/GET_INFO` ioctl、`mmap` |
| `Makefile` | 板端编译用 |

模块参数：

| 参数 | 默认 | 说明 |
|---|---|---|
| `num_periods` | 2048 | 环内周期数，2048 × 24576 B = 48 MiB |
| `period_size` | 24576 | 每周期字节数，与 PL 一致 |
| `user_cached` | 1 | 用户态 mmap 是否使用 cacheable 映射 |

## 编译与使用（板子上执行）

```sh
mkdir -p /root/tlu/driver && cp board/driver/* /root/tlu/driver/
cd /root/tlu/driver
make -C /lib/modules/$(uname -r)/build M=$PWD KCFLAGS='-march=armv7-a -mtune=cortex-a9'

insmod ./tlu_dma_cyclic.ko num_periods=2048 period_size=24576 user_cached=1
rmmod tlu_dma_cyclic

/etc/init.d/tlu-dma start | stop | restart | status

ls -l /dev/tlu_dma
cat /sys/module/tlu_dma_cyclic/parameters/{num_periods,period_size,user_cached}
dmesg | tail -5
```

正常日志：

```
TLU cyclic DMA ready: 2048 x 24576 bytes ... 49152 KB ring, userspace mmap cacheable
TLU cyclic DMA started: 2048 periods
```

## 说明

- 环深超过 255 需要使用打过补丁的内核（`XILINX_DMA_NUM_DESCS=4096`），见 `docs/DMA环深上限-255与内核补丁.md`。未打补丁时启动会失败，服务脚本按 2048→255→128 自动降级。
- `num_periods` 为模块参数，加载后需 `rmmod` 再重新 `insmod` 修改。
- `insmod`/`rmmod` 位于 `/sbin`，脚本中需使用完整路径或设置 `PATH`。
- 环深受 CMA（`cma=64M`）限制，2048 段（48 MiB）可用，更大可能分配失败。
