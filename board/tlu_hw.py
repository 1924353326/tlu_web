# -*- coding: utf-8 -*-
"""
TLU 硬件扩展模块（Python 3.5 兼容，仅标准库）

  Dac       —— 8 路触发阈值电压，经 AXI IIC(0x41600000) 控制板上两片 4 通道 DAC
               (DA1 0x3E → 通道 0~3，DA2 0x26 → 通道 4~7)
               阈值域 −1.3 V ~ +1.3 V；DAC 域 0 ~ 1.3 V；关系 Vth = 2·Vdac − 1.3
  Capture   —— 从 /dev/tlu_dma 环形缓冲采集 24 B 事件记录，落盘 .bin (+可选 .csv)

记录格式（eventFormatter_rtl.vhd，每条 3×64 bit = 24 B）：
  w0 = evttype[63:60] | var[59:48] | sec[47:26] | subsec[25:0]   (subsec = 40 MHz tick)
  w1 = t0..t3[63:32]  | evt_no[31:0]
  w2 = t4..t7[63:32]  | magic[31:6](=0x3FFFFFF) | status[5:0]
"""

import fcntl
import mmap
import ctypes
import os
import re
import socket
import struct
import subprocess
import threading
import time

# ---------------------------------------------------------------- AXI IIC / DAC

IIC_BASE = 0x41600000
IIC_SOFTR = 0x040          # 软复位（写 0x0A 复位核；与 C 版一样 32 bit 访问）
IIC_CR = 0x100            # 控制寄存器
IIC_SR = 0x104            # 状态寄存器
IIC_TX_FIFO = 0x108       # 发送 FIFO（写一个字节）
IIC_DTR = 0x108           # 发送寄存器（与 TX_FIFO 同址，动态模式用高字节）
IIC_TFO = 0x114           # 发送 FIFO 占用（32 bit）
IIC_ISR = 0x020           # 中断状态（bit0 = 仲裁丢失）
IIC_GPO = 0x124           # 通用输出：关核后可直接驱动 SCL/SDA 引脚

ISR_ARB_LOST = 0x01

CR_EN = 1 << 0            # 使能
CR_TX_RESET = 1 << 1      # 发送 FIFO 复位
CR_MSMS = 1 << 2          # 主机模式
CR_TX = 1 << 3            # 方向: 发送

SR_BUS_BUSY = 1 << 2
SR_TX_FULL = 1 << 4
SR_RX_EMPTY = 1 << 6
SR_TX_EMPTY = 1 << 7

DYN_START = 0x0100        # 写 DTR 时置位 → 产生 START
DYN_STOP = 0x0200         # 写 DTR 时置位 → 末字节后产生 STOP

DA1_ADDR = 0x3E
DA2_ADDR = 0x26
DAC_CH_CMD = (0x18, 0x19, 0x1A, 0x1B)     # A/B/C/D

VREF = 1.3
THR_MIN_MV = -1300
THR_MAX_MV = 1300

BUS_TIMEOUT = 0.05          # 单次 IIC 事务超时（秒）
RETRY_MAX = 3

# 阈值 DAC 的后端：
#   regtool —— 壳掉用户自己的 tlu_regtool（板上实测 8 路 12 ms，从未失败）
#   native  —— 本模块直接操作 AXI IIC 寄存器（Python 逐字节太慢，会 TX underrun）
REGTOOL = os.environ.get("TLU_REGTOOL", "/home/root/ps-tlu/tlu_reg_demo/tlu_regtool")

# 阈值"记忆"文件：板上 DAC（AD5662 / AD5665R）没有 I2C 回读，硅片里的值读不回来，
# 所以"回读阈值"只能是回读上次写进去的记录。这个文件由 tlu_regtool 每次写成功后落盘，
# 网页这边只读它 —— 于是无论谁（网页 / 命令行 regtool）改过，都能看到最后一次的值。
STATE_FILE = os.environ.get("TLU_DAC_STATE", "/var/lib/tlu-web/dac_state")


def mv_to_code(mv):
    """阈值(mV) → DAC 码值。Vdac = (Vth + 1.3) / 2，D = Vdac / 1.3 * 65536"""
    vdac = (float(mv) / 1000.0 + VREF) / 2.0
    if vdac <= 0:
        return 0
    if vdac >= VREF:
        return 0xFFFF
    return int(vdac / VREF * 65535.0 + 0.5)


def code_to_mv(code):
    """DAC 码值 → 阈值(mV)，与板上实测一致：Vth = 2.6·D/65536 − 1.3"""
    return int(round(2.6 * code / 65536.0 * 1000.0 - 1300.0))


def code_to_mv_alt(code):
    """另一种换算（差 < 1 mV），仅供界面参考：Vdac = D/65535·1.3，Vth = 2·Vdac − 1.3"""
    return int(round((code / 65535.0 * VREF * 2.0 - VREF) * 1000.0))


