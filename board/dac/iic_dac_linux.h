#ifndef IIC_DAC_LINUX_H
#define IIC_DAC_LINUX_H

/* =============================================================
 * iic_dac_linux.h —— Linux(Petalinux) 用户态版本
 *
 * 逐行对应 iic_dac_vitis.h（Vitis 裸机版, 已在板上验证通过）,
 * 仅替换访问层: Xil_Out32/Xil_In32 -> /dev/mem + mmap。
 *
 * 与裸机版的差异只有三处, 均已标注 [LINUX]:
 *   1. 寄存器访问走 mmap("/dev/mem")
 *   2. xil_printf -> printf
 *   3. 针对用户态抢占增加: 超时分级返回 + 失败软复位重试
 *
 * 用法示例:
 *   dac_init();                    // 上电初始化 IIC（含首次配置）
 *   dac_set_voltage(0, 0.65f);     // DA1_CHA = 0.65V
 *
 * 通道编号 0~7:
 *   0=DA1_CHA 1=DA1_CHB 2=DA1_CHC 3=DA1_CHD
 *   4=DA2_CHA 5=DA2_CHB 6=DA2_CHC 7=DA2_CHD
 *
 * 注意: 需要 root 权限运行（/dev/mem）
 * ============================================================= */

/*
 * _DEFAULT_SOURCE: 让 glibc 暴露 usleep()/MAP_FAILED 等 POSIX/BSD 声明。
 * gcc 默认 -std=gnu11 下 features.h 已经把它定义成 1, 直接 #define 会触发
 * "_DEFAULT_SOURCE redefined" warning; 而 -std=c99 这类严格模式下它又不会被自动定义,
 * 所以这里必须保留、但要加守卫: 未定义时才补上。
 */
#ifndef _DEFAULT_SOURCE
#define _DEFAULT_SOURCE
#endif
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <fcntl.h>
#include <unistd.h>
#include <errno.h>
#include <sys/mman.h>

/* 裸机版的 u8/u16/u32/s32 类型 */
typedef uint8_t  u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef int32_t  s32;

/* IIC 基地址 */
#define IIC_BASEADDR    0x41600000u

#define SOFTR           0x040
#define CR              0x100
#define SR              0x104
#define TX_FIFO         0x108

#define IIC_CR_EN           (1 << 0)
#define IIC_CR_TX_FIFO_RST  (1 << 1)
#define IIC_CR_MSMS         (1 << 2)
#define IIC_CR_TX           (1 << 3)

#define IIC_SR_TX_FIFO_EMPTY (1 << 7)
#define IIC_SR_TX_FIFO_FULL  (1 << 4)
#define IIC_SR_BUSY          (1 << 2)

#define IIC_TIMEOUT_MAX  2000

/* [LINUX] 失败重试次数（用户态抢占可能导致偶发超时, 重试即可恢复） */
#define DAC_RETRY_MAX    3

/************************ DAC 参数配置区 ************************/
#define DAC_VREF        1.3f

#define DA1_ADDR        0x3E
#define DA2_ADDR        0x26

#define DAC_CH_A        0x18
#define DAC_CH_B        0x19
#define DAC_CH_C        0x1A
#define DAC_CH_D        0x1B

// DA1 四路上电默认输出电压（dac_init 时写入）
#define DA1_VOLT_CHA    0.65f
#define DA1_VOLT_CHB    1.3f
#define DA1_VOLT_CHC    1.3f
#define DA1_VOLT_CHD    1.3f

// DA2 四路上电默认输出电压（dac_init 时写入）
#define DA2_VOLT_CHA    1.3f
#define DA2_VOLT_CHB    1.3f
#define DA2_VOLT_CHC    1.3f
#define DA2_VOLT_CHD    1.3f

