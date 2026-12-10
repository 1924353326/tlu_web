/*
 * tlu_regtool.c - TLU AXI4-Lite 寄存器交互配置工具 (Linux 板上运行)
 *
 * 功能: 内置全部 TLU 寄存器表(cfg 40 个 + sts 53 个), 交互式读写/位操作/
 *       状态面板/变化监视, 用于代替 devmem 逐个敲地址。
 *
 * 编译(板上): gcc -O2 -Wall -o tlu_regtool tlu_regtool.c
 * 运行:       ./tlu_regtool                 # 交互模式(需 root, /dev/mem)
 *             ./tlu_regtool -c "r TriggerVetoW"  # 单命令模式(脚本用)
 *
 * 寄存器依据: tlu_regs.h / TLU_WR寄存器映射.md,
 *             与 RTL 一致: CFG_REG_COUNT=40, STS_REG_COUNT=64, sts 基址 0xA0。
 * 地址规则:   cfg(N) @ N*4 (0x00~0x9C);  sts(N) @ 0xA0 + N*4 (0xA0~0x180)
 *             sts 实际使用到 sts(56): sts(53~56) 为 WR 绝对时间/同步状态,
 *             见 §时钟同步状态寄存器 (WrSecR / WrTimeStatR / PpsIntervalR /
 *             AlignedPpsCountR)。sts(57~63) 仍未用。
 *
 * 注意:
 *   - printf 全英文(串口防乱码), 注释保留中文
 *   - cfg 写入经 AXI->固件时钟域翻转握手同步, 生效延迟约数 us;
 *     sts 读回滞后固件域约 125~250ns, 高速计数器读回可能撕裂(非同一拍)
 *   - cfg(12) EventFifoCSR 与 cfg(26) TriggerMatch 是"值变化触发", 必须交替写
 *   - cfg(31) bit1 软复位是上升沿触发, 写 1 后要写回 0
 *   - HDMI 使能寄存器 cfg(32~36) 上电默认全 0(全关), PS 启动须写值复原
 */

#define _GNU_SOURCE

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>   /* strcasecmp */
#include <stdint.h>
#include <ctype.h>
#include <errno.h>
#include <signal.h>
#include <fcntl.h>
#include <unistd.h>
#include <time.h>
#include <sys/mman.h>
#include <sys/stat.h>   /* mkdir: 阈值状态文件目录 */
#include "iic_dac_linux.h"
/* ---------------- 基址与映射 ---------------- */

#define TLU_AXI_BASEADDR   0x40000000u
#define TLU_AXI_MAP_LEN    (4u * 1024u)     /* 实际寄存器区 ~0x184, 按页映射 */

static volatile uint8_t *g_vbase = NULL;    /* 映射后的虚拟基址 */
static int g_fd = -1;

static uint32_t reg_rd(unsigned off)
{
    return *(volatile uint32_t *)(g_vbase + off);
}

static void reg_wr(unsigned off, uint32_t val)
{
    *(volatile uint32_t *)(g_vbase + off) = val;
}

/*
 * 各通道当前设定值缓存, 单位是 DAC 输出域电压(V), 范围 0 ~ DAC_VREF(1.3V)。
 *
 * 两个电压域不要混:
 *   - DAC 输出域 Vdac: dac_set_voltage() 的入参, 0 ~ 1.3V
 *   - 物理阈值域 Vth : 板卡实测 Vth[mV] = 2000 * Vdac[V] - 1300
 *                      (Vdac=0.65V -> Vth=0mV; Vdac=1.3V -> Vth=1300mV)
 * volt 子命令走 DAC 域, thr 子命令走阈值域(内部做逆变换)。
 * 不能用 const: volt/thr 写成功后要更新缓存。
 * 初值 -1.0f 表示"本进程尚未设置过"(真实硬件值取决于上电/上一次运行)。
 */
#define CH_VOLT_UNKNOWN (-1.0f)

static float ch_volt[8] = {
    CH_VOLT_UNKNOWN, CH_VOLT_UNKNOWN, CH_VOLT_UNKNOWN, CH_VOLT_UNKNOWN,
    CH_VOLT_UNKNOWN, CH_VOLT_UNKNOWN, CH_VOLT_UNKNOWN, CH_VOLT_UNKNOWN,
};

/* DAC 是否可用: Iic_Init 失败时置 0, 此时 volt/thr 报"不可用", 其余命令照常 */
static int g_dac_ready = 0;

/*
 * 阈值状态的持久化("记忆")。
 *
 * 为什么要这个文件: 板上 DAC 是 AD5662 / AD5665R, 这两颗芯片**没有 I2C 回读**
 * (写进去的 16bit 值读不回来, Linux 的 ad5064 驱动也只用 dac_cache 软件缓存,
 *  注释里明确写 "chip does not support readback")。所以"回读阈值"只能回读
 *  **上次写进去的记录**, 不可能从硅片里读。
 *
 * 之前 ch_volt[] 只活在本进程内存里 -> 进程一退, 再跑 volt 查询就是
 * "not set in this session (unknown)"。现在每写成功一路就落盘, 下次启动先读回,
 * 于是 ./tlu_regtool 的 volt 查询、以及网页控制台的"从板子读"都能拿到上一次的值。
 *
 * 文件格式: 每行 "chN=<电压V>", N=0..7, 共 8 行。
 * 路径可用环境变量 TLU_DAC_STATE 覆盖(默认 /var/lib/tlu-web/dac_state)。
 */
#define DAC_STATE_FILE_DEFAULT "/var/lib/tlu-web/dac_state"

static int g_state_from_file = 0;   /* 1 = 当前 ch_volt 是从状态文件读回来的 */

static const char *dac_state_path(void)
{
    const char *p = getenv("TLU_DAC_STATE");
    return (p && *p) ? p : DAC_STATE_FILE_DEFAULT;
}

/* 读回上次写入的记录(不是硬件回读, 硬件读不回来) */
static void dac_state_load(void)
{
    FILE *f = fopen(dac_state_path(), "r");
    char line[256];
    int ch = 0;

    if (!f)
        return;
    while (ch < 8 && fgets(line, sizeof(line), f)) {
        char *eq = strchr(line, '=');
        if (!eq)
            continue;
        ch_volt[ch] = (float)strtod(eq + 1, NULL);
        ch++;
    }
    fclose(f);
    g_state_from_file = (ch == 8);
}

/* 每路写成功后调用: 把 8 路当前值整体落盘(原子性够用, 文件很小) */
static void dac_state_save(void)
{
    const char *path = dac_state_path();
    char dir[256];
    char *slash;
    FILE *f;
    int ch;

    snprintf(dir, sizeof(dir), "%s", path);
    slash = strrchr(dir, '/');
    if (slash) {
        *slash = '\0';
        if (dir[0])
            mkdir(dir, 0755);
    }
    f = fopen(path, "w");
    if (!f)
        return;                     /* 只读根文件系统等: 退化成内存态, 不报错 */
    for (ch = 0; ch < 8; ch++)
        fprintf(f, "ch%d=%.6f\n", ch, (double)ch_volt[ch]);
    fclose(f);
    g_state_from_file = 1;
}

/* 单行命令最多切多少个 token(volt/thr 批量形式用得多, 16 够 15 组 ch=v) */
#define MAX_ARG 16

/* ---------------- 寄存器表 ---------------- */

/*
 * 每项: 名字 / 偏移 / 属性('W'=cfg 可写, 'R'=sts 只读) / 描述
 * 名字可用 list 命令查, 大小写不敏感; 也接受 cfgN/stsN 索引或 0x 偏移。
 */
