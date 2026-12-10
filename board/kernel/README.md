# `board/kernel/` —— 打过补丁的内核镜像（跑 2048 环必须刷）

原厂内核里 `XILINX_DMA_NUM_DESCS` 是 **255**，所以 DMA 环最多 255 段（≈6 MB，2 MHz 下只够 125 ms）。这个目录里的 `image.ub` 是把该宏改成 **4096** 之后重新编译打包的内核 + 设备树，刷上去才能用 2048 段（48 MB）。

> 原理与补丁见 [`../../docs/DMA环深上限-255与内核补丁.md`](../../docs/DMA环深上限-255与内核补丁.md) 和 [`../../tools/kernel-dma-num-descs.patch`](../../tools/kernel-dma-num-descs.patch)。
> 上层说明见 [`../README.md`](../README.md)。

## 文件一览

| 文件 | 作用 | 说明 |
|---|---|---|
| `image.ub-2048` | 打过 `XILINX_DMA_NUM_DESCS=4096` 的内核镜像（内核 + 设备树打包），2026-11-12 构建，4,137,640 B | md5 `cc88a7929fa7cd0283dde6bc067e2b10` |

## 能跑的命令（在板子上，先备份再刷）

两种启动布局，先判断自己是哪种：

```sh
ls /efi/image.ub 2>/dev/null && echo "布局 A: /efi" || echo "布局 B: boot 分区"
```

**布局 A（`/efi` 是 FAT 启动分区，systemd 板的常见布局）**

```sh
cp /efi/image.ub /efi/image.ub.bak-$(date +%Y%m%d)     # 备份
cp board/kernel/image.ub-2048 /efi/image.ub && sync
md5sum /efi/image.ub                                    # 应等于 cc88a7929fa7cd0283dde6bc067e2b10
reboot
```

**布局 B（内核在第一个分区）**

```sh
mkdir -p /mnt/boot && mount /dev/mmcblk0p1 /mnt/boot
cp /mnt/boot/image.ub /mnt/boot/image.ub.bak-$(date +%Y%m%d)
cp board/kernel/image.ub-2048 /mnt/boot/image.ub && sync
umount /mnt/boot && reboot
```

**刷完验证**

```sh
uname -a                                  # 构建时间应是 2026-11-12（原来是 11-05）
insmod /root/tlu/driver/tlu_dma_cyclic.ko num_periods=2048
dmesg | grep -a "cyclic DMA"
# 期望: TLU cyclic DMA ready: 2048 x 24576 bytes ... 49152 KB ring
```

## 注意

- **刷错内核会起不来**，串口（115200 8N1）能看到 U-Boot/内核报错。所以务必留 `.bak`，最坏情况用 SD 卡重做。
- 两块板的内核要**一致**：只有一块打了补丁时，那块能跑 2048 环，另一块会自动降到 255。
- 换内核后**驱动必须重编**（`board/driver/`），旧 `.ko` 会报 `version magic` 不匹配。
- 这个文件 4 MB，放在 git 里是有意的（让别人拿到就能刷）；`.gitattributes` 里标了 `*.ub binary`，别让它被当成文本做行尾转换。
