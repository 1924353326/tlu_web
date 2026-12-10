# `board/driver/` —— 环形 DMA 驱动（板上编译）

PL 每个周期产生一段 24 KB 的原始记录（1 条 24 B × 1024 条 = 24576 B）。这个驱动把那段数据用 AXI DMA（scatter-gather 循环模式）搬进 DDR 里一个环，用户态 `mmap /dev/tlu_dma` 直接读，全程不落盘、不走 SD。

> 上层说明见 [`../README.md`](../README.md)；环深原理见 [`../../docs/DMA环深上限-255与内核补丁.md`](../../docs/DMA环深上限-255与内核补丁.md)。

## 文件一览

| 文件 | 作用 | 说明 |
|---|---|---|
| `tlu_dma_cyclic.c` | 驱动源码：申请环、建 S/G 描述符、`START/STOP/GET_INFO` ioctl、`mmap` 支持 | 改了要重编（`.ko` 不入库） |
| `Makefile` | 板上编译用（`KERNELDIR := /lib/modules/$(uname -r)/build`） | 换内核才动 |

模块参数：

| 参数 | 默认 | 含义 |
|---|---|---|
| `num_periods` | 2048 | 环里放几个周期（段）。`2048 × 24576 B ≈ 48 MB`，按 2 MHz 事件率约 1 秒缓冲 |
| `period_size` | 24576 | 每段字节数，必须和 PL 的周期大小一致 |
| `user_cached` | 1 | 用户态 `mmap` 是否走 cacheable（快 2~3 倍，`memcpy` 约 290 MB/s vs 100 MB/s） |

## 能跑的命令（在板子上）

```sh
# 1) 拷源码并编译（必须带 KCFLAGS，否则报 isb/armv7 不支持）
mkdir -p /root/tlu/driver && cp board/driver/* /root/tlu/driver/
cd /root/tlu/driver
make -C /lib/modules/$(uname -r)/build M=$PWD KCFLAGS='-march=armv7-a -mtune=cortex-a9'

# 2) 装卸
insmod ./tlu_dma_cyclic.ko num_periods=2048 period_size=24576 user_cached=1
rmmod tlu_dma_cyclic
# 也可以走服务脚本（会读 /etc/default/tlu-dma）
/etc/init.d/tlu-dma start | stop | restart | status

# 3) 看结果
ls -l /dev/tlu_dma
cat /sys/module/tlu_dma_cyclic/parameters/{num_periods,period_size,user_cached}
dmesg | tail -5
```

`dmesg` 里正常的两行：

```
TLU cyclic DMA ready: 2048 x 24576 bytes ... 49152 KB ring, userspace mmap cacheable
TLU cyclic DMA started: 2048 periods
```

## 注意

- **环深 > 255 需要打过补丁的内核**：`drivers/dma/xilinx/xilinx_dma.c` 的 `XILINX_DMA_NUM_DESCS` 默认 255，`prep_dma_cyclic()` 不可能拿到更多描述符。没打补丁就会报 `prep_dma_cyclic failed`，服务脚本自动降级 `2048 → 255 → 128`。
- `num_periods` 是模块参数，**加载后不可改**（`sysfs` 里是只读的），要换得 `rmmod` 再 `insmod`。
- `insmod`/`rmmod` 在 `/sbin`，通过某些 ssh/脚本调用时要写全路径或先 `export PATH=/sbin:$PATH`。
- 环越大越能容忍网络卡顿，但占的是 CMA（这块板 `cma=64M`，实测 2048 段 48 MB 没问题，4095 段 96 MB 会 `dmam_alloc_coherent` 失败 `-12`）。