typedef struct {
    const char *name;
    unsigned    off;
    char        rw;
    const char *desc;
} reg_ent_t;

static const reg_ent_t g_regs[] = {
    /* ---- cfg 0~11: DUT / Shutter ---- */
    { "DUTMaskW",                  0x000, 'W', "cfg0  [7:0] DUT output enable mask" },
    { "IgnoreDUTBusyW",            0x004, 'W', "cfg1  [7:0] ignore DUT busy" },
    { "IgnoreShutterVetoW",        0x008, 'W', "cfg2  [0] ignore shutter veto" },
    { "DUTInterfaceModeW",         0x00C, 'W', "cfg3  2bit/DUT [15:0]: bit(2i)=1 AIDA, bit(2i+1)=AIDA no trig-num" },
    { "DUTInterfaceModeModifierW", 0x010, 'W', "cfg4  2bit/DUT [15:0]: bit(2i)=EUDET active veto" },
    { "ControlW",                  0x014, 'W', "cfg5  b0=enable_sequence, b1=enable_internal_cycle (needs RunActiveW=1)" },
    { "ShutterSelectW",            0x018, 'W', "cfg6  [2:0] Emin source select (accelerator_signals_i)" },
    { "InternalShutterPeriodW",    0x01C, 'W', "cfg7  [31:0] internal cycle period (40MHz ticks)" },
    { "ShutterOnTimeW",            0x020, 'W', "cfg8  [31:0] T1 threshold (shutter high)" },
    { "ShutterVetoOffTimeW",       0x024, 'W', "cfg9  [31:0] T2 threshold (veto release), must T1<T2<T3" },
    { "ShutterOffTimeW",           0x028, 'W', "cfg10 [31:0] T3 threshold (shutter low, veto re-assert)" },
    { "RunActiveW",                0x02C, 'W', "cfg11 [0] run enable, rising edge generates T0 pulse" },
    /* ---- cfg 12~15: buffer / formatter / trigger inputs ---- */
    { "EventFifoCSRW",             0x030, 'W', "cfg12 [31:0] FIFO+AXIS reset CMD, VALUE-CHANGE triggered (same value = no-op)" },
    { "ResetTimestampW",           0x034, 'W', "cfg13 [0] OBSOLETE: coarse ts is now reset by every PPS, cfg13 no longer affects it" },
    { "SerdesRstW",                0x038, 'W', "cfg14 b0=rst_iserdes, b1=clear ThrCount0~7R, b2=cal_idelay (readback only)" },
    { "InvertEdgeW",               0x03C, 'W', "cfg15 [7:0] 0=rising edge trigger, 1=falling edge trigger" },
    /* ---- cfg 16~30: trigger logic ---- */
    { "InternalTriggerIntervalW",  0x040, 'W', "cfg16 [31:0] <5=off, else interval=val-2 (160MHz cycles)" },
    { "TriggerVetoW",              0x044, 'W', "cfg17 [0] internal veto, 1=STOP triggers/records" },
    { "TriggerPattern_0_W",        0x048, 'W', "cfg18 [31:0] CFGLUT5 INIT (LUT0)" },
    { "TriggerPattern_1_W",        0x04C, 'W', "cfg19 [31:0] CFGLUT5 INIT (LUT1)" },
    { "TriggerPattern_2_W",        0x050, 'W', "cfg20 [31:0] CFGLUT5 INIT (LUT2)" },
    { "TriggerPattern_3_W",        0x054, 'W', "cfg21 [31:0] CFGLUT5 INIT (LUT3)" },
    { "TriggerPattern_4_W",        0x058, 'W', "cfg22 [31:0] CFGLUT5 INIT (LUT4)" },
    { "TriggerPattern_5_W",        0x05C, 'W', "cfg23 [31:0] CFGLUT5 INIT (LUT5)" },
    { "TriggerPattern_6_W",        0x060, 'W', "cfg24 [31:0] CFGLUT5 INIT (LUT6)" },
    { "TriggerPattern_7_W",        0x064, 'W', "cfg25 [31:0] CFGLUT5 INIT (LUT7)" },
    { "TriggerMatch_W",            0x068, 'W', "cfg26 [31:0] pattern RELOAD cmd, VALUE-CHANGE triggered (NOT an interval)" },
    { "PulseDelay0_W",             0x06C, 'W', "cfg27 5bit/ch low 32bit, bit[5i+4:5i], actual delay=val+1 (6.25ns)" },
    { "PulseDelay1_W",             0x070, 'W', "cfg28 high 32bit of 64bit PulseDelayWord (only low 40bit used)" },
    { "PulseStretch0_W",           0x074, 'W', "cfg29 5bit/ch low 32bit, bit[5i+4:5i], width=val cycles" },
    { "PulseStretch1_W",           0x078, 'W', "cfg30 high 32bit of 64bit PulseWidthWord" },
    /* ---- cfg 31~39: clocks / HDMI ---- */
    { "LogicRstW",                 0x07C, 'W', "cfg31 b0=logic rst (1-cycle pulse), b1=soft rst PLL (rising edge!), b2=clk_sel 0=xtal 1=WR" },
    { "HDMI_BusyEnW",              0x080, 'W', "cfg32 [7:0] HDMI busy out enable, power-on default 0x00" },
    { "HDMI_ContEnW",              0x084, 'W', "cfg33 [7:0] HDMI cont enable, power-on default 0x00 (orig wiring 0xFF)" },
    { "HDMI_TrigEnW",              0x088, 'W', "cfg34 [7:0] HDMI trig enable, power-on default 0x00 (orig wiring 0xFF)" },
    { "HDMI_SpareEnW",             0x08C, 'W', "cfg35 [7:0] HDMI spare enable, power-on default 0x00 (orig wiring 0xFF)" },
    { "HDMI_ClkEnW",               0x090, 'W', "cfg36 [7:0] HDMI clk enable, power-on default 0x00 (orig wiring 0xFF)" },
    { "cfg37",                     0x094, 'W', "cfg37 reserved (BLOCK_SIZE=8 alignment)" },
    { "cfg38",                     0x098, 'W', "cfg38 reserved" },
    { "cfg39",                     0x09C, 'W', "cfg39 reserved" },

    /* ---- sts 0~18: DUT / shutter / fifo / formatter ---- */
    { "DUTMasterR",                0x0A0, 'R', "sts0  [7:0] cfg(0) DUTMaskW readback" },
    { "IgnoreDUTBusyR",            0x0A4, 'R', "sts1  [7:0] cfg(1) readback" },
    { "IgnoreShutterVetoR",        0x0A8, 'R', "sts2  [0] cfg(2) readback" },
    { "DUTInterfaceModeR",         0x0AC, 'R', "sts3  [15:0] cfg(3) readback" },
    { "DUTInterfaceModeModifierR", 0x0B0, 'R', "sts4  [15:0] cfg(4) readback" },
    { "ControlR",                  0x0B4, 'R', "sts5  cfg(5) readback, b0=enable_sequence b1=enable_internal_cycle" },
    { "ShutterSelectR",            0x0B8, 'R', "sts6  [2:0] cfg(6) readback" },
    { "InternalShutterPeriodR",    0x0BC, 'R', "sts7  [31:0] cfg(7) readback" },
    { "ShutterOnTimeR",            0x0C0, 'R', "sts8  [31:0] cfg(8) T1 readback" },
    { "ShutterVetoOffTimeR",       0x0C4, 'R', "sts9  [31:0] cfg(9) T2 readback" },
    { "ShutterOffTimeR",           0x0C8, 'R', "sts10 [31:0] cfg(10) T3 readback" },
    { "RunActiveR",                0x0CC, 'R', "sts11 [0] cfg(11) readback" },
    { "EventFifoDataR",            0x0D0, 'R', "sts12 [31:0] FIFO dout mirror, reading does NOT pop (debug only)" },
    { "EventFifoFillLevelR",       0x0D4, 'R', "sts13 [12:0] rd_data_count in 64bit words, 8191=full" },
    { "EventFifoCSRR",             0x0D8, 'R', "sts14 b0=empty b1=almost_empty b2=almost_full b3=full b4=prog_full" },
    { "EventFifoFillLevelFlagsR",  0x0DC, 'R', "sts15 [0] prog_full only (name misleading, other bits are 0)" },
    { "Enable_Record_DataR",       0x0E0, 'R', "sts16 b0=trig b1=shutter b2=spill b[10:3]=8 edge events (default 0); no cfg" },
    { "CurrentTimestampLR",        0x0E4, 'R', "sts17 [31:0] 40MHz ticks elapsed in CURRENT SECOND (0..39999999), reset by each PPS = record w0[25:0] subsec source" },
    { "CurrentTimestampHR",        0x0E8, 'R', "sts18 [15:0] always 0 (counter wraps at 40000000, high bits never set)" },
    /* ---- sts 19~27: serdes / per-input counters ---- */
    { "SerdesRstR",                0x0EC, 'R', "sts19 b0=rst_iserdes b1=counter_reset b2=cal_idelay; b[4+2i]/b[5+2i]=IDELAY busy" },
    { "ThrCount0R",                0x0F0, 'R', "sts20 [31:0] ch0 count; ALWAYS counts rising edges (ignores InvertEdgeW)" },
    { "ThrCount1R",                0x0F4, 'R', "sts21 [31:0] ch1 count" },
    { "ThrCount2R",                0x0F8, 'R', "sts22 [31:0] ch2 count" },
    { "ThrCount3R",                0x0FC, 'R', "sts23 [31:0] ch3 count" },
    { "ThrCount4R",                0x100, 'R', "sts24 [31:0] ch4 count" },
    { "ThrCount5R",                0x104, 'R', "sts25 [31:0] ch5 count" },
    { "ThrCount6R",                0x108, 'R', "sts26 [31:0] ch6 count" },
    { "ThrCount7R",                0x10C, 'R', "sts27 [31:0] ch7 count" },
    /* ---- sts 28~46: trigger logic ---- */
    { "PostVetoTriggersR",         0x110, 'R', "sts28 [31:0] triggers passing veto (= event count, cleared by logic_reset or T0)" },
    { "PreVetoTriggersR",          0x114, 'R', "sts29 [31:0] triggers before veto" },
    { "InternalTriggerIntervalR",  0x118, 'R', "sts30 [31:0] cfg(16) POST-PROCESSING readback: 0 (off) or val-2" },
    { "TriggerVetoR",              0x11C, 'R', "sts31 cfg(17) readback, b0=internal veto state" },
    { "ExternalTriggerVetoR",      0x120, 'R', "sts32 [0] overall veto live (buffer_full|DUT_veto|shutter_veto)" },
    { "AuxTriggerCountR",          0x124, 'R', "sts33 [31:0] reserved, never incremented, always 0" },
    { "TriggerPattern_0_R",        0x128, 'R', "sts34 [31:0] cfg(18) readback" },
    { "TriggerPattern_1_R",        0x12C, 'R', "sts35 [31:0] cfg(19) readback" },
    { "TriggerPattern_2_R",        0x130, 'R', "sts36 [31:0] cfg(20) readback" },
    { "TriggerPattern_3_R",        0x134, 'R', "sts37 [31:0] cfg(21) readback" },
    { "TriggerPattern_4_R",        0x138, 'R', "sts38 [31:0] cfg(22) readback" },
    { "TriggerPattern_5_R",        0x13C, 'R', "sts39 [31:0] cfg(23) readback" },
    { "TriggerPattern_6_R",        0x140, 'R', "sts40 [31:0] cfg(24) readback" },
    { "TriggerPattern_7_R",        0x144, 'R', "sts41 [31:0] cfg(25) readback" },
    { "TriggerMatch_R",            0x148, 'R', "sts42 [31:0] cfg(26) readback (only bit0 functional)" },
    { "PulseDelay0_R",             0x14C, 'R', "sts43 [31:0] PulseDelayWord low 32bit readback" },
    { "PulseDelay1_R",             0x150, 'R', "sts44 [31:0] PulseDelayWord high 32bit readback" },
    { "PulseStretch0_R",           0x154, 'R', "sts45 [31:0] PulseWidthWord low 32bit readback" },
    { "PulseStretch1_R",           0x158, 'R', "sts46 [31:0] PulseWidthWord high 32bit readback" },
    /* ---- sts 47~52: clocks / HDMI ---- */
    { "LogicClocksCSR",            0x15C, 'R', "sts47 b0=all locked, b1=PLL0 locked, b2=clk_src (0=xtal 1=WR)" },
    { "HDMI_BusyEnR",              0x160, 'R', "sts48 [7:0] cfg(32) firmware-domain readback (real pin value)" },
    { "HDMI_ContEnR",              0x164, 'R', "sts49 [7:0] cfg(33) firmware-domain readback" },
    { "HDMI_TrigEnR",              0x168, 'R', "sts50 [7:0] cfg(34) firmware-domain readback" },
    { "HDMI_SpareEnR",             0x16C, 'R', "sts51 [7:0] cfg(35) firmware-domain readback" },
    { "HDMI_ClkEnR",               0x170, 'R', "sts52 [7:0] cfg(36) firmware-domain readback" },
    /* ---- sts 53~56: WR absolute time / PPS sync (wrTimeSync) ---- */
    { "WrSecR",                    0x174, 'R', "sts53 [31:0] WR absolute seconds (full 32bit TAI); record w0[47:26] carries only low 22bit (mod 2^22, ~48.5 days)" },
    { "WrTimeStatR",               0x178, 'R', "sts54 [31:26]=status b26 time_valid b27 wr_locked b28 aligned b29 pps_lost; [25:0]=subsec (40MHz tick 0..39999999)" },
    { "PpsIntervalR",              0x17C, 'R', "sts55 [31:0] 40MHz ticks between last two PPS, EXPECT exactly 40000000; drift = freq error" },
    { "AlignedPpsCountR",          0x180, 'R', "sts56 [31:0] consecutive anchored PPS (>=3 means aligned and stable)" },
};

