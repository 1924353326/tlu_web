# `board/dac/` —— 阈值电压 DAC 的 C 版批量写工具

网页「阈值电压」页要把 8 路 DAC 写成一组值，Python 逐路走 `/sys/bus/i2c` 一次要 1 秒以上；这个 C 程序直接 `ioctl(I2C_RDWR)` 批量发，8 路约 **12 ms**，所以它是默认路径。缺了它服务会退化到 `native`（慢，且实测会失败），页面会提示 `backend=native`。

> 上层说明见 [`../README.md`](../README.md)；DAC/阈值用法见 [`../../docs/使用手册.md`](../../docs/使用手册.md) §4.6。

## 文件一览

| 文件 | 作用 | 说明 |
|---|---|---|
| `tlu_regtool` | **ARM 二进制**（板上直接跑）：寄存器读写 + DAC 批量写/读 | 安装到 `/home/root/ps-tlu/tlu_reg_demo/tlu_regtool` |
| `tlu_regtool.c` | 源码（单文件，含 I2C 时序、DAC 码值换算） | 想改行为时改它，交叉编译后替换二进制 |
| `iic_dac_linux.h` | Linux `i2c-dev` 头文件（编译依赖） | 只在编译时用 |

## 能跑的命令（在板子上）

```sh
# 打印用法（不带参数）
/home/root/ps-tlu/tlu_reg_demo/tlu_regtool

# 看寄存器 / 读写单个寄存器
./tlu_regtool list cfg
./tlu_regtool list sts
./tlu_regtool w   <reg> <val>
./tlu_regtool rmw <reg> <mask> <val>
./tlu_regtool set <reg> <bit>
./tlu_regtool clr <reg> <bit>
./tlu_regtool watch <reg> [poll_ms]

# DAC 子命令（volt / thr）的用法，直接不带参数跑
./tlu_regtool volt
./tlu_regtool thr
```

网页上对应的入口是 `/api/thr/scan`、`/api/thr/write`（批量写 8 路）。调用成功时 `/api/thr/scan` 返回 `backend=regtool`；返回 `native` 就说明这个目录里的二进制没装上。

## 注意

- 板上跑之前要确认 AXI IIC 已在设备树里（`ls /dev/i2c-*`，本项目是 `/dev/i2c-0`）。
- 这个二进制是 **ARM 32 位、动态链接 glibc**，和板子上的 PetaLinux 2019.2 匹配；换镜像/换工具链就要重编。
- 只是在网页上点「写入阈值」不需要手动跑它，`install.sh` / `deploy` 会自动装。
