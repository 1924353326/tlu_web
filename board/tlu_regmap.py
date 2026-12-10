# -*- coding: utf-8 -*-
"""TLU 寄存器名与逐位说明 —— **数据源是同目录的 regmap-tlu.json**。

改寄存器名 / 字节偏移 / 所属模块 / 一句话作用 / 逐位说明，只改 regmap-tlu.json，
不需要动这个文件。环境变量 TLU_REGMAP 可以指向别的 JSON（调试用；指向旧的合并
格式 regmap.json 也能读，会自动取其中的 "tlu" 段）。

JSON 结构（每个寄存器一条，顶层直接就是 base/cfg/sts）：
    "0": {"name": "DUTMaskW", "addr": "0x0000", "module": "DUTInterfaces",
          "desc": "...", "bits": [[7, 0, "..."], [31, 8, "未用"]]}

bits 只写文档定义过的位段；未覆盖的位段由下面的 _pack() 自动补成「未用」，
保证界面上 32 位连续铺满。文件缺失/解析失败时返回空表 —— 页面退化成
cfg0/cfg1… 编号显示，不会崩。

Python 3.5 兼容：不使用 f-string。
"""

import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

GAP_TEXT = "未用：文档未定义功能，写入无作用（恒 0）"


def _path():
    return os.environ.get("TLU_REGMAP") or os.path.join(HERE, "regmap-tlu.json")


def _load():
    p = _path()
    try:
        with io.open(p, encoding="utf-8") as f:
            doc = json.load(f)
    except Exception as e:
        sys.stderr.write("WARN: 寄存器表 %s 未加载（%s）；寄存器名/位说明不可用\n" % (p, e))
        return {}
    # 新的 regmap-tlu.json 顶层就是 base/cfg/sts；旧的合并格式外面套了一层 "tlu"
    if "cfg" in doc or "sts" in doc:
        return doc
    return doc.get("tlu") or {}


def _to_internal(section):
    out = {}
    for k, v in (section or {}).items():
        out[int(k)] = {
            "n": v.get("name", "?"),
            "a": v.get("addr", ""),
            "m": v.get("module", ""),
            "d": v.get("desc", ""),
            "b": [tuple(x) for x in (v.get("bits") or [])],
        }
    return out


_DOC = _load()
CFG = _to_internal(_DOC.get("cfg"))
STS = _to_internal(_DOC.get("sts"))


def _pack(d):
    """转成可以直接 json 序列化的紧凑结构：{n,a,m,d,b:[[hi,lo,text],...]}

    文档里有些寄存器只写了有效位（例如 HDMI_BusyEnW 只写 [7:0]），高位没有
    单独说明。这里把未覆盖的位段自动补成「未用 / 恒 0」，保证界面上「每一位」
    都有介绍，且位域表从 [31:0] 连续铺满。
    """
    bits = [[hi, lo, txt] for (hi, lo, txt) in d.get("b", [])]
    bits.sort(key=lambda x: x[1])                  # 按低位升序，方便算缺口
    merged, cov = [], 0
    for hi, lo, txt in bits:
        if lo > cov:                               # 低位方向有缺口
            merged.append([lo - 1, cov, GAP_TEXT])
        merged.append([hi, lo, txt])
        cov = max(cov, hi + 1)
    if cov < 32:                                   # 高位方向有缺口
        merged.append([31, cov, GAP_TEXT])
    merged.sort(key=lambda x: x[0], reverse=True)  # 界面按高位在上显示
    return {"n": d["n"], "a": d.get("a", ""), "m": d.get("m", ""), "d": d.get("d", ""),
            "b": merged}


def cfg_doc():
    return dict((str(k), _pack(v)) for k, v in sorted(CFG.items()))


def sts_doc():
    return dict((str(k), _pack(v)) for k, v in sorted(STS.items()))


def cfg_names():
    return dict((k, v["n"]) for k, v in sorted(CFG.items()))


def sts_names():
    return dict((k, v["n"]) for k, v in sorted(STS.items()))


if __name__ == "__main__":
    print("regmap: %s" % _path())
    print("cfg=%d sts=%d" % (len(CFG), len(STS)))
    print(json.dumps(cfg_doc()["17"], ensure_ascii=False, indent=2))
