# -*- coding: utf-8 -*-
"""WR (White Rabbit) 核访问层 —— 只依赖标准库，Python 3.5 可用。

三件事：
  1) WR 寄存器窗口 0x80080000（子块步长 16 字节）的读，以及白名单内的写；
  2) WRPC 诊断寄存器（0x80082000）的解码：链路 / 伺服 / PTP / TAI 时间 / 延迟 / 温度；
  3) AXI-UARTLite（0x42C00000，9600 8N1）上跑 WR 壳命令，用来真正"配置" WR。

地址律（WR_寄存器与AXI_UARTLite手册.md §3）：
    PS 地址 = 0x80000000 + (WB 字节偏移 × 4)
    子块基址 = 0x80000000 + (二级偏移 × 4)
    寄存器地址 = 子块基址 + 字号 × 16
  早期用"二级偏移 ×1"（如 0x80020800）读到的是 LM32 固件字，成对重复，别再用。

寄存器读写：必须走 ctypes 的 c_uint32 指针，**不能**用 struct.pack_into 读写这块
mmap（会 SIGBUS，实测 exit 135）—— 与 tlu_hw.py 里 IIC 窗口同一个坑。
"""

import ctypes
import mmap
import os
import threading
import re
import time

# ---- 寄存器表来自 regmap-wr.json（TLU 侧在 regmap-tlu.json，两份互不相干）----
# 改子块名 / 基址 / 字数 / 寄存器名 / 逐位说明，只改 regmap-wr.json。
# 环境变量 TLU_REGMAP_WR 可指向别的文件；旧的合并格式也能读（自动取其中的 "wr" 段）。
# 文件缺失时退化为空表：WR 页仍能读写寄存器，只是没有名字和说明。
_REGMAP_PATH = os.environ.get("TLU_REGMAP_WR") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "regmap-wr.json")


def _load_wr_map():
    import io as _io
    import json as _json
    try:
        with _io.open(_REGMAP_PATH, encoding="utf-8") as f:
            doc = _json.load(f)
    except Exception as e:
        import sys as _sys
        _sys.stderr.write("WARN: 寄存器表 %s 未加载（%s）；WR 页缺少寄存器名与说明\n"
                          % (_REGMAP_PATH, e))
        return {}
    # 新的 regmap-wr.json 顶层就是 blocks/names/…；旧的合并格式外面套了一层 "wr"
    if "blocks" in doc or "names" in doc:
        return doc
    return doc.get("wr") or {}


_WR = _load_wr_map()

WR_LEN = 0x4000
ULITE_LEN = 0x1000
WR_BASE = int(_WR.get("window_base") or "0x80080000", 16)
ULITE_BASE = int(_WR.get("ulite_base") or "0x42C00000", 16)

# 子块表：key / 显示名 / 基址 / 字数
BLOCKS = [
    {"key": b["key"], "name": b["name"], "base": int(b["base"], 16), "count": int(b["count"])}
    for b in (_WR.get("blocks") or [])
]
BLOCK_BY_KEY = dict((b["key"], b) for b in BLOCKS)

# 每个子块的寄存器名（按字号索引的列表，未命名的位置留 "-"）
NAMES = dict((k, list(v)) for k, v in (_WR.get("names") or {}).items())

# 逐字说明：(block, word) -> 一句话
NOTES = {}
for _blk, _words in (_WR.get("notes") or {}).items():
    for _i, _txt in _words.items():
        NOTES[(_blk, int(_i))] = _txt

# 伺服状态 / PTP 状态码表：值 -> (英文名, 中文含义)
SERVOSTATE = dict((int(k), tuple(v)) for k, v in (_WR.get("servostate") or {}).items())
PTPSTATE = dict((int(k), tuple(v)) for k, v in (_WR.get("ptpstate") or {}).items())

# 允许写的寄存器全表：(block, word) -> 说明。其余一律只读。
WRITABLE = {}
for _w in (_WR.get("writable") or []):
    WRITABLE[(_w["block"], int(_w["i"]))] = _w["why"]

# 波特率 -> BCR 值（bcr = baud * 1048576 / 62500000）
BCR_TABLE = dict((int(k), int(v)) for k, v in (_WR.get("bcr") or {}).items())