#define REG_N (sizeof(g_regs) / sizeof(g_regs[0]))
#define STS_BASE 0xA0u

/* ---------------- 名字解析 ---------------- */

static const reg_ent_t *reg_lookup_by_off(unsigned off);

/*
 * 返回 NULL 或表项指针。支持三种写法:
 *   名字(大小写不敏感) / cfg5 或 sts13 (十进制索引) / 0x44 (原始偏移)
 */
static const reg_ent_t *reg_lookup(const char *s)
{
    size_t i;

    if (!s || !*s)
        return NULL;

    for (i = 0; i < REG_N; i++)
        if (strcasecmp(s, g_regs[i].name) == 0)
            return &g_regs[i];

    /* cfgN / stsN 索引 */
    if ((s[0] == 'c' || s[0] == 'C') && strncasecmp(s, "cfg", 3) == 0) {
        long idx = strtol(s + 3, NULL, 0);
        if (idx >= 0 && idx < 40)
            return reg_lookup_by_off((unsigned)(idx * 4));
    }
    if ((s[0] == 's' || s[0] == 'S') && strncasecmp(s, "sts", 3) == 0) {
        long idx = strtol(s + 3, NULL, 0);
        if (idx >= 0 && idx < 57)   /* sts 实际使用到 sts(56) */
            return reg_lookup_by_off(STS_BASE + (unsigned)(idx * 4));
    }

    /* 原始偏移 */
    if (s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) {
        long off = strtol(s, NULL, 16);
        if (off >= 0 && off < 0x184)
            return reg_lookup_by_off((unsigned)off);
    }
    return NULL;
}

