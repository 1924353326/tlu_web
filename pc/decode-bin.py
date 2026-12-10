#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Decode a TLU capture .bin into a 15-column CSV (PC-side, no board needed).

Same rules as tlu_hw.decode_bin() on the board:
  - each record is 24 B (3 x 64 bit)
  - anchor: the u32 at record offset+16, >>6 must equal 0x3FFFFFF
  - on a bad anchor, scan forward byte by byte for the next valid one (dropped records shift the grid)
  - time: accumulate the modular delta of subsec into monotonic ticks (40 MHz, 25 ns); sec only anchors the absolute second
    together with 22-bit second wrap detection (subsec and sec come from different counters)

Usage:
    python decode-bin.py <in.bin> [out.csv]
"""
import os
import struct
import sys
import time

def _say(msg):
    try:
        sys.stdout.write(str(msg) + '\n')
        sys.stdout.flush()
    except UnicodeEncodeError:
        enc = sys.stdout.encoding or 'ascii'
        sys.stdout.write(str(msg).encode(enc, 'replace').decode(enc, 'replace') + '\n')
        sys.stdout.flush()

REC_SIZE = 24
W2_MAGIC = 0x3FFFFFF
SEC_MASK = 0x3FFFFF
SEC_WRAP = 1 << 22
SUB_WRAP = 40000000            # subsec 每秒 0..39 999 999（不是 2^26 自由计数）
TICK = 25e-9

CSV_HEADER = ("evt_no,sec,subsec,t_abs,evttype,var,status,"
              "t0,t1,t2,t3,t4,t5,t6,t7\n")
_ROW_FMT = "%u,%u,%u,%.9f,0x%X,0x%03X,0x%02X,%u,%u,%u,%u,%u,%u,%u,%u"


def _u32le(b, o):
    return b[o] | (b[o + 1] << 8) | (b[o + 2] << 16) | (b[o + 3] << 24)


def new_ts_state():
    return {"prev_sub": None, "tick": 0, "prev_sec": None, "prev_sec_abs": None,
            "wrap": 0, "off": None, "epoch": 0, "epoch_off": 0}


def parse_record(rec, st):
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
        # 秒往后退：真回绕需要连续采集 >= 2^22 s，否则是换时基/软复位把 sec 清零了
        if (prev_sec - sec) > (SEC_WRAP // 2) and st["tick"] * TICK >= (SEC_WRAP - 1):
            st["wrap"] += 1
        else:
            st["epoch"] += 1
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

    if st["off"] is None:
        st["off"] = sec_abs - st["tick"] * TICK
    t_abs = st["tick"] * TICK + st["off"]

    t = [(w1 >> 56) & 0xFF, (w1 >> 48) & 0xFF, (w1 >> 40) & 0xFF, (w1 >> 32) & 0xFF,
         (w2 >> 56) & 0xFF, (w2 >> 48) & 0xFF, (w2 >> 40) & 0xFF, (w2 >> 32) & 0xFF]
    return (evt_no, sec, subsec, t_abs, evttype, var, status, t)


def decode(bin_path, csv_path, chunk_periods=16, period_size=24576, quiet=False):
    total = os.path.getsize(bin_path)
    block = period_size * chunk_periods
    rows = bad = done = 0
    ts = new_ts_state()
    t0 = time.time()
    last_pct = -1
    with open(bin_path, "rb") as fb, open(csv_path, "w") as fc:
        fc.write(CSV_HEADER)
        while True:
            chunk = fb.read(block)
            if not chunk:
                break
            n = len(chunk)
            off = 0
            out = []
            while off + REC_SIZE <= n:
                if (_u32le(chunk, off + 16) >> 6) != W2_MAGIC:
                    bad += 1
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
            if not quiet and total:
                pct = done * 100 // total
                if pct != last_pct:
                    last_pct = pct
                    sys.stdout.write("\rdecoding %3d%%  rows=%d bad=%d" % (pct, rows, bad))
                    sys.stdout.flush()
    el = time.time() - t0
    if not quiet:
        sys.stdout.write("\r" + " " * 60 + "\r")
    return rows, bad, el, total


def main():
    if len(sys.argv) < 2:
        _say(__doc__)
        return 2
    src = sys.argv[1]
    dst = sys.argv[2] if len(sys.argv) > 2 else os.path.splitext(src)[0] + ".csv"
    if not os.path.isfile(src):
        _say("file not found: %s" % src)
        return 1
    rows, bad, el, total = decode(src, dst)
    slots = total // REC_SIZE
    _say("decoded: %s" % dst)
    _say("  rows=%d  bad=%d  slots=%d  yield=%.4f%%" %
          (rows, bad, slots, (100.0 * rows / slots) if slots else 0.0))
    _say("  took %.1f s  (%.2f MB/s)  output %.2f MB" %
          (el, (total / 1048576.0 / el) if el else 0, os.path.getsize(dst) / 1048576.0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
