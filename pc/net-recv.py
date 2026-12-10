#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TLU event data - PC-side TCP receiver. Writes the pushed periods to disk as-is.

Pairs with board-side net-send.py. One frame per period: <4sIIQ> magic|seq|period_size|tick_us + data.

Usage (Windows, any Python 3):
    python net-recv.py --port 5001 --out D:\\data\\tlu-run1.bin --arm
    python net-recv.py --port 5001 --out ... --csv     # also parse 24 B records into a CSV

--arm listens first, then asks the board to start pushing, so the two sides can
never miss each other (the board dials only once per "start streaming").

Ctrl+C to stop; prints total bytes / rate / dropped frames.
"""
import argparse
import json
import os
import socket
import struct
import sys
import time
import urllib.request

def _say(msg):
    try:
        sys.stdout.write(str(msg) + '\n')
        sys.stdout.flush()
    except UnicodeEncodeError:
        enc = sys.stdout.encoding or 'ascii'
        sys.stdout.write(str(msg).encode(enc, 'replace').decode(enc, 'replace') + '\n')
        sys.stdout.flush()

MAGIC = b'TLU1'
HDR = struct.Struct('<4sIIQ')
REC = 24


def recv_exact(conn, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return bytes(buf)


def _local_ip_for(host):
    """The local address this machine would use to reach the board (never sent as a packet)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((host, 9))
        return s.getsockname()[0]
    except Exception:
        return None
    finally:
        s.close()


def _board_post(base, path, body=None):
    data = json.dumps(body if body is not None else {}).encode('utf-8')
    req = urllib.request.Request(base.rstrip('/') + path, data=data,
                                 headers={'Content-Type': 'application/json'})
    fd = urllib.request.urlopen(req, timeout=15)
    try:
        return json.loads(fd.read().decode('utf-8', 'replace'))
    finally:
        fd.close()