static const reg_ent_t *reg_lookup_by_off(unsigned off)
{
    size_t i;
    for (i = 0; i < REG_N; i++)
        if (g_regs[i].off == off)
            return &g_regs[i];
    return NULL;
}

/* ---------------- 位域解码打印 ---------------- */

static void print_bits(uint32_t v)
{
    int b, first = 1;

    printf("  bits: ");
    for (b = 0; b < 32; b++) {
        if (v & (1u << b)) {
            printf("%s%d", first ? "" : ",", b);
            first = 0;
        }
    }
    if (first)
        printf("(none)");
    printf("\n");
}

/* 个别寄存器解码 */
static void decode_reg(const reg_ent_t *r, uint32_t v)
{
    switch (r->off) {
    case 0xD4: /* EventFifoFillLevelR */
        printf("  fifo words used: %u / 8192%s\n", v & 0x1FFF,
               (v & 0x1FFF) == 8191 ? " (FULL!)" : "");
        break;
    case 0xD8: /* EventFifoCSRR */
        printf("  %s%s%s%s%s\n",
               (v & 1u)  ? "EMPTY " : "",
               (v & 2u)  ? "ALMOST_EMPTY " : "",
               (v & 4u)  ? "ALMOST_FULL " : "",
               (v & 8u)  ? "FULL " : "",
               (v & 16u) ? "PROG_FULL " : "");
        break;
    case 0x120: /* ExternalTriggerVetoR */
        printf("  overall_veto=%d (buffer_full|DUT_veto|shutter_veto)\n", v & 1u);
        break;
    case 0x15C: /* LogicClocksCSR */
        printf("  locked=%d pll0=%d clk_src=%s\n  wr_clk62_5M_locked=%d\n", v & 1u, (v >> 1) & 1u,
               ((v >> 2) & 1u) ? "white_rabbit" : "xtal", (v >> 3) & 1u);
        break;
    case 0x44: /* TriggerVetoW */
        printf("  internal_veto=%d (1 = triggers/records STOPPED)\n", v & 1u);
        break;
    case 0x7C: /* LogicRstW */
        printf("  logic_rst=%d soft_rst=%d clk_sel=%s\n",
               v & 1u, (v >> 1) & 1u, ((v >> 2) & 1u) ? "WR" : "xtal");
        break;
    case 0x14: /* ControlW */
        printf("  enable_sequence=%d enable_internal_cycle=%d\n", v & 1u, (v >> 1) & 1u);
        break;
    /* ---- sts 53~56: WR absolute time ---- */
    case 0x174: /* WrSecR */
        printf("  sec=%u  low22=0x%06X (%u)  <- record w0[47:26] carries this low22\n",
               v, v & 0x3FFFFFu, v & 0x3FFFFFu);
        break;
    case 0x178: { /* WrTimeStatR: [31:26]=status, [25:0]=subsec */
        uint32_t st = (v >> 26) & 0x3Fu;
        uint32_t ss = v & 0x3FFFFFFu;
        printf("  time_valid=%d wr_locked=%d aligned=%d pps_lost=%d\n",
               (st >> 0) & 1u, (st >> 1) & 1u, (st >> 2) & 1u, (st >> 3) & 1u);
        printf("  subsec=%u (%.9f s, 40MHz tick, LSB 25ns)\n",
               ss, (double)ss * 25.0 / 1e9);
        if ((st & 1u) == 0)
            printf("  !! time_valid=0: timestamps NOT trustworthy "
                   "(do NOT use for cross-TLU absolute alignment)\n");
        if (((st >> 2) & 1u) == 0)
            printf("  !! aligned=0: fewer than 3 anchored PPS, still converging\n");
        break;
    }
    case 0x17C: /* PpsIntervalR */
        printf("  pps_interval=%u %s\n", v,
               (v == 40000000u) ? "OK (expect 40000000)"
               : "DEVIATION - check 62.5M->40M chain and WR link quality");
        break;
    case 0x180: /* AlignedPpsCountR */
        printf("  aligned_cnt=%u %s\n", v,
               (v >= 3u) ? "(aligned)" : "(NOT aligned yet, need >=3 PPS)");
        break;
    default:
        break;
    }
}

static void print_reg(const reg_ent_t *r)
{
    uint32_t v = reg_rd(r->off);

    printf("%-26s @0x%03x [%c] = 0x%08X (%u)\n",
           r->name, r->off, r->rw, v, v);
    print_bits(v);
    decode_reg(r, v);
    printf("    %s\n", r->desc);
}

/* ---------------- 命令实现 ---------------- */

static void cmd_help(void)
{
    printf(
    "commands:\n"
    "  h | help                    this help\n"
    "  l | list [cfg|sts]          list register table with current values\n"
    "  r <reg>                     read one register\n"
    "  w <reg> <val>               write + readback verify (val: dec or 0xhex)\n"
    "  rmw <reg> <mask> <val>      read-modify-write: r = (r & ~mask) | (val & mask)\n"
    "  set <reg> <bit>             set one bit\n"
    "  clr <reg> <bit>             clear one bit\n"
    "  fiforeset                   toggle cfg12 (event FIFO + AXIS reset)\n"
    "  patload                     toggle cfg26 (trigger pattern reload)\n"
    "  softreset                   pulse cfg31 bit1 (PLL soft reset 1->0)\n"
    "  switch                      switch WR / xtal\n"
    "  cmd_tlu_init_ext_trig_ch0    init ext trig ch0\n"
    "  status                      status dashboard (clock/fifo/veto/counters/ts)\n"
    "  volt <chlist> [v]               DAC domain: query, or set 0 ~ 1.3 V\n"
    "  thr <chlist> <v>                threshold domain: set -1.3 ~ +1.3 V\n"
    "                                  (Vth[mV] = 2000*Vdac - 1300)\n"
    "      <chlist> = all | 0 | 0,2,5 | 0-3 | 0,2-4,7\n"
    "      per-channel form: volt 0=0.65 7=1.3   /   thr 0=-1.0 7=1.0\n"
    "      e.g.  volt all 0.65    thr 0-3 0.5\n"
    "  watch <reg> [ms]            poll register, print on change (Ctrl+C stops)\n"
    "  dump                        raw dump of all registers\n"
    "  q | quit                    exit\n"
    "<reg> = name (case-insensitive) | cfgN | stsN | 0xOFFSET\n"
    "example: w DUTMaskW 0xFF / set TriggerVetoW 0 / watch PostVetoTriggersR 500\n");
}

static void cmd_list(const char *which)
{
    size_t i;
    int want_cfg = 1, want_sts = 1;

    if (which) {
        if (strcasecmp(which, "cfg") == 0) want_sts = 0;
        else if (strcasecmp(which, "sts") == 0) want_cfg = 0;
        else if (strcasecmp(which, "all") != 0) {
            printf("usage: list [cfg|sts|all]\n");
            return;
        }
    }
    for (i = 0; i < REG_N; i++) {
        const reg_ent_t *r = &g_regs[i];
        int is_cfg = (r->off < STS_BASE);

        if (is_cfg ? !want_cfg : !want_sts)
            continue;
        printf("%-26s @0x%03x [%c] 0x%08X  %s\n",
               r->name, r->off, r->rw, reg_rd(r->off), r->desc);
    }
}

