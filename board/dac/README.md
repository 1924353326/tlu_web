# `board/dac/` —— 阈值电压 DAC 批量写工具

网页「阈值电压」使用该 C 程序通过 `ioctl(I2C_RDWR)` 批量写入 8 路 DAC。缺少该文件时后端会使用 `native` 方式，速度较慢。

## 文件一览

| 文件 | 作用 |
|---|---|
| `tlu_regtool` | ARM 可执行文件：寄存器读写 + DAC 批量读写，安装到 `/home/root/ps-tlu/tlu_reg_demo/tlu_regtool` |
| `tlu_regtool.c` | 源码 |
| `iic_dac_linux.h` | Linux `i2c-dev` 头文件 |

## 命令（板子上执行）

```sh
/home/root/ps-tlu/tlu_reg_demo/tlu_regtool        # 查看用法
./tlu_regtool list cfg
./tlu_regtool list sts
./tlu_regtool w   <reg> <val>
./tlu_regtool rmw <reg> <mask> <val>
./tlu_regtool set <reg> <bit>
./tlu_regtool clr <reg> <bit>
./tlu_regtool watch <reg> [poll_ms]
./tlu_regtool volt
./tlu_regtool thr
```

对应接口：`/api/thr/scan`、`/api/thr/write`。`/api/thr/scan` 返回 `backend=regtool` 表示使用的是该工具。

## 说明

- 需要设备树中存在 AXI IIC 节点（`/dev/i2c-0`）。
- 二进制适用于 ARM 32 位、PetaLinux 2019.2 环境。
- 安装脚本会自动安装，无需手工操作。