/************************ 转换宏（原有逻辑完全保留） ************************/
#define VOLT_TO_DAC(v)  ( ( (v) >= DAC_VREF ) ? 0xFFFF : (u16)( (v) / DAC_VREF * 65536.0f + 0.5f ) )
#define DAC_HIGH(v)     (u8)( VOLT_TO_DAC(v) >> 8 )
#define DAC_LOW(v)      (u8)( VOLT_TO_DAC(v) & 0xFF )
#define VOLT_TO_MV(v)   (u32)( (v) * 1000 + 0.5f )

/************************ 阈值电压计算（基于DAC码值D） ************************/
// 公式：Vth = (2.6 * D) / 65536 - 1.3  单位：V
// 转换为毫伏(mV)整数输出，支持负值
#define DAC_D_TO_THRESH_MV(d)  ( (s32)( (2.6f * (d)) / 65536.0f * 1000.0f + 0.5f ) - 1300 )

/* =============================================================
 * [LINUX] 寄存器访问层: /dev/mem + mmap 替代 Xil_Out32/Xil_In32
 * ============================================================= */
static volatile u32 *g_iic_regs = NULL;   /* 映射后的寄存器虚拟基址 */
static int           g_mem_fd  = -1;     /* /dev/mem 文件描述符     */

#define MAP_PAGE_SIZE  4096u

/* 打开 /dev/mem 并映射（幂等, 重复调用安全） */
static inline int Iic_MapRegs(u32 base_addr)
{
    void *virt;

    if (g_iic_regs != NULL)
        return 0;                        /* 已映射 */

    g_mem_fd = open("/dev/mem", O_RDWR | O_SYNC);
    if (g_mem_fd < 0) {
        perror("open /dev/mem (run as root)");
        return -1;
    }

    /* 0x41600000 已按 4K 页对齐 */
    if (base_addr & (MAP_PAGE_SIZE - 1)) {
        printf("base addr 0x%08x not page aligned\n", base_addr);
        close(g_mem_fd);
        g_mem_fd = -1;
        return -1;
    }

    virt = mmap(NULL, MAP_PAGE_SIZE, PROT_READ | PROT_WRITE,
                MAP_SHARED, g_mem_fd, (off_t)base_addr);
    if (virt == MAP_FAILED) {
        perror("mmap");
        close(g_mem_fd);
        g_mem_fd = -1;
        return -1;
    }

    g_iic_regs = (volatile u32 *)virt;
    return 0;
}

static inline void Iic_UnmapRegs(void)
{
    if (g_iic_regs != NULL) {
        munmap((void *)g_iic_regs, MAP_PAGE_SIZE);
        g_iic_regs = NULL;
    }
    if (g_mem_fd >= 0) {
        close(g_mem_fd);
        g_mem_fd = -1;
    }
}

static inline void Iic_WriteReg(u32 base, u32 offset, u32 data)
{
    (void)base;                          /* 物理基址固化在映射里 */
    g_iic_regs[offset / 4] = data;        /* 寄存器 32bit 排布 */
}

static inline u32 Iic_ReadReg(u32 base, u32 offset)
{
    (void)base;
    return g_iic_regs[offset / 4];
}

/************************ IIC 初始化（仅执行1次） ************************/
static inline int Iic_Init(u32 base_addr)
{
    if (Iic_MapRegs(base_addr) != 0)     /* [LINUX] 先映射寄存器 */
        return -1;

    Iic_WriteReg(base_addr, SOFTR, 0x0A);
    usleep(20);
    Iic_WriteReg(base_addr, CR, IIC_CR_EN | IIC_CR_TX_FIFO_RST);
    usleep(10);
    Iic_WriteReg(base_addr, CR, IIC_CR_EN);
    return 0;
}