static int parse_u32(const char *s, uint32_t *out)
{
    char *end;
    unsigned long v;

    if (!s || !*s)
        return -1;
    errno = 0;
    v = strtoul(s, &end, 0);
    if (errno || *end || end == s || v > 0xFFFFFFFFul)
        return -1;
    *out = (uint32_t)v;
    return 0;
}

/* 严格解析 float, 返回 0=成功, -1=失败 */
static int parse_f32(const char *s, float *out)
{
    char *end;
    float v;

    if (!s || !*s)
        return -1;
    errno = 0;
    v = strtof(s, &end);
    if (errno || *end || end == s)
        return -1;
    *out = v;
    return 0;
}

static int cmd_write(const char *name, const char *val_s)
{
    const reg_ent_t *r = reg_lookup(name);
    uint32_t val, rb;

    if (!r) { printf("unknown register: %s\n", name); return -1; }
    if (r->rw != 'W') {
        printf("%s is read-only (sts register)\n", r->name);
        return -1;
    }
    if (parse_u32(val_s, &val)) { printf("bad value: %s\n", val_s); return -1; }

    reg_wr(r->off, val);
    rb = reg_rd(r->off);
    printf("write %s = 0x%08X, readback = 0x%08X %s\n",
           r->name, val, rb, (rb == val) ? "OK" : "MISMATCH!");
    return 0;
}

static int cmd_rmw(const char *name, const char *mask_s, const char *val_s)
{
    const reg_ent_t *r = reg_lookup(name);
    uint32_t mask, val, old, newv, rb;

    if (!r) { printf("unknown register: %s\n", name); return -1; }
    if (r->rw != 'W') { printf("%s is read-only\n", r->name); return -1; }
    if (parse_u32(mask_s, &mask) || parse_u32(val_s, &val)) {
        printf("bad mask/value\n");
        return -1;
    }
    old  = reg_rd(r->off);
    newv = (old & ~mask) | (val & mask);
    reg_wr(r->off, newv);
    rb = reg_rd(r->off);
    printf("rmw %s: 0x%08X -> 0x%08X (mask 0x%08X), readback 0x%08X %s\n",
           r->name, old, newv, mask, rb, (rb == newv) ? "OK" : "MISMATCH!");
    return 0;
}

static int cmd_bit(const char *name, const char *bit_s, int set)
{
    const reg_ent_t *r = reg_lookup(name);
    uint32_t bit, old, newv;

    if (!r) { printf("unknown register: %s\n", name); return -1; }
    if (r->rw != 'W') { printf("%s is read-only\n", r->name); return -1; }
    if (parse_u32(bit_s, &bit) || bit > 31) {
        printf("bad bit: %s\n", bit_s);
        return -1;
    }
    old  = reg_rd(r->off);
    newv = set ? (old | (1u << bit)) : (old & ~(1u << bit));
    reg_wr(r->off, newv);
    printf("%s %s bit%u: 0x%08X -> 0x%08X\n",
           set ? "set" : "clr", r->name, bit, old, newv);
    return 0;
}

/* cfg12: 值变化触发 FIFO+AXIS 复位, 交替写全反 */
static void cmd_fiforeset(void)
{
    uint32_t cur = reg_rd(0x30);
    uint32_t nxt = cur ^ 0xFFFFFFFFu;

    reg_wr(0x30, nxt);
    printf("EventFifoCSRW: 0x%08X -> 0x%08X (edge triggered reset)\n", cur, nxt);

    /* 已知缺陷: 软复位不清 FIFO 内容, 排空要靠 DMA 持续读走,
     * 这里只报当前水位供人工判断 */
    usleep(1000);
    printf("fifo level after reset: %u\n", reg_rd(0xD4) & 0x1FFF);
}

/* cfg26: 值变化触发 pattern 重载, 交替写 0/1 */
static void cmd_patload(void)
{
    uint32_t cur = reg_rd(0x68);

    reg_wr(0x68, cur ^ 1u);
    printf("TRIGGER_MATCH: 0x%08X -> 0x%08X (pattern reload)\n", cur, cur ^ 1u);
}

/* cfg31 bit1: 上升沿软复位, 写 1 后写回 0 */
static void cmd_softreset(void)
{
    uint32_t cur = reg_rd(0x7C);

    reg_wr(0x7C, cur | 2u);
    usleep(1000);
    reg_wr(0x7C, cur & ~2u);
    printf("soft reset pulsed (bit1 1->0), clk_sel kept\n");
}
/*
 * 切换时钟源 (cfg31 bit2):
 *   RTL(logic_clocks.vhd L221-224): clk_sel 变化自动触发软复位(~1.6us 展宽),
 *   PLL0/PLL1/MMCM2 全部重锁, 需要 ms 级时间;
 *   切到 WR 方向时 PLL1 复位被 wr_clk62_5M_locked 门控(L281-282),
 *   链路未 link+sync 则联合锁定永远为 0 —— 所以必须轮询等待+超时提示,
 *   sleep 固定时间后读一次 sts47 只会看到失锁, 误判切换失败。
 */
