#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TLU event data - board-side TCP streamer (Python 3.5 compatible, no third-party deps)

Sends /dev/tlu_dma ring periods (24576 B by default) straight to the PC over TCP,
without writing the SD card. Protocol (one frame per period):

    struct '<4sIIQ'  magic('TLU1') | seq | period_size | tick_us
    followed by period_size bytes of raw period data

Usage (on the board, insmod first):
    /sbin/insmod /home/root/ps-tlu/dma_sg_mode/tlu_dma_cyclic.ko
    python3 net-send.py --dest 192.168.1.10:5001 --seconds 30
    python3 net-send.py --dest 192.168.1.10:5001 --seconds 0     # stream until Ctrl+C
"""
import argparse
import fcntl
import mmap
import os
import socket
import struct
import sys
import time

MAGIC = b'TLU1'
HDR = struct.Struct('<4sIIQ')          # 20 B
IOCTL_START = 0x5401
IOCTL_STOP = 0x5402
IOCTL_GET_INFO = 0x80105403
DEV = '/dev/tlu_dma'


def log(msg):
    sys.stdout.write('[%.3f] %s\n' % (time.time(), msg))
    sys.stdout.flush()


def get_info(fd):
    buf = bytearray(16)
    fcntl.ioctl(fd, IOCTL_GET_INFO, buf, True)
    period_size, num_periods, buf_len, _ = struct.unpack('<IIII', bytes(buf))
    return period_size, num_periods, buf_len


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dest', required=True, help='host:port, e.g. 192.168.1.10:5001')
    ap.add_argument('--seconds', type=float, default=0, help='0 = stream until Ctrl+C')
    ap.add_argument('--dev', default=DEV)
    ap.add_argument('--skip', type=int, default=0, help='stop after N periods (debugging)')
    args = ap.parse_args()

    host, _, port = args.dest.rpartition(':')
    port = int(port)

    if not os.path.exists(args.dev):
        log('ERROR: %s not present, insmod tlu_dma_cyclic.ko first' % args.dev)
        return 2

    fd = os.open(args.dev, os.O_RDWR)
    period_size, num_periods, buf_len = get_info(fd)
    log('device: period=%d num_periods=%d ring=%d B' % (period_size, num_periods, buf_len))

    try:
        fcntl.ioctl(fd, IOCTL_STOP)
    except OSError:
        pass
    fcntl.ioctl(fd, IOCTL_START)
    mm = mmap.mmap(fd, buf_len, mmap.MAP_SHARED, mmap.PROT_READ)

    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
    except OSError:
        pass
    log('connecting %s:%d ...' % (host, port))
    s.connect((host, port))
    log('connected, streaming (Ctrl+C to stop)')

    t_end = time.time() + args.seconds if args.seconds > 0 else None
    last = 0
    seq = 0
    sent_periods = 0
    sent_bytes = 0
    lost = 0
    t0 = time.time()
    t_log = t0
    try:
        while True:
            if t_end and time.time() >= t_end:
                break
            done = struct.unpack('<Q', os.read(fd, 8))[0]
            if done == last:
                time.sleep(0.002)
                continue
            if done - last > num_periods:
                lost += (done - num_periods) - last
                first = done - num_periods + 1
            else:
                first = last + 1
            for n in range(first, done + 1):
                off = ((n - 1) % num_periods) * period_size
                chunk = mm[off:off + period_size]
                s.sendall(HDR.pack(MAGIC, seq & 0xFFFFFFFF, period_size,
                                   int(time.time() * 1e6) & 0xFFFFFFFFFFFFFFFF))
                s.sendall(chunk)
                seq += 1
                sent_periods += 1
                sent_bytes += len(chunk)
                if args.skip and sent_periods >= args.skip:
                    raise KeyboardInterrupt
            last = done

            now = time.time()
            if now - t_log >= 1.0:
                dt = now - t_log
                log('sent=%d periods  %.2f MB  %.2f MB/s  lost=%d' %
                    (sent_periods, sent_bytes / 1048576.0,
                     (sent_bytes / 1048576.0) / max(now - t0, 1e-6) if sent_bytes else 0.0,
                     lost))
                t_log = now
    except KeyboardInterrupt:
        pass
    except (BrokenPipeError, ConnectionResetError) as e:
        log('peer closed: %s' % e)
    finally:
        el = time.time() - t0
        try:
            fcntl.ioctl(fd, IOCTL_STOP)
        except OSError:
            pass
        try:
            mm.close()
        except Exception:
            pass
        try:
            s.close()
        except Exception:
            pass
        os.close(fd)
        log('DONE periods=%d bytes=%d %.2f s avg=%.3f MB/s lost=%d' %
            (sent_periods, sent_bytes, el, (sent_bytes / 1048576.0) / max(el, 1e-6), lost))
    return 0


if __name__ == '__main__':
    sys.exit(main())
