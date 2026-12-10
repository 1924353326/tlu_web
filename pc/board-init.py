#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Put the board into a known-good streaming state.

After every power-up the PL cfg registers are all zero: the trigger chain is
disabled, so the DMA ring stays empty and a stream starts with 0 periods even
though sts20 shows the input clock running. This replays the same sequence as
the console "init" button.

Usage (on the board):
    python3 board-init.py                    # default: board ip from argv/127.0.0.1
    python3 board-init.py 192.168.1.50
    python3 board-init.py --check-only 192.168.1.50

Exit: 0 = configured (or already healthy), 1 = failed.
"""
import json
import sys
import time
import urllib.request

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8080


def api(base, path, method="GET", body=None, timeout=10):
    url = "%s%s" % (base, path)
    data = None
    if method == "POST":
        data = json.dumps(body or {}).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", "replace")
    return json.loads(raw) if raw else {}


def cfg_write(base, writes, toggle=None):
    body = {"writes": writes}
    if toggle:
        body["toggle"] = toggle
    return api(base, "/api/cfg", "POST", body)


def health(base):
    """Return (ok, detail dict) for 'is the trigger chain producing records'.

    cfg17 bit0 is TriggerVetoW's internal veto: 1 = force-reject (that is the
    'stop streaming' state), 0 = normal. So a *healthy* board has bit0 == 0;
    do not test cfg17 != 0 or a running board looks broken.
    Real evidence that records are flowing is sts13 (FIFO level) > 0.
    """
    st = api(base, "/api/status")
    cfg = st.get("cfg") or []
    sts = st.get("sts") or []
    d = {
        "cfg11_runactive": cfg[11] if len(cfg) > 11 else None,
        "cfg17_veto": cfg[17] if len(cfg) > 17 else None,
        "cfg18_lut0": cfg[18] if len(cfg) > 18 else None,
        "sts13_fifo": sts[13] if len(sts) > 13 else None,
        "sts20_edges": sts[20] if len(sts) > 20 else None,
        "sts29_pre": sts[29] if len(sts) > 29 else None,
    }
    veto_bit = (d["cfg17_veto"] or 0) & 1
    ok = (
        bool(d["cfg11_runactive"])     # RunActive: T0 armed
        and d["cfg18_lut0"]            # at least one channel enabled in the LUT
        and veto_bit == 0              # internal veto released
        and (d["sts13_fifo"] or 0) > 0  # records actually reached the FIFO
    )
    d["ok"] = ok
    return ok, d


def init_sequence(base):
    """Replay the console 'init' button: same order, same values."""
    st = api(base, "/api/status")
    cur = (st.get("cfg") or [0] * 40)[17]
    keep1 = cur & 0x2  # preserve 'ignore buffer full' (bit1)

    steps = []
    cfg_write(base, [{"i": 17, "v": keep1 | 1}])
    steps.append("stream off (keep bit1)")
    cfg_write(base, [{"i": 16, "v": 0}, {"i": 15, "v": 0}])
    steps.append("clear interval/edge")
    cfg_write(base, [{"i": 14, "v": 3}])
    time.sleep(0.02)
    cfg_write(base, [{"i": 14, "v": 0}])
    steps.append("serdes reset pulse")
    cfg_write(base, [{"i": 18 + k, "v": 0} for k in range(8)])
    steps.append("clear LUTs")
    cfg_write(base, [{"i": 18, "v": 2}], toggle=[26])
    steps.append("LUT0=0x2 + reload")
    cfg_write(base, [{"i": 1, "v": 0xFF}, {"i": 2, "v": 1}, {"i": 0, "v": 0}])
    steps.append("ignore busy/shutter veto, DUT off")
    cfg_write(base, [], toggle=[12])
    steps.append("clear FIFO")
    cfg_write(base, [{"i": 11, "v": 0}])
    time.sleep(0.04)
    cfg_write(base, [{"i": 11, "v": 1}])
    steps.append("RunActive pulse (T0)")
    cfg_write(base, [{"i": 17, "v": keep1}])
    steps.append("stream on (keep bit1)")
    return steps


def main(argv):
    host = DEFAULT_HOST
    port = DEFAULT_PORT
    check_only = False
    for a in argv[1:]:
        if a in ("--check-only", "-c"):
            check_only = True
        elif a in ("--help", "-h"):
            print(__doc__)
            return 0
        elif a.startswith("-"):
            print("unknown option: %s" % a)
            return 1
        elif ":" in a:
            host, _, p = a.partition(":")
            port = int(p)
        else:
            host = a
    base = "http://%s:%d" % (host, port)

    try:
        ok, detail = health(base)
    except Exception as e:
        print("cannot reach %s : %s" % (base, e))
        return 1

    print("before: %s" % json.dumps(detail, sort_keys=True))
    if ok:
        print("already healthy, nothing to do")
        return 0
    if check_only:
        print("NOT healthy (run without --check-only to fix)")
        return 1

    print("configuring ...")
    for s in init_sequence(base):
        print("  - %s" % s)
    time.sleep(0.5)

    ok2, detail2 = health(base)
    print("after : %s" % json.dumps(detail2, sort_keys=True))
    if ok2:
        print("OK - trigger chain is producing records")
        return 0
    print("STILL NOT healthy - check the input signal and the PL bitstream")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
