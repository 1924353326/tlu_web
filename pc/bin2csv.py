#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 .bin（纯 24 B 记录流）解包成 CSV —— 全量、流式、内存占用恒定。

网页「以太网直传 → 数据解包」里的「导出解包 CSV」受浏览器内存限制（默认 20 万行），
几百万条的整份文件请用这个脚本在电脑上转。

用法:
    python bin2csv.py cap.bin                        # 产出 cap.csv（全部记录）
    python bin2csv.py cap.bin -o out.csv
    python bin2csv.py cap.bin --limit 100000         # 只转前 10 万条
    python bin2csv.py cap.bin --gaps-only            # 只输出触发号异常行

列（24 列）:
    #,偏移,触发号,触发号HEX,事件类型,变量,秒,亚秒tick,时间(s),状态,本地时基,
    t0,t1,t2,t3,t4,t5,t6,t7,w0,w1,w2,间隔,标记

锚点: 每条记录 offset+16 处的 u32，`>> 6` 必须等于 0x3FFFFFF（w2 bit31:6 = c_W2_MAGIC），
      对不上就逐字节向后找 —— 与网页解析、`tlu_hw.decode_bin` 完全一致。
时间: 时间(s) = sec + subsec × 25 ns（记录自带，不受连续与否影响）。
本地时基: 状态位 bit4 = 1 表示这条记录的秒不是 UTC/TAI，而是本地时基（晶振）。
"""
import argparse
import io
import os
import struct
import sys
import time

MAGIC = 0x3FFFFFF
REC = 24
CHUNK = 8 << 20
TICK = 25e-9


def main(argv=None):
    ap = argparse.ArgumentParser(add_help=True, description='把 .bin 记录流转成 CSV')
    ap.add_argument('src', help='输入 .bin（记录流，不含 20 B 帧头）')
    ap.add_argument('-o', '--out', help='输出 CSV，默认与输入同名 .csv')
    ap.add_argument('--rec', type=int, default=REC, help='记录大小，默认 24')
    ap.add_argument('--limit', type=int, default=0, help='最多导出多少条，0 = 不限')
    ap.add_argument('--gaps-only', action='store_true', help='只输出触发号异常的行')
    ap.add_argument('--no-bom', action='store_true', help='不写 UTF-8 BOM')
    args = ap.parse_args(argv)

    rec = args.rec if args.rec >= 16 else REC
    out = args.out or (os.path.splitext(args.src)[0] + '.csv')
    total = os.path.getsize(args.src)
    head = ['#', '偏移', '触发号', '触发号HEX', '事件类型', '变量', '秒', '亚秒tick', '时间(s)',
            '状态', '本地时基', 't0', 't1', 't2', 't3', 't4', 't5', 't6', 't7',
            'w0', 'w1', 'w2', '间隔', '标记']

    n = 0
    bad = 0
    resync = 0
    gaps = dup = back = epoch = 0
    lost = 0
    prev = None
    first = last = None
    base = 0                 # data[0] 的绝对偏移
    tail = b''
    t0 = time.time()
    rows = []
    with io.open(args.src, 'rb') as fi, io.open(out, 'w', encoding='utf-8-sig' if not args.no_bom else 'utf-8',
                                                newline='') as fo:
        fo.write(','.join(head) + '\n')
        while True:
            chunk = fi.read(CHUNK)
            if not chunk:
                break
            data = tail + chunk if tail else chunk
            o = 0
            end = len(data)
            while o + rec <= end:
                w2lo = struct.unpack_from('<I', data, o + 16)[0]
                if (w2lo >> 6) != MAGIC:
                    o += 1
                    bad += 1
                    resync += 1
                    continue
                w0, w1, w2 = struct.unpack_from('<QQQ', data, o)
                ev = w1 & 0xFFFFFFFF
                et = (w0 >> 60) & 0xF
                var = (w0 >> 48) & 0xFFF
                sec = (w0 >> 26) & 0x3FFFFF
                sub = w0 & 0x3FFFFFF
                status = w2 & 0x3F
                if first is None:
                    first = ev
                mark = ''
                delta = ''
                if prev is not None:
                    d = (ev - prev) & 0xFFFFFFFF
                    delta = d if d < 0x80000000 else -(0x100000000 - d)
                    if d == 0:
                        dup += 1
                        mark = '重号'
                    elif d > 1:
                        if d >= 0x80000000:
                            back += 1
                            mark = '回退'
                        elif d > 1000000:
                            epoch += 1
                            mark = '跳变'
                        else:
                            gaps += 1
                            lost += d - 1
                            mark = '断号'
                prev = ev
                last = ev
                n += 1
                if args.gaps_only and not mark:
                    if args.limit and n >= args.limit:
                        break
                    o += rec
                    continue
                rows.append('%d,%d,%d,0x%08X,%d,0x%03X,%d,%d,%.9f,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,0x%016X,0x%016X,0x%016X,%s,%s' % (
                    n, base + o, ev, ev, et, var, sec, sub, sec + sub * TICK, status,
                    1 if (status & 0x10) else 0,
                    (w1 >> 56) & 0xFF, (w1 >> 48) & 0xFF, (w1 >> 40) & 0xFF, (w1 >> 32) & 0xFF,
                    (w2 >> 56) & 0xFF, (w2 >> 48) & 0xFF, (w2 >> 40) & 0xFF, (w2 >> 32) & 0xFF,
                    w0, w1, w2, delta, mark))
                if len(rows) >= 4000:
                    fo.write('\n'.join(rows) + '\n')
                    rows = []
                o += rec
                if args.limit and n >= args.limit:
                    break
                if (n % 2000000) == 0:
                    el = max(0.001, time.time() - t0)
                    sys.stderr.write('  %s 条 / %.1f%%  %.0f 条/s\n' % ('{:,}'.format(n), (base + o) * 100.0 / max(1, total), n / el))
                    sys.stderr.flush()
            base += o
            tail = data[o:]
            if args.limit and n >= args.limit:
                break
        if rows:
            fo.write('\n'.join(rows) + '\n')

    el = max(0.001, time.time() - t0)
    sys.stderr.write('完成: %s 条 -> %s (%.1f MB, %.1f s, %.0f 条/s)\n' % (
        '{:,}'.format(n), out, os.path.getsize(out) / 1e6, el, n / el))
    sys.stderr.write('触发号: %s -> %s\n' % ('0x%08X' % first if first is not None else '-',
                                             '0x%08X' % last if last is not None else '-'))
    sys.stderr.write('异常: 断号 %d (缺 %d 条) / 重号 %d / 回退 %d / 跳变 %d / 锚点错位 %d B\n' % (
        gaps, lost, dup, back, epoch, bad))
    return 0


if __name__ == '__main__':
    sys.exit(main())
