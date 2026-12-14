#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TLU 板端 Web 配置服务 —— 单文件，只依赖 Python 标准库。

用法:
    python3 tlu_web.py                          # 监听 0.0.0.0:8080，直接访问 /dev/mem
    python3 tlu_web.py --sim                    # 无硬件模拟模式（PC 上调页面试界面用）
    python3 tlu_web.py -p 80 -t 1234            # 换端口 + 简单 token 认证
    python3 tlu_web.py -b 192.168.1.50          # 只监听内网某个地址

接口:
    GET  /               单页前端
    GET  /api/status     一次性状态快照 (JSON)
    GET  /api/stream     SSE 周期推送（默认 1 s）
    POST /api/cfg        {"writes":[{"i":0,"v":255}], "toggle":[12,26]}

寄存器访问:
    cfg(i) -> 4*i            (0x000 ~ 0x09C，共 40)
    sts(i) -> 0xA0 + 4*i     (0x0A0 ~ 0x19C，共 64)
    只允许写 cfg 0~36；sts 一律只读。
"""

import argparse
import collections
import glob
import json
import mmap
import os
import re
import shutil
import signal
import struct
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
try:
    from http.server import ThreadingHTTPServer          # Python 3.7+
except ImportError:                                       # Python 3.5 (PetaLinux 2019.2 自带)
    import socketserver

    class ThreadingHTTPServer(socketserver.ThreadingMixIn, HTTPServer):
        daemon_threads = True
        allow_reuse_address = True
from typing import Any
from urllib.parse import urlparse, parse_qs

TLU_BASE = 0x40000000
WINDOW = 4096
STS_BASE = 0xA0
# 直传链路的实测推流能力参考值（十进制 MB/s）。
# 2026-11-12 反复实测更正：这一点多次量错，留下完整记录。
# 消费端（Python 单线程推流）的真实能力在 38~46 MB/s 之间浮动，取决于板子 CPU 是否被打扰
# （每 1 s 轮询 /api/status 就掉到 38 左右，不打扰时 45.6）。
# - 12 s 推流：23374 周期 / 574 439 424 B / 12.01 s = 45.61 MB/s，lost 仅 55（0.6%）
# - 20 s 推流：32216 周期 / 791 740 416 B / 20.03 s = 37.70 MB/s，lost 3833（16%）
# 以上都是 3 MB（128 段）小环时的数据 —— 小环会把消费端速率一起压下来，
# 因为消费者稍一落后就被覆盖，有效吞吐被「丢数」吃掉了。
# 2026-11-12 打内核补丁把环加深到 48 MB（2048 段）后重测：
# - 40 s 全程不打扰：76780 周期 / 1 886 945 280 B / 40.00 s = 47.17 MB/s，lost 1.63%
# - 20 s：38781 周期 / 953 MB / 21.29 s = 44.76 MB/s，lost 0.51%
# 深环能吸收消费端的突发停顿，所以真实可推送速率已经接近 2 MHz 的理论值 48 MB/s。
# 因此参考上限改用 2 MHz 对应的理论负载 48.0 MB/s（换算事件率 2.00 MHz）。
# 注意：这里仍然只是「2 MHz 输入」的参考基准，不是链路的物理极限
# （1 GbE 理论上限 125 MB/s，裸 TCP 实测 87.3 MB/s）。
NET_CEILING_MB = 48.0
CFG_WRITABLE_MAX = 36          # cfg(0)..cfg(36)，37~39 保留

# 寄存器名与逐位说明来自 board/regmap-tlu.json（TLU 侧）与 board/regmap-wr.json（WR 侧），
# 由 tlu_regmap.py / tlu_wr.py 各自加载；原始来源 = TLU_WR寄存器映射.md。
# 改 JSON 即可，不用动 Python。
try:
    import tlu_regmap
    CFG_DOC = tlu_regmap.cfg_doc()
    STS_DOC = tlu_regmap.sts_doc()
    CFG_NAMES = tlu_regmap.cfg_names()
    STS_NAMES = tlu_regmap.sts_names()
except Exception as _e:                                    # 缺文件时退回空表，不影响寄存器读写
    sys.stderr.write("WARN: tlu_regmap not loaded (%s); names/bit docs disabled\n" % _e)
    CFG_DOC, STS_DOC, CFG_NAMES, STS_NAMES = {}, {}, {}, {}

_CFG_NAMES_FALLBACK = {
    0: "DUTMaskW", 1: "IgnoreDUTBusyW", 2: "IgnoreShutterVetoW",
    3: "DUTInterfaceModeW", 4: "DUTInterfaceModeModifierW",
    5: "ControlW", 6: "ShutterSelectW", 7: "InternalShutterPeriodW",
    8: "ShutterOnTimeW", 9: "ShutterVetoOffTimeW", 10: "ShutterOffTimeW",
    11: "RunActiveW", 12: "EventFifoCSRW", 13: "ResetTimestampW",
    14: "SerdesRstW", 15: "InvertEdgeW", 16: "InternalTriggerIntervalW",
    17: "TriggerVetoW", 18: "TriggerPattern_0_W", 19: "TriggerPattern_1_W",
    20: "TriggerPattern_2_W", 21: "TriggerPattern_3_W", 22: "TriggerPattern_4_W",
    23: "TriggerPattern_5_W", 24: "TriggerPattern_6_W", 25: "TriggerPattern_7_W",
    26: "TriggerMatch_W", 27: "PulseDelay0_W", 28: "PulseDelay1_W",
    29: "PulseStretch0_W", 30: "PulseStretch1_W", 31: "LogicRstW",
    32: "HDMI_BusyEnW", 33: "HDMI_ContEnW", 34: "HDMI_TrigEnW",
    35: "HDMI_SpareEnW", 36: "HDMI_ClkEnW",
}
if not CFG_NAMES:                    # 缺 tlu_regmap.py 时的最小兜底
    CFG_NAMES = _CFG_NAMES_FALLBACK
# 这两个是「值变化触发」，写相同值无效
VALUE_CHANGE_REGS = (12, 26)

# sts 区的语义名与逐位说明同样来自 tlu_regmap（缺文件时为空，界面退化为 stsN）

PRESET_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "presets")
PRESET_RE = re.compile(r"^[A-Za-z0-9_.\- ]{1,40}$")

CAPTURE_DIR = os.environ.get("TLU_CAPTURE_DIR", "/tmp/tlu-capture")
CAPTURE_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")

try:
    import tlu_hw                      # 同目录：阈值 DAC + 事件采集
except Exception as _e:                # 装在别处 / Windows 上没有 fcntl 时，页面其它功能照常用
    tlu_hw = None
    sys.stderr.write("tlu_hw 未加载（%s）：阈值/采集/DMA 推流不可用，页面其它功能正常\n" % _e)

try:
    import tlu_wr                      # 同目录：WR 核寄存器窗口 + AXI-UARTLite 命令
except Exception:
    tlu_wr = None


class Tlu(object):
    """寄存器窗口。sim=True 时不碰硬件，返回合成数据，供 PC 端联调页面。"""

    def __init__(self, sim=False):
        self.sim = sim
        self.lock = threading.Lock()
        self.t0 = time.monotonic()
        self.hist = collections.deque(maxlen=900)   # 每个快照记一条，供曲线用
        self._sim_cfg = [0] * 40
        self._sim_cfg[3] = 0x000000FF
        self._sim_cfg[5] = 0x00000000
        self._sim_cfg[20] = 0x00000000
        self._mm = None
        self._fd = None
        if not sim:
            self._fd = os.open("/dev/mem", os.O_RDWR | getattr(os, "O_SYNC", 0))
            self._mm = mmap.mmap(self._fd, WINDOW, mmap.MAP_SHARED,
                                 mmap.PROT_READ | mmap.PROT_WRITE,
                                 offset=TLU_BASE)

    # ---------- 底层访问 ----------
    def cfg(self, i):
        if self.sim:
            return self._sim_cfg[i] & 0xFFFFFFFF
        return struct.unpack_from("<I", self._mm, 4 * i)[0]

    def sts(self, i):
        if self.sim:
            return self._sim_sts(i)
        return struct.unpack_from("<I", self._mm, STS_BASE + 4 * i)[0]

    def wr(self, i, v):
        if self.sim:
            self._sim_cfg[i] = v & 0xFFFFFFFF
            return
        struct.pack_into("<I", self._mm, 4 * i, v & 0xFFFFFFFF)

    def _sim_sts(self, i):
        t = time.monotonic() - self.t0
        if i == 47:
            return 0x7
        if i == 13:
            return int(t * 120) % 300
        if i == 14:
            return 0x11 if int(t * 120) % 300 == 0 else 0x10
        if i == 16:
            return 7
        if i in (17,):
            return int((t % 1.0) * 40000000)
        if i in (18, 19):
            return 0
        if 20 <= i <= 27:
            return (int(t * 10) + i) & 0xFFFFFFFF
        if i == 28 or i == 29:
            return int(t * (120 if self._sim_cfg[17] == 0 else 0)) & 0xFFFFFFFF
        if i == 30:
            v = self._sim_cfg[16]
            return max(0, v - 2) if v >= 5 else 0
        if i == 31:
            return self._sim_cfg[17] & 1
        if i == 32:
            return 0
        if 34 <= i <= 41:
            return self._sim_cfg[18 + i - 34]
        if 48 <= i <= 52:
            return self._sim_cfg[32 + i - 48]
        if i == 53:
            return 1762300000 + int(t)
        if i == 54:
            # bit30 = 本地时基：仿真里 clk=0x7（bit2=0）就是晶振时基
            return (1 << 30) | (0x3 << 26) | int((t % 1.0) * 40000000)
        if i == 55:
            return 40000000
        if i == 56:
            return 5
        return 0

    # ---------- 批量操作 ----------
    def read_all(self):
        with self.lock:
            return self._status_locked()

    def _status_locked(self):
        d = {
            "uptime": int(time.monotonic() - self.t0),
            "sim": self.sim,
            "clk": self.sts(47),
            "fifo_level": self.sts(13) & 0x1FFF,
            "fifo_csr": self.sts(14) & 0x1F,
            "veto_int": self.sts(31) & 1,
            "veto_ext": self.sts(32) & 1,
            "pre": self.sts(29),
            "post": self.sts(28),
            "itv": self.sts(30),
            "thr": [self.sts(20 + k) for k in range(8)],
            "serdes": self.sts(19),
            "sec": self.sts(53),
            "tstat": self.sts(54),
            "pps": self.sts(55),
            "aligned": self.sts(56),
            "tsl": self.sts(17),
            "tsh": self.sts(18) & 0xFFFF,
            "local_base": (self.sts(54) >> 30) & 1,
            "rec": self.sts(16),
            "hv": [self.sts(48 + k) for k in range(5)],
            "pattern": [self.sts(34 + k) for k in range(8)],
            "cfg": [self.cfg(i) for i in range(40)],
            "sts": [self.sts(i) for i in range(64)],
        }
        try:
            self.hist.append([d["uptime"], d["fifo_level"], d["post"], d["pre"],
                              sum(d["thr"]), d["sec"], d["clk"]])
        except Exception:
            pass
        d["hist_len"] = len(self.hist)
        return d

    def history(self, n=300):
        with self.lock:
            rows = list(self.hist)[-int(n):]
        keys = ("t", "fifo", "post", "pre", "thr", "sec", "clk")
        out = dict((k, []) for k in keys)
        for r in rows:
            for k, v in zip(keys, r):
                out[k].append(v)
        return out

    def write_batch(self, writes, toggles):
        """按索引写 cfg，返回每项的回读结果。调用方保证顺序。"""
        out = []
        with self.lock:
            for item in writes:
                i = int(item.get("i", -1))
                v = int(item.get("v", 0)) & 0xFFFFFFFF
                if not (0 <= i <= CFG_WRITABLE_MAX):
                    out.append({"i": i, "v": v, "error": "index out of range"})
                    continue
                self.wr(i, v)
                rb = self.cfg(i)
                out.append({
                    "i": i, "name": CFG_NAMES.get(i, "cfg%d" % i),
                    "v": v, "rb": rb, "ok": rb == v,
                })
            for i in toggles:
                i = int(i)
                if not (0 <= i <= CFG_WRITABLE_MAX):
                    out.append({"i": i, "error": "index out of range"})
                    continue
                cur = self.cfg(i)
                nv = (~cur) & 0xFFFFFFFF
                self.wr(i, nv)
                out.append({
                    "i": i, "name": CFG_NAMES.get(i, "cfg%d" % i),
                    "v": nv, "rb": nv, "ok": True, "toggled_from": cur,
                })
        return out

    def close(self):
        try:
            if self._mm:
                self._mm.close()
            if self._fd is not None:
                os.close(self._fd)
        except Exception:
            pass


class Handler(BaseHTTPRequestHandler):
    server_version = "tlu-web/1.0"
    protocol_version = "HTTP/1.1"

    # ---------- 工具 ----------
    def _authed(self, qs):
        token = getattr(self.server, "token", None)
        if not token:
            return True
        if self.headers.get("X-Token") == token:
            return True
        if qs.get("t", [""])[0] == token:
            return True
        return False

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def log_message(self, fmt, *args):
        sys.stderr.write("%s  %s\n" % (time.strftime("%H:%M:%S"), fmt % args))

    # ---------- GET ----------
    def do_GET(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        if not self._authed(qs):
            self._json({"ok": False, "error": "unauthorized"}, 401)
            return

        if u.path in ("/", "/index.html"):
            self._serve_index()
        elif u.path == "/api/status":
            self._json(self.server.tlu.read_all())
        elif u.path == "/api/stream":
            self._stream()
        elif u.path == "/api/history":
            try:
                n = int(qs.get("n", ["300"])[0])
            except ValueError:
                n = 300
            self._json(self.server.tlu.history(n))
        elif u.path == "/api/meta":
            # client_ip = 发起请求的浏览器那台机器的地址；页面用它当「电脑 IP」默认值
            self._json({"client_ip": self.client_address[0],
                        "cfg_names": CFG_NAMES,
                        "sts_names": STS_NAMES,
                        "cfg_doc": CFG_DOC,
                        "sts_doc": STS_DOC,
                        "value_change": list(VALUE_CHANGE_REGS),
                        "cfg_writable": CFG_WRITABLE_MAX,
                        "base": "0x%08X" % TLU_BASE,
                        "version": self.server_version})
        elif u.path == "/api/regmap":
            # 两份寄存器表各管一边：regmap-tlu.json（0x40000000）/ regmap-wr.json（0x80080000）。
            # ?part=tlu|wr 取单份原文；不带参数返回合并视图 {"tlu":…, "wr":…}（旧格式，兼容老调用）。
            _base = os.path.dirname(os.path.abspath(__file__))
            _files = {"tlu": "regmap-tlu.json", "wr": "regmap-wr.json"}
            _part = (qs.get("part") or [""])[0]
            if _part in _files:
                _p = os.path.join(_base, _files[_part])
                try:
                    _fh = open(_p, "rb")
                    try:
                        _body = _fh.read()
                    finally:
                        _fh.close()
                    self._send(200, _body)
                except Exception as _e:
                    self._json({"ok": False, "error": u"%s 读取失败：%s" % (_files[_part], _e)}, 500)
                return
            _merged = {}
            for _k in ("tlu", "wr"):
                _p = os.path.join(_base, _files[_k])
                try:
                    _fh = open(_p, "rb")
                    try:
                        _raw = _fh.read()
                    finally:
                        _fh.close()
                    _merged[_k] = json.loads(_raw.decode("utf-8"))
                except Exception as _e:
                    _merged[_k] = None
                    _merged.setdefault("errors", {})[_k] = u"%s 读取失败：%s" % (_files[_k], _e)
            self._json(_merged)
            return
        elif u.path == "/api/presets":
            self._json({"presets": self._preset_list()})
        elif u.path == "/api/hw":
            self._json(self._hw_state())
        elif u.path == "/api/thr/scan":
            dac = getattr(self.server, "dac", None)
            if not dac:
                self._json({"ok": False, "error": "tlu_hw 未加载"}, 503)
            else:
                be = dac.backend()
                self._json({"ok": True, "found": dac.scan(), "backend": be,
                            "scan_supported": be != "regtool"})
        elif u.path == "/api/capture":
            self._json(self._capture_state())
        elif u.path == "/api/net":
            self._json(self._net_state())
        elif u.path == "/api/capture/decode":
            self._json(self._dec_state())
        elif u.path.startswith("/api/capture/file/"):
            self._capture_download(u.path[len("/api/capture/file/"):])
        elif u.path.startswith("/api/presets/"):
            self._preset_get(u.path[len("/api/presets/"):])
        elif u.path == "/api/wr/status":
            self._wr_status()
        elif u.path == "/api/wr/blocks":
            self._wr_blocks()
        elif u.path.startswith("/api/wr/block/"):
            self._wr_block(u.path[len("/api/wr/block/"):])
        elif u.path == "/api/wr/uart":
            self._wr_uart()
        elif u.path == "/api/wr/term":
            self._wr_term(qs)
        elif u.path == "/favicon.ico":
            self._send(200, b"", "image/x-icon")
        else:
            self._json({"ok": False, "error": "not found"}, 404)

    # ---------- 预设（存成板子上的 JSON 文件） ----------
    def _preset_list(self):
        out = []
        for p in sorted(glob.glob(os.path.join(PRESET_DIR, "*.json"))):
            try:
                out.append({"name": os.path.splitext(os.path.basename(p))[0],
                            "mtime": int(os.path.getmtime(p)),
                            "size": os.path.getsize(p)})
            except OSError:
                pass
        return out

    def _preset_path(self, name):
        name = name.strip()
        if not PRESET_RE.match(name) or "/" in name:
            return None
        return os.path.join(PRESET_DIR, name + ".json")

    def _preset_get(self, raw):
        path = self._preset_path(raw)
        if not path or not os.path.exists(path):
            self._json({"ok": False, "error": "no such preset"}, 404)
            return
        try:
            with open(path, "r") as f:
                self._json(json.load(f))
        except (OSError, ValueError) as e:
            self._json({"ok": False, "error": str(e)}, 500)

    def _preset_save(self, raw, body):
        path = self._preset_path(raw)
        if not path:
            self._json({"ok": False, "error": "预设名只允许字母数字 _ . - 空格，最长 40"}, 400)
            return
        cfg = body.get("cfg")
        if not isinstance(cfg, list) or len(cfg) < 37:
            self._json({"ok": False, "error": "cfg 必须是 >=37 项的数组"}, 400)
            return
        rec = {"name": raw.strip(),
               "saved": int(time.time()),
               "cfg": [int(x) & 0xFFFFFFFF for x in cfg[:40]],
               "note": str(body.get("note", ""))[:200]}
        try:
            os.makedirs(PRESET_DIR, exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(rec, f, ensure_ascii=False, indent=1)
            os.rename(tmp, path)
        except OSError as e:
            self._json({"ok": False, "error": str(e)}, 500)
            return
        self._json({"ok": True, "presets": self._preset_list()})

    def _preset_delete(self, raw):
        path = self._preset_path(raw)
        if not path or not os.path.exists(path):
            self._json({"ok": False, "error": "no such preset"}, 404)
            return
        try:
            os.remove(path)
        except OSError as e:
            self._json({"ok": False, "error": str(e)}, 500)
            return
        self._json({"ok": True, "presets": self._preset_list()})

    # ---------- 阈值 DAC / 触发逻辑 / 采集 ----------
    def _hw_state(self):
        dac = getattr(self.server, "dac", None)
        cap = getattr(self.server, "cap", None)
        return {"ok": True,
                "dac": dac.state() if dac else {"ok": False, "error": "tlu_hw 未加载"},
                "capture": cap.status() if cap else {"state": "idle"},
                "net": self._net_state(),
                "has_module": tlu_hw is not None}

    # ---------- 以太网直传 ----------
    def _pl_rate(self):
        """PL 侧事件率（evt/s），用 sts(20) ThrCount0R 差分。

        sts(20) 是第 0 路输入的上升沿计数，总是数上升沿、不受 InvertEdgeW 影响，
        是 PL 真实事件率的唯一正确来源（sts(29)/sts(28) 是触发计数，不是速率）。
        32 位会回绕，差分必须 & 0xFFFFFFFF。首次采样只建立基准，返回 None。
        """
        tlu = getattr(self.server, "tlu", None)
        if tlu is None:
            return None
        try:
            cur = tlu.sts(20) & 0xFFFFFFFF
        except Exception:
            return None
        now = time.time()
        with self.server.pl_lock:
            last = self.server.pl_last
            self.server.pl_last = (cur, now)
        if last is None:
            return None
        pv, pt = last
        dt = now - pt
        if dt <= 0.0:
            return None
        dv = (cur - pv) & 0xFFFFFFFF
        return dv / dt

    def _net_state(self):
        net = getattr(self.server, "net", None)
        st = net.status() if net else {"state": "idle", "msg": "tlu_hw 未加载"}
        dma = {"ok": False, "error": "tlu_hw 未加载"}
        if tlu_hw is not None:
            try:
                dma = tlu_hw.dma_info()
            except Exception as e:
                dma = {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
        # 实时数字：PL 事件率 / 期望负载 / 实际负载 / 事件丢失率
        pl = self._pl_rate()
        out = {"ok": True, "stream": st, "dma": dma,
               "pl": None if pl is None else int(pl),
               "ceiling_mb": NET_CEILING_MB,
               "load_mb": None, "ceiling_pct": None,
               "fifo_level": None, "fifo_full": None,
               "drop_pct": None, "drop_evt_pct": None}
        # 期望负载 = PL 事件率 × 24 B 记录（十进制 MB/s）；这是「链路必须扛住多少」
        if pl is not None:
            out["load_mb"] = round(pl * 24 / 1e6, 2)
            out["ceiling_pct"] = round(100.0 * out["load_mb"] / NET_CEILING_MB, 1)
        # FIFO 水位：8191/8192 满 = PL 上游已经在丢事件，此时 lost 仍可能是 0
        tlu = getattr(self.server, "tlu", None)
        if tlu is not None:
            try:
                lv = tlu.sts(13) & 0x1FFF
                out["fifo_level"] = lv
                out["fifo_full"] = (lv >= 8191)
            except Exception:
                pass
        # 链路侧丢周期率（DDR 环被覆盖）—— 这就是真实的事件丢失率：
        # lost 计数的是「被新数据覆盖掉的周期数」，每个周期 24576 B = 1024 条 24 B 记录，
        # 所以 lost 与 periods 同单位，lost/(lost+periods) 就是事件级丢失率。
        lost = st.get("lost") or 0
        periods = st.get("periods") or 0
        tot = lost + periods
        if tot > 0:
            out["drop_pct"] = round(100.0 * lost / tot, 2)
        out["drop_evt_pct"] = out["drop_pct"]
        # 消费/生产速率对比：periods/elapsed 是消费速率，pl 换算是生产速率。
        # 差值才是「真的来不及发」的量，单独给前端做旁证。
        if pl is not None and tlu_hw is not None:
            el = st.get("elapsed") or 0
            if el > 0 and st.get("state") == "running":
                out["push_evt_s"] = int(periods * (st.get("period_size") or 0) / float(tlu_hw.REC_SIZE) / el)
        return out

    def _post_net_start(self, body):
        net = getattr(self.server, "net", None)
        if not net:
            self._json({"ok": False, "error": "tlu_hw 未加载"}, 503)
            return
        ok, err = net.start(body.get("host"), body.get("port", 5001),
                            body.get("seconds", 30), body.get("skip", 0),
                            body.get("flush_ms"))
        self._json({"ok": ok, "error": err, "stream": net.status()},
                   200 if ok else 400)

    def _post_net_stop(self):
        net = getattr(self.server, "net", None)
        if net:
            net.stop()
        self._json({"ok": True, "stream": net.status() if net else {}})

    def _post_thr(self, body):
        dac = getattr(self.server, "dac", None)
        if not dac:
            self._json({"ok": False, "error": "tlu_hw 未加载"}, 503)
            return
        mv = body.get("mv")
        if isinstance(mv, list) and len(mv) >= 8:
            items = dac.set_all([float(x) for x in mv[:8]])
        elif body.get("ch") is not None:
            items = [dac.set_mv(int(body["ch"]), float(body.get("value", 0)))]
        else:
            self._json({"ok": False, "error": "需要 mv:[8] 或 ch+value"}, 400)
            return
        ok = all(i.get("ok") for i in items)
        self._json({"ok": ok, "items": items, "dac": dac.state()})

    def _post_logic(self, body):
        if tlu_hw is None:
            self._json({"ok": False, "error": "tlu_hw 未加载"}, 503)
            return
        mode = str(body.get("mode", "or")).lower()
        if mode not in ("and", "or"):
            self._json({"ok": False, "error": "mode 只能是 and 或 or"}, 400)
            return
        chans = body.get("channels")
        if not isinstance(chans, list) or not chans:
            self._json({"ok": False, "error": "channels 必须是 8 个布尔值，或通道号列表"}, 400)
            return
        luts = tlu_hw.build_luts(mode, chans)
        writes = [{"i": 18 + k, "v": luts[k] & 0xFFFFFFFF} for k in range(8)]
        items = self.server.tlu.write_batch(writes, [26])
        time.sleep(0.002)
        st = self.server.tlu.read_all()
        self._json({"ok": all(i.get("ok") for i in items),
                    "mode": mode, "channels": chans,
                    "luts": ["0x%08X" % v for v in luts],
                    "points": tlu_hw.luts_to_points(luts),
                    "items": items, "status": st})

    def _capture_state(self):
        cap = getattr(self.server, "cap", None)
        st = cap.status() if cap else {"state": "idle"}
        try:
            st["files"] = tlu_hw.list_captures(CAPTURE_DIR) if tlu_hw else []
        except Exception:
            st["files"] = []
        st["dir"] = CAPTURE_DIR
        st["decode"] = self._dec_state()
        return st

    # ---- .bin → CSV 解码（采集结束后按需触发）----
    def _dec_state(self):
        d = getattr(self.server, "dec", None)
        if not d:
            return {"state": "idle"}
        out = {"state": d.get("state"), "name": d.get("name"),
               "csv": d.get("csv"), "done": d.get("done", 0),
               "total": d.get("total", 0), "rows": d.get("rows", 0),
               "bad": d.get("bad", 0), "msg": d.get("msg", ""),
               "started": d.get("started", 0), "finished": d.get("finished", 0)}
        tot = out["total"] or 0
        if tot:
            out["pct"] = round(100.0 * out["done"] / tot, 1)
        return out

    def _post_capture_decode(self, body):
        name = str(body.get("name", "")).strip()
        if not CAPTURE_RE.match(name) or "/" in name or not name.endswith(".bin"):
            self._json({"ok": False, "error": "只接受 .bin 文件名"}, 400)
            return
        src = os.path.join(CAPTURE_DIR, name)
        if not os.path.exists(src):
            self._json({"ok": False, "error": "没有这个文件"}, 404)
            return
        cur = getattr(self.server, "dec", None)
        if cur and cur.get("state") == "running":
            self._json({"ok": False, "error": "已经在解码 %s" % cur.get("name"),
                        "decode": self._dec_state()}, 409)
            return
        if not tlu_hw:
            self._json({"ok": False, "error": "tlu_hw 未加载"}, 503)
            return
        csv_name = os.path.splitext(name)[0] + ".csv"
        dst = os.path.join(CAPTURE_DIR, csv_name)
        d = {"state": "running", "name": name, "csv": csv_name,
             "done": 0, "total": os.path.getsize(src), "rows": 0, "bad": 0,
             "msg": "", "started": int(time.time()), "finished": 0,
             "stop": threading.Event()}
        self.server.dec = d

        def prog(done, tot, rows, bad):
            d["done"] = done
            d["total"] = tot
            d["rows"] = rows
            d["bad"] = bad

        def run():
            try:
                tlu_hw.decode_bin(src, dst, on_progress=prog,
                                  should_stop=d["stop"].is_set)
                d["state"] = "done"
                d["msg"] = "解码完成"
            except Exception as e:
                d["state"] = "error"
                d["msg"] = "%s: %s" % (type(e).__name__, e)
            finally:
                d["finished"] = int(time.time())

        th = threading.Thread(target=run)
        th.daemon = True
        th.start()
        self._json({"ok": True, "decode": self._dec_state()})

    def _post_capture_start(self, body):
        cap = getattr(self.server, "cap", None)
        if not cap:
            self._json({"ok": False, "error": "tlu_hw 未加载"}, 503)
            return
        if cap.state == "running":
            self._json({"ok": False, "error": "已经在采集了", "capture": cap.status()}, 409)
            return
        try:
            dur = float(body.get("duration", 10))
        except (TypeError, ValueError):
            dur = 10.0
        dur = max(0.5, min(3600.0, dur))
        cap.duration = dur
        cap.csv = False                       # 采集只写 .bin，解码另行触发
        cap.tag = str(body.get("tag", "capture"))[:24] or "capture"
        try:
            os.makedirs(CAPTURE_DIR, exist_ok=True)
        except OSError as e:
            self._json({"ok": False, "error": str(e)}, 500)
            return
        if not cap.start():
            self._json({"ok": False, "error": "启动失败"}, 500)
            return
        self._json({"ok": True, "capture": cap.status()})

    def _capture_download(self, raw):
        name = raw.strip()
        if not CAPTURE_RE.match(name) or "/" in name:
            self._json({"ok": False, "error": "非法文件名"}, 400)
            return
        path = os.path.join(CAPTURE_DIR, name)
        if not os.path.exists(path):
            self._json({"ok": False, "error": "没有这个文件"}, 404)
            return
        try:
            with open(path, "rb") as f:
                body = f.read()
        except OSError as e:
            self._json({"ok": False, "error": str(e)}, 500)
            return
        ctype = "text/csv; charset=utf-8" if name.endswith(".csv") else "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Disposition", 'attachment; filename="%s"' % name)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _serve_index(self):
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")
        try:
            with open(path, "rb") as f:
                body = f.read()
        except OSError as e:
            self._send(500, "index.html 读取失败: %s" % e, "text/plai ; charset=utf-8")
            return
        self._send(200, body, "text/html; charset=utf-8")

    def _stream(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        interval = getattr(self.server, "interval", 1.0)
        try:
            while not self.server.stopping:
                snap = self.server.tlu.read_all()
                payload = "data: " + json.dumps(snap, ensure_ascii=False) + "\n\n"
                self.wfile.write(payload.encode("utf-8"))
                self.wfile.flush()
                time.sleep(interval)
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    # ---------- POST ----------
    def do_POST(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        if not self._authed(qs):
            self._json({"ok": False, "error": "unauthorized"}, 401)
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        except Exception as e:
            self._json({"ok": False, "error": "bad json: %s" % e}, 400)
            return

        if u.path.startswith("/api/presets/"):
            self._preset_save(u.path[len("/api/presets/"):], body)
            return
        if u.path == "/api/thr":
            self._post_thr(body)
            return
        if u.path == "/api/trig/logic":
            self._post_logic(body)
            return
        if u.path == "/api/capture/decode":
            self._post_capture_decode(body)
            return
        if u.path == "/api/capture/start":
            self._post_capture_start(body)
            return
        if u.path == "/api/capture/stop":
            cap = getattr(self.server, "cap", None)
            if cap:
                cap.stop()
            self._json({"ok": True, "capture": cap.status() if cap else {}})
            return
        if u.path == "/api/net/start":
            self._post_net_start(body)
            return
        if u.path == "/api/net/stop":
            self._post_net_stop()
            return
        if u.path == "/api/wr/term/stop":
            self._post_wr_term_stop()
            return
        if u.path == "/api/wr/term/clear":
            self._post_wr_term_clear()
            return
        if u.path == "/api/wr/term":
            self._post_wr_term(body)
            return
        if u.path == "/api/wr/write":
            self._post_wr_write(body)
            return
        if u.path == "/api/wr/uart/cmd":
            self._post_wr_cmd(body)
            return
        if u.path == "/api/wr/bcr":
            self._post_wr_bcr(body)
            return
        if u.path == "/api/wr/snapshot":
            self._post_wr_snapshot(body)
            return
        if u.path != "/api/cfg":
            self._json({"ok": False, "error": "not found"}, 404)
            return

        writes = body.get("writes") or []
        toggles = body.get("toggle") or []
        if not isinstance(writes, list) or not isinstance(toggles, list):
            self._json({"ok": False, "error": "writes/toggle 必须是数组"}, 400)
            return
        items = self.server.tlu.write_batch(writes, toggles)
        # 让 cfg 影子寄存器跨到 fw_clk 域再给前端一个一致快照
        time.sleep(float(body.get("settle_ms", 2)) / 1000.0)
        self._json({"ok": True, "items": items,
                    "status": self.server.tlu.read_all()})

    # ---------- DELETE ----------
    def do_DELETE(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        if not self._authed(qs):
            self._json({"ok": False, "error": "unauthorized"}, 401)
            return
        if u.path.startswith("/api/presets/"):
            self._preset_delete(u.path[len("/api/presets/"):])
            return
        self._json({"ok": False, "error": "not found"}, 404)


    # ---------- WR 核 ----------
    def _wr(self):
        return getattr(self.server, "wr", None)

    def _wr_status(self):
        wr = self._wr()
        if wr is None:
            self._json({"ok": False, "error": "tlu_wr 未加载"}, 503)
            return
        self._json(wr.status())

    def _wr_blocks(self):
        wr = self._wr()
        if wr is None:
            self._json({"ok": False, "error": "tlu_wr 未加载"}, 503)
            return
        self._json({"ok": True, "blocks": wr.all_blocks(),
                    "writable": wr.writable_list()})

    def _wr_block(self, key):
        wr = self._wr()
        if wr is None:
            self._json({"ok": False, "error": "tlu_wr 未加载"}, 503)
            return
        blk = wr.block(key)
        if blk is None:
            self._json({"ok": False, "error": "没有这个子块: %s" % key}, 404)
            return
        self._json({"ok": True, "block": blk})

    def _wr_uart(self):
        wr = self._wr()
        if wr is None:
            self._json({"ok": False, "error": "tlu_wr 未加载"}, 503)
            return
        self._json({"ok": True, "uart": wr.uart.status(),
                    "base": "0x%08X" % wr.uart.win.base,
                    "bcr": wr.uart.bcr_readback()})

    def _post_wr_write(self, body):
        wr = self._wr()
        if wr is None:
            self._json({"ok": False, "error": "tlu_wr 未加载"}, 503)
            return
        blk = body.get("block")
        try:
            n = int(body.get("i"))
            v = int(str(body.get("value", "0")), 0)
        except (TypeError, ValueError):
            self._json({"ok": False, "error": "i/value 必须是整数（value 可用 0x 前缀）"}, 400)
            return
        self._json(wr.write(blk, n, v))

    def _post_wr_cmd(self, body):
        wr = self._wr()
        if wr is None:
            self._json({"ok": False, "error": "tlu_wr 未加载"}, 503)
            return
        text = (body.get("cmd") or "").strip()
        if not text:
            self._json({"ok": False, "error": "cmd 不能为空"}, 400)
            return
        try:
            settle = float(body.get("settle", 0.9))
        except (TypeError, ValueError):
            settle = 0.9
        settle = max(0.3, min(settle, 4.0))
        quiet = bool(body.get("quiet", True))
        term = getattr(self.server, "wrterm", None)
        if term is not None:                     # 终端独占 UART，避免两边抢字节
            self._json(term.command(text, settle=settle, quiet=quiet))
            return
        self._json(wr.uart.cmd(text, settle=settle, quiet_console=quiet))

    def _wr_term(self, qs):
        term = getattr(self.server, "wrterm", None)
        if term is None:
            self._json({"ok": False, "error": "WR 终端未启动"}, 503)
            return
        try:
            since = int((qs.get("since") or ["0"])[0])
        except (TypeError, ValueError):
            since = 0
        j = term.read(since)
        j["ok"] = True
        self._json(j)

    def _post_wr_term(self, body):
        term = getattr(self.server, "wrterm", None)
        if term is None:
            self._json({"ok": False, "error": "WR 终端未启动"}, 503)
            return
        text = (body.get("cmd") or "").strip()
        if not text:
            self._json({"ok": False, "error": "cmd 不能为空"}, 400)
            return
        if len(text) > 120:
            self._json({"ok": False, "error": "命令长度 1~120"}, 400)
            return
        # ESC / Ctrl-C 必须单独发、不带 CR：壳在 gui / stat on 全屏监视里只认裸 ESC
        n = term.send(text, enter=(text not in (chr(27), chr(3))))
        self._json({"ok": True, "queued": n, "cmd": text})

    def _post_wr_term_stop(self):
        term = getattr(self.server, "wrterm", None)
        if term is None:
            self._json({"ok": False, "error": "WR 终端未启动"}, 503)
            return
        self._json(term.stop_stream())

    def _post_wr_term_clear(self):
        term = getattr(self.server, "wrterm", None)
        if term is None:
            self._json({"ok": False, "error": "WR 终端未启动"}, 503)
            return
        self._json({"ok": True, "cleared": term.clear(), "end": term.mark()})

    def _post_wr_bcr(self, body):
        wr = self._wr()
        if wr is None:
            self._json({"ok": False, "error": "tlu_wr 未加载"}, 503)
            return
        try:
            baud = int(body.get("baud", 9600))
        except (TypeError, ValueError):
            baud = 9600
        self._json(wr.set_bcr(baud))

    def _post_wr_snapshot(self, body):
        wr = self._wr()
        if wr is None:
            self._json({"ok": False, "error": "tlu_wr 未加载"}, 503)
            return
        self._json(wr.snapshot(bool(body.get("freeze", True))))


class Server(ThreadingHTTPServer):
    """浏览器关页面、curl 超时都会让 keep-alive 连接被硬断，
    这类 ConnectionError 不该打 traceback 刷屏。"""
    daemon_threads = True

    def handle_error(self, request, client_address):
        import sys as _sys
        exc = _sys.exc_info()[0]
        if exc in (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            return
        super().handle_error(request, client_address)


def main():
    ap = argparse.ArgumentParser(description="TLU 板端 Web 配置服务")
    ap.add_argument("-b", "--bind", default="0.0.0.0", help="监听地址（默认 0.0.0.0）")
    ap.add_argument("-p", "--port", type=int, default=8080, help="端口（默认 8080）")
    ap.add_argument("-t", "--token", default="", help="访问 token，留空则不校验")
    ap.add_argument("-i", "--interval", type=float, default=1.0, help="SSE 推送周期秒（默认 1.0）")
    ap.add_argument("--sim", action="store_true", help="模拟模式，不访问 /dev/mem")
    args = ap.parse_args()

    try:
        tlu = Tlu(sim=args.sim)
    except PermissionError:
        sys.stderr.write("打开 /dev/mem 失败：需要 root（sudo 或 systemd User=root）\n")
        return 2
    except FileNotFoundError:
        sys.stderr.write("找不到 /dev/mem。若只想调页面，请加 --sim\n")
        return 2

    try:
        httpd = Server((args.bind, args.port), Handler)
    except OSError as e:
        code = getattr(e, "winerror", None) or getattr(e, "errno", None)
        sys.stderr.write("监听 %s:%d 失败：%s\n" % (args.bind, args.port, e))
        if code in (10013, 10048, 98, 99):
            sys.stderr.write(
                "  这个端口被别的程序占着，或落在 Windows 的保留端口段里。\n"
                "  换个端口：  python board/tlu_web.py --sim -p 8081\n"
                "  或：        .\\pc\\tlu.ps1 serve -WebPort 8081\n"
                "  不加端口也行：.\\pc\\tlu.ps1 serve  （会自动挑一个空端口）\n")
        return 2
    httpd.tlu = tlu
    httpd.token = args.token
    httpd.interval = args.interval
    httpd.stopping = False
    httpd.dac = None
    httpd.cap = None
    httpd.net = None
    httpd.wr = None
    httpd.wrterm = None
    httpd.pl_last = None                    # (sts(20), time) 上次 PL 事件计数采样
    httpd.pl_lock = threading.Lock()        # /api/net 被多线程并发请求
    if tlu_hw is not None:
        try:
            httpd.dac = tlu_hw.Dac(sim=args.sim)
            httpd.cap = tlu_hw.Capture(CAPTURE_DIR, duration=10.0, csv=True)
            httpd.net = tlu_hw.NetStream()
        except Exception as e:                      # 阈值/采集坏了不影响寄存器页
            sys.stderr.write("tlu_hw 初始化失败（阈值与采集不可用）：%s\n" % e)
            httpd.dac = None
            httpd.cap = None
            httpd.net = None
    else:
        sys.stderr.write("tlu_hw 不可用（Windows 没有 fcntl 或文件缺失）：阈值/采集/DMA 推流不可用，页面其它功能正常\n")

    if tlu_wr is not None:
        try:
            httpd.wr = tlu_wr.WrCore(sim=args.sim)
            try:
                httpd.wr.uart.reset()   # 启动时清一次收发 FIFO，避免残留半帧
                httpd.wr.set_bcr(9600)   # 启动时重写 BCR：PL 复位后它是 0
            except Exception as e:
                sys.stderr.write("WR BCR 初始化失败：%s\n" % e)
            httpd.wrterm = tlu_wr.WrTerm(httpd.wr.uart).start()
        except Exception as e:                  # WR 核坏了不影响 TLU 寄存器页
            sys.stderr.write("tlu_wr 初始化失败（WR 页不可用）：%s\n" % e)
            httpd.wr = None
            httpd.wrterm = None
    else:
        sys.stderr.write("未找到 tlu_wr.py，WR 配置功能不可用\n")

    def bye(signum, frame):
        httpd.stopping = True
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, bye)
    signal.signal(signal.SIGINT, bye)

    mode = "模拟模式（无硬件）" if args.sim else "硬件模式 /dev/mem @0x%08X" % TLU_BASE
    sys.stderr.write("TLU Web 已启动  http://%s:%d/  %s\n"
                     % ("127.0.0.1" if args.bind == "0.0.0.0" else args.bind,
                        args.port, mode))
    try:
        httpd.serve_forever(poll_interval=0.5)
    finally:
        httpd.stopping = True
        tlu.close()
        httpd.server_close()
        sys.stderr.write("已退出\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