static void cmd_switch(void)
{
    uint32_t old_cfg = reg_rd(0x7C);
    uint32_t to_wr   = !(old_cfg & 4u);
    int t;

    reg_wr(0x7C, old_cfg ^ (1u << 2));

    /* 软复位 ~1.6us + PLL1/MMCM2 重锁 ms 级; WR 方向还要等链路 sync,
     * 给 10s 超时(xtal 方向几十 ms 内必锁) */
    for (t = 0; t < 10000; t++) {
        usleep(1000);
        if (reg_rd(0x15C) & 1u)
            break;
    }

    if (t >= 10000)
        printf("switch %s -> %s: LOCK TIMEOUT "
               "(WR path needs link+sync, check SFP)\n",
               to_wr ? "xtal" : "WR", to_wr ? "WR" : "xtal");
    else
        printf("switch %s -> %s: locked after %d ms\n",
               to_wr ? "xtal" : "WR", to_wr ? "WR" : "xtal", t);

    /* 诊断: 读 sts47 看时钟状态 */
    {
        //更新sts47字段，添加wr_clk62_5M_locked位
        uint32_t sts = reg_rd(0x15C);
        printf("sts47: locked=%u pll0_locked=%u clk_src=%s wr_clk62_5M_locked=%u\n",
               !!(sts & 1u), !!(sts & 2u),
               (sts & 4u) ? "WR" : "xtal", !!(sts & 8u));
    }
}
static int cmd_tlu_init_ext_trig_ch0(void){
    int timeout;
    int i;
    //等待时钟锁定
    for(timeout = 0; timeout <2000; timeout++){
        if(reg_rd(0x15C) & 1u){
            break;
        }
        usleep(10);
    }
    if(timeout >= 2000){
        printf("clk lock timeout (sts47 bit0), init aborted\n");
        return -1;
    }
    //第一步: 先关触发流(veto=1), 保证配置期间无假触发进入 FIFO
    //(上电默认 veto=0 是开着的, 必须显式关; 且 CFGLUT5 上电 INIT=0xFFFFFFFE,
    // patload 之前几乎任意输入都触发)
    reg_wr(0x44, 1u);
    //触发源设置，只用外部触发
    reg_wr(0x40, 0u);//内部触发间隔=0, 关闭内部触发
    reg_wr(0x3C, 0u);//通道0上升沿触发
    //复位操作(cfg14 电平有效: 写1保持复位, 写0释放)
    reg_wr(0x38,1u<<0 | 1u<<1);
    usleep(1000);
    reg_wr(0x38,0u);

    //trigger mode match
    //注意(coincidenceLogic_rtl.vhd): LUT I0~I4=输入0~4(I0是地址LSB),
    //输入5~7是3bit LUT选择器 —— pattern0=2(bit1)表示仅输入0为高且
    //输入5~7全0(选中LUT0)时触发; ch5~7有信号会选到INIT=0的LUT, 触发被吞
    for(i = 0; i < 8; i++){
        reg_wr(0x48+i*4u, 0u);
    }
    reg_wr(0x48, 2u);//通道0触发模式匹配
    cmd_patload();
    //忽略DUT BUSY
    reg_wr(0x4, 0xFFu);
    //忽略shutter veto
    reg_wr(0x8, 1u);
    //DUT输出全关(只用外部触发做记录, 不驱动DUT)
    reg_wr(0x0, 0x0u);
    //FIFO复位
    cmd_fiforeset();
    //时间戳复位(cfg13 电平有效)
    reg_wr(0x34, 1u);
    usleep(10);
    reg_wr(0x34, 0u);

    //启动运行
    reg_wr(0x2C, 0u);
    usleep(10);
    reg_wr(0x2C, 1u);

    //最后一步: 一切就绪后才开触发流(veto=0)
    reg_wr(0x44, 0u);
    printf("init done: ext trig ch0, trigger stream open\n");

    return 0;
}
static void cmd_status(void)
{
    uint32_t clk   = reg_rd(0x15C);
    uint32_t lvl   = reg_rd(0xD4) & 0x1FFF;
    uint32_t fifocsr  = reg_rd(0xD8);
    uint32_t veto  = reg_rd(0x44);
    uint32_t extv  = reg_rd(0x120);
    uint32_t post  = reg_rd(0x110);
    uint32_t pre   = reg_rd(0x114);
    uint64_t ts    = ((uint64_t)reg_rd(0xE8) << 32) | reg_rd(0xE4);
    int i;

    printf("== clock ==\n");
    printf("  locked=%d pll0=%d clk_src=%s\n  wr_clk62_5M_locked=%d\n", clk & 1u, (clk >> 1) & 1u,
           ((clk >> 2) & 1u) ? "white_rabbit" : "xtal", (clk >> 3) & 1u);
    printf("== event fifo ==\n");
    printf("  level=%u/8192 flags: %s%s%s%s%s\n", lvl,
           (fifocsr & 1u)  ? "EMPTY " : "", (fifocsr & 2u)  ? "AEMPTY " : "",
           (fifocsr & 4u)  ? "AFULL " : "", (fifocsr & 8u)  ? "FULL "   : "",
           (fifocsr & 16u) ? "PROG_FULL " : "");
    printf("== veto ==\n");
    printf("  TriggerVetoW(cfg17)=%d ExternalTriggerVetoR(sts32)=%d\n", veto & 1u, extv & 1u);
    printf("== trigger counters ==\n");
    printf("  post_veto=%u pre_veto=%u (lost to veto: %u)\n",
           post, pre, (uint32_t)(pre - post));
    printf("== coarse ts (40MHz ticks in CURRENT second) ==\n");
    printf("  0x%012llX = %llu ticks = %.9f s into the second (PPS-reset)\n",
           (unsigned long long)ts, (unsigned long long)ts,
           (double)ts * 25.0 / 1e9);
    {
        uint32_t wsec  = reg_rd(0x174);
        uint32_t wstat = reg_rd(0x178);
        uint32_t ppsiv = reg_rd(0x17C);
        uint32_t algn  = reg_rd(0x180);
        uint32_t st    = (wstat >> 26) & 0x3Fu;
        uint32_t ss    = wstat & 0x3FFFFFFu;

        printf("== WR absolute time (sts53~56) ==\n");
        printf("  sec=%u (low22=0x%06X)  subsec=%u (%.9f s)\n",
               wsec, wsec & 0x3FFFFFu, ss, (double)ss * 25.0 / 1e9);
        printf("  time_valid=%d wr_locked=%d aligned=%d pps_lost=%d\n",
               (st >> 0) & 1u, (st >> 1) & 1u, (st >> 2) & 1u, (st >> 3) & 1u);
        printf("  pps_interval=%u (%s40000000)  aligned_cnt=%u\n",
               ppsiv, (ppsiv == 40000000u) ? "==" : "!=", algn);
        if ((st & 1u) == 0)
            printf("  !! time_valid=0: NOT usable for cross-TLU absolute alignment\n");
    }
    printf("== trigger counters (ThrCount0~7) ==\n  ");
    for (i = 0; i < 8; i++)
        printf("in%d=%u \n", i, reg_rd(0xF0 + 4u * i));

    printf("== trigger mode ==\n");
    for (i = 0; i < 8; i++)
        printf(" TriggerPattern%d=%u \n", i, reg_rd(0x128+i*4u));
    printf("\n");
}

/*
 * 统一的设置入口: vdac 是 DAC 输出域电压(0 ~ DAC_VREF)。
 * 返回 0 成功, 非 0 失败(参数非法 / IIC 失败)。
 */
static int volt_set(uint32_t ch, float vdac)
{
    int rc;

    if (ch >= 8) {
        printf("invalid ch: %u (expect 0~7)\n", ch);
        return -1;
    }
    /* dac_set_voltage() 内部会钳位, 但这里提前拦住, 免得用户以为负值有意义 */
    if (vdac < 0.0f || vdac > DAC_VREF) {
        printf("invalid v: %.4f (DAC output must be 0 ~ %.2f V)\n",
               (double)vdac, (double)DAC_VREF);
        return -1;
    }
    if (!g_dac_ready) {
        printf("IIC DAC not available (Iic_Init failed at startup), "
               "volt/thr disabled\n");
        return -1;
    }

    /* dac_set_voltage() 内部已有 3 次重试 + 控制器软复位, 这里只看最终返回值 */
    rc = dac_set_voltage(ch, vdac);
    if (rc != 0) {
        printf("CH%u set FAILED (rc=%d)\n", ch, rc);
        return rc;
    }

    ch_volt[ch] = vdac;
    dac_state_save();               /* 落盘, 下次进程/网页回读靠它 */
    printf("CH%u OK: DAC %u mV => threshold %d mV\n",
           ch, VOLT_TO_MV(vdac),
           DAC_D_TO_THRESH_MV(VOLT_TO_DAC(vdac)));
    return 0;
}

/*
 * 解析通道列表 -> 位掩码(bit0=CH0 ... bit7=CH7)
 * 支持: all | 单通道 | 逗号分隔 | 短横线范围, 可混合
 *   "0"        -> 0x01
 *   "all"      -> 0xFF
 *   "0,2,5"    -> 0x25
 *   "0-3"      -> 0x0F
 *   "0,2-4,7"  -> 0x9D
 * 返回 0 成功, -1 语法错(错误已打印)
 */