/************************ IIC 主模式发送（按 PG090 标准流程） ************************/
/* PG090 v2.0 Chapter 3 "Programming Sequence → IIC Master Transmitter" 步骤8~11:
 *   8.  除最后一个字节外全部写入 TX_FIFO
 *   9.  等 TX FIFO 空(核已节流总线, SCL拉低)
 *   10. 清 MSMS —— 核将在"下一字节"发完后自动产生 STOP
 *   11. 写最后一个字节, 核发完它即 STOP, 释放总线
 *
 * 原裸机版顺序是"4字节全写完 → 等发空 → 清MSMS", 全部字节移完后清MSMS
 * 不会产生STOP, 核持续占用总线(SR=0xC4: 两FIFO全空+BB=1)。Vitis下
 * usleep(10)精确10us, 清MSMS时末字节恰好还在移位, 碰巧产生STOP;
 * Linux下usleep实际耗时更长, 碰巧的概率变成随机/全灭, 故重排。
 *
 * 返回: 0 成功; -1 FIFO FULL 超时; -2 FIFO EMPTY 超时; -3 BUSY 超时 */
static inline int Iic_MasterSend(u32 base_addr, u8 *send_buf, u32 len)
{
    u32 timeout = 0;
    u32 i;

    if (len == 0)
        return 0;

    /* 开工前若总线仍忙(上次传输未正常STOP):
     * SOFTR软复位会清除核内的BB标志(PG090 SOFTR一节), 用Iic_Init完成 */
    if (Iic_ReadReg(base_addr, SR) & IIC_SR_BUSY) {
        Iic_Init(base_addr);
        if (Iic_ReadReg(base_addr, SR) & IIC_SR_BUSY) {
            printf("  [dbg] bus busy before start, SR=0x%08x\n",
                   Iic_ReadReg(base_addr, SR));
            return -3;
        }
    }

    // 复位TX FIFO
    Iic_WriteReg(base_addr, CR, IIC_CR_EN | IIC_CR_TX_FIFO_RST);
    usleep(5);
    Iic_WriteReg(base_addr, CR, IIC_CR_EN);

    // 置MSMS生成START，进入主发送模式
    Iic_WriteReg(base_addr, CR, IIC_CR_EN | IIC_CR_MSMS | IIC_CR_TX);

    // 步骤8: 除最后一个字节外全部写入TX FIFO
    for (i = 0; i < len - 1; i++) {
        timeout = 0;
        while ((Iic_ReadReg(base_addr, SR) & IIC_SR_TX_FIFO_FULL) && (timeout < IIC_TIMEOUT_MAX)) {
            timeout++;
            usleep(1);
        }
        if (timeout >= IIC_TIMEOUT_MAX) {
            printf("  [dbg] TX_FIFO_FULL stuck, SR=0x%08x\n",
                   Iic_ReadReg(base_addr, SR));
            return -1;
        }
        Iic_WriteReg(base_addr, TX_FIFO, send_buf[i]);
    }

    // 步骤9: 等TX FIFO空。注意TX_FIFO_Empty置位时末字节可能还在输出
    // 流水线/移位中(PG090 SR位描述), 再等一个字节时间(~9个SCL时钟,
    // 100kHz下约90us)确保核进入节流态(SCL被拉低等数据)
    timeout = 0;
    while (!(Iic_ReadReg(base_addr, SR) & IIC_SR_TX_FIFO_EMPTY) && (timeout < IIC_TIMEOUT_MAX)) {
        timeout++;
        usleep(1);
    }
    if (timeout >= IIC_TIMEOUT_MAX) {
        printf("  [dbg] TX_FIFO_EMPTY stuck, SR=0x%08x\n",
               Iic_ReadReg(base_addr, SR));
        return -2;
    }
    usleep(100);

    // 步骤10: 节流态下清MSMS —— 核在下一字节(即末字节)发完后自动STOP
    Iic_WriteReg(base_addr, CR, IIC_CR_EN);

    // 步骤11: 写最后一个字节
    timeout = 0;
    while ((Iic_ReadReg(base_addr, SR) & IIC_SR_TX_FIFO_FULL) && (timeout < IIC_TIMEOUT_MAX)) {
        timeout++;
        usleep(1);
    }
    if (timeout >= IIC_TIMEOUT_MAX) {
        printf("  [dbg] TX_FIFO_FULL stuck (last byte), SR=0x%08x\n",
               Iic_ReadReg(base_addr, SR));
        return -1;
    }
    Iic_WriteReg(base_addr, TX_FIFO, send_buf[len - 1]);

    // 等待STOP发出、总线空闲
    timeout = 0;
    while ((Iic_ReadReg(base_addr, SR) & IIC_SR_BUSY) && (timeout < IIC_TIMEOUT_MAX)) {
        timeout++;
        usleep(1);
    }
    if (timeout >= IIC_TIMEOUT_MAX) {
        printf("  [dbg] BUSY stuck, SR=0x%08x\n",
               Iic_ReadReg(base_addr, SR));
        return -3;
    }

    return 0;
}