class Dac(object):
    def __init__(self, sim=False, base=IIC_BASE):
        self.sim = sim
        self.last = [0] * 8            # 最近一次写入的阈值(mV)
        self._lock = threading.Lock()
        self._fd = None
        self._mm = None
        self._buf = None
        self._arr = None
        self.error = None
        if sim:
            return
        try:
            self._fd = os.open("/dev/mem", os.O_RDWR | os.O_SYNC)
            self._mm = mmap.mmap(self._fd, 0x1000, mmap.MAP_SHARED,
                                 mmap.PROT_READ | mmap.PROT_WRITE,
                                 offset=base)
        except (OSError, ValueError) as e:
            self.error = str(e)
            self._mm = None

    @property
    def ok(self):
        return self.sim or self._mm is not None

    # ---- 寄存器读写：与板上验证过的 C 版一致，一律 32 bit 访问 ----
    # 注意：**不能**用 struct.pack_into 读写这块 mmap（会 SIGBUS，实测 exit 135），
    # 必须走 ctypes 的 c_uint32 指针（和 C 的 g_iic_regs[offset/4] 完全等价）。
    def _ptr(self):
        if self._arr is None:
            self._buf = (ctypes.c_char * 0x1000).from_buffer(self._mm)
            self._arr = ctypes.cast(self._buf, ctypes.POINTER(ctypes.c_uint32))
        return self._arr

    def _rd32(self, off):
        return int(self._ptr()[off // 4])

    def _wr32(self, off, v):
        self._ptr()[off // 4] = ctypes.c_uint32(v & 0xFFFFFFFF).value
        return True

    def sr(self):
        return self._rd32(IIC_SR) & 0xFF

    def cr(self):
        return self._rd32(IIC_CR) & 0xFF

    def tfo(self):
        return self._rd32(IIC_TFO)

    def isr(self):
        try:
            return self._rd32(IIC_ISR)
        except Exception:
            return 0

    # ---- 总线：PG090 主机发送流程（与 iic_dac_linux.h 逐行对应）----
    def init(self):
        """软复位 + 使能：SOFTR=0x0A → CR=EN|TX_FIFO_RST → CR=EN。
        软复位会清 BB（总线忙）标志和残留 FIFO 内容，是从“卡死”状态恢复的关键
        （板上实测：C 版写 SOFTR 后 SR 从 0x40 变 0xC0）。"""
        if not self.ok or self.sim:
            return True
        self._wr32(IIC_SOFTR, 0x0A)
        time.sleep(0.00002)                 # 20 us
        self._wr32(IIC_CR, CR_EN | CR_TX_RESET)
        time.sleep(0.00001)                 # 10 us
        self._wr32(IIC_CR, CR_EN)
        return True

    def bus_recover(self):
        """SR 报总线忙（上次传输没收尾）时先软复位；不行再用 9 个手工 SCL 把从机松开。"""
        if not self.ok or self.sim:
            return True
        if self.sr() & SR_BUS_BUSY:
            self.init()
            if not (self.sr() & SR_BUS_BUSY):
                return True
        self._wr32(IIC_CR, 0)                    # 关核，让 GPO 直接驱动引脚
        time.sleep(0.005)
        for _ in range(9):
            self._wr32(IIC_GPO, 0x00)
            time.sleep(0.0002)
            self._wr32(IIC_GPO, 0x01)
            time.sleep(0.0002)
        self._wr32(IIC_GPO, 0x03)
        time.sleep(0.001)
        self._wr32(IIC_ISR, 0xFFFFFFFF)
        self.init()
        return True

    def _wait(self, cond, deadline):
        while time.time() < deadline:
            if cond():
                return True
            time.sleep(0.00005)
        return False

    def _bus_send(self, pkt):
        """PG090 主机发送流程（逐字节，和板上验证过的 C 版一致）：
        1) 总线忙 → init() 软复位
        2) CR=EN|TX_FIFO_RST → CR=EN
        3) CR=EN|MSMS|TX 产生 START
        4) 除最后一字节外全部写进 TX_FIFO（每字节前等 FIFO 不满）
        5) 等 TX FIFO 空（核进入节流态），再等 100 us
        6) CR=EN 清 MSMS —— 核在末字节发完后自动 STOP
        7) 写最后一字节，然后等总线释放
        返回 0 成功 / -1 FIFO FULL 超时 / -2 FIFO EMPTY 超时 / -3 BUSY 超时"""
        if not pkt:
            return 0
        if self.sr() & SR_BUS_BUSY:
            self.init()
            if self.sr() & SR_BUS_BUSY:
                return -3
        deadline = time.time() + BUS_TIMEOUT
        self._wr32(IIC_CR, CR_EN | CR_TX_RESET)
        time.sleep(0.000005)
        self._wr32(IIC_CR, CR_EN)
        self._wr32(IIC_CR, CR_EN | CR_MSMS | CR_TX)
        for b in pkt[:-1]:
            if not self._wait(lambda: not (self.sr() & SR_TX_FULL), deadline):
                self._wr32(IIC_CR, CR_EN)
                return -1
            self._wr32(IIC_TX_FIFO, b & 0xFF)
        if not self._wait(lambda: self.sr() & SR_TX_EMPTY, deadline):
            self._wr32(IIC_CR, CR_EN)
            return -2
        time.sleep(0.0001)                      # 100 us：等末字节移完，进入节流态
        self._wr32(IIC_CR, CR_EN)               # 清 MSMS → 末字节发完自动 STOP
        if not self._wait(lambda: not (self.sr() & SR_TX_FULL), deadline):
            return -1
        self._wr32(IIC_TX_FIFO, pkt[-1] & 0xFF)
        if not self._wait(lambda: not (self.sr() & SR_BUS_BUSY), deadline):
            return -3
        return 0

    def _send(self, dev, cmd, code):
        pkt = [dev & 0xFF, cmd & 0xFF, (code >> 8) & 0xFF, code & 0xFF]
        if self.sim:
            return 0
        rc = -1
        for _ in range(RETRY_MAX):
            rc = self._bus_send(pkt)
            if rc == 0:
                return 0
            self.bus_recover()          # 超时/仲裁丢失多半是总线被拉死，先解锁再重试
            time.sleep(0.001)
        return rc

    # ---- 对外 ----
    def backend(self):
        """当前用的是哪条路：'regtool'（板上实测可靠）还是 'native'（直接写 AXI IIC 寄存器）。"""
        if os.environ.get("TLU_DAC_MODE", "") == "native":
            return "native"
        if os.path.isfile(REGTOOL) and os.access(REGTOOL, os.X_OK):
            return "regtool"
        return "native"

    def _regtool_set(self, pairs):
        """一次进程调用里把若干组 (ch, mv) 写下去。
        返回 [(ok, msg), ...]，顺序与 pairs 一致。"""
        cmds = []
        for ch, mv in pairs:
            volt = (float(mv) / 1000.0 + VREF) / 2.0      # 阈值 → DAC 输出电压
            volt = max(0.0, min(VREF, volt))
            cmds.append("thr %d %.5f" % (ch, float(mv) / 1000.0))
        try:
            p = subprocess.Popen([REGTOOL], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, universal_newlines=True,
                                 cwd=os.path.dirname(REGTOOL) or None)
            out, _ = p.communicate("\n".join(cmds) + "\nquit\n", timeout=30)
        except Exception as e:                              # noqa: BLE001
            return [(False, "调用 tlu_regtool 失败：%s" % e) for _ in pairs]
        out = out or ""
        res = []
        for ch, mv in pairs:
            ok = re.search(r"^CH%d\s+OK" % ch, out, re.M) is not None
            if ok:
                res.append((True, None))
            else:
                bad = re.search(r"^CH%d:.*$" % ch, out, re.M)
                res.append((False, bad.group(0).strip() if bad else "tlu_regtool 未返回结果"))
        return res

    def set_mv(self, ch, mv):
        ch = int(ch)
        if not (0 <= ch <= 7):
            raise ValueError("channel 0..7")
        mv = max(THR_MIN_MV, min(THR_MAX_MV, int(round(float(mv)))))
        code = mv_to_code(mv)
        dev = DA1_ADDR if ch < 4 else DA2_ADDR
        cmd = DAC_CH_CMD[ch % 4]
        with self._lock:
            if self.backend() == "regtool":
                ok, msg = self._regtool_set([(ch, mv)])[0]
                rc = 0 if ok else -9
            else:
                rc = self._send(dev, cmd, code)
                ok = (rc == 0)
                msg = None
            if ok:
                self.last[ch] = mv
                self.last_err = None
            else:
                self.last_err = msg or ("I2C 写失败(rc=%d, SR=0x%02X)：器件 0x%02X · 通道命令 0x%02X"
                                        % (rc, self.sr(), dev, cmd))
        return {"ch": ch, "mv": mv, "code": code, "ok": bool(ok),
                "error": None if ok else self.last_err,
                "dev": "0x%02X" % dev, "cmd": "0x%02X" % cmd}

    def set_all(self, mvs):
        pairs = [(ch, max(THR_MIN_MV, min(THR_MAX_MV, int(round(float(v))))))
                 for ch, v in enumerate(mvs[:8])]
        if self.backend() == "regtool" and pairs:
            with self._lock:
                res = self._regtool_set(pairs)
                out = []
                for (ch, mv), (ok, msg) in zip(pairs, res):
                    code = mv_to_code(mv)
                    dev = DA1_ADDR if ch < 4 else DA2_ADDR
                    cmd = DAC_CH_CMD[ch % 4]
                    if ok:
                        self.last[ch] = mv
                    else:
                        self.last_err = msg
                    out.append({"ch": ch, "mv": mv, "code": code, "ok": bool(ok),
                                "error": None if ok else msg,
                                "dev": "0x%02X" % dev, "cmd": "0x%02X" % cmd})
                if any(i["ok"] for i in out):
                    self.last_err = None
                return out
        return [self.set_mv(ch, mv) for ch, mv in pairs]

    def _load_saved(self):
        """读 tlu_regtool 落盘的阈值记录 → (mv 列表, 保存时间, 来源, 未设过的通道)。

        返回来源为 'state_file' 时 mv 来自磁盘记录（跨进程/重启有效）；
        读不到就退回内存里的 self.last，来源标 'memory'。"""
        path = STATE_FILE
        try:
            st = os.stat(path)
        except OSError:
            return list(self.last), None, "memory", []
        vals = [None] * 8
        try:
            with open(path, "r") as f:
                for line in f:
                    eq = line.find("=")
                    if eq < 0:
                        continue
                    key, val = line[:eq].strip(), line[eq + 1:].strip()
                    if not key.startswith("ch"):
                        continue
                    try:
                        i = int(key[2:])
                        v = float(val)
                    except ValueError:
                        continue
                    if 0 <= i <= 7:
                        # 文件里存的是 DAC 输出域电压(V)；网页用的是阈值域(mV)：
                        #   Vth[mV] = 2000·Vdac[V] − 1300
                        # 负值 = 该路从没设过（tlu_regtool 用 -1.0 当哨兵）
                        vals[i] = None if v < 0 else int(round(v * 2000.0 - 1300.0))
        except OSError:
            return list(self.last), None, "memory", []
        unknown = [i for i in range(8) if vals[i] is None]
        for i in unknown:
            vals[i] = self.last[i]          # 没记录过的通道用内存值兜底
        saved = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime))
        return vals, saved, "state_file", unknown

    def state(self):
        be = self.backend()
        err = self.error
        if be == "regtool" and not os.path.isfile(REGTOOL):
            err = "找不到 tlu_regtool（%s），退回 native 直写 AXI IIC" % REGTOOL
        mv, saved_at, source, unknown = self._load_saved()
        return {"ok": self.ok, "sim": self.sim, "error": err, "backend": be,
                "mv": mv, "code": [mv_to_code(v) for v in mv],
                "source": source, "saved_at": saved_at, "state_file": STATE_FILE,
                "unknown": unknown,
                "min": THR_MIN_MV, "max": THR_MAX_MV}

    def scan(self, lo=0x08, hi=0x78, timeout=0.02):
        """扫一遍 I2C 地址。

        regtool 后端没有扫描功能（它只会写），所以这种情况返回空列表并给出说明；
        native 后端才真的逐地址试一发。"""
        if self.backend() == "regtool":
            return []
        if not self.ok or self.sim:
            return []
        found = []
        for addr in range(lo, hi):
            rc = self._bus_send([(addr << 1) & 0xFE])
            if rc == 0 and not (self.isr() & ISR_ARB_LOST):
                found.append(addr)
        return found

    def close(self):
        try:
            if self._mm:
                self._mm.close()
            if self._fd is not None:
                os.close(self._fd)
        except Exception:
            pass


# ---------------------------------------------------------------- 触发逻辑 LUT

def normalize_channels(channels):
    """把两种写法都吃下来，返回通道号列表：

    * `[True, False, ...]`（8 个布尔，界面用）→ [0, ...]
    * `[0, 3, 5]`（直接列通道号）→ [0, 3, 5]

    注意：不能对布尔值做 int()，True 会变成 1（ch1）——这是之前的 bug。
    """
    vals = list(channels or [])
    if vals and all(isinstance(v, bool) or v in (0, 1, "0", "1") for v in vals) and len(vals) == 8:
        return [i for i, v in enumerate(vals) if v in (True, 1, "1")]
    out = []
    for c in vals:
        try:
            n = int(c)
        except (TypeError, ValueError):
            continue
        if 0 <= n <= 7:
            out.append(n)
    return sorted(set(out))


def build_luts(mode, channels):
    """8 路触发逻辑 → 8 个 32 bit LUT（cfg18..25）

    RTL 语义：LUT 索引 = ch5..ch7（3 bit），表内地址 = ch0..ch4（5 bit），
    于是整张真值表就是 8×32 = 256 格，覆盖 8 个输入的全部组合。
    mode='and'：所选通道全为 1 才通过（其余通道无关）
    mode='or' ：所选通道任一为 1 即通过
    """
    chs = normalize_channels(channels)
    luts = [0] * 8
    if not chs:
        return luts
    mask = 0
    for c in chs:
        mask |= 1 << c
    for idx in range(8):                      # ch5..ch7
        word = 0
        for a in range(32):                   # ch0..ch4
            pat = (idx << 5) | a
            if mode == "and":
                hit = (pat & mask) == mask
            else:
                hit = (pat & mask) != 0
            if hit:
                word |= 1 << a
        luts[idx] = word
    return luts


def luts_to_points(luts, limit=8):
    """把 LUT 反解成若干触发条件（连续 1 的位段 → ch 列表），用于界面显示"""
    pts = []
    for idx in range(8):
        word = luts[idx] & 0xFFFFFFFF
        a = 0
        while a < 32:
            if not (word >> a) & 1:
                a += 1
                continue
            b = a
            while b + 1 < 32 and (word >> (b + 1)) & 1:
                b += 1
            if b > a:
                chs = [c for c in range(5) if ((a ^ b) >> c) & 1]
                pts.append({"hi": [c for c in range(3) if (idx >> c) & 1],
                            "lo": chs,
                            "range": [a, b]})
            a = b + 1
        if len(pts) > limit:
            break
    return pts[:limit]


# ---------------------------------------------------------------- DMA 采集

TLUDMA_MAGIC = ord("T")
TLUDMA_START = 0x5401                     # _IO('T', 1)
TLUDMA_STOP = 0x5402                      # _IO('T', 2)
TLUDMA_GET_INFO = 0x80105403              # _IOR('T', 3, struct tludma_info)  16B

REC_SIZE = 24
SEC_MASK = 0x3FFFFF
SEC_WRAP = 1 << 22
SUB_WRAP = 40000000           # subsec = 每秒 0..39 999 999 的 40 MHz 计数，跨秒归零
TICK = 25e-9                  # 25 ns（40 MHz）
W2_MAGIC = 0x3FFFFFF


def new_ts_state():
    """时间戳解算状态。subsec 与 sec 是两个独立计数器，不能直接相加：
    - subsec = 每秒 0..39 999 999 的 40 MHz 计数（跨秒归零，不是 2^26 自由计数器）
    - sec    = 22 bit 秒计数（TAI 或本地，取决于当前时基）
    所以用 subsec 的取模增量累积出单调的相对时间，再用 sec 锚定绝对秒；
    中间若整秒丢失（dsec > 1），真实增量是 dsec * 40 000 000 - prev_sub + subsec
    （整秒数 + 两端的亚秒差）；不能用 (subsec - prev_sub) 的模差，那样会少算 1 s。
    epoch / epoch_off 用来吸收「换时基导致 sec 清零」，见 parse_record()。"""
    return {"prev_sub": None, "tick": 0, "prev_sec": None, "prev_sec_abs": None,
            "wrap": 0, "off": None, "epoch": 0, "epoch_off": 0}


def _u32le(b, o):
    return b[o] | (b[o + 1] << 8) | (b[o + 2] << 16) | (b[o + 3] << 24)


def parse_record(rec, st):
    """24 B 记录 → tuple；st 由 new_ts_state() 建立，就地更新。

    subsec 是「每秒 0..39 999 999 的 40 MHz 计数」，sec 是 22 bit 秒计数，两者由
    同一个脉冲清零（WR 模式下来自 PPS，本地时基或丢 PPS 时来自本地回卷 —— 见
    wrTimeSync_rtl.vhd:449-458），所以 subsec 的取模增量就是真实流逝时间：时间由
    它单调累积，sec 只用于 22 bit 回绕检测、补整秒缺口、锚定绝对秒。

    2026-11 时间戳对齐改版后要额外注意两点：
      * sec 可能是 TAI，也可能是本地时基的秒 —— 看 status 的 bit4（1 = 本地）。
        本函数不区分，它们都只是「那个时基下的秒」。
      * 换时钟源 / PLL 失锁会软复位，sec 从 0 重来。这里按复位处理（重新接上、
        t_abs 保持单调），不会被当成回绕而跳 48.5 天。

    返回 (evt_no, sec, subsec, t_abs, evttype, var, status, t[0..7])，
    其中 t_abs 是相对首个捕获记录的绝对秒（首条 = sec 的值）。
    """
    w0, w1, w2 = struct.unpack("<QQQ", rec)
    evttype = (w0 >> 60) & 0xF
    var = (w0 >> 48) & 0xFFF
    sec = (w0 >> 26) & SEC_MASK
    subsec = w0 & 0x3FFFFFF
    evt_no = w1 & 0xFFFFFFFF
    status = w2 & 0x3F

    prev_sub = st["prev_sub"]

    prev_sec = st["prev_sec"]
    rebased = False
    if prev_sec is not None and sec < prev_sec:
        # 秒往后退只有两种可能，必须分开处理：
        #   a) 22 bit 秒计数器回绕 —— 只有连续采集 >= 2^22 s（约 48.5 天）才会发生；
        #   b) 时间基切换 / PLL 失锁 —— 新固件换源会软复位，sec 从 0 重新开始
        #      （wrTimeSync_rtl.vhd:306-314 把 sec/subsec/stat 一起清零）。
        # 旧代码把 (b) 当成 (a)，sec_abs 凭空 +2^22，t_abs 直接跳 48.5 天。
        if (prev_sec - sec) > (SEC_WRAP // 2) and st["tick"] * TICK >= (SEC_WRAP - 1):
            st["wrap"] += 1                        # 真正的回绕
        else:
            st["epoch"] += 1                       # 复位：接上，不制造空档
            st["epoch_off"] = st["prev_sec_abs"] + 1 - sec
            rebased = True
    st["prev_sec"] = sec
    sec_abs = st["epoch_off"] + (st["wrap"] << 22) + sec

    # tick 累加必须在算出 sec_abs 之后：判断缺口要用到它。
    p_abs = st["prev_sec_abs"]
    if prev_sub is not None:
        if sec_abs > p_abs + 1 and not rebased:            # 真丢整秒
            d = (sec_abs - p_abs) * SUB_WRAP - prev_sub + subsec
        else:                                             # 连续（含复位）
            d = (subsec - prev_sub) % SUB_WRAP
        if d > 0:
            st["tick"] += d
    st["prev_sub"] = subsec
    st["prev_sec_abs"] = sec_abs

    if st["off"] is None:                       # 首条记录：用 sec 锚定
        st["off"] = sec_abs - st["tick"] * TICK
    t_abs = st["tick"] * TICK + st["off"]

    t = [(w1 >> 56) & 0xFF, (w1 >> 48) & 0xFF, (w1 >> 40) & 0xFF, (w1 >> 32) & 0xFF,
         (w2 >> 56) & 0xFF, (w2 >> 48) & 0xFF, (w2 >> 40) & 0xFF, (w2 >> 32) & 0xFF]
    return (evt_no, sec, subsec, t_abs, evttype, var, status, t)


CSV_HEADER = ("evt_no,sec,subsec,t_abs,evttype,var,status,"
              "t0,t1,t2,t3,t4,t5,t6,t7\n")

_ROW_FMT = "%u,%u,%u,%.9f,0x%X,0x%03X,0x%02X,%u,%u,%u,%u,%u,%u,%u,%u"


def decode_bin(bin_path, csv_path, on_progress=None, should_stop=None,
               chunk_periods=16, period_size=24576):
    """把采集得到的 .bin 解码成 15 列 CSV（只读 .bin，不改动它）。

    锚点规则与采集时完全一致：每条 24 B 记录 offset+16 处的 u32 右移 6 位后必须
    等于 W2_MAGIC（W2_MAGIC 占高 26 位，status 占低 6 位），否则该 24 B 槽位丢弃
    （说明这里不是有效记录起点），并逐字节向后重同步。
    时间戳用 new_ts_state() + parse_record()，与原来采集时算的一样。

    返回 (rows, bad)，可选 on_progress(done_bytes, total_bytes, rows, bad)。
    """
    try:
        total = os.path.getsize(bin_path)
    except OSError:
        total = 0
    rows = 0
    bad = 0
    done = 0
    ts = new_ts_state()
    block = period_size * chunk_periods
    with open(bin_path, "rb") as fb, open(csv_path, "w") as fc:
        fc.write(CSV_HEADER)
        while True:
            if should_stop is not None and should_stop():
                break
            chunk = fb.read(block)
            if not chunk:
                break
            n = len(chunk)
            off = 0
            out = []
            while off + REC_SIZE <= n:
                if (_u32le(chunk, off + 16) >> 6) != W2_MAGIC:
                    bad += 1
                    # 事件率高时 PL 侧可能丢了非整数条记录，24 B 栅格会错位。
                    # 往后逐字节找一个有效锚点重新对齐，比整段丢到周期末更划算。
                    nxt = None
                    lim = min(off + REC_SIZE * 4, n - REC_SIZE + 1)
                    for k in range(off + 1, lim):
                        if (_u32le(chunk, k + 16) >> 6) == W2_MAGIC:
                            nxt = k
                            break
                    off = nxt if nxt is not None else off + REC_SIZE
                    continue
                r = parse_record(chunk[off:off + REC_SIZE], ts)
                t = r[7]
                out.append(_ROW_FMT % (r[0], r[1], r[2], r[3], r[4], r[5], r[6],
                                       t[0], t[1], t[2], t[3],
                                       t[4], t[5], t[6], t[7]))
                rows += 1
                off += REC_SIZE
            if out:
                fc.write("\n".join(out))
                fc.write("\n")
            done += n
            if on_progress is not None:
                on_progress(done, total, rows, bad)
    return rows, bad


class Capture(object):
    """一次性采集任务：跑在后台线程，把环形缓冲里的新周期取出来落盘。"""

    def __init__(self, outdir, duration=10.0, csv=False, tag="capture"):
        self.outdir = outdir
        self.duration = float(duration)
        self.csv = False          # 采集只写 .bin；解码成 CSV 由 decode_bin() 在采集完成后做
        self.tag = tag
        self.state = "idle"          # idle|running|done|error
        self.msg = ""
        self.period_size = 0
        self.num_periods = 0
        self.periods = 0
        self.lost_periods = 0
        self.bytes = 0
        self.started = 0
        self.finished = 0
        self.name = ""
        self._stop = threading.Event()
        self._th = None

    # ---- 对外 ----
    def start(self):
        if self.state == "running":
            return False
        self.state = "running"
        self.msg = ""
        self.periods = 0
        self.lost_periods = 0
        self.bytes = 0
        self.started = int(time.time())
        self.finished = 0
        self._stop.clear()
        self._th = threading.Thread(target=self._run)
        self._th.daemon = True
        self._th.start()
        return True

    def stop(self):
        self._stop.set()
        if self._th:
            self._th.join(timeout=5)

    def status(self):
        d = {"state": self.state, "msg": self.msg, "name": self.name,
             "periods": self.periods, "lost": self.lost_periods,
             "bytes": self.bytes, "duration": self.duration,
             "started": self.started, "finished": self.finished,
             "csv": self.csv, "period_size": self.period_size,
             "num_periods": self.num_periods}
        if self.state == "running" and self.periods and self.period_size:
            el = max(0.001, time.time() - self._t_begin)
            d["rate_evt"] = self.periods * (self.period_size / float(REC_SIZE)) / el
        return d

    # ---- 线程主体 ----
    def _run(self):
        fd = None
        mm = None
        try:
            fd = os.open("/dev/tlu_dma", os.O_RDONLY)
            info = bytearray(16)
            fcntl.ioctl(fd, TLUDMA_GET_INFO, info, True)
            period_size, num_periods, buf_len = struct.unpack("<III", bytes(info[:12]))
            if period_size <= 0 or num_periods <= 0 or buf_len != period_size * num_periods:
                raise RuntimeError("ioctl 返回的环参数异常: %s" % ((period_size, num_periods, buf_len),))
            self.period_size = period_size
            self.num_periods = num_periods

            try:
                fcntl.ioctl(fd, TLUDMA_STOP, 0)
            except OSError:
                pass                                    # 本来没在跑
            fcntl.ioctl(fd, TLUDMA_START, 0)

            mm = mmap.mmap(fd, buf_len, mmap.MAP_SHARED, mmap.PROT_READ)

            os.makedirs(self.outdir, exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S")
            self.name = "%s-%s" % (stamp, self.tag)
            bin_path = os.path.join(self.outdir, self.name + ".bin")
            self.bin_path = bin_path

            fb = open(bin_path, "wb")
            last = 0
            self._t_begin = time.time()
            deadline = self._t_begin + self.duration

            while not self._stop.is_set() and time.time() < deadline:
                done = struct.unpack("<Q", os.read(fd, 8))[0]
                if done == last:
                    self._stop.wait(0.02)
                    continue
                first = last + 1
                if done - last > num_periods:           # 追不上，最老的已被覆盖
                    self.lost_periods += (done - num_periods) - last
                    first = done - num_periods + 1
                for n in range(first, done + 1):
                    off = ((n - 1) % num_periods) * period_size
                    chunk = mm[off:off + period_size]
                    fb.write(chunk)
                    self.bytes += len(chunk)
                    self.periods += 1
                last = done
                fb.flush()

            fb.close()
            self.state = "done"
            self.msg = "采集完成"
        except Exception as e:                          # 任何异常都要让状态可见
            self.state = "error"
            self.msg = "%s: %s" % (type(e).__name__, e)
        finally:
            self.finished = int(time.time())
            try:
                if fd is not None:
                    try:
                        fcntl.ioctl(fd, TLUDMA_STOP, 0)
                    except OSError:
                        pass
                    os.close(fd)
            except Exception:
                pass
            try:
                if mm is not None:
                    mm.close()
            except Exception:
                pass


def list_captures(outdir):
    out = []
    try:
        for fn in sorted(os.listdir(outdir)):
            if not (fn.endswith(".bin") or fn.endswith(".csv")):
                continue
            p = os.path.join(outdir, fn)
            try:
                out.append({"name": fn, "size": os.path.getsize(p),
                            "mtime": int(os.path.getmtime(p))})
            except OSError:
                pass
    except OSError:
        pass
    out.sort(key=lambda d: -d["mtime"])
    return out


# =========================================================================
# 以太网直传：DMA 写 DDR 环 → 用户态 mmap 读 → TCP 推给 PC（不落盘）
# =========================================================================
NET_MAGIC = b"TLU1"
NET_HDR = struct.Struct("<4sIIQ")        # magic | seq | period_size | tick_us（20 B）

# 用户态聚合参数：
#   NET_AGG_BYTES   一次 sendmsg 想凑多少字节（1 MiB ≈ 43 个 24 KB 周期）。
#                   头与数据用 iovec 直接指向 mmap，不拷进 Python 缓冲区。
#   NET_SNDBUF_FORCE 内核 wmem_max 只有 160 KB，SO_SNDBUF 会被截断到 320 KB，
#                   发送循环于是总在等内核腾缓冲；SO_SNDBUFFORCE 才能真正拿到 4 MB。
NET_AGG_BYTES = 1 << 20          # 一次 sendmsg 聚合 ~1 MiB（约 43 个 24 KB 周期）
NET_SNDBUF_FORCE = 4 << 20

# 攒批超时（毫秒）：1 MiB 没攒满，但已经等了这么久，就先把已有的发出去。
#   0    = 老行为：有一批就立刻发（延迟最低，低速率下每周期一次 sendmsg）
#   5000 = 默认：最多攒 5 s，攒满 1 MiB 或到时立刻发
NET_AGG_FLUSH_MS = 5000


def _send_iov(sock, iov):
    """把 iovec 列表发完；sendmsg 可能只发出去一部分，按字节扣掉再续发。"""
    while iov:
        try:
            n = sock.sendmsg(iov)
        except AttributeError:                 # 极老的 python 没有 sendmsg
            n = sock.send(b"".join(iov))
        if n <= 0:
            raise RuntimeError("sendmsg 返回 %d" % n)
        while iov and n >= len(iov[0]):
            n -= len(iov[0])
            iov.pop(0)
        if iov and n:
            iov[0] = memoryview(iov[0])[n:]


def dma_info(dev="/dev/tlu_dma"):
    """只读查询 DMA 环参数，不启动传输。"""
    fd = os.open(dev, os.O_RDONLY)
    try:
        info = bytearray(16)
        fcntl.ioctl(fd, TLUDMA_GET_INFO, info, True)
        ps, np, bl, _ = struct.unpack("<IIII", bytes(info))
        return {"ok": True, "period_size": ps, "num_periods": np, "buf_len": bl}
    finally:
        os.close(fd)


class NetStream(object):
    """把 DDR 环里的新周期通过 TCP 原样推给 PC，板端不写任何文件。

    帧格式与主机端 net-send.py / net-recv.py 完全一致：
        '<4sIIQ' (magic=b'TLU1', seq, period_size, tick_us) + period_size 字节原始周期
    """

    def __init__(self, dev="/dev/tlu_dma"):
        self.dev = dev
        self.state = "idle"        # idle|running|done|error
        self.msg = ""
        self.host = ""
        self.port = 0
        self.duration = 0.0
        self.periods = 0
        self.bytes = 0
        self.lost = 0
        self.seq = 0
        self.period_size = 0
        self.num_periods = 0
        self.buf_len = 0
        self.started = 0
        self.finished = 0
        self._stop = threading.Event()
        self._th = None
        self._t0 = 0.0
        self.flush_ms = NET_AGG_FLUSH_MS

    # ---- 对外 ----
    def start(self, host, port=5001, seconds=30.0, skip=0, flush_ms=None):
        if self.state == "running":
            return False, "直传已经在跑了"
        host = (host or "").strip()
        if not host:
            return False, "没填目标 IP"
        try:
            port = int(port)
            if not (1 <= port <= 65535):
                raise ValueError()
        except (TypeError, ValueError):
            return False, "端口不合法"
        try:
            seconds = float(seconds)
            if seconds <= 0:
                raise ValueError()
        except (TypeError, ValueError):
            return False, "时长不合法"
        if flush_ms is None:
            flush_ms = NET_AGG_FLUSH_MS
        try:
            self.flush_ms = max(0, int(float(flush_ms)))
        except (TypeError, ValueError):
            self.flush_ms = NET_AGG_FLUSH_MS
        self.host = host
        self.port = port
        self.duration = seconds
        self.periods = 0
        self.bytes = 0
        self.lost = 0
        self.seq = 0
        self.msg = ""
        self.started = int(time.time())
        self.finished = 0
        self._stop.clear()
        self._skip = max(0, int(skip or 0))
        self._t0 = 0.0
        self.state = "running"
        self._th = threading.Thread(target=self._run)
        self._th.daemon = True
        self._th.start()
        return True, ""

    def stop(self):
        self._stop.set()
        if self._th is not None:
            self._th.join(timeout=5)

    def status(self):
        d = {"state": self.state, "msg": self.msg,
             "host": self.host, "port": self.port, "duration": self.duration,
             "periods": self.periods, "bytes": self.bytes, "lost": self.lost,
             "period_size": self.period_size, "num_periods": self.num_periods,
             "buf_len": self.buf_len,
             "started": self.started, "finished": self.finished,
             "flush_ms": self.flush_ms}
        if self.state == "running" and self._t0 > 0:
            el = max(0.001, time.time() - self._t0)
            d["elapsed"] = round(el, 2)
            d["mb_s"] = round(self.bytes / 1048576.0 / el, 3)
            d["remaining"] = round(max(0.0, self.duration - el), 1)
            if self.period_size:
                d["evt_s"] = int(self.periods * (self.period_size / float(REC_SIZE)) / el)
        return d

    def _fail(self, e):
        self.state = "error"
        self.msg = "%s: %s" % (type(e).__name__, e)

    # ---- 线程主体 ----
    def _run(self):
        fd = None
        mm = None
        sock = None
        try:
            fd = os.open(self.dev, os.O_RDWR)
            info = bytearray(16)
            fcntl.ioctl(fd, TLUDMA_GET_INFO, info, True)
            ps, np, bl = struct.unpack("<III", bytes(info[:12]))
            if ps <= 0 or np <= 0 or bl != ps * np:
                raise RuntimeError("ioctl 环参数异常: %s" % ((ps, np, bl),))
            self.period_size, self.num_periods, self.buf_len = ps, np, bl

            try:
                fcntl.ioctl(fd, TLUDMA_STOP, 0)
            except OSError:
                pass
            fcntl.ioctl(fd, TLUDMA_START, 0)
            mm = mmap.mmap(fd, bl, mmap.MAP_SHARED, mmap.PROT_READ)

            self.msg = "连接 %s:%d ..." % (self.host, self.port)
            sock = socket.create_connection((self.host, self.port), 5)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
            except OSError:
                pass
            # 顺序不能反：SO_SNDBUF 会被 wmem_max 截断，先设小的再 FORCE 才能留住大缓冲
            try:
                sock.setsockopt(socket.SOL_SOCKET,
                                getattr(socket, "SO_SNDBUFFORCE", 32),
                                NET_SNDBUF_FORCE)
            except (OSError, AttributeError):
                pass
            self.msg = "已连接，推送中"

            last = 0
            self._t0 = time.time()
            deadline = self._t0 + self.duration
            if self._skip:
                d0 = struct.unpack("<Q", os.read(fd, 8))[0]
                last = max(0, d0 - self._skip)

            mv = memoryview(mm)              # 零拷贝：iovec 直接指向 DMA 环
            hdr = NET_HDR.pack
            flush_s = max(0, int(self.flush_ms)) / 1000.0
            pend = []                        # 待发批次：hdr, data, hdr, data ...
            pend_bytes = 0
            pend_t0 = 0.0

            def _flush():
                # 把当前批次发出去（可能远小于 1 MiB）。_send_iov 会消费 iov，先数。
                if not pend:
                    return
                sent_periods = len(pend) // 2
                _send_iov(sock, pend)
                del pend[:]
                self.periods += sent_periods
                self.bytes += sent_periods * ps

            while not self._stop.is_set() and time.time() < deadline:
                done = struct.unpack("<Q", os.read(fd, 8))[0]
                if done > last:
                    first = last + 1
                    if done - last > np:                 # 追不上，最老的已被覆盖
                        self.lost += (done - np) - last
                        first = done - np + 1
                    n = first
                    while n <= done and not self._stop.is_set():
                        if pend and pend_bytes + ps + NET_HDR.size > NET_AGG_BYTES:
                            _flush()                     # 攒满 1 MiB 了，先发
                            pend_bytes = 0
                        off = ((n - 1) % np) * ps
                        self.seq += 1
                        tick_us = int((time.time() - self._t0) * 1000000.0) & 0xFFFFFFFFFFFF
                        if not pend:
                            pend_t0 = time.time()
                        pend.append(hdr(NET_MAGIC, self.seq & 0xFFFFFFFF, ps, tick_us))
                        pend.append(mv[off:off + ps])
                        pend_bytes += ps + NET_HDR.size
                        n += 1
                    last = done
                # 攒批超时：没攒够 1 MiB，但已经等了 flush_ms，先把已有的发出去
                if pend and flush_s and (time.time() - pend_t0) >= flush_s:
                    _flush()
                    pend_bytes = 0
                if pend and not flush_s:
                    _flush()                             # flush_ms=0：老行为，立刻发
                    pend_bytes = 0
                # 1 ms 而不是 20 ms：5 MHz 下一个周期 205 us 就满，睡太久会攒成
                # 大突发，也让环更容易被写指针越过。
                self._stop.wait(0.001)
            _flush()                     # 收尾：最后不满 1 MiB 的批次也要发掉

            self.state = "done"
            self.msg = "推流结束"
        except Exception as e:
            # 接收端先关连接（用户按 Ctrl+C / 到了 --seconds）会让 sendall 抛
            # BrokenPipe/ConnectionReset/timeout。这是"被我们要求停下"，不是故障，
            # 否则页面会挂一条吓人的 error 让人以为采集失败。
            if self._stop.is_set():
                self.state = "done"
                self.msg = "推流结束（接收端已停止）"
            else:
                self._fail(e)
        finally:
            self.finished = int(time.time())
            try:
                if sock is not None:
                    sock.close()
            except Exception:
                pass
            try:
                if fd is not None:
                    try:
                        fcntl.ioctl(fd, TLUDMA_STOP, 0)
                    except OSError:
                        pass
                    os.close(fd)
            except Exception:
                pass
            try:
                if mm is not None:
                    mm.close()
            except Exception:
                pass