static int parse_ch_list(char *s, uint32_t *mask)
{
    const char *p = s;

    *mask = 0;

    if (strcasecmp(s, "all") == 0) {
        *mask = 0xFFu;
        return 0;
    }

    while (*p) {
        unsigned long a, b;
        char *end;

        if (*p == ',' || *p == ' ') {   /* 允许 "0, 1, 2" 这种带空格的写法 */
            p++;
            continue;
        }

        a = strtoul(p, &end, 10);       /* 固定 10 进制: "08" 不会被当八进制 */
        if (end == p || a > 7) {
            printf("bad channel list: %s (ch must be 0~7)\n", s);
            return -1;
        }
        p = end;
        while (*p == ' ') p++;

        if (*p == '-') {                /* 范围 */
            p++;
            while (*p == ' ') p++;
            b = strtoul(p, &end, 10);
            if (end == p || b > 7 || b < a) {
                printf("bad channel range: %s (expect lo-hi, 0~7)\n", s);
                return -1;
            }
            p = end;
        } else {
            b = a;
        }

        for (; a <= b; a++)
            *mask |= 1u << a;

        while (*p == ' ') p++;
        if (*p && *p != ',') {
            printf("bad channel list: %s (unexpected '%c')\n", s, *p);
            return -1;
        }
    }

    if (*mask == 0) {
        printf("bad channel list: %s (no valid channel)\n", s);
        return -1;
    }
    return 0;
}

/* 按掩码批量设置: 任一通道失败则整体返回非 0(其余通道照设, 不停) */
static int volt_set_mask(uint32_t mask, float vdac)
{
    uint32_t ch;
    int rc = 0, first = 1;

    for (ch = 0; ch < 8; ch++) {
        if (!(mask & (1u << ch)))
            continue;
        if (!first)                     /* 通道间留 1ms, 与 test_dac.c 一致 */
            usleep(1000);
        first = 0;
        if (volt_set(ch, vdac) != 0)
            rc = -1;
    }
    return rc;
}

/* 按掩码打印各通道当前缓存值 */
static void volt_show_mask(uint32_t mask)
{
    uint32_t ch;

    for (ch = 0; ch < 8; ch++) {
        if (!(mask & (1u << ch)))
            continue;
        if (ch_volt[ch] < 0.0f)
            printf("CH%u: unknown (no record yet; this DAC has no readback)\n",
                   ch);
        else
            printf("CH%u: DAC %u mV => threshold %d mV  [recorded%s]\n",
                   ch, VOLT_TO_MV(ch_volt[ch]),
                   DAC_D_TO_THRESH_MV(VOLT_TO_DAC(ch_volt[ch])),
                   g_state_from_file ? ", from state file" : "");
    }
}

static const char *volt_usage(void)
{
    return "usage:\n"
           "  volt <chlist>                 query cached value\n"
           "  volt <chlist> <v>             set DAC output, v = 0 ~ 1.3 V\n"
           "  volt <ch>=<v> [<ch>=<v> ...]  per-channel voltage\n"
           "  chlist: all | 0 | 0,2,5 | 0-3 | 0,2-4,7\n"
           "  e.g.  volt all 0.65   /   volt 0-3 1.0   /   volt 0=0.65 7=1.3\n";
}

/*
 * av/ac 是去掉命令名之后的参数列表。
 *   参数里含 '=' -> 逐通道形式: 0=0.65 1=1.3
 *   否则         -> 通道列表 + 统一电压: 0-3 1.0
 */
static int cmd_volt(char **av, int ac)
{
    uint32_t mask;
    float v;
    int i, rc = 0;

    if (ac < 1) {
        printf("%s", volt_usage());
        return -1;
    }

    /* ---- 形式二: per-channel, "0=0.65 1=1.3" ---- */
    if (strchr(av[0], '=')) {
        for (i = 0; i < ac; i++) {
            char *eq = strchr(av[i], '=');

            if (!eq) {
                printf("bad arg: %s (expect <ch>=<v>)\n", av[i]);
                rc = -1;
                continue;
            }
            *eq = '\0';                 /* 就地切成 "通道" + "电压" 两段 */
            if (parse_ch_list(av[i], &mask) != 0 ||
                parse_f32(eq + 1, &v) != 0) {
                printf("bad arg: %s=%s (v must be 0 ~ %.2f V)\n",
                       av[i], eq + 1, (double)DAC_VREF);
                rc = -1;
                continue;
            }
            if (volt_set_mask(mask, v) != 0)
                rc = -1;
        }
        return rc;
    }

    /* ---- 形式一: 通道列表 [+ 统一电压] ---- */
    if (parse_ch_list(av[0], &mask) != 0)
        return -1;

    if (ac < 2) {                       /* 只给通道 -> 查询 */
        volt_show_mask(mask);
        return 0;
    }
    if (parse_f32(av[1], &v) != 0) {
        printf("invalid v: %s (expect 0 ~ %.2f V)\n", av[1], (double)DAC_VREF);
        return -1;
    }
    return volt_set_mask(mask, v);
}

static const char *thr_usage(void)
{
    return "usage:\n"
           "  thr <chlist> <v>              set threshold, v = -1.3 ~ +1.3 V\n"
           "  thr <ch>=<v> [<ch>=<v> ...]   per-channel threshold\n"
           "  chlist: all | 0 | 0,2,5 | 0-3 | 0,2-4,7\n"
           "  Vth[mV] = 2000 * Vdac[V] - 1300\n"
           "  e.g.  thr all 0   /   thr 0-3 0.5   /   thr 0=-1.0 7=1.0\n";
}

/* 同 cmd_volt, 但入参是阈值域, 内部逆变换 Vdac = (Vth + 1.3) / 2 */
static int cmd_thr(char **av, int ac)
{
    uint32_t mask;
    float vth;
    int i, rc = 0;
    int is_pair = (ac >= 1) && (strchr(av[0], '=') != NULL);

    if (ac < 1 || (!is_pair && ac < 2)) {
        printf("%s", thr_usage());
        return -1;
    }

    if (is_pair) {
        for (i = 0; i < ac; i++) {
            char *eq = strchr(av[i], '=');

            if (!eq) {
                printf("bad arg: %s (expect <ch>=<v>)\n", av[i]);
                rc = -1;
                continue;
            }
            *eq = '\0';
            if (parse_ch_list(av[i], &mask) != 0 ||
                parse_f32(eq + 1, &vth) != 0 || vth < -1.3f || vth > 1.3f) {
                printf("bad arg: %s=%s (threshold must be -1.3 ~ +1.3 V)\n",
                       av[i], eq + 1);
                rc = -1;
                continue;
            }
            if (volt_set_mask(mask, (vth + 1.3f) / 2.0f) != 0)
                rc = -1;
        }
        return rc;
    }

    if (parse_ch_list(av[0], &mask) != 0)
        return -1;
    if (parse_f32(av[1], &vth) != 0 || vth < -1.3f || vth > 1.3f) {
        printf("invalid v: %s (threshold must be -1.3 ~ +1.3 V)\n", av[1]);
        return -1;
    }
    return volt_set_mask(mask, (vth + 1.3f) / 2.0f);
}
static void cmd_dump(void)
{
    unsigned off;

    for (off = 0; off < 0x184; off += 4) {
        const reg_ent_t *r = reg_lookup_by_off(off);
        printf("0x%03x [%c] %-26s 0x%08X\n", off,
               r ? r->rw : '?', r ? r->name : "?",
               reg_rd(off));
    }
}

static volatile sig_atomic_t g_sigint = 0;
static void sig_handler(int sig) { (void)sig; g_sigint = 1; }

static void cmd_watch(const char *name, const char *ms_s)
{
    const reg_ent_t *r = reg_lookup(name);
    uint32_t ms = 200, last, cur;
    int count = 0;

    if (!r) { printf("unknown register: %s\n", name ? name : ""); return; }
    if (ms_s) {
        uint32_t v;
        if (parse_u32(ms_s, &v) == 0 && v >= 10 && v <= 10000)
            ms = v;
    }

    printf("watching %s @0x%03x every %ums (Ctrl+C to stop)\n",
           r->name, r->off, ms);
    g_sigint = 0;
    last = reg_rd(r->off);
    while (!g_sigint) {
        usleep(ms * 1000);
        cur = reg_rd(r->off);
        if (cur != last) {
            printf("%s: 0x%08X -> 0x%08X\n", r->name, last, cur);
            last = cur;
            count++;
        }
    }
    printf("watch stopped, %d changes\n", count);
    g_sigint = 0;
}

