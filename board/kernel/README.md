# `board/kernel/` —— 内核镜像

原厂内核 `XILINX_DMA_NUM_DESCS=255`，DMA 环最多 255 段。本目录提供的 `image.ub-2048` 已将该值改为 4096，支持 2048 段（48 MiB）环。

相关文档：[`DMA环深上限-255与内核补丁.md`](../../docs/DMA环深上限-255与内核补丁.md)、[`kernel-dma-num-descs.patch`](../../tools/kernel-dma-num-descs.patch)。

## 文件一览

| 文件 | 说明 |
|---|---|
| `image.ub-2048` | 已打补丁的内核镜像（4,137,640 B），md5 `cc88a7929fa7cd0283dde6bc067e2b10` |

## 使用（板子上执行，先备份）

确认启动分区：

```sh
ls /efi/image.ub 2>/dev/null && echo "布局 A: /efi" || echo "布局 B: boot 分区"
```

布局 A：

```sh
cp /efi/image.ub /efi/image.ub.bak-$(date +%Y%m%d)
cp board/kernel/image.ub-2048 /efi/image.ub && sync
md5sum /efi/image.ub
reboot
```

布局 B：

```sh
mkdir -p /mnt/boot && mount /dev/mmcblk0p1 /mnt/boot
cp /mnt/boot/image.ub /mnt/boot/image.ub.bak-$(date +%Y%m%d)
cp board/kernel/image.ub-2048 /mnt/boot/image.ub && sync
umount /mnt/boot && reboot
```

验证：

```sh
uname -a
insmod /root/tlu/driver/tlu_dma_cyclic.ko num_periods=2048
dmesg | grep -a "cyclic DMA"
# 期望：TLU cyclic DMA ready: 2048 x 24576 bytes ... 49152 KB ring
```

## 说明

- 替换前务必保存原镜像；若无法启动，可通过串口查看日志并恢复备份。
- 更换内核后需重新编译驱动模块。
- 两块板可分别使用不同内核；未打补丁的板子环深会自动降级。