def _arm_board(base, host, port, seconds):
    """Ask the board to start pushing to us. Called AFTER we are listening, so the
    board can never dial in before the socket exists."""
    return _board_post(base, '/api/net/start',
                       {'host': host, 'port': port, 'seconds': seconds})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=5001)
    ap.add_argument('--bind', default='0.0.0.0')
    ap.add_argument('--out', required=True)
    ap.add_argument('--csv', action='store_true')
    ap.add_argument('--seconds', type=float, default=0)
    ap.add_argument('--accept-timeout', type=float, default=0,
                    help='seconds to wait for the board to dial in; 0 = wait forever (default)')
    ap.add_argument('--arm', action='store_true',
                    help='after listening, ask the board to start pushing (removes the ordering trap)')
    ap.add_argument('--board', default='http://192.168.1.50:8080')
    ap.add_argument('--advertise', default='',
                    help='IP the board should connect back to; default = auto-detect')
    args = ap.parse_args()

    if os.path.isdir(args.out):
        _say('[recv] ERROR: --out is a DIRECTORY: %s' % args.out)
        _say('       give a file name instead, e.g.  --out %s\\tlu-run-1.bin'
             % args.out.rstrip('\\/'))
        return 2
    outdir = os.path.dirname(os.path.abspath(args.out))
    if outdir and not os.path.isdir(outdir):
        os.makedirs(outdir)

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((args.bind, args.port))
    srv.listen(1)
    _say('[recv] listening %s:%d -> %s' % (args.bind, args.port, args.out))
    _say('[recv] waiting for the board to connect: open http://192.168.1.50:8080 -> '
         'the net tab -> start streaming (or run pc\\tlu.ps1 capture); Ctrl+C to quit')
    sys.stdout.flush()

    srv.settimeout(args.accept_timeout if args.accept_timeout and args.accept_timeout > 0 else None)
    if args.arm:
        bhost = args.board.split('//')[-1].split('/')[0].split(':')[0]
        lip = args.advertise or _local_ip_for(bhost) or '127.0.0.1'
        secs = args.seconds if args.seconds and args.seconds > 0 else 30.0
        _say('[recv] arming the board: POST %s/api/net/start host=%s port=%d seconds=%g'
             % (args.board.rstrip('/'), lip, args.port, secs))
        sys.stdout.flush()
        try:
            r = _arm_board(args.board, lip, args.port, secs)
            _say('[recv] board says: ok=%s msg=%s err=%s'
                 % (r.get('ok'), r.get('msg') or '', r.get('err') or ''))
        except Exception as e:
            _say('[recv] ERROR: cannot arm the board (%s).' % e)
            _say('       start streaming by hand: http://192.168.1.50:8080 -> net tab -> start')
        sys.stdout.flush()
    try:
        conn, peer = srv.accept()
    except socket.timeout:
        _say('[recv] no connection within %g s: the board never started streaming, '
             'or pc.ip / netPort in config.json does not match this machine'
             % args.accept_timeout)
        srv.close()
        return 3
    srv.settimeout(None)
    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    _say('[recv] connected from %s:%d' % peer)
    sys.stdout.flush()

    f = open(args.out, 'wb')
    fcsv = open(args.out + '.csv', 'w') if args.csv else None
    if fcsv:
        fcsv.write('evt_no,sec,subsec,t_abs,evttype,var,status,t0,t1,t2,t3,t4,t5,t6,t7\n')
    periods = 0
    nbytes = 0
    lost = 0
    last_seq = None
    t0 = time.time()
    t_log = t0
    t_end = t0 + args.seconds if args.seconds > 0 else None

    def u32(b, off):
        return struct.unpack_from('<I', b, off)[0]

    try:
        while True:
            if t_end and time.time() >= t_end:
                break
            h = recv_exact(conn, HDR.size)
            if h is None:
                break
            magic, seq, size, tick = HDR.unpack(h)
            if magic != MAGIC:
                _say('[recv] bad magic %r, stop' % magic)
                break
            data = recv_exact(conn, size)
            if data is None:
                break
            f.write(data)
            nbytes += len(data)
            periods += 1
            if last_seq is not None and seq != (last_seq + 1) & 0xFFFFFFFF:
                lost += (seq - last_seq - 1) & 0xFFFFFFFF
            last_seq = seq

            if fcsv:
                base = tick / 1e6
                for i in range(0, size - REC + 1, REC):
                    w0, w1, w2 = struct.unpack_from('<QQQ', data, i)
                    evttype = (w0 >> 60) & 0xF
                    var = (w0 >> 48) & 0xFFF
                    sec = (w0 >> 26) & 0x3FFFFF
                    subsec = w0 & 0x3FFFFFF
                    evt_no = w1 & 0xFFFFFFFF
                    status = w2 & 0x3F
                    t = list(struct.unpack('<4B', struct.pack('<I', (w1 >> 32) & 0xFFFFFFFF))) + \
                        list(struct.unpack('<4B', struct.pack('<I', (w2 >> 32) & 0xFFFFFFFF)))
                    fcsv.write('%d,%d,%d,%.9f,%d,0x%03X,0x%02X,%d,%d,%d,%d\n' % (
                        evt_no, sec, subsec, base + subsec * 25e-9, evttype, var, status,
                        t[0], t[1], t[2], t[3], t[4], t[5], t[6], t[7]))

            now = time.time()
            if now - t_log >= 1.0:
                _say('[recv] periods=%d  %.2f MB  %.2f MB/s  lost=%d' %
                      (periods, nbytes / 1048576.0,
                       (nbytes / 1048576.0) / max(now - t0, 1e-6), lost))
                sys.stdout.flush()
                t_log = now
    except KeyboardInterrupt:
        pass
    finally:
        el = time.time() - t0
        f.close()
        if fcsv:
            fcsv.close()
        if args.arm:
            # tell the board to stop BEFORE we close, otherwise its next send hits a
            # closed socket and the page shows a scary (harmless) ConnectionResetError
            try:
                _board_post(args.board, '/api/net/stop', {})
            except Exception:
                pass
            time.sleep(0.3)
        try:
            conn.close()
        except Exception:
            pass
        srv.close()
        _say('[recv] DONE periods=%d bytes=%d %.2f s avg=%.3f MB/s lost=%d' %
              (periods, nbytes, el, (nbytes / 1048576.0) / max(el, 1e-6), lost))
        sys.stdout.flush()


if __name__ == '__main__':
    sys.exit(main())