/* ---------------- 主循环 ---------------- */

static int exec_cmd(char *line)
{
    /*
     * 参数数组: 原来只切 3 个 token(a1/a2/a3), volt/thr 的批量形式
     * (e.g. "volt 0=0.65 1=1.3 7=0.2") 需要不限个数, 所以改成数组。
     */
    char *av[MAX_ARG];
    int ac = 0;
    char *cmd, *a1, *a2, *a3;
    char *save = NULL;
    int rc = 0;                         /* 命令自身的失败码, 供 -c 批处理做退出码 */

    /* 去掉行尾换行, 切词 */
    line[strcspn(line, "\r\n")] = '\0';
    for (cmd = strtok_r(line, " \t", &save);
         cmd && ac < MAX_ARG;
         cmd = strtok_r(NULL, " \t", &save))
        av[ac++] = cmd;

    if (ac == 0)
        return 0;                       /* 空行 */

    cmd = av[0];
    a1  = (ac > 1) ? av[1] : NULL;
    a2  = (ac > 2) ? av[2] : NULL;
    a3  = (ac > 3) ? av[3] : NULL;

    if (strcasecmp(cmd, "h") == 0 || strcasecmp(cmd, "help") == 0)
        cmd_help();
    else if (strcasecmp(cmd, "l") == 0 || strcasecmp(cmd, "list") == 0)
        cmd_list(a1);
    else if (strcasecmp(cmd, "r") == 0 || strcasecmp(cmd, "read") == 0) {
        const reg_ent_t *r = reg_lookup(a1);
        if (r) print_reg(r);
        else printf("unknown register: %s\n", a1 ? a1 : "");
    }
    else if (strcasecmp(cmd, "w") == 0 || strcasecmp(cmd, "write") == 0) {
        if (!a1 || !a2) printf("usage: w <reg> <val>\n");
        else cmd_write(a1, a2);
    }
    else if (strcasecmp(cmd, "rmw") == 0) {
        if (!a1 || !a2 || !a3) printf("usage: rmw <reg> <mask> <val>\n");
        else cmd_rmw(a1, a2, a3);
    }
    else if (strcasecmp(cmd, "set") == 0) {
        if (!a1 || !a2) printf("usage: set <reg> <bit>\n");
        else cmd_bit(a1, a2, 1);
    }
    else if (strcasecmp(cmd, "clr") == 0) {
        if (!a1 || !a2) printf("usage: clr <reg> <bit>\n");
        else cmd_bit(a1, a2, 0);
    }
    else if (strcasecmp(cmd, "fiforeset") == 0)
        cmd_fiforeset();
    else if (strcasecmp(cmd, "patload") == 0)
        cmd_patload();
    else if (strcasecmp(cmd, "switch") == 0)
        cmd_switch();
    else if (strcasecmp(cmd, "softreset") == 0)
        cmd_softreset();
    else if (strcasecmp(cmd, "status") == 0)
        cmd_status();
    else if (strcasecmp(cmd, "cmd_tlu_init_ext_trig_ch0") == 0)
        cmd_tlu_init_ext_trig_ch0();
    else if (strcasecmp(cmd, "watch") == 0) {
        if (!a1) printf("usage: watch <reg> [poll_ms]\n");
        else cmd_watch(a1, a2);
    }
    else if (strcasecmp(cmd, "dump") == 0)
        cmd_dump();
    else if (strcasecmp(cmd, "volt") == 0) {
        if (ac < 2) printf("%s", volt_usage());
        else rc = cmd_volt(av + 1, ac - 1);
    }
    else if (strcasecmp(cmd, "thr") == 0) {
        if (ac < 2) printf("%s", thr_usage());
        else rc = cmd_thr(av + 1, ac - 1);
    }
    else if (strcasecmp(cmd, "q") == 0 || strcasecmp(cmd, "quit") == 0 ||
             strcasecmp(cmd, "exit") == 0)
        return 1;
    else {
        printf("unknown command: %s (try 'help')\n", cmd);
        rc = -1;                        /* 拼错的命令也要让 -c 批处理拿到非 0 */
    }

    return rc;
}

int main(int argc, char **argv)
{
    char line[256];
    int i, batch = 0, rc = 0;

    /*
     * IIC DAC 初始化: 失败不再直接 return 1。
     * IIC 只是 8 路阈值 DAC 的旁路外设, 挂了不应该连寄存器读写都用不了 ——
     * 降级成警告, 只有 volt/thr 两个子命令会拒绝执行。
     */
    if (Iic_Init(IIC_BASEADDR) != 0) {
        printf("WARNING: IIC DAC init failed, volt/thr disabled "
               "(other commands still work)\n");
        g_dac_ready = 0;
    } else {
        g_dac_ready = 1;
    }
    /* -c "cmd args": 单命令模式, 执行完退出(脚本友好) */
    for (i = 1; i < argc; i++) {
        if (strcmp(argv[i], "-c") == 0 && i + 1 < argc) {
            batch = 1;
            break;
        }
    }

    g_fd = open("/dev/mem", O_RDWR | O_SYNC);
    if (g_fd < 0) {
        printf("open /dev/mem failed: %s (need root)\n", strerror(errno));
        return 1;
    }
    g_vbase = (volatile uint8_t *)mmap(NULL, TLU_AXI_MAP_LEN,
                                       PROT_READ | PROT_WRITE, MAP_SHARED,
                                       g_fd, (off_t)TLU_AXI_BASEADDR);
    if (g_vbase == MAP_FAILED) {
        printf("mmap 0x%08X failed: %s\n", TLU_AXI_BASEADDR, strerror(errno));
        close(g_fd);
        return 1;
    }

    /* 读回上次写入的阈值记录(硬件回读不了, 详见 dac_state_save 注释) */
    dac_state_load();

    /*
     * SA_RESTART: fgets 被信号打断后自动重启, Ctrl+C 不会退出 shell;
     * 而 usleep/nanosleep 属于"永不重启"的系统调用, watch 循环照样能被
     * Ctrl+C 及时打断 —— 两边行为都正确。
     */
    {
        struct sigaction sa;

        memset(&sa, 0, sizeof(sa));
        sa.sa_handler = sig_handler;
        sa.sa_flags   = SA_RESTART;
        sigaction(SIGINT, &sa, NULL);
    }

    if (batch) {
        for (i = 1; i < argc; i++) {
            if (strcmp(argv[i], "-c") == 0 && i + 1 < argc) {
                /* snprintf 到局部缓冲避免改 argv */
                char buf[256];
                snprintf(buf, sizeof(buf), "%s", argv[++i]);
                if (exec_cmd(buf) != 0)
                    rc = 1;             /* 任一命令失败 -> 进程退出码非 0 */
            }
        }
    } else {
        printf("TLU register tool, AXI-Lite base 0x%08X, %u regs\n",
               TLU_AXI_BASEADDR, (unsigned)REG_N);
        printf("type 'help' for commands, 'status' for dashboard\n");
        for (;;) {
            printf("tlu> ");
            fflush(stdout);
            if (!fgets(line, sizeof(line), stdin))
                break;              /* EOF */
            g_sigint = 0;
            if (exec_cmd(line))
                break;
        }
    }

    munmap((void *)g_vbase, TLU_AXI_MAP_LEN);
    close(g_fd);
    return rc;
}
