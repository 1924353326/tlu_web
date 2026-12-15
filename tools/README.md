# `tools/` —— 内核补丁

将内核 `drivers/dma/xilinx/xilinx_dma.c` 中的 `XILINX_DMA_NUM_DESCS` 从 255 改为 4096，使 DMA 环深上限提高到 4095 段。

相关文档：[`DMA环深上限-255与内核补丁.md`](../docs/DMA环深上限-255与内核补丁.md)；已编译镜像：[`board/kernel/`](../board/kernel/README.md)。

## 文件一览

| 文件 | 作用 |
|---|---|
| `kernel-dma-num-descs.patch` | 修改 `XILINX_DMA_NUM_DESCS` 为 4096 |

## 使用（PetaLinux 工程中）

```sh
cd <plnx-proj>/build/tmp/work-shared/<machine>/kernel-source
patch -p1 < /path/to/tools/kernel-dma-num-descs.patch
grep -n "define XILINX_DMA_NUM_DESCS" drivers/dma/xilinx/xilinx_dma.c
# 期望：176:#define XILINX_DMA_NUM_DESCS 4096

petalinux-build -c kernel
petalinux-build -x package
```

产物位于 `images/linux/image.ub`。

板端验证：

```sh
insmod /root/tlu/driver/tlu_dma_cyclic.ko num_periods=2048
dmesg | grep -a "cyclic DMA"
# 出现 "2048 x 24576 ... 49152 KB" 表示生效
```

## 说明

- 补丁提高的是上限，实际环深由 `num_periods` 决定（1…4095）。
- 4096 已满足需求，更大的值会增加 CMA 占用。
- 打过补丁的内核需重新编译 DMA 驱动模块。