class _Win(object):
    """一段 /dev/mem 窗口。读写一律 32 bit，走 ctypes 指针。"""

    def __init__(self, base, length, fake=False):
        self.base = base
        self.length = length
        self.error = None
        self._fd = None
        self._mm = None
        self._arr = None
        try:
            self._fd = os.open("/dev/mem", os.O_RDWR | getattr(os, "O_SYNC", 0))
            self._mm = mmap.mmap(self._fd, length, mmap.MAP_SHARED,
                                 mmap.PROT_READ | mmap.PROT_WRITE, offset=base)
        except (OSError, ValueError) as e:
            self.error = str(e)
            # sim / Windows：没有 /dev/mem 时用一块零缓冲顶着，
            # 读回 0、写入只落在内存里，页面照样能看，也不会碰硬件。
            self._mm = bytearray(length) if fake else None

    @property
    def ok(self):
        return self._mm is not None

    def ptr(self):
        if self._arr is None:
            # 注意：只能从 mmap 的缓冲区建 ctypes 数组，
            # 不能用 struct.pack_into（SIGBUS）。
            self._buf = (ctypes.c_char * self.length).from_buffer(self._mm)
            self._arr = ctypes.cast(self._buf, ctypes.POINTER(ctypes.c_uint32))
        return self._arr

    def rd(self, addr):
        return int(self.ptr()[(addr - self.base) // 4])

    def wr(self, addr, v):
        self.ptr()[(addr - self.base) // 4] = ctypes.c_uint32(v & 0xFFFFFFFF).value

    def close(self):
        self._arr = None
        self._buf = None
        try:
            if self._mm is not None:
                self._mm.close()
        except (AttributeError, BufferError, ValueError):
            pass
        try:
            if self._fd is not None:
                os.close(self._fd)
        except OSError:
            pass
        self._mm = None
        self._fd = None


# ============================ AXI-UARTLite ============================

UL_RX = 0x00
UL_TX = 0x04
UL_STAT = 0x08
UL_BCR = 0x04
UL_CTRL = 0x0C
UL_ST_RX_VALID = 0x01
UL_ST_RX_FULL = 0x02
UL_ST_TX_EMPTY = 0x04
UL_ST_TX_FULL = 0x08

NL = chr(10)
CHAR_GAP = 0.010          # WR 侧 uart_async_rx 没有 FIFO，字符间隔必须 ≥10 ms


def _clean(raw):
    """WR shell prefixes every echoed char with ESC[1@ (VT100 insert).
    Strip all ESC sequences so the reply is plain text."""
    txt = raw.decode("utf-8", "replace")
    esc = chr(27)
    out = []
    i = 0
    n = len(txt)
    while i < n:
        c = txt[i]
        if c == esc:
            j = i + 1
            if j < n and txt[j] == "[":
                j += 1
                while j < n and txt[j] in "0123456789;?<>":
                    j += 1
                if j < n:
                    j += 1
            else:
                j = i + 2
            i = j
            continue
        out.append(c)
        i += 1
    txt = "".join(out)
    txt = txt.replace(chr(13) + chr(10), chr(10)).replace(chr(13), chr(10))
    return txt


class UartLite(object):
    """AXI-UARTLite（按字节偏移，**不 ×4**）。WR 壳只认它。"""

    def __init__(self, base=ULITE_BASE, gap=CHAR_GAP):
        self.win = _Win(base, ULITE_LEN)
        self.gap = gap
        self.lock = threading.Lock()
        self.last_bcr = None             # BCR 只写、读回恒 0，只能记最后一次写值

    def bcr_readback(self):
        if not self.win.ok:
            return {"ok": False, "error": self.win.error}
        return {"ok": True,
                "raw": self.win.rd(self.win.base + UL_BCR),
                "last_written": self.last_bcr,
                "note": "BCR 只写，读回恒 0；这里显示本次运行最后一次写入值"}

    @property
    def ok(self):
        return self.win.ok

    def status(self):
        if not self.win.ok:
            return {"ok": False, "error": self.win.error}
        s = self.win.rd(self.win.base + UL_STAT)
        return {"ok": True, "raw": s,
                "rx_valid": 1 if s & UL_ST_RX_VALID else 0,
                "rx_full": 1 if s & UL_ST_RX_FULL else 0,
                "tx_empty": 1 if s & UL_ST_TX_EMPTY else 0,
                "tx_full": 1 if s & UL_ST_TX_FULL else 0,
                "overrun": 1 if s & 0x20 else 0,
                "framing": 1 if s & 0x40 else 0,
                "parity": 1 if s & 0x80 else 0}

    def reset(self):
        if not self.win.ok:
            return False
        self.win.wr(self.win.base + UL_CTRL, 0x03)   # TX RST | RX RST
        time.sleep(0.02)
        self.win.wr(self.win.base + UL_CTRL, 0x00)
        return True

    def getc(self):
        if not self.win.ok:
            return None
        s = self.win.rd(self.win.base + UL_STAT)
        if not (s & UL_ST_RX_VALID):
            return None
        return self.win.rd(self.win.base + UL_RX) & 0xFF

    def putc(self, b):
        if not self.win.ok:
            return False
        # FIFO 只有 16 B，满了要等
        for _ in range(400):
            if not (self.win.rd(self.win.base + UL_STAT) & UL_ST_TX_FULL):
                break
            time.sleep(0.002)
        self.win.wr(self.win.base + UL_TX, b & 0xFF)
        return True

    def drain(self, sec=0.12):
        """把 RX FIFO 里的残渣全读掉，返回读到的字节数。"""
        n = 0
        end = time.time() + sec
        while time.time() < end:
            got = False
            while True:
                c = self.getc()
                if c is None:
                    break
                n += 1
                got = True
            if not got:
                time.sleep(0.004)
        return n

    def _send_line(self, text):
        for ch in text:
            self.putc(ord(ch) & 0xFF)
            time.sleep(self.gap)
        self.putc(0x0D)                  # 壳用 CR 结束行，不是 CRLF
        # 这里**不能**再睡：回包紧跟着 CR 就出来了，睡 10 ms 会让只有
        # 16 B 的 RX FIFO 在开始收之前就溢出（stat 行前几个字段丢字）
        _ = self.win.rd(self.win.base + UL_STAT)

    def _collect(self, sec):
        """紧贴轮询：UARTLite 的 RX FIFO 只有 16 B（@9600 = 16 ms），
        中间任何 sleep 都会造成溢出丢字节。"""
        out = bytearray()
        end = time.time() + sec
        while time.time() < end:
            c = self.getc()
            if c is None:
                time.sleep(0.002)
                continue
            out.append(c)
        return bytes(out)

    def _collect_until(self, sec, marker=b"wrc#"):
        """收到提示符就提前返回：stat 这类命令会打印两次，固定窗口会截断后半段。"""
        out = bytearray()
        end = time.time() + sec
        while time.time() < end:
            c = self.getc()
            if c is None:
                if marker and marker in out:
                    break
                time.sleep(0.002)
                continue
            out.append(c)
        return bytes(out)

    def cmd(self, text, settle=0.7, quiet_console=True):
        """发一条壳命令并收回显。返回 dict。"""
        if not self.win.ok:
            return {"ok": False, "error": "UARTLite 未映射：%s" % self.win.error}
        if not text or len(text) > 120:
            return {"ok": False, "error": "命令长度 1~120"}
        with self.lock:
            drop1 = self.drain(0.10)
            pre = b""
            if quiet_console:
                # 先关异步刷屏，否则命令会被 lnk:/stat 行冲掉
                self._send_line("stat off")
                pre = self._collect(0.25)
                self.drain(0.06)
            self._send_line(text)
            raw = self._collect_until(settle)
        txt = _clean(raw)
        # 去掉壳提示符（wrc#）与回显的命令行
        txt = txt.replace("wrc#", "")
        lines = [ln.strip() for ln in txt.split(NL)]
        lines = [ln for ln in lines if ln.strip()]
        # 第一行通常就是刚发的命令（回显）；被截断成命令前缀也丢掉
        if lines:
            f = lines[0].strip()
            if f == text or (len(f) < len(text) and text.startswith(f)):
                lines.pop(0)
        return {"ok": True, "cmd": text, "lines": lines,
                "text": NL.join(lines), "bytes": len(raw),
                "dropped_before": drop1,
                "pre": _clean(pre).strip()[:400]}


# ============================== WR 核 ==============================

def _s32(v):
    v &= 0xFFFFFFFF
    return v - 0x100000000 if v & 0x80000000 else v


def decode_temp(raw):
    """Q16.16 定点。0x80000000 = -32768.0000 = 传感器未接（正常）。"""
    raw &= 0xFFFFFFFF
    if raw == 0x80000000:
        return None                        # 传感器未接，界面显示 "—"
    i = int(raw) >> 16
    frac = (int(raw) & 0xFFFF) * 10000 // 65536
    return {"int": i, "frac": frac, "c": i + frac / 10000.0,
            "text": "%d.%04d" % (i, frac)}


class WrCore(object):
    def __init__(self, sim=False):
        self.sim = sim
        self.lock = threading.Lock()
        self.win = _Win(WR_BASE, WR_LEN, fake=sim)
        self.uart = UartLite()
        self.last_read = 0

    @property
    def ok(self):
        return self.sim or self.win.ok

    # ---- 原始读 ----
    def word(self, block, n):
        b = BLOCK_BY_KEY.get(block)
        if b is None or n < 0 or n >= b["count"]:
            raise ValueError("bad register %s[%s]" % (block, n))
        return self.win.rd(b["base"] + n * 16)

    def block(self, key):
        b = BLOCK_BY_KEY.get(key)
        if b is None:
            return None
        names = NAMES.get(key) or []
        out = []
        for n in range(b["count"]):
            addr = b["base"] + n * 16
            try:
                v = self.win.rd(addr)
            except Exception as e:
                v = 0
                out.append({"i": n, "name": names[n] if n < len(names) else "w%d" % n,
                            "addr": "0x%08X" % addr, "v": v, "hex": "-----",
                            "bits": [], "note": "读失败 %s" % e,
                            "rw": ("diag", n) in WRITABLE})
                continue
            v &= 0xFFFFFFFF
            nm = names[n] if n < len(names) else "w%d" % n
            out.append({"i": n, "name": nm, "addr": "0x%08X" % addr,
                        "v": v, "hex": "0x%08X" % v,
                        "bits": [k for k in range(32) if (v >> k) & 1],
                        "note": NOTES.get((key, n), ""),
                        "rw": (key, n) in WRITABLE})
        return {"key": key, "name": b["name"],
                "base": "0x%08X" % b["base"], "words": out}

    def all_blocks(self):
        return [{"key": b["key"], "name": b["name"],
                 "base": "0x%08X" % b["base"], "count": b["count"]}
                for b in BLOCKS]

    def read_all_blocks(self):
        return [self.block(b["key"]) for b in BLOCKS]

    # ---- diag 解码 ----
    def diag(self):
        if not self.win.ok:
            return {"ok": False, "error": self.win.error}
        r = [self.win.rd(0x80082000 + i * 16) & 0xFFFFFFFF for i in range(20)]
        sstat, pstat, ptp = r[2], r[3], r[4]
        ss = (sstat >> 8) & 0xF
        ps = ptp & 0xFF
        ssn = SERVOSTATE.get(ss, ("UNKNOWN", "未知状态 %d" % ss))
        psn = PTPSTATE.get(ps, ("WR_STATE_%d" % ps, "WR 专有状态"))
        temp = decode_temp(r[19])
        sec = ((r[8] & 0xFFFFFFFF) << 32) | (r[9] & 0xFFFFFFFF)
        mu = ((r[11] & 0xFFFFFFFF) << 32) | (r[12] & 0xFFFFFFFF)
        dms = ((r[13] & 0xFFFFFFFF) << 32) | (r[14] & 0xFFFFFFFF)
        return {
            "ok": True,
            "ver": r[0],
            "ctrl": r[1],
            "snapshot_frozen": 1 if (r[1] & 0x100) else 0,
            "wr_mode": sstat & 1,
            "servostate": ss,
            "servostate_name": ssn[0],
            "servostate_cn": ssn[1],
            "servo_ok": 1 if ss == 4 else 0,
            "link": pstat & 1,
            "locked": (pstat >> 1) & 1,
            "ptpstate": ps,
            "ptpstate_name": psn[0],
            "ptpstate_cn": psn[1],
            "ptp_slave": 1 if ps == 9 else 0,
            "astat": r[5] & 0xFF,
            "txfcnt": r[6],
            "rxfcnt": r[7],
            "sec": sec,
            "sec_lsb": r[9],
            "ns": r[10] % 1000000000,
            "ns_raw": r[10],
            "mu_ps": mu,
            "dms_ps": dms,
            "asym_ps": _s32(r[15]),
            "cko_ps": _s32(r[16]),
            "setp_ps": _s32(r[17]),
            "ucnt": r[18],
            "temp": temp,
            "raw": r,
        }

    def board(self):
        """Syscon 里的板卡信息。"""
        if not self.win.ok:
            return {"ok": False, "error": self.win.error}
        hwfr = self.win.rd(0x80081030)
        hwifr = self.win.rd(0x80081040)
        name = "".join(chr((hwifr >> (8 * k)) & 0xFF) for k in range(4))
        name = "".join(c for c in name if 32 <= ord(c) < 127)
        return {"ok": True,
                "name": name,
                "memsize_kb": hwfr & 0xF,
                "storage_type": (hwfr >> 8) & 0x3,
                "storage_sec": (hwfr >> 16) & 0xFFFF,
                "sdb_base": self.win.rd(0x80081050),
                "tcr": self.win.rd(0x80081060),
                "tvr": self.win.rd(0x80081070),
                "gpsr": self.win.rd(0x80081010),
                "sfp_det": (self.win.rd(0x80081010) >> 7) & 1,
                "btn1": (self.win.rd(0x80081010) >> 5) & 1,
                "btn2": (self.win.rd(0x80081010) >> 6) & 1}

    def status(self):
        """给前端 1 s 轮询用的小快照。"""
        st = {"ok": self.ok, "sim": self.sim,
              "uart": self.uart.status(),
              "base": "0x%08X" % WR_BASE,
              "ulite": "0x%08X" % ULITE_BASE}
        if not self.ok:
            st["error"] = self.win.error
            return st
        if self.sim:
            st["diag"] = {"ok": True, "ver": 1, "ctrl": 1, "wr_mode": 1,
                          "servostate": 4, "servostate_name": "TRACK_PHASE",
                          "servostate_cn": "相位跟踪（正常锁定）", "servo_ok": 1,
                          "link": 1, "locked": 1, "ptpstate": 9,
                          "ptpstate_name": "PPS_SLAVE", "ptpstate_cn": "slave（目标态）",
                          "ptp_slave": 1, "astat": 1, "txfcnt": 0, "rxfcnt": 0,
                          "sec": 0, "sec_lsb": 0, "ns": 0, "ns_raw": 0,
                          "mu_ps": 0, "dms_ps": 0, "asym_ps": 0, "cko_ps": 0,
                          "setp_ps": 0, "ucnt": 0, "temp": None,
                          "snapshot_frozen": 0, "raw": [0] * 20}
            st["board"] = {"ok": True, "name": "SIM", "memsize_kb": 4,
                           "storage_type": 0, "storage_sec": 0, "sdb_base": 0,
                           "tcr": 0, "tvr": 0, "gpsr": 0, "sfp_det": 0,
                           "btn1": 0, "btn2": 0}
        else:
            st["diag"] = self.diag()
            st["board"] = self.board()
        return st

    # ---- 白名单写 ----
    def write(self, block, n, value):
        key = (block, int(n))
        if key not in WRITABLE:
            return {"ok": False, "error": "%s[%d] 不在可写白名单内（只读）" % (block, n)}
        b = BLOCK_BY_KEY.get(block)
        if b is None or n < 0 or n >= b["count"]:
            return {"ok": False, "error": "bad register"}
        if key == ("diag", 1):
            # CTRL 只允许动 bit8（快照冻结），其余位保持
            cur = self.win.rd(b["base"] + n * 16)
            v = (cur & ~0x100) | (0x100 if (int(value) & 0x100) else 0)
        else:
            v = int(value) & 0xFFFFFFFF
        with self.lock:
            before = self.win.rd(b["base"] + n * 16)
            self.win.wr(b["base"] + n * 16, v)
            time.sleep(0.01)
            after = self.win.rd(b["base"] + n * 16)
        nm = (NAMES.get(block) or [])[n] if n < len(NAMES.get(block) or []) else "w%d" % n
        return {"ok": True, "block": block, "i": n, "name": nm,
                "wrote": v, "before": before, "after": after,
                "readback_ok": after == v,
                "note": "该寄存器只写、读回恒 0" if (block, n) == ("uart", 1) else ""}

    def writable_list(self):
        """告诉前端哪些寄存器可以写、以及白名单理由。"""
        out = []
        for (blk, i), why in sorted(WRITABLE.items()):
            nm = (NAMES.get(blk) or [])
            out.append({"block": blk, "i": i,
                        "name": nm[i] if i < len(nm) else "w%d" % i,
                        "why": why})
        return out

    def set_bcr(self, baud=9600):
        code = BCR_TABLE.get(int(baud))
        if code is None:
            code = int(round(int(baud) * 1048576.0 / 62500000.0))
        r = self.write("uart", 1, code)
        if r.get("ok"):
            self.uart.last_bcr = code
            r["baud"] = int(baud)
        return r

    def snapshot(self, freeze=True):
        return self.write("diag", 1, 0x100 if freeze else 0x000)

    def close(self):
        self.win.close()
        self.uart.win.close()


# ============================ 交互终端 ============================

class WrTerm(object):
    """独占 UARTLite 的交互终端。

    - 后台线程持续把 RX FIFO 读空，按“绝对字节偏移”保留最近 cap 字节；
      前端只带 since 来取增量，因此 stat on / gui 这类每秒刷新的输出可以一直流。
    - 发送走队列，逐字节保持 CHAR_GAP（10 ms），因为 WR 侧 uart_async_rx 没有 FIFO。
    - ESC 序列（壳给每个回显字符都塞一个 ESC[1@）在入队时剥掉，
      CR/CRLF 归一成 LF，退格直接改缓冲。
    """

    def __init__(self, uart, cap=65536):
        self.uart = uart
        self.cap = cap
        self.lock = threading.Lock()
        self.buf = bytearray()
        self.base = 0
        self.drop = 0
        self.txq = []
        self.last_tx = 0.0
        self.gap = CHAR_GAP
        self.stop = False
        self.in_esc = 0
        self.last_nl = True
        self.t = None
        # 静默自愈：PL 软复位会清掉 WR 侧写不回的波特率分频
        self.sent_at = 0.0
        self.sent_data = []
        self.sent_retry = 0
        self.rx_after_send = 0
        self.silent_heal = 0

    # ---- 生命周期 ----
    def start(self):
        if self.t is not None:
            return self
        self.t = threading.Thread(target=self._loop)
        self.t.setDaemon(True)
        self.t.start()
        return self

    def close(self):
        self.stop = True

    # ---- 内部：入缓冲 ----
    def _push(self, c):
        self.rx_after_send += 1              # 有任何回包就不再自愈
        if self.in_esc == 1:
            self.in_esc = 2 if c == 0x5B else 0      # '['
            return
        if self.in_esc == 2:
            if 0x40 <= c <= 0x7E:                    # CSI 结束字节
                self.in_esc = 0
            return
        if c == 0x1B:
            self.in_esc = 1
            return
        if c in (0x0D, 0x0A):
            if not self.last_nl:
                self.buf.append(0x0A)
                self.last_nl = True
            return
        if c == 0x08:                                # 退格
            if len(self.buf):
                self.buf.pop()
            self.last_nl = False
            return
        if c < 0x20 and c != 0x09:
            return
        self.buf.append(c)
        self.last_nl = False
        if len(self.buf) > self.cap:
            n = len(self.buf) - self.cap
            del self.buf[:n]
            self.base += n
            self.drop += n

    # ---- 后台线程 ----
    def _loop(self):
        idle = 0
        while not self.stop:
            did = False
            try:
                if self.uart.win.ok:
                    if self.txq:
                        s = self.uart.win.rd(self.uart.win.base + UL_STAT)
                        if not (s & UL_ST_TX_FULL):
                            now = time.time()
                            if now - self.last_tx >= self.gap:
                                with self.lock:
                                    b = self.txq.pop(0)
                                self.uart.win.wr(self.uart.win.base + UL_TX, b)
                                self.last_tx = now
                                did = True
                    c = self.uart.getc()
                    while c is not None:
                        self._push(c)
                        did = True
                        c = self.uart.getc()
                    # 命令发完 1.8 s 还一个字节都没回来：多半是 PL 复位
                    # 把 WR 侧波特率分频清了，重写 BCR 再把命令补发一次。
                    if (self.sent_at and not self.txq and not self.rx_after_send
                            and time.time() - self.sent_at > 1.8
                            and self.sent_retry < 1):
                        self.sent_retry = 1
                        self.sent_at = time.time()
                        self.silent_heal += 1
                        try:
                            self.uart.reset()        # 先脉冲复位收发 FIFO
                            self.uart.win.wr(self.uart.win.base + UL_BCR, 80)
                            self.uart.last_bcr = 80
                        except Exception:
                            pass
                        with self.lock:
                            self.txq = list(self.sent_data)
                        self.rx_after_send = 0
            except Exception:
                pass
            if did:
                idle = 0
                time.sleep(0.002)
            else:
                idle += 1
                time.sleep(0.002 if idle < 20 else 0.014)

    # ---- 读侧 ----
    def mark(self):
        with self.lock:
            return self.base + len(self.buf)

    def read(self, since=0, limit=24000):
        with self.lock:
            end = self.base + len(self.buf)
            if since is None or since < 0:
                since = end
            if since < self.base:
                since = self.base
            if since > end:
                since = end
            txt = bytes(self.buf[since - self.base:]).decode('latin-1')
            if len(txt) > limit:
                txt = txt[-limit:]
                since = end - len(txt)
            return {"since": since, "end": end, "text": txt,
                    "busy": len(self.txq) > 0, "dropped": self.drop,
                    "heal": self.silent_heal}

    # ---- 写侧 ----
    def send(self, text, enter=True):
        if not text:
            return 0
        data = [ord(ch) & 0xFF for ch in text]
        if enter:
            data.append(0x0D)                        # 壳只认 CR
        with self.lock:
            self.txq = data                          # 新的命令顶掉没发完的旧命令
        self.sent_data = data
        self.sent_at = time.time()
        self.sent_retry = 0
        self.rx_after_send = 0
        return len(data)

    def clear(self):
        with self.lock:
            n = len(self.buf)
            del self.buf[:]
            self.base += n
        return n

    def tail(self, n=600):
        with self.lock:
            return bytes(self.buf[-n:]).decode('latin-1')

    def stop_stream(self):
        u"""停掉 gui 全屏监视，以及 stat on 的每秒打印。

        板卡实测：gui 只认裸 ESC（不带 CR）；stat on 只能靠 stat off 关。
        两个动作都做一遍，谁在跑都能停下来。
        """
        did = []
        tail = self.tail(400)
        if 'Sync Monitor' in tail:
            self.send(chr(27), enter=False)
            did.append('ESC')
            time.sleep(0.55)
            tail = self.tail(300)
        # 板卡在每秒打印时，LM32 忙于 printf 会丢掉命令的首字符（实测「stat off」变成「at off」），
        # 所以先判断是不是真的在流，并且允许重发三次。
        if 'lnk:1' in tail or 'Sync Monitor' in tail:
            for _ in range(3):
                self.send("stat off")
                did.append('stat off')
                end = time.time() + 1.2
                while time.time() < end:
                    time.sleep(0.05)
                    if 'statistics now off' in self.tail(240):
                        break
                if 'statistics now off' in self.tail(240):
                    break
        return {"ok": True, "did": did, "tail": self.tail(160)}

    def command(self, text, settle=1.2, quiet=True):
        """一条一次性命令：发出去，等输出静止（或超时）后把这段文本取回来。"""
        start = self.mark()
        if quiet:
            self.send("stat off")
            time.sleep(0.45)
            start = self.mark()
        self.send(text)
        end = time.time() + max(0.4, min(settle, 6.0))
        cur = self.mark()
        stable = 0
        while time.time() < end:
            time.sleep(0.05)
            now = self.mark()
            if now != cur:
                cur = now
                stable = 0
            else:
                stable += 1
                if stable >= 6:                      # 300 ms 没新数据就算说完
                    break
        j = self.read(start)
        lines = [ln.strip() for ln in j["text"].replace("wrc#", "").split(NL)]
        lines = [ln for ln in lines if ln]
        if lines:
            f = lines[0]
            if f == text or (len(f) < len(text) and text.startswith(f)):
                lines.pop(0)
        return {"ok": True, "cmd": text, "lines": lines,
                "text": NL.join(lines), "bytes": len(j["text"])}
