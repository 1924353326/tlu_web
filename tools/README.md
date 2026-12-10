# `tools/` —— 内核补丁

只有一个文件：把 Linux 内核里 Xilinx AXI DMA 的描述符池从 **255 改成 4096**。不打它，DMA 环永远超不过 255 段（≈6 MB，2 MHz 下只够 125 ms）。

> 为什么要改、改完怎么用见 [`../docs/DMA环深上限-255与内核补丁.md`](../docs/DMA环深上限-255与内核补丁.md)；现成打过补丁的镜像在 [`../board/kernel/`](../board/kernel/README.md)。

## 文件一览

| 文件 | 作用 | 影响面 |
|---|---|---|
| `kernel-dma-num-descs.patch` | `drivers/dma/xilinx/xilinx_dma.c` 里 `#define XILINX_DMA_NUM_DESCS 255` → `4096` | 描述符池大小；环深上限从 255 提到 4095 |

## 能跑的命令（在 PetaLinux 工程里，不是板子上）

```sh
# 1) 进内核源码树（PetaLinux 2019.2 的共享工作目录）
cd <plnx-proj>/build/tmp/work-shared/<machine>/kernel-source

# 2) 打补丁
patch -p1 < /path/to/tools/kernel-dma-num-descs.patch

# 3) 确认
grep -n "define XILINX_DMA_NUM_DESCS" drivers/dma/xilinx/xilinx_dma.c
# 期望: ...:176:#define XILINX_DMA_NUM_DESCS 4096

# 4) 重编内核并重新打包镜像（PetaLinux 工程根）
petalinux-build -c kernel
petalinux-build -c device-tree
# 产物: images/linux/image.ub
```

**验证补丁是否生效（板子上）**

```sh
insmod /root/tlu/driver/tlu_dma_cyclic.ko num_periods=2048
dmesg | grep -a "cyclic DMA"
# 出现 "2048 x 24576 ... 49152 KB" 才算真的生效；
# 出现 "prep_dma_cyclic failed" 就说明还在用 255 的内核。
```

## 注意

- 补丁只提高**上限**，实际用多少仍由驱动参数 `num_periods` 决定（1…4095）。
- 别直接改成超大值（比如 65536）：`XILINX_DMA_NUM_DESCS` 决定的是驱动里数组大小和内存占用，4096 已经足够，再大只是浪费 CMA。
- 打补丁后**驱动必须重编**（`board/driver/`），并且两块板内核要一致，否则只有一块能用 2048 环。