/************************ 通道地址映射表 ************************/
// 索引 0~7: DA1_CHA..CHD, DA2_CHA..CHD
static const u8 dac_dev_addr[8] = {
    DA1_ADDR, DA1_ADDR, DA1_ADDR, DA1_ADDR,
    DA2_ADDR, DA2_ADDR, DA2_ADDR, DA2_ADDR
};
static const u8 dac_ch_cmd[8] = {
    DAC_CH_A, DAC_CH_B, DAC_CH_C, DAC_CH_D,
    DAC_CH_A, DAC_CH_B, DAC_CH_C, DAC_CH_D
};

/************************ 单通道电压设置（核心接口） ************************/
// ch: 0~7 (0-3=DA1_CHA..CHD, 4-7=DA2_CHA..CHD)
// volt: 输出电压，单位 V，范围 [0, DAC_VREF]，越界自动钳位
// 返回: 0 成功, -1 失败（通道号非法或 IIC 传输超时）
// [LINUX] 失败后软复位控制器并重试 DAC_RETRY_MAX 次
static inline int dac_set_voltage(u32 ch, float volt)
{
    u8 pkt[4];
    int retry, rc = -1;

    if (ch >= 8) {
        printf("dac_set_voltage: bad channel %d (0-7)\r\n", ch);
        return -1;
    }
    if (volt < 0.0f)          volt = 0.0f;        // 负值钳位到 0V
    if (volt >= DAC_VREF)     volt = DAC_VREF;    // VOLT_TO_DAC 内部同样处理

    pkt[0] = dac_dev_addr[ch];
    pkt[1] = dac_ch_cmd[ch];
    pkt[2] = DAC_HIGH(volt);
    pkt[3] = DAC_LOW(volt);

    for (retry = 0; retry < DAC_RETRY_MAX; retry++) {
        rc = Iic_MasterSend(IIC_BASEADDR, pkt, 4);
        if (rc == 0)
            break;
        /* 失败后软复位控制器核(SOFTR同时清除BB标志)再重试 */
        Iic_Init(IIC_BASEADDR);
    }

    if (rc != 0) {
        printf("CH%d: IIC fail (rc=%d, retried %d)\r\n", ch, rc, DAC_RETRY_MAX);
        return -1;
    }

    printf("CH%d: DAC set to %d mV | threshold %d mV\r\n",
           ch, VOLT_TO_MV(volt), DAC_D_TO_THRESH_MV(VOLT_TO_DAC(volt)));
    return 0;
}

/************************ 上电初始化 + 默认电压批量配置 ************************/
// 初始化 IIC 控制器，并按 DAC 参数配置区的默认值写入 8 个通道。
// 之后主程序可随时调用 dac_set_voltage() 修改任意通道。
static inline int dac_init(void)
{
    const float def_volt[8] = {
        DA1_VOLT_CHA, DA1_VOLT_CHB, DA1_VOLT_CHC, DA1_VOLT_CHD,
        DA2_VOLT_CHA, DA2_VOLT_CHB, DA2_VOLT_CHC, DA2_VOLT_CHD
    };
    int i;

    if (Iic_Init(IIC_BASEADDR) != 0)
        return -1;

    for (i = 0; i < 8; i++) {
        dac_set_voltage(i, def_volt[i]);
    }
    return 0;
}

#endif /* IIC_DAC_LINUX_H */
