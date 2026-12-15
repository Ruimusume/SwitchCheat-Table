#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Switch Cheat Table · Noexes / sys-botbase / 模拟器 GDB Stub
==========================================================

一个「金手指表」小工具：同一个界面、同一套指针表达式，三种连接方式任选其一。

    1. Noexes        实机，TCP 7331（JNoExs 要关掉，只能占一条连接）
    2. sys-botbase   实机，TCP 6000（文本协议，每行一条命令）
    3. GDB Stub      模拟器（eden / yuzu / lichii…），TCP 6543

表里每一条 = 描述 + 指针表达式 + 类型 + 锁定值：

    [操作列]  修改 → 写一次；锁定 / 解锁 → 持续写 / 停止
            开关功能：开启 / 关闭
    [写入一次]  只写一次，不锁定
    [读取一次]  按表达式解析地址，读回当前值

日志页可以定时读取「任意指针的 2 字节数值」，带时间戳、变化方向；
默认只在变化时记录，也可以每条都记。

指针写法（和 CE / JNoExs 一致）：

    main / heap            模块基址 / 堆基址（模拟器用 alias 堆窗口）
    041F8688               不带 0x 也当十六进制
    [X]                    在 X 处读 8 字节当作下一级地址
    + / -                  偏移

    例：[[main+041F8688]+49A0]+31CEC

依赖：仅 Python 标准库（tkinter）。Windows 下后缀 .pyw 就没有控制台窗口。
"""

import json
import os
import queue
import re
import socket
import struct
import sys
import threading
import time
import tkinter as tk
import webbrowser
import xml.etree.ElementTree as ET
from tkinter import ttk

APP_NAME = "Switch Cheat Table (Noexes / sys-botbase / Emu)"
APP_VER = "1.0.0"

# ---------------------------------------------------------------- 连接参数
DEFAULT_IP = "192.168.0.0"      # sys-botbase / Noexes 的 Switch IP
NOEXES_PORT = 7331              # Noexes（JNoExs 协议）
BOTBASE_PORT = 6000             # sys-botbase
GDB_PORT = 6543                 # eden / yuzu 系模拟器的 GDB Stub
GDB_HOST = "127.0.0.1"
AUTO_READ_MS = 300              # 数值读取自动刷新的默认间隔（毫秒）
DRAG_START_PX = 4               # 表格行按住左键后移动多少像素开始拖动排序
LOCK_MS = 300                   # 锁值重写的默认间隔（毫秒）

# ---------------------------------------------------------------- 外观
BRAND = "#2165B0"              # 主色：选中页签 / 列表选中 / 强调
BRAND_DARK = "#174C86"         # 页签外框 / 主色加深
BRAND_LIGHT = "#7FB0E0"        # 输入框聚焦边框（和滚动条滑块同色）
EDGE_LINE = "#d9dde2"          # 输入框常态细边框
MONO = ("Consolas", 9)
UI_FONT = ("Microsoft YaHei UI", 9)   # 输入框 / 界面统一字体
CELL_BTN_W = 41                # 操作列按钮的请求尺寸（_install_styles 按字体实测）
CELL_BTN_H = 24

TYPES = ("1 字节", "2 字节", "3 字节", "4 字节", "6 字节",
         "7 字节", "8 字节", "单浮点", "双浮点", "字节数组")
SIZE_OF = {"1 字节": 1, "2 字节": 2, "3 字节": 3, "4 字节": 4,
           "6 字节": 6, "7 字节": 7, "8 字节": 8, "单浮点": 4,
           "双浮点": 8}
FLOAT_TYPES = ("单浮点", "双浮点")
FLOAT_FMT = {"单浮点": "<f", "双浮点": "<d"}
BYTE_ARRAY = "字节数组"
BYTE_ARRAY_RE = re.compile(r"^字节数组(?:\((\d+)\))?$")

# 项目类别
KINDS = ("数值读取", "数值修改/锁定", "开关功能")
MODES = ("修改", "锁定")
KIND_ALIASES = {"下拉列表": "数值修改/锁定"}


def norm_kind(kind):
    """旧类别兼容：下拉列表 → 数值修改/锁定。"""
    k = KIND_ALIASES.get(str(kind or ""), str(kind or ""))
    return k if k in KINDS else KINDS[0]


def is_header(c):
    """分组表头（不是金手指项目）。"""
    return bool(isinstance(c, dict) and c.get("header"))


def is_link(c):
    """表头样式的网址链接行。"""
    return bool(isinstance(c, dict) and c.get("link"))


def normalize_url(value):
    s = str(value or "").strip()
    if not s:
        return ""
    low = s.lower()
    if "://" not in s and not low.startswith(("mailto:", "file:")):
        s = "https://" + s
    return s


def level_of(c):
    """缩进层级：0 = 根，1 = 表头里，依次类推。"""
    try:
        return max(0, int(c.get("level") or 0))
    except (TypeError, ValueError):
        return 0


COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def norm_color(value):
    s = str(value or "").strip()
    return s.upper() if COLOR_RE.match(s) else ""


def normalize_levels(items):
    """修正层级：最多缩进到上一个表头里面，避免孤儿缩进。"""
    prev = None
    for c in items:
        lv = level_of(c)
        if prev is None:
            lv = 0
        else:
            pl = level_of(prev)
            maxlv = pl + 1 if is_header(prev) else pl
            if lv > maxlv:
                lv = maxlv
        c["level"] = lv
        prev = c


TABLE_COLUMNS = ("name", "kind", "addr", "type", "value", "now",
                 "state", "action")
TYPE_NAME_OF = {1: "1 字节", 2: "2 字节", 3: "3 字节", 4: "4 字节",
                6: "6 字节", 7: "7 字节", 8: "8 字节"}
CODE_WORD = re.compile(r"^[0-9A-Fa-f]{8}$")

TEST_EXPR = "[[main+041F8688]+49A0]+31CEC"     # 作者给的测试指针
TEST_VALUE = "0003"

if getattr(sys, "frozen", False):      # 打包成 exe 后：配置放在 exe 旁边
    HERE = os.path.dirname(os.path.abspath(sys.executable))
else:
    HERE = os.path.dirname(os.path.abspath(__file__))
CONF = os.path.join(HERE, "NxCheats.json")


def resource_path(rel):
    """打包后优先用 exe 里内嵌的资源，否则用脚本旁边的文件。"""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        p = os.path.join(base, rel)
        if os.path.exists(p):
            return p
    return os.path.join(HERE, rel)


# ====================================================================== 小工具

class LinkError(Exception):
    """连接 / 协议层面的错误（UI 统一捕获后写日志）。"""

    def __init__(self, msg, rc=None):
        Exception.__init__(self, msg)
        self.rc = rc


NxError = LinkError           # Noexes 后端用这个名字，含义一致


def hexs(value, size):
    """值 → 定宽十六进制（2 字节 3 → 0003）。"""
    return "%0*X" % (max(2, size * 2), value & ((1 << (8 * size)) - 1))


def _last_hex_line(text):
    """取文本最后一行的十六进制字符（sys-botbase 的应答可能前面带一句 SUCCESS）。"""
    lines = [ln for ln in str(text or "").splitlines() if ln.strip()]
    line = lines[-1] if lines else str(text or "")
    return "".join(ch for ch in line if ch in "0123456789abcdefABCDEF")


def fmt_addr(addr):
    return "0x%X" % addr if addr else "-"


def short_err(e):
    s = str(e).strip().splitlines()
    return (s[0] if s else e.__class__.__name__)[:80]


def is_byte_array_type(type_name):
    return bool(BYTE_ARRAY_RE.match(str(type_name or "")))


def byte_array_size(type_name):
    m = BYTE_ARRAY_RE.match(str(type_name or ""))
    return int(m.group(1)) if m and m.group(1) else 0


def size_of(type_name):
    if type_name in SIZE_OF:
        return SIZE_OF[type_name]
    return byte_array_size(type_name) or 2


def looks_byte_array(text):
    """值里带空格或逗号就按字节数组处理。"""
    return bool(re.search(r"[\s,]", str(text or "").strip()))


def parse_byte_array(text):
    """「00 00 00」→ bytes；长度不限（最多 65535 字节）。"""
    toks = [x for x in re.split(r"[\s,]+", str(text or "").strip()) if x]
    if not toks:
        raise ValueError("字节数组是空的")
    if len(toks) > 65535:
        raise ValueError("字节数组太长")
    out = []
    for i, x in enumerate(toks, 1):
        if x.lower().startswith("0x"):
            x = x[2:]
        if not re.match(r"^[0-9A-Fa-f]{1,2}$", x):
            raise ValueError("第 %d 个字节格式不对：%s" % (i, x))
        out.append(int(x, 16))
    return bytes(out)


def format_byte_array(raw):
    return " ".join("%02X" % b for b in bytes(raw or b""))


def is_float_type(type_name):
    return type_name in FLOAT_TYPES


def parse_value(text, size, hexmode=True):
    """锁定值文本 → 整数。HEX 勾上时 "0003" = 3；不勾按十进制。0x 开头永远十六进制。"""
    t = (text or "").strip().lower().replace("_", "")
    if not t:
        raise ValueError("锁定值是空的")
    if t.startswith("0x"):
        v = int(t[2:] or "0", 16)
    elif hexmode:
        v = int(t, 16)
    else:
        v = int(t, 10)
    top = 1 << (8 * size)
    if not 0 <= v < top:
        raise ValueError("值超出 %d 字节范围（0 ~ 0x%X）" % (size, top - 1))
    return v


def pack_value(text, size, hexmode=True):
    """锁定值文本 → 小端字节。"""
    return parse_value(text, size, hexmode).to_bytes(size, "little")


def parse_typed(text, typ, hexmode=True):
    """按项目类型把文本转成字节；浮点在十进制模式下按浮点数值解析。"""
    size = size_of(typ)
    t = str(text or "").strip()
    if not t:
        raise ValueError("值是空的")
    if is_byte_array_type(typ):
        data = parse_byte_array(t)
        if size and len(data) != size:
            raise ValueError("需要 %d 个字节，当前 %d 个"
                             % (size, len(data)))
        return data
    if is_float_type(typ) and not hexmode and not t.lower().startswith("0x"):
        try:
            fv = float(t)
        except ValueError:
            raise ValueError("不是浮点数：%s" % t)
        try:
            return struct.pack(FLOAT_FMT[typ], fv)
        except (OverflowError, struct.error):
            raise ValueError("浮点数超出范围：%s" % t)
    iv = parse_value(t, size, hexmode)
    return iv.to_bytes(size, "little")


def format_typed(typ, raw, hexmode=True):
    """字节 → 显示文本；浮点在十进制模式下显示浮点值。"""
    if not raw:
        return "-"
    size = size_of(typ)
    if is_byte_array_type(typ):
        return format_byte_array(bytes(raw[:size]).ljust(size, b"\x00"))
    buf = bytes(raw[:size]).ljust(size, b"\x00")
    if is_float_type(typ) and not hexmode:
        try:
            fv = struct.unpack(FLOAT_FMT[typ], buf)[0]
        except struct.error:
            return "-"
        s = format(fv, ".7g") if typ == "单浮点" else repr(fv)
        if s.endswith(".0"):
            s = s[:-2]
        return "0" if s in ("-0", "-0.0") else s
    iv = int.from_bytes(buf, "little")
    return hexs(iv, size) if hexmode else str(iv)


def parse_data_columns(rows, size, hexmode=True):
    """映射数据（值 = 描述）→ 选项列表。rows 是 (值, 描述) 序列。

    值里带空格 / 逗号时按字节数组处理，长度由数据决定（忽略 size）。
    """
    opts, seen = [], {}
    mode = None
    ba_len = 0
    for n, pair in enumerate(rows, 1):
        try:
            vt, label = pair
        except (TypeError, ValueError):
            vt, label = pair, ""
        vt = str(vt or "").strip()
        label = str(label or "").strip()
        if not vt and not label:
            continue
        if not vt:
            return [], "第 %d 行缺少值" % n
        if looks_byte_array(vt):
            if mode == "int":
                return [], "第 %d 行不能把字节数组和普通数值混用" % n
            mode = "ba"
            try:
                data = parse_byte_array(vt)
            except ValueError as e:
                return [], "第 %d 行：%s" % (n, e)
            if not ba_len:
                ba_len = len(data)
            elif len(data) != ba_len:
                return [], ("第 %d 行有 %d 个字节，和第 1 行的 %d 个不一致"
                            % (n, len(data), ba_len))
            canon = format_byte_array(data)
            fallback = canon
        else:
            if mode == "ba":
                return [], "第 %d 行不能把普通数值和字节数组混用" % n
            mode = "int"
            try:
                iv = parse_value(vt, size, hexmode)
            except ValueError as e:
                return [], "第 %d 行：%s" % (n, e)
            canon = hexs(iv, size) if hexmode else str(iv)
            fallback = vt
        if canon in seen:
            return [], "第 %d 行的值 %s 和第 %d 行重复" % (n, canon, seen[canon])
        seen[canon] = n
        opts.append({"value": canon, "label": label or fallback})
    if not opts:
        return [], "至少要填一行数据"
    return opts, ""


def _fit_size(n):
    """字节数往上取到 1 / 2 / 4 / 8，超过 8 返回 0。"""
    for s in (1, 2, 3, 4, 6, 7, 8):
        if n <= s:
            return s
    return 0


def hex_digit_count(text):
    """值文本 → 十六进制位数（去掉 0x），不合法就抛 ValueError。"""
    raw = str(text or "").strip().replace("_", "")
    t = raw.lower()
    if t.startswith("0x"):
        t = t[2:]
    if not t:
        raise ValueError("值是空的")
    if not re.match(r"^[0-9a-f]+$", t):
        raise ValueError("不是十六进制：%s" % raw)
    return len(t)


def value_bytes(text, hexmode=True):
    """单个值文本 → 至少需要几个字节（1/2/4/8），超 8 字节返回 0。"""
    raw = str(text or "").strip().replace("_", "")
    t = raw.lower()
    if not t:
        raise ValueError("值是空的")
    prefixed = t.startswith("0x")
    if prefixed:
        t = t[2:]
        if not t:
            raise ValueError("值是空的")
    if hexmode or prefixed:
        n = (hex_digit_count(raw) + 1) // 2
    else:
        if not re.match(r"^[0-9]+$", t):
            raise ValueError("不是十进制：%s" % raw)
        n = max(1, (int(t, 10).bit_length() + 7) // 8)
    return _fit_size(n)


def options_are_byte_arrays(options):
    return any(looks_byte_array((o or {}).get("value"))
               for o in (options or []))


def data_options_size(options):
    """已保存的映射数据 → (字节数, 错误)。

    普通数值要求所有值的 HEX 位数一致；字节数组要求字节数一致。
    """
    first_n, first_line, count = None, 0, 0
    mode = None
    ba_len, ba_line = 0, 0
    for i, o in enumerate(options or [], 1):
        v = str((o or {}).get("value") or "").strip()
        if not v:
            continue
        count += 1
        if looks_byte_array(v):
            if mode == "int":
                return 0, "不能把字节数组和普通数值混用"
            mode = "ba"
            try:
                data = parse_byte_array(v)
            except ValueError as e:
                return 0, "第 %d 行：%s" % (i, e)
            n = len(data)
            if not ba_len:
                ba_len, ba_line = n, i
            elif n != ba_len:
                return 0, ("第 %d 行有 %d 个字节，和第 %d 行的 %d 个不一致"
                           % (i, n, ba_line, ba_len))
            continue
        if mode == "ba":
            return 0, "不能把普通数值和字节数组混用"
        mode = "int"
        try:
            n = hex_digit_count(v)
        except ValueError as e:
            return 0, "第 %d 行：%s" % (i, e)
        if first_n is None:
            first_n, first_line = n, i
        elif n != first_n:
            return 0, ("第 %d 行的值有 %d 位，和第 %d 行的 %d 位不一致，"
                       "请统一长度" % (i, n, first_line, first_n))
    if not count:
        return 0, "至少要填一行数据"
    if mode == "ba":
        return ba_len, ""
    size = _fit_size((first_n + 1) // 2)
    if not size:
        return 0, "值超过 8 字节"
    return size, ""


def options_to_text(options):
    """映射数据 → NCT 里的紧凑文本：一行一个「值: 描述」。"""
    lines = []
    for o in options or []:
        v = str(o.get("value") or "").strip()
        if not v:
            continue
        label = str(o.get("label") or "").replace("\r", " ").replace("\n", " ")
        lines.append("%s: %s" % (v, label))
    return "\n".join(lines)


def options_from_text(text):
    """NCT 紧凑文本 → 映射数据；分隔符认 : / = / Tab（取最靠前的）。"""
    opts = []
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        marks = [(line.find(sep), sep) for sep in (":", "=", "\t")
                 if line.find(sep) >= 0]
        if marks:
            pos, sep = min(marks)
            v, label = line[:pos], line[pos + 1:]
        else:
            v, label = line, ""
        v = v.strip()
        label = label.strip()
        if v:
            opts.append({"value": v, "label": label or v})
    return opts


def parse_data_text(text, hexmode=True, fixed_size=0):
    """多行「值: 描述」→ (选项, 错误, 字节数)。

    fixed_size 为 0 时按值的长度判断字节数；HEX 模式要求所有值的位数一致。
    """
    rows = []
    for n, raw in enumerate(str(text or "").splitlines(), 1):
        s = raw.strip()
        if not s:
            continue
        marks = [(s.find(ch), ch) for ch in (":", "：", "=", "\t")
                 if s.find(ch) != -1]
        if marks and min(marks)[1] == "：":
            return [], "第 %d 行：冒号请用英文 :" % n, 0
        parts = re.split(r"[:=\t]", s, 1)
        if len(parts) == 2:
            v, label = parts[0].strip(), parts[1].strip()
        else:
            v, label = s, ""
        if not v:
            return [], "第 %d 行缺少值" % n, 0
        rows.append((n, v, label or v))
    if not rows:
        return [], "至少要填一行数据", 0
    if any(looks_byte_array(v) for _n, v, _label in rows):
        if any(not looks_byte_array(v) for _n, v, _label in rows):
            return [], "不能把字节数组和普通数值混用", 0
        opts, seen, ba_len = [], {}, 0
        for n, v, label in rows:
            try:
                data = parse_byte_array(v)
            except ValueError as e:
                return [], "第 %d 行：%s" % (n, e), 0
            if not ba_len:
                ba_len = len(data)
            elif len(data) != ba_len:
                return [], ("第 %d 行有 %d 个字节，和第 1 行的 %d 个不一致"
                            % (n, len(data), ba_len)), 0
            canon = format_byte_array(data)
            if canon in seen:
                return [], ("第 %d 行的值 %s 和第 %d 行重复"
                            % (n, canon, seen[canon])), 0
            seen[canon] = n
            opts.append({"value": canon, "label": label or canon})
        return opts, "", ba_len
    if fixed_size:
        size = fixed_size
    elif hexmode:
        first_n, first_line = None, 0
        for n, v, _label in rows:
            try:
                digits = hex_digit_count(v)
            except ValueError as e:
                return [], "第 %d 行：%s" % (n, e), 0
            if first_n is None:
                first_n, first_line = digits, n
            elif digits != first_n:
                return [], ("第 %d 行的值有 %d 位，和第 %d 行的 %d 位不一致，"
                            "请统一长度" % (n, digits, first_line, first_n)), 0
        size = _fit_size((first_n + 1) // 2)
        if not size:
            return [], "值超过 8 字节", 0
    else:
        need = 1
        for n, v, _label in rows:
            try:
                got = value_bytes(v, hexmode)
            except ValueError as e:
                return [], "第 %d 行：%s" % (n, e), 0
            if not got:
                return [], "第 %d 行的值超过 8 字节" % n, 0
            need = max(need, got)
        size = _fit_size(need)
    opts, seen = [], {}
    for n, v, label in rows:
        try:
            iv = parse_value(v, size, hexmode)
        except ValueError as e:
            return [], "第 %d 行：%s" % (n, e), 0
        canon = hexs(iv, size) if hexmode else str(iv)
        if canon in seen:
            return [], "第 %d 行的值 %s 和第 %d 行重复" % (n, canon, seen[canon]), 0
        seen[canon] = n
        opts.append({"value": canon, "label": label})
    return opts, "", size


def _parse_cheat_words(words):
    """把大气层金手指词表走一遍，得到 (指针表达式, 宽度, 写入值, True, err)。

    支持常见的指针链写法，例如：
        58000000 041F8688            R0 = *(main + 41F8688)
        58001000 000049A0            R0 = *(R0 + 49A0)
        78000000 0003F318            R0 = R0 + 3F318
        64000000 00000000 000003E7   写 4 字节 0x3E7 到 [R0]
    """
    cur = {}                     # 寄存器 → 当前地址的表达式
    i, n = 0, len(words)
    steps = 0
    last = ""                    # 最后算出的地址（代码没写写入值时用它）

    def u(k):
        return int(words[k], 16)

    while i < n:
        steps += 1
        if steps > 64:
            return "", 0, None, True, "代码太长（超过 64 条）"
        w = u(i)
        t = (w >> 28) & 0xF
        width = (w >> 24) & 0xF or 4
        m = (w >> 20) & 0xF
        r = (w >> 16) & 0xF

        if t == 0x0:                 # 静态写入（可以只写地址，不带值）
            if i + 1 >= n:
                return "", 0, None, True, "0 型代码不完整（缺偏移）"
            off = ((w & 0xFF) << 32) | u(i + 1)
            if m not in (0, 1):
                return "", 0, None, True, "只支持 main（0）/ heap（1）区域"
            base = "main" if m == 0 else "heap"
            need = 4 if width == 8 else 3
            if i + need > n:          # 没写值：只当地址
                return "%s+%X" % (base, off), width, None, True, ""
            val = u(i + 2)
            if width == 8:
                val = (val << 32) | u(i + 3)
            return "%s+%X" % (base, off), width, val, True, ""

        if t == 0x4:                 # 寄存器 = 常数
            if i + 2 >= n:
                return "", 0, None, True, "4 型代码不完整"
            cur[r] = "%X" % ((u(i + 1) << 32) | u(i + 2))
            last = cur[r]
            i += 3
            continue

        if t == 0x5:                 # 寄存器 = 读内存（指针）
            if i + 1 >= n:
                return "", 0, None, True, "5 型代码不完整（缺偏移）"
            mode = (w >> 12) & 0xF
            off = ((w & 0xFF) << 32) | u(i + 1)
            if mode == 0:
                base = {0: "main", 1: "heap"}.get(m)
                if not base:
                    return "", 0, None, True, "只支持 main / heap 起始"
                cur[r] = "[%s+%X]" % (base, off)
            elif mode == 1:
                if r not in cur:
                    return "", 0, None, True, "R%d 还没赋值" % r
                cur[r] = "[%s+%X]" % (cur[r], off)
            elif mode == 2:
                rr = (w >> 8) & 0xF
                if rr not in cur:
                    return "", 0, None, True, "R%d 还没赋值" % rr
                cur[r] = "[%s+%X]" % (cur[rr], off)
            else:
                return "", 0, None, True, "5 型只支持模式 0/1/2"
            last = cur[r]
            i += 2
            continue

        if t == 0x7:                 # 寄存器运算（老式）
            c = (w >> 12) & 0xF
            if i + 1 >= n or r not in cur:
                return "", 0, None, True, "7 型代码不完整或寄存器未赋值"
            val = u(i + 1)
            if c == 0:
                cur[r] = "%s+%X" % (cur[r], val)
            elif c == 1:
                cur[r] = "%s-%X" % (cur[r], val)
            else:
                return "", 0, None, True, "7 型只支持加 / 减"
            last = cur[r]
            i += 2
            continue

        if t == 0x6:                 # 把值写进寄存器指向的地址
            if i + 2 >= n or r not in cur:
                return "", 0, None, True, "6 型代码不完整或寄存器未赋值"
            if (w >> 8) & 0xF:
                return "", 0, None, True, "6 型暂不支持偏移寄存器"
            val = (u(i + 1) << 32) | u(i + 2)
            return cur[r], width, val, True, ""

        return "", 0, None, True, "暂不支持 %X 型代码" % t

    if last:                      # 没有写入指令：当“只有地址”的代码
        return last, 0, None, True, ""
    return "", 0, None, True, "代码里没有可用的地址"


def parse_project_code(text):
    """解析项目的「代码 / 地址」输入。

    两种写法都支持：
      1) 指针表达式：[[main+041F8688]+49A0]+31CEC、main+100、heap+1200
      2) 大气层金手指：04000000 0050A1B2 00000003（只取第一条 0 型静态写入）

    返回 (expr, size, value, is_code, err)。size=0 表示是指针表达式。
    """
    lines = []
    for raw in str(text or "").splitlines():
        s = raw.split("#", 1)[0].strip()
        if s:
            lines.append(s)
    if not lines:
        return "", 0, None, False, "代码 / 地址是空的"
    words, is_code = [], True
    for ln in lines:
        toks = ln.split()
        if not all(CODE_WORD.match(t) for t in toks):
            is_code = False
            break
        words.extend(toks)
    if is_code:
        if not words:
            return "", 0, None, True, "代码是空的"
        return _parse_cheat_words(words)
    expr = "".join(str(text).split())
    verr = validate_project_expr(expr)
    if verr:
        return "", 0, None, False, verr
    return expr, 0, None, False, ""


def trim_project_code(text, kind="数值读取"):
    """多段地址 / 表达式只保留第一段。

    金手指代码：保留第一段指针链；数值读取会去掉最后的写入行。
    普通表达式：只保留第一行。
    """
    raw = str(text or "")
    lines = []
    for rawline in raw.splitlines():
        s = rawline.split("#", 1)[0].strip()
        if s:
            lines.append(s)
    if not lines:
        return raw
    if not all(all(CODE_WORD.match(t) for t in ln.split()) for ln in lines):
        # main+ / heap+ / [[...]] 这类表达式：只留第一行
        return lines[0]
    keep = []
    seen_base = False
    read_only = (kind or "") == "数值读取"
    for ln in lines:
        toks = ln.split()
        try:
            w = int(toks[0], 16)
        except (ValueError, IndexError):
            break
        t = (w >> 28) & 0xF
        if t == 0x5:
            if ((w >> 12) & 0xF) == 0:
                if seen_base:          # 第二条 58000000 = 下一段地址
                    break
                seen_base = True
            keep.append(ln)
            continue
        if t == 0x0:
            if seen_base:              # 指针链后面的静态地址：下一段
                break
            if read_only and len(toks) > 2:
                ln = " ".join(toks[:2])   # 读值只需要地址，不需要写入值
            keep.append(ln)
            break
        if t == 0x6:
            if read_only:              # 读值不需要写入行
                break
            keep.append(ln)
            break
        keep.append(ln)
    if not keep:
        return raw
    return "\n".join(keep)


def entry_from_dict(it, fallback_name="项目", default_hex=True):
    """配置 / 加载文件里的一条 → 内部项目（兼容旧数据：没有 kind 就是数值读取）。"""
    if not isinstance(it, dict):
        return None
    raw_kind = str(it.get("kind") or "")
    kind = norm_kind(raw_kind)
    expr = str(it.get("expr") or "").strip()
    code = str(it.get("code") or "").strip()
    if code:
        code = trim_project_code(code, kind)
        got_expr, _sz, _val, _is, cerr = parse_project_code(code)
        if not cerr and (_is or not expr):
            expr = got_expr
    if not expr:
        return None
    typ = it.get("type") if it.get("type") in TYPES else "4 字节"
    mode = (it.get("mode") if it.get("mode") in MODES
            else ("锁定" if raw_kind == "下拉列表" else "修改"))
    if kind != "数值修改/锁定":
        mode = ""
    hexv = it.get("hex")
    if not isinstance(hexv, bool):
        hexv = bool(default_hex)
    opts = []
    for o in (it.get("options") or []):
        if isinstance(o, dict) and str(o.get("value") or "").strip():
            v = str(o["value"]).strip()
            opts.append({"value": v, "label": str(o.get("label") or v).strip()})
    try:
        sel = int(it.get("sel") or 0)
    except (TypeError, ValueError):
        sel = 0
    if not 0 <= sel < len(opts):
        sel = 0
    return {
        "name": str(it.get("name") or fallback_name),
        "kind": kind, "expr": expr, "type": typ,
        "hex": hexv,
        "show_text": bool(it.get("show_text")),
        "value": str(it.get("value") or "0"),
        "code": code,
        "on_value": str(it.get("on_value") or ""),
        "off_value": str(it.get("off_value") or ""),
        "options": opts, "sel": sel, "mode": mode, "on": False,
    }


def entry_to_dict(c):
    """内部项目 → 可写进 JSON 的纯数据。"""
    kind = norm_kind(c.get("kind"))
    mode = c.get("mode") if c.get("mode") in MODES else "修改"
    if kind != "数值修改/锁定":
        mode = ""
    return {"name": c.get("name") or "项目",
            "kind": kind,
            "expr": c.get("expr") or "",
            "type": c.get("type") if c.get("type") in TYPES else "4 字节",
            "hex": c.get("hex") if isinstance(c.get("hex"), bool) else True,
            "show_text": bool(c.get("show_text")),
            "value": c.get("value") or "0",
            "code": c.get("code") or "",
            "on_value": c.get("on_value") or "",
            "off_value": c.get("off_value") or "",
            "options": c.get("options") or [],
            "sel": c.get("sel") if isinstance(c.get("sel"), int) else 0,
            "mode": mode}


def place_on_root(win, root, w=None, h=None):
    """把弹窗摆到主窗口客户区正中。"""
    win.update_idletasks()
    if w is None:
        w = win.winfo_reqwidth()
    if h is None:
        h = win.winfo_reqheight()
    if root.winfo_width() <= 1 or root.winfo_height() <= 1:
        rx, ry = 0, 0
        rw, rh = root.winfo_screenwidth(), root.winfo_screenheight()
    else:
        rx, ry = root.winfo_rootx(), root.winfo_rooty()
        rw, rh = root.winfo_width(), root.winfo_height()
    x = rx + max(0, (rw - w) // 2)
    y = ry + max(0, (rh - h) // 2)
    win.geometry("+%d+%d" % (x, y))


def msgbox(root, title, text, buttons):
    """自绘提示窗（居中在主窗口），配色和主界面一致。"""
    win = tk.Toplevel(root)
    win.title(title or "")
    win.transient(root)
    win.resizable(False, False)
    body = ttk.Frame(win, padding=(20, 16, 20, 12))
    body.pack(fill="both", expand=True)
    tk.Label(body, text=str(text or ""), font=("Microsoft YaHei UI", 9),
             justify="left", anchor="w", wraplength=480).pack(anchor="w")
    bar = ttk.Frame(body)
    bar.pack(fill="x", pady=(14, 0))
    res = {"v": None}

    def done(v):
        res["v"] = v
        win.destroy()

    for label, val in reversed(list(buttons)):
        ttk.Button(bar, text=label, width=8,
                   command=lambda v=val: done(v)).pack(side="right", padx=(8, 0))
    win.bind("<Escape>", lambda e: done(None))
    win.bind("<Return>", lambda e: done(buttons[0][1]))
    win.update_idletasks()
    w, h = win.winfo_reqwidth(), win.winfo_reqheight()
    place_on_root(win, root, w, h)
    try:
        win.wait_visibility()
        place_on_root(win, root, w, h)
        win.grab_set()
    except tk.TclError:
        pass
    win.focus_force()
    root.wait_window(win)
    return res["v"]


def show_info(root, title, text):
    msgbox(root, title, text, [("确定", True)])


def show_error(root, title, text):
    msgbox(root, title, text, [("确定", True)])


def ask_yesno(root, title, text):
    return bool(msgbox(root, title, text, [("是", True), ("否", False)]))


class Tip(object):
    """鼠标悬停显示说明。"""

    def __init__(self, widget, text):
        self.w = widget
        self.text = text
        self.tip = None
        widget.bind("<Enter>", self.show, add="+")
        widget.bind("<Leave>", self.hide, add="+")
        widget.bind("<ButtonPress>", self.hide, add="+")

    def show(self, ev=None):
        if self.tip or not self.text:
            return
        x = self.w.winfo_rootx() + 10
        y = self.w.winfo_rooty() + self.w.winfo_height() + 4
        self.tip = tk.Toplevel(self.w)
        self.tip.wm_overrideredirect(True)
        self.tip.wm_geometry("+%d+%d" % (x, y))
        tk.Label(self.tip, text=self.text, background="#ffffe0",
                 relief="solid", borderwidth=1,
                 font=("Microsoft YaHei UI", 9)).pack()

    def hide(self, ev=None):
        if self.tip:
            self.tip.destroy()
            self.tip = None


def bid_from_note(buf):
    """从一段内存里取 GNU build-id note 的前 8 字节（16 位十六进制）。"""
    if not buf:
        return ""
    i = buf.rfind(b"GNU\x00")
    if i >= 4:
        descsz = int.from_bytes(buf[i - 8:i - 4], "little")
        desc = buf[i + 4:i + 4 + min(descsz, 0x20)]
        if desc and any(desc[:8]):
            return desc[:8].hex()
    return ""


def table_default_name(tid):
    """保存时的默认文件名：连上设备用 TID，没连上用 cheats.nct。"""
    return ("%016X.nct" % int(tid)) if tid else "cheats.nct"


def save_nct(path, cheats, tid=0, bid="", columns=None, datasets=None):
    """把项目表写成 NCT（XML），顺便保存表格列宽和数据管理。"""
    root = ET.Element("NCT", {"version": "2.0", "app": "NxCheats",
                              "appVersion": APP_VER})
    game = ET.SubElement(root, "Game")
    if tid:
        game.set("tid", "%016X" % int(tid))
    if bid and str(bid) not in ("-", ""):
        game.set("bid", str(bid).upper())
    ds_all = {str(k): v for k, v in (datasets or {}).items() if v}
    if ds_all:
        dss = ET.SubElement(root, "DataSets")
        for name in sorted(ds_all):
            ds = ET.SubElement(dss, "DataSet", {"name": name})
            txt = options_to_text(ds_all[name])
            if txt:
                ds.text = ("\n" + "\n".join("      " + ln
                                             for ln in txt.split("\n"))
                           + "\n    ")
    widths = columns or {}
    if any(cid in widths for cid in TABLE_COLUMNS):
        cols = ET.SubElement(root, "Columns")
        for cid in TABLE_COLUMNS:
            try:
                w = int(widths.get(cid))
            except (TypeError, ValueError):
                continue
            if 20 <= w <= 3000:
                ET.SubElement(cols, "Column", {"id": cid, "width": str(w)})
    projects = ET.SubElement(root, "Projects")
    for c in cheats:
        if is_link(c):
            url = str(c.get("url") or c.get("name") or "").strip()
            if not url:
                continue
            attrs = {"name": url, "url": url,
                     "level": str(level_of(c))}
            color = norm_color(c.get("color"))
            if color:
                attrs["color"] = color
            ET.SubElement(projects, "Link", attrs)
            continue
        if is_header(c):
            attrs = {
                "name": str(c.get("name") or "表头"),
                "level": str(level_of(c)),
                "open": "1" if bool(c.get("open", True)) else "0",
            }
            color = norm_color(c.get("color"))
            if color:
                attrs["color"] = color
            ET.SubElement(projects, "Header", attrs)
            continue
        kind = norm_kind(c.get("kind"))
        attrs = {
            "name": str(c.get("name") or ""),
            "kind": kind,
            "type": c.get("type") if c.get("type") in TYPES else "4 字节",
            "hex": "1" if c.get("hex") is not False else "0",
            "showText": "1" if c.get("show_text") else "0",
        }
        if kind == "数值修改/锁定":
            attrs["mode"] = c.get("mode") if c.get("mode") in MODES else "修改"
            attrs["inputHex"] = ("1" if c.get("hex") is not False else "0")
        lv = level_of(c)
        if lv:
            attrs["level"] = str(lv)
        color = norm_color(c.get("color"))
        if color:
            attrs["color"] = color
        ref = str(c.get("data_ref") or "").strip()
        use_ref = bool(ref and ref in ds_all)
        if use_ref:
            attrs["dataRef"] = ref
        p = ET.SubElement(projects, "Project", attrs)
        # NCT 不再单独存 Expr：Code 就是地址 / 指针表达式本身
        code_text = trim_project_code(
            c.get("code") or c.get("expr") or "",
            c.get("kind") or KINDS[0])
        ET.SubElement(p, "Code").text = code_text
        if not (kind == "数值修改/锁定" and c.get("options")):
            ET.SubElement(p, "Value").text = str(c.get("value") or "")
        for tag, key in (("OnValue", "on_value"),
                         ("OffValue", "off_value")):
            ET.SubElement(p, tag).text = str(c.get(key) or "")
        opts = ET.SubElement(p, "Options")
        if not use_ref:
            opt_text = options_to_text(c.get("options"))
            if opt_text:
                # <Options> 在 Project 下缩进 6 格，数据行 8 格
                opts.text = "\n" + "\n".join(
                    "        " + ln for ln in opt_text.split("\n")) + "\n      "
        sel_out = c.get("sel") if isinstance(c.get("sel"), int) else 0
        opts_now = c.get("options") or []
        if kind == "数值修改/锁定" and opts_now:
            want = str(c.get("value") or "").strip()
            for idx, o in enumerate(opts_now):
                if str(o.get("value") or "").strip() == want:
                    sel_out = idx
                    break
            else:
                sel_out = min(max(0, sel_out), len(opts_now) - 1)
        ET.SubElement(p, "Selected").text = str(sel_out)
    tree = ET.ElementTree(root)
    try:
        ET.indent(tree, space="  ")
    except AttributeError:
        pass
    tree.write(path, encoding="utf-8", xml_declaration=True)


def load_nct(path, meta=None):
    """读 NCT（XML）→ 内部项目列表；meta["columns"] 带回列宽。"""
    root = ET.parse(path).getroot()
    if root.tag != "NCT":
        raise ValueError("不是 NCT 文件（根节点是 %s）" % root.tag)
    if meta is not None:
        game = root.find("Game")
        meta["game"] = ({"tid": game.get("tid") or "",
                         "bid": game.get("bid") or ""}
                        if game is not None else {"tid": "", "bid": ""})
        widths = {}
        for el in root.findall("./Columns/Column"):
            cid = el.get("id") or ""
            try:
                w = int(el.get("width") or 0)
            except (TypeError, ValueError):
                continue
            if cid in TABLE_COLUMNS and 20 <= w <= 3000:
                widths[cid] = w
        meta["columns"] = widths
    datasets = {}
    for ds in root.findall("./DataSets/DataSet"):
        name = str(ds.get("name") or "").strip()
        if not name:
            continue
        datasets[name] = options_from_text(ds.text or "")
    if meta is not None:
        meta["datasets"] = datasets
    items = []
    proj_root = root.find("Projects")
    elems = list(proj_root) if proj_root is not None else []
    for p in elems:
        if p.tag == "Link" or (p.tag == "Header" and
                                str(p.get("url") or "").strip()):
            url = str(p.get("url") or "").strip()
            if not url and p.tag == "Link":
                url = str(p.get("name") or "").strip()
            if not url:
                continue
            try:
                lv = max(0, int(p.get("level") or 0))
            except ValueError:
                lv = 0
            items.append({
                "link": True,
                "name": url,
                "url": url,
                "level": lv,
                "color": norm_color(p.get("color")),
            })
            continue
        if p.tag == "Header":
            try:
                lv = max(0, int(p.get("level") or 0))
            except ValueError:
                lv = 0
            items.append({
                "header": True,
                "name": str(p.get("name") or "表头"),
                "open": (p.get("open") or "1") not in ("0", "false", "False"),
                "level": lv,
                "color": norm_color(p.get("color")),
            })
            continue
        if p.tag != "Project":
            continue
        raw_kind = str(p.get("kind") or "")
        kind = norm_kind(raw_kind)
        raw_typ = str(p.get("type") or "")
        if raw_typ == BYTE_ARRAY:
            raw_typ = "%s(8)" % BYTE_ARRAY
        typ = (raw_typ if (raw_typ in TYPES or is_byte_array_type(raw_typ))
               else "4 字节")
        ref = str(p.get("dataRef") or "").strip()
        opt_text = p.findtext("Options") or ""
        opts = options_from_text(opt_text) if opt_text.strip() else []
        if not opts:
            for o in p.findall("./Options/Option"):
                v = str(o.get("value") or "").strip()
                if v:
                    opts.append({"value": v,
                                 "label": str(o.get("label") or v)})
        if ref:
            if datasets.get(ref):
                opts = [dict(o) for o in datasets[ref]]
            else:
                ref = ""
        try:
            sel = int(p.findtext("Selected") or 0)
        except ValueError:
            sel = 0
        if not 0 <= sel < len(opts):
            sel = 0
        value_text = p.findtext("Value") or ""
        if (kind == "数值修改/锁定" and opts
                and not value_text.strip()):
            value_text = opts[sel]["value"]
        marker = p.get("inputHex")
        if (marker is None and kind == "数值修改/锁定" and not opts
                and value_text.strip()):
            old_hex = not is_float_type(typ)
            new_hex = (p.get("hex") or "1") not in ("0", "false", "False")
            if old_hex != new_hex:
                try:
                    raw = parse_typed(value_text, typ, old_hex)
                    value_text = format_typed(typ, raw, new_hex)
                except ValueError:
                    pass
        # Code 支持 main+ / heap+ 表达式和大气层金手指代码；
        # 旧 NCT 只有 <Expr> 时就拿 Expr 当 Code 用。
        code = trim_project_code(
            (p.findtext("Code") or p.findtext("Expr") or "").strip(), kind)
        if not code:
            continue
        expr, _sz, _val, _is_code, perr = parse_project_code(code)
        if perr:
            raise ValueError("项目 %r 的代码无效：%s"
                             % (p.get("name") or "项目", perr))
        mode = (p.get("mode") if p.get("mode") in MODES
                else ("锁定" if raw_kind == "下拉列表" else "修改"))
        if kind != "数值修改/锁定":
            mode = ""
        c = {
            "name": p.get("name") or "项目",
            "kind": kind, "type": typ,
            "hex": (p.get("hex") or "1") not in ("0", "false", "False"),
            "show_text": (p.get("showText") or "0") in ("1", "true", "True"),
            "expr": expr,
            "code": code,
            "value": value_text,
            "on_value": p.findtext("OnValue") or "",
            "off_value": p.findtext("OffValue") or "",
            "options": opts, "sel": sel, "mode": mode, "on": False,
            "data_ref": ref,
            "color": norm_color(p.get("color")),
        }
        try:
            c["level"] = max(0, int(p.get("level") or 0))
        except ValueError:
            c["level"] = 0
        if expr:
            items.append(c)
    normalize_levels(items)
    return items


class ThinScroll(tk.Canvas):
    """自绘细滚动条：没有箭头，只有一条圆角滑块。"""

    TROUGH = "#E9F1FA"
    THUMB = BRAND_LIGHT
    THUMB_HOVER = BRAND

    def __init__(self, parent, orient="vertical", command=None, thickness=10, **kw):
        self.orient = orient
        self._cmd = command
        self.first, self.last = 0.0, 1.0
        self._drag = None
        self._hover = False
        try:
            self.TROUGH = (ttk.Style(parent).lookup("TFrame", "background")
                           or "#f0f0f0")
        except tk.TclError:
            pass
        if orient == "vertical":
            super().__init__(parent, width=thickness, highlightthickness=0,
                             borderwidth=0, background=self.TROUGH, **kw)
        else:
            super().__init__(parent, height=thickness, highlightthickness=0,
                             borderwidth=0, background=self.TROUGH, **kw)
        self.bind("<Configure>", lambda e: self._draw())
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<B1-Motion>", self._motion)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)

    def _len(self):
        return self.winfo_height() if self.orient == "vertical" else self.winfo_width()

    def _thumb(self):
        L = self._len()
        if L <= 0:
            return 0, 0
        x0, x1 = int(self.first * L), int(self.last * L)
        if x1 - x0 < 20:
            x1 = min(L, x0 + 20)
            x0 = max(0, x1 - 20)
        return x0, x1

    def _draw(self):
        self.delete("all")
        L = self._len()
        if L <= 0 or self.last - self.first >= 0.999:
            return
        color = self.THUMB_HOVER if self._hover else self.THUMB
        x0, x1 = self._thumb()
        pad = 2
        if self.orient == "vertical":
            w = self.winfo_width()
            self.create_rectangle(pad, x0 + pad, w - pad, x1 - pad,
                                  fill=color, outline="")
        else:
            h = self.winfo_height()
            self.create_rectangle(x0 + pad, pad, x1 - pad, h - pad,
                                  fill=color, outline="")

    def set(self, first, last):
        try:
            self.first, self.last = float(first), float(last)
        except (TypeError, ValueError):
            return
        self._draw()

    def _pos(self, ev):
        return ev.y if self.orient == "vertical" else ev.x

    def _press(self, ev):
        L = self._len()
        if L <= 0 or not self._cmd:
            return
        p = self._pos(ev)
        x0, x1 = self._thumb()
        if x0 <= p <= x1:
            self._drag = (p, self.first)
        else:
            self._cmd("scroll", 1 if p > x1 else -1, "pages")

    def _motion(self, ev):
        if not self._drag or not self._cmd:
            return
        L = self._len()
        p0, f0 = self._drag
        self._cmd("moveto", max(0.0, min(1.0, f0 + (self._pos(ev) - p0) / float(L))))

    def _release(self, ev=None):
        self._drag = None

    def _enter(self, ev=None):
        self._hover = True
        self._draw()

    def _leave(self, ev=None):
        self._hover = False
        self._draw()


def thin_sb(parent, orient, command, width=10):
    return ThinScroll(parent, orient=orient, command=command, thickness=width)


def attach_scroll(wrap, widget, horizontal=False):
    """给 Treeview / Text 加细滚动条；horizontal=True 时横向条按需显示。"""
    wrap.rowconfigure(0, weight=1)
    wrap.columnconfigure(0, weight=1)
    sb = thin_sb(wrap, "vertical", widget.yview)
    widget.configure(yscrollcommand=sb.set)
    widget.grid(row=0, column=0, sticky="nsew")
    sb.grid(row=0, column=1, sticky="ns")
    if not horizontal:
        return sb
    hsb = thin_sb(wrap, "horizontal", widget.xview)

    def xcommand(first, last):
        hsb.set(first, last)
        try:
            full = float(first) <= 0.0 and float(last) >= 1.0
        except (TypeError, ValueError):
            full = True
        if full:
            hsb.grid_remove()
        else:
            hsb.grid()

    widget.configure(xscrollcommand=xcommand)
    widget._xscroll_sync = xcommand
    hsb.grid(row=1, column=0, sticky="we")
    hsb.grid_remove()
    widget.bind("<Configure>", lambda e: xcommand(*widget.xview()), add="+")
    widget.bind("<ButtonRelease-1>", lambda e: xcommand(*widget.xview()), add="+")
    return sb


class _StatusBar(ttk.Label):
    """状态栏：换 text 时自动把字色还给主题默认。"""

    def config(self, cnf=None, **kw):
        if "text" in kw and "foreground" not in kw:
            kw["foreground"] = ""
        return super(_StatusBar, self).config(cnf, **kw)

    configure = config


class TabHost(object):
    """极简页签宿主（配合自绘页签条）。"""

    def __init__(self, container):
        self.container = container
        self.pages = []
        self.texts = {}
        self.cur = None
        self.cb = None

    def add(self, page, text=""):
        self.pages.append(page)
        self.texts[str(page)] = text
        if self.cur is None:
            self.select(page)

    def bind(self, seq, fn):
        if seq == "<<NotebookTabChanged>>":
            self.cb = fn

    def select(self, page=None):
        if page is None:
            return str(self.cur) if self.cur is not None else ""
        if page not in self.pages:
            return ""
        if self.cur is not page:
            if self.cur is not None:
                self.cur.pack_forget()
            page.pack(fill="both", expand=True)
            self.cur = page
            if self.cb:
                self.cb(None)
        return str(page)

    def tab(self, page, opt="text"):
        return self.texts.get(str(page), "") if opt == "text" else ""


# ====================================================================== Noexes 协议

PORT = NOEXES_PORT
GECKO = 8192
CMD_STATUS, CMD_POKE8, CMD_POKE16, CMD_POKE32, CMD_POKE64 = 1, 2, 3, 4, 5
CMD_READ, CMD_WRITE, CMD_CONTINUE, CMD_PAUSE, CMD_ATTACH = 6, 7, 8, 9, 10
CMD_DETACH, CMD_QUERY, CMD_QUERY_MULTI, CMD_CURRENT_PID = 11, 12, 13, 14
CMD_ATTACHED_PID, CMD_PIDS, CMD_TITLEID, CMD_DISCONNECT = 15, 16, 17, 18
GAP_TYPES = (0x00, 0x10)
TYPE_RESERVED = 0x10
TYPE_CODE = 0x03
TYPE_RODATA = 0x04
TYPE_HEAP = 0x05


def _atomic(fn):
    """串行化一次完整的 Noexes 请求（一条连接是一问一答的串行状态机）。"""

    def wrap(self, *a, **kw):
        with self.lock:
            if self.broken and fn.__name__ not in ("close", "reconnect"):
                self.broken = False
                try:
                    self.reconnect()
                except (LinkError, OSError):
                    self.broken = True
            try:
                return fn(self, *a, **kw)
            except OSError:
                self.broken = True
                raise

    wrap.__name__ = fn.__name__
    wrap.__doc__ = fn.__doc__
    return wrap


# build-id note 的固定头（namesz=4、descsz=0x14、type=3、name="GNU\\0"）
BID_PAT = b"\x04\x00\x00\x00\x14\x00\x00\x00\x03\x00\x00\x00GNU\x00"


def scan_build_id(read, start, end, chunk, stop=None, retry_partial=False):
    """在 [start, end) 里找 GNU build-id note，返回 40 位十六进制；找不到返回 ""。"""
    keep = len(BID_PAT) + 20 - 1
    addr, tail = start, b""
    while addr < end:
        if stop and stop():
            return ""
        n = min(chunk, end - addr)
        data, err = read(addr, n)
        data = data or b""
        buf = tail + data
        i = buf.find(BID_PAT)
        while i >= 0:
            if i + len(BID_PAT) + 20 <= len(buf):
                bid = buf[i + len(BID_PAT):i + len(BID_PAT) + 20]
                if any(bid):
                    return bid.hex().upper()
            i = buf.find(BID_PAT, i + 1)
        if retry_partial and err:
            addr += len(data) if data else n
            tail = b""
            continue
        tail = buf[-keep:]
        addr += n
    return ""


class Region(object):
    __slots__ = ("addr", "size", "type", "perm")

    def __init__(self, addr, size, type_, perm):
        self.addr, self.size, self.type, self.perm = addr, size, type_, perm

    @property
    def end(self):
        return self.addr + self.size

    @property
    def readable(self):
        return bool(self.perm & 1)


class Nx(object):
    """Noexes 原生客户端（JNoExs 协议）。"""

    def __init__(self, host, port=PORT, timeout=20.0):
        try:
            self.sock = socket.create_connection((host, port), timeout=5.0)
        except OSError as e:
            raise LinkError("连不上 %s:%d（%s）。\n检查 Noexes 是否在跑、JNoExs 是否关掉"
                            "（只能占一条连接）" % (host, port, e))
        try:
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        self.sock.settimeout(timeout)
        self.host, self.port = host, port
        self.buf = bytearray()
        self.pos = 0
        self._pid = 0
        self.running = False
        self.diag = []
        self.lock = threading.RLock()
        self.broken = False
        self.tid = 0

    # ---- 基础收发
    @_atomic
    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    @_atomic
    def reconnect(self):
        self.close()
        self.sock = socket.create_connection((self.host, self.port), timeout=5.0)
        self.sock.settimeout(20.0)
        self.buf = bytearray()
        self.pos = 0
        if self._pid:
            rc = self.attach(self._pid)
            if rc:
                raise LinkError("重连后 ATTACH 失败：rc=0x%X" % rc)
            if self.running:
                self.resume()

    def _send(self, b):
        self.sock.sendall(b)

    def _fill(self, need):
        want = max(65536, need - (len(self.buf) - self.pos))
        while True:
            c = self.sock.recv(want)
            if not c:
                raise LinkError("服务端关闭了连接")
            self.buf += c
            if len(self.buf) - self.pos >= need:
                return
            want = 65536

    def _take(self, n):
        """压缩缓冲必须发生在取下标之前，否则返回的下标已经过期。"""
        if self.pos and (len(self.buf) - self.pos < n or self.pos > (1 << 20)):
            del self.buf[:self.pos]
            self.pos = 0
        if len(self.buf) < n:
            self._fill(n)
        s = self.pos
        self.pos += n
        return s

    def _bytes(self, n):
        s = self._take(n)
        return bytes(self.buf[s:s + n])

    def _u8(self):
        return self._bytes(1)[0]

    def _u32(self):
        return struct.unpack("<I", self._bytes(4))[0]

    def _u64(self):
        return struct.unpack("<Q", self._bytes(8))[0]

    @staticmethod
    def rc_text(rc):
        # libnx: MAKERESULT(module, desc) = (module << 9) | desc
        return "0x%08X（module=%d desc=%d）" % (rc, (rc >> 9) & 0x1FF, rc & 0x1FF)

    # ---- 状态 / 进程
    @_atomic
    def current_pid(self):
        self._send(bytes([CMD_CURRENT_PID]))
        pid = self._u64()
        rc = self._u32()
        return pid, rc

    @_atomic
    def titleid(self, pid):
        self._send(bytes([CMD_TITLEID]) + struct.pack("<Q", pid))
        tid = self._u64()
        rc = self._u32()
        return tid, rc

    @_atomic
    def attach(self, pid):
        self._send(bytes([CMD_ATTACH]) + struct.pack("<Q", pid))
        rc = self._u32()
        if rc == 0:
            self._pid = pid
        return rc

    @_atomic
    def attached_pid(self):
        self._send(bytes([CMD_ATTACHED_PID]))
        pid = self._u64()
        return pid, self._u32()

    @_atomic
    def detach(self):
        self._send(bytes([CMD_DETACH]))
        return self._u32()

    @_atomic
    def pause(self):
        self._send(bytes([CMD_PAUSE]))
        rc = self._u32()
        if rc == 0:
            self.running = False
        return rc

    @_atomic
    def resume(self):
        self._send(bytes([CMD_CONTINUE]))
        rc = self._u32()
        if rc == 0:
            self.running = True
        return rc

    # ---- 映射
    @_atomic
    def regions(self, addr=0, count=1024):
        self._send(bytes([CMD_QUERY_MULTI]) + struct.pack("<QI", addr, count))
        out = []
        pos = addr
        n = 0
        while n < count:
            a, sz, t, p, rc = struct.unpack("<QQIII", self._bytes(28))
            n += 1
            if rc:
                break
            if t == TYPE_RESERVED:
                if sz:
                    pos = a + sz
                break
            if sz == 0:
                continue
            if t not in GAP_TYPES:
                out.append(Region(a, sz, t, p))
            pos = a + sz
        self._u32()
        return out, pos

    @_atomic
    def all_regions(self, start=0, end=0x8000000000, limit=200000):
        out, pos = [], start
        while pos < end and len(out) < limit:
            got, nxt = self.regions(pos, 1024)
            if nxt <= pos:
                break
            out.extend(got)
            pos = nxt
        return out

    # ---- 读
    @staticmethod
    def _rle(pairs, n):
        out = bytearray()
        for i in range(0, len(pairs) - 1, 2):
            out += bytes((pairs[i],)) * pairs[i + 1]
        if len(out) != n:
            raise LinkError("RLE 长度不符：%d != %d" % (len(out), n))
        return bytes(out)

    @_atomic
    def read(self, addr, size, strict=False):
        """读 addr 起 size 字节 → (data, err)。

        必须串行（@_atomic）：一条 TCP 连接只有一份接收缓冲，锁值循环、日志
        定时读、BID 扫描、用户点「读取一次」都会同时进来；不发锁的话两个线程
        会拿到对方的应答，表现为「读 0x… 失败」/指针链莫名其妙断掉。

        每 8 KB 一块 [Result + flag + len (+ pos + RLE)]，收尾还有一个 Result；
        出错和正常结束两条路都必须把它吃掉，否则后面的字节流整体错位。
        """
        if not 0 <= addr < (1 << 64):
            raise LinkError("READ 地址越界：0x%X" % addr)
        self._send(bytes([CMD_READ]) + struct.pack("<QI", addr, size & 0xFFFFFFFF))
        rc = self._u32()
        if rc:
            self._u32()
            if strict:
                raise LinkError("READ 前置失败：rc=%s" % self.rc_text(rc), rc)
            return b"", rc
        out = bytearray()
        got = 0
        err = 0
        while got < size:
            rc = self._u32()
            if rc:
                self._u32()
                err = rc
                break
            flag = self._u8()
            ln = self._u32()
            if flag:
                pos = self._u32()
                data = self._rle(self._bytes(pos), ln)
            else:
                data = self._bytes(ln)
            out += data
            got += len(data)
        else:
            self._u32()
        return bytes(out), err

    @_atomic
    def build_id(self, start, end, chunk=0x100000, stop=None):
        return scan_build_id(self.read, start, end, chunk, stop, retry_partial=True)

    # ---- 写
    @_atomic
    def write(self, addr, data):
        data = bytes(data)
        n = len(data)
        self._send(bytes([CMD_WRITE]) + struct.pack("<QI", addr, n))
        rc = self._u32()
        if rc:
            self._u32()
            raise LinkError("WRITE 前置失败：rc=%s" % self.rc_text(rc), rc)
        for off in range(0, n, GECKO):
            self._send(data[off:off + GECKO])
        self._u32()

    # ---- 附加
    @_atomic
    def prepare(self, resume=True):
        self.diag = diag = []
        pid, rc = self.current_pid()
        diag.append("当前游戏 pid=0x%X" % pid)
        if not pid:
            raise LinkError("没有正在运行的游戏")
        self.tid = 0
        try:
            self.tid = self.titleid(pid)[0]
            diag.append("TID=%016X" % self.tid)
        except LinkError:
            diag.append("TID 读取失败")
        rc = self.attach(pid)
        diag.append("ATTACH 0x%X → %s" % (pid, "0" if not rc else self.rc_text(rc)))
        if rc:
            # 上一次会话没脱离时服务端还挂着旧 handle：先脱离再试一次
            try:
                held, _ = self.attached_pid()
            except (LinkError, OSError):
                held = 0
            diag.append("服务端当前附加 pid=0x%X" % held)
            if held:
                self.detach()
                rc = self.attach(pid)
                diag.append("先脱离 0x%X 再试 → %s"
                            % (held, "0" if not rc else self.rc_text(rc)))
        if rc:
            raise LinkError("ATTACH 失败\n" + "\n".join(diag))
        regs = self.all_regions()
        diag.append("枚举到 %d 段映射" % len(regs))
        cs = [r for r in regs if r.type == TYPE_CODE and r.perm == 5]
        if len(cs) == 1:
            self.main_addr = cs[0].addr
        elif cs:
            self.main_addr = cs[1].addr        # cs[0] 通常是 rtld
        else:
            self.main_addr = 0
        self.heap_addr = next((r.addr for r in regs if r.type == TYPE_HEAP), 0)
        if resume:
            rc = self.resume()
            diag.append("CONTINUE → %s" % ("0" if not rc else self.rc_text(rc)))
        return pid, regs


# ====================================================================== 后端 1：Noexes

class Noexes(object):
    kind = "noexes"
    name = "Noexes（实机）"
    is_emu = False

    def __init__(self, host, port=NOEXES_PORT):
        self.raw = Nx(host, port)
        self.main_addr = 0
        self.heap_addr = 0
        self.alias_addr = 0
        self.tid = 0
        self.bid = ""
        self.pid = 0
        self.regions = []
        self.diag = []

    def prepare(self, note=None):
        pid, regs = self.raw.prepare(resume=True)
        self.pid = pid
        self.regions = regs
        self.main_addr = getattr(self.raw, "main_addr", 0) or 0
        self.heap_addr = getattr(self.raw, "heap_addr", 0) or 0
        self.tid = getattr(self.raw, "tid", 0) or 0
        self.diag = list(getattr(self.raw, "diag", []))
        return pid, regs

    def read(self, addr, size):
        data, err = self.raw.read(addr, size)
        if err or len(data) < size:
            raise LinkError("读 0x%X 失败%s"
                            % (addr, "：" + Nx.rc_text(err) if err else "：数据不全"))
        return data

    def write(self, addr, data):
        self.raw.write(addr, data)

    def build_bid(self):
        """取 main 模块的 build-id（16 位十六进制）。

        实机一次 READ 有固定往返开销，全扫十几 MB 要好几秒；build-id note 通常
        贴在 .rodata 末尾，所以先读每段最后 0x200 字节，找不到再按 128 KB 小范围扫。
        """
        main = self.main_addr
        if not main:
            return ""
        regs = sorted([r for r in self.regions
                       if r.readable and r.addr >= main], key=lambda x: x.addr)
        if not regs:
            return ""
        # main 模块的连续一片：遇到大空洞就停
        run, end = [], main
        for r in regs:
            if r.addr > end + 0x10000:
                break
            run.append(r)
            end = max(end, r.end)
        # 1) 先看各段末尾 0x200
        for r in reversed(run):
            if r.size < 0x200:
                continue
            try:
                tail = self.read(r.end - 0x200, 0x200)
            except (LinkError, OSError):
                continue
            bid = bid_from_note(tail)
            if bid:
                return bid
        # 2) 只读段小范围扫（总量最多 4 MB）
        budget = 0x400000
        for r in [x for x in run if not (x.perm & 4)]:
            if budget <= 0:
                break
            start = r.addr
            end = min(r.end, start + budget)
            while start < end and budget > 0:
                n = min(0x20000, end - start)
                try:
                    data = self.read(start, n)
                except (LinkError, OSError):
                    break
                bid = bid_from_note(data)
                if bid:
                    return bid
                start += n
                budget -= n
        return ""

    def close(self):
        """断开：先放行、再 detach、最后关 socket。

        raw.broken 每次都清掉：_atomic 看到 broken 会在下一条命令前自动 reconnect，
        关窗时再重连一次只会卡住，还可能把设备重新附加。
        """
        def safe(fn):
            try:
                self.raw.broken = False
                fn()
            except Exception:               # noqa: BLE001
                pass

        if getattr(self.raw, "running", False):
            safe(self.raw.resume)          # 别把游戏停在暂停状态
        safe(self.raw.detach)
        safe(self.raw.close)


# ====================================================================== 后端 2：sys-botbase

class Botbase(object):
    kind = "botbase"
    name = "sys-botbase（实机）"
    is_emu = False
    HEXRE = re.compile(r"^[0-9A-Fa-f]+$")

    def __init__(self, host, port=BOTBASE_PORT, timeout=6.0):
        try:
            self.sock = socket.create_connection((host, port), timeout=5.0)
        except OSError as e:
            raise LinkError("连不上 %s:%d（%s）。\n确认 sys-botbase 已安装并在跑"
                            % (host, port, e))
        try:
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        self.sock.settimeout(timeout)
        self.host, self.port = host, port
        self.lock = threading.RLock()
        self.main_addr = 0
        self.heap_addr = 0
        self.alias_addr = 0
        self.tid = 0
        self.bid = ""
        self.regions = []
        self.diag = []

    # ---- 一行命令一问一答
    def _drain_idle(self, wait=0.0):
        """把「上一条命令可能留下的应答」清掉。

        pokeAbsolute 按没回包处理（和老客户端一致），但有些版本会回一句 SUCCESS，
        留下的字节会让下一次 peek 的返回值里混进 SUCCESS 里的 C/E（它们也是
        十六进制字符）。发之前先读一下；wait > 0 时先等一小会儿再读。
        """
        try:
            old = self.sock.gettimeout()
        except OSError:
            return
        try:
            if wait:
                self.sock.settimeout(wait)
                try:
                    self.sock.recv(65536)
                except OSError:
                    pass
            self.sock.settimeout(0)          # 非阻塞：有多少吃多少
            try:
                while True:
                    if not self.sock.recv(65536):
                        break
            except OSError:
                pass
        finally:
            try:
                self.sock.settimeout(old)
            except OSError:
                pass

    def _recv(self, nchars=None, timeout=4.0):
        """收一条应答：nchars 给了就收到够长（peek 的十六进制），否则收到换行/静默。

        取「最后一行」的十六进制字符：万一前面残留了一句 SUCCESS，
        也不会把它的 C/E 拼进本次数值里。
        """
        end = time.time() + timeout
        buf = b""
        old = self.sock.gettimeout()
        try:
            self.sock.settimeout(0.25)
            while time.time() < end:
                try:
                    c = self.sock.recv(65536)
                except socket.timeout:
                    if buf:
                        break
                    continue
                if not c:
                    break
                buf += c
                if nchars is not None:
                    text = _last_hex_line(buf.decode(errors="ignore"))
                    if len(text) >= nchars:
                        break
                elif buf.endswith(b"\n") or buf.endswith(b"\r"):
                    break
        finally:
            try:
                self.sock.settimeout(old)
            except OSError:
                pass
        return buf.decode(errors="ignore").strip()

    def _cmd(self, text, expect=True, nchars=None):
        with self.lock:
            self._drain_idle()
            try:
                self.sock.sendall((text + "\r\n").encode())
            except OSError as e:
                raise LinkError("%s 发送失败：%s" % (text.split()[0], e))
            if not expect:
                self._drain_idle(0.03)       # 万一回了 SUCCESS：读掉，不给下一条留垃圾
                return "SUCCESS"
            r = self._recv(nchars=nchars)
            if r.upper().startswith("ERROR"):
                raise LinkError("%s 返回：%s" % (text.split()[0], r))
            return r

    def _hex_number(self, cmd):
        r = self._cmd(cmd)
        for tok in reversed(re.split(r"\s+", r.strip())):
            t = tok.replace("0x", "").replace("0X", "")
            if t and self.HEXRE.match(t):
                return int(t, 16)
        raise LinkError("%s 返回异常：%r" % (cmd, r))

    def _hex_text(self, cmd):
        r = self._cmd(cmd)
        t = "".join(ch for ch in r if ch in "0123456789abcdefABCDEF")
        return t or "-"

    def prepare(self, note=None):
        self.main_addr = self._hex_number("getMainNsoBase")
        try:
            self.heap_addr = self._hex_number("getHeapBase")
        except LinkError:
            self.heap_addr = 0
        try:
            self.tid = self._hex_number("getTitleID")
        except LinkError:
            self.tid = 0
        try:
            self.bid = self._hex_text("getBuildID")
        except LinkError:
            self.bid = ""
        self.diag = ["main=0x%X" % self.main_addr, "heap=0x%X" % self.heap_addr]
        if not self.main_addr:
            raise LinkError("getMainNsoBase 返回 0：游戏还没运行？")
        return 0, []

    # ---- 内存
    def read(self, addr, size):
        r = self._cmd("peekAbsolute 0x%X %d" % (addr, size), nchars=size * 2)
        t = _last_hex_line(r)
        if len(t) < size * 2:
            raise LinkError("读 0x%X 失败：%r" % (addr, r[:60]))
        return bytes.fromhex(t[:size * 2])       # 服务端给的就是内存顺序

    def write(self, addr, data):
        data = bytes(data)
        r = self._cmd("pokeAbsolute 0x%X 0x%s" % (addr, data.hex()), expect=False)
        if r != "SUCCESS":
            raise LinkError("写 0x%X 失败：%r" % (addr, r))

    def build_bid(self):
        return self.bid if self.bid and self.bid != "-" else ""

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


# ====================================================================== 后端 3：GDB Stub（模拟器）

GDB_HEX_RE = re.compile(r"^[0-9A-Fa-f]*$")
GDB_RANGE_RE = re.compile(r"(?:0x)?([0-9A-Fa-f]+)\s*-\s*(?:0x)?([0-9A-Fa-f]+)\s+(\S+)(.*)")


class GdbEmu(object):
    """eden / yuzu 系模拟器的 GDB Remote Serial Protocol 客户端。

    映射来自 monitor 扩展 `qRcmd,mappings`：
        0x0084a96000 - 0x0085bccfff r-x Code ----- [0, 0]
    """

    GDB_PORT = GDB_PORT
    PACKET = 0x4000          # qSupported 报的 PacketSize=4000（16 KB）
    MAIN_MIN = 0x10000       # 小于 64 KB 的可执行段是 rtld，不算主程序

    kind = "emu"
    name = "模拟器 GDB"
    is_emu = True

    def __init__(self, host=GDB_HOST, port=GDB_PORT, timeout=8.0):
        self.host, self.port = host, port
        self.timeout = timeout
        self.lock = threading.RLock()
        self.buf = b""
        self.maps = []           # [(start, end, perm, name)]
        self.main_addr = 0
        self.heap_addr = 0
        self.heap_end = 0
        self.alias_addr = 0
        self.alias_end = 0
        self.tid = 0
        self.pid = 0
        self.bid = ""
        self.regions = []
        self.diag = []
        self.running = True
        try:
            self.sock = socket.create_connection((host, port), timeout=timeout)
        except OSError as e:
            raise LinkError(
                "连不上模拟器 %s:%d（%s）\n\n"
                "1. 确认模拟器已经在运行游戏；\n"
                "2. 确认设置里勾上了 Enable GDB Stub；\n"
                "3. 如果模拟器开着、端口却拒绝连接，说明它的 GDB stub 已经退出，"
                "去设置里把 GDB Stub 关掉再勾上。" % (host, port, e))
        self.sock.settimeout(timeout)
        for cmd, t in (("qSupported:multiprocess+;swbreak+;hwbreak+", 4), ("?", 3)):
            try:
                self.command(cmd, timeout=t)
            except LinkError:
                pass

    # ---------- RSP
    def _send(self, payload):
        data = payload.encode()
        self.sock.sendall(b"$" + data + b"#%02x" % (sum(data) & 0xFF))

    def _fill(self):
        chunk = self.sock.recv(65536)
        if not chunk:
            raise LinkError("模拟器关闭了 GDB 连接")
        self.buf += chunk

    def _read_packet(self):
        while True:
            while self.buf[:1] in (b"+", b"-"):
                if self.buf[:1] == b"-":
                    raise LinkError("GDB 收到 NAK")
                self.buf = self.buf[1:]
            if b"$" not in self.buf:
                self._fill()
                continue
            start = self.buf.index(b"$")
            end = self.buf.find(b"#", start)
            if end < 0 or len(self.buf) < end + 3:
                self._fill()
                continue
            payload = self.buf[start + 1:end]
            self.buf = self.buf[end + 3:]
            try:
                self.sock.sendall(b"+")
            except OSError:
                pass
            return payload.decode("ascii", "replace")

    def command(self, payload, timeout=None):
        with self.lock:
            if not self.sock:
                raise LinkError("GDB 尚未连接")
            old = self.sock.gettimeout()
            try:
                if timeout is not None:
                    self.sock.settimeout(timeout)
                self._send(payload)
                return self._read_packet()
            except OSError as e:
                raise LinkError("%s 失败：%s" % (payload.split(",")[0], e))
            finally:
                try:
                    self.sock.settimeout(old)
                except OSError:
                    pass

    def monitor(self, text, timeout=8):
        """qRcmd：eden 回的是十六进制编码的文本。"""
        try:
            r = self.command("qRcmd," + text.encode().hex(), timeout=timeout)
        except LinkError:
            return ""
        if r and len(r) % 2 == 0 and GDB_HEX_RE.match(r):
            try:
                return bytes.fromhex(r).decode("utf-8", "replace")
            except ValueError:
                pass
        return r if r not in ("OK", "") else ""

    def _continue(self):
        """放行：运行中不会有回包，所以只发不等（顺手把 ack 吃掉）。"""
        with self.lock:
            try:
                self._send("c")
                self.sock.settimeout(0.15)
                try:
                    self.sock.recv(64)
                except OSError:
                    pass
                self.sock.settimeout(self.timeout)
            except OSError:
                pass
        self.running = True

    def _ensure_running(self):
        if getattr(self, "running", True) is False:
            return
        self._continue()

    # ---------- 地址换算
    def _xlate(self, addr):
        """逻辑堆地址 → alias 窗口（仅在直读失败时当备用地址用）。"""
        h0, h1 = self.heap_addr or 0, self.heap_end or 0
        a0 = self.alias_addr or 0
        if h0 and h1 > h0 and h0 <= addr < h1:
            if a0:
                return addr - (h0 - a0)
            # info 里没有 Alias 行：eden 的 alias 窗口就在逻辑堆下面 4 GB
            return addr - 0x100000000
        return addr

    # ---------- 内存（和 switch_memlink_demo 的 GdbLink 一样：GDB 包直读）
    def _read_at(self, addr, size, chunk=0x1000):
        out = bytearray()
        while len(out) < size:
            n = min(chunk, size - len(out))
            r = self.command("m%x,%x" % (addr + len(out), n))
            if not r or not GDB_HEX_RE.match(r) or len(r) % 2:
                raise LinkError("读 0x%X 失败（回包 %r）" % (addr + len(out), r[:24]))
            try:
                out += bytes.fromhex(r)
            except ValueError:
                raise LinkError("读 0x%X 失败：回包不是十六进制" % (addr + len(out)))
        return bytes(out)

    def read(self, addr, size):
        """先按给的地址读；失败且是逻辑堆地址时，再换 alias 试一次。"""
        try:
            return self._read_at(addr, size)
        except LinkError:
            alt = self._xlate(addr)
            if alt == addr:
                raise
            return self._read_at(alt, size)

    def _write_at(self, addr, data, chunk=0x400):
        data = bytes(data)
        done = 0
        while done < len(data):
            part = data[done:done + chunk]
            r = self.command("M%x,%x:%s" % (addr + done, len(part),
                                           part.hex().upper()))
            if r != "OK":
                raise LinkError("写 0x%X 失败：%r" % (addr + done, r[:40]))
            done += len(part)

    def write(self, addr, data):
        try:
            self._write_at(addr, data)
        except LinkError:
            alt = self._xlate(addr)
            if alt == addr:
                raise
            self._write_at(alt, data)

    # ---------- 映射
    def mappings(self):
        text = self.monitor("mappings") or ""
        self.maps = []
        for line in text.splitlines():
            m = GDB_RANGE_RE.search(line)
            if m:
                # eden 给的是闭区间，存成右开区间
                name = m.group(4).strip().split()[0] if m.group(4).strip() else "-"
                self.maps.append((int(m.group(1), 16), int(m.group(2), 16) + 1,
                                  m.group(3), name))
        return self.maps

    @staticmethod
    def _type_of(name):
        n = (name or "").strip().lower()
        if n in ("code", "r-x", "text"):
            return TYPE_CODE
        if n in ("codedata", "rodata", "code data"):
            return TYPE_RODATA
        if "heap" in n or n in ("normal", "rw", "data"):
            return TYPE_HEAP
        if "thread" in n:
            return 0x0C
        if "stack" in n:
            return 0x13
        if "code" in n:
            return TYPE_RODATA
        return 0x06

    def all_regions(self, refresh=False):
        regs = []
        for a, b, perm, name in (self.mappings() if refresh
                                 else (self.maps or self.mappings())):
            if perm == "Free" or "r" not in perm.lower() or b <= a:
                continue
            p = (1 if "r" in perm else 0) | (2 if "w" in perm else 0) | \
                (4 if "x" in perm else 0)
            regs.append(Region(a, b - a, self._type_of(name), p))
        regs.sort(key=lambda r: r.addr)
        self.regions = regs
        return regs

    def _info(self):
        text = self.monitor("info") or ""
        m = re.search(r"Program Id:\s*(?:0x)?([0-9A-Fa-f]+)", text)
        if m:
            self.tid = int(m.group(1), 16)
        m = re.search(r"Process:\s*(?:0x)?([0-9A-Fa-f]+)", text)
        if m:
            self.pid = int(m.group(1), 16)
        m = re.search(r"Alias:\s*(?:0x)?([0-9A-Fa-f]+)\s*-\s*(?:0x)?([0-9A-Fa-f]+)", text)
        if m:
            self.alias_addr = int(m.group(1), 16)
            self.alias_end = int(m.group(2), 16) + 1
        m = re.search(r"Heap:\s*(?:0x)?([0-9A-Fa-f]+)\s*-\s*(?:0x)?([0-9A-Fa-f]+)", text)
        if m:
            self.heap_addr = int(m.group(1), 16)
            self.heap_end = int(m.group(2), 16)
        elif not self.heap_addr:
            m = re.search(r"Heap:\s*(?:0x)?([0-9A-Fa-f]+)", text)
            if m:
                self.heap_addr = int(m.group(1), 16)
        return text

    def libraries(self):
        out, off = [], 0
        for _ in range(16):
            try:
                r = self.command("qXfer:libraries:read::%x,%x" % (off, 0x2000))
            except LinkError:
                break
            if not r:
                break
            tag, data = r[0], r[1:]
            out.append(data)
            off += len(data)
            if tag == "l":
                break
        mods = []
        for m in re.finditer(r"<library\b[^>]*>", "".join(out)):
            tag = m.group(0)
            name = re.search(r'name="([^"]*)"', tag)
            addr = re.search(r'addr="(0x[0-9A-Fa-f]+)"', tag)
            if name and addr:
                mods.append((name.group(1), int(addr.group(1), 16)))
        return mods

    def _pick_main(self):
        """主模块：先看模块表；否则取地址最低且 ≥64 KB 的可执行段（跳过 rtld）。"""
        try:
            for name, base in self.libraries():
                if "main" in (name or "").lower():
                    return base, name
        except (LinkError, OSError):
            pass
        code = [r for r in self.mappings()
                if r[2] != "Free" and "x" in r[2] and r[1] - r[0] >= self.MAIN_MIN]
        if not code:
            return None
        start, stop, _perm, name = min(code, key=lambda r: r[0])
        return start, "%s %.1f MB" % (name, (stop - start) / 1048576.0)

    def wait_main(self, note=None, timeout=90.0, interval=1.0):
        end = time.time() + timeout
        last = "还没看到可执行段"
        while time.time() < end:
            try:
                pick = self._pick_main()
                if pick:
                    start, info = pick
                    self.read(start, 4)
                    self.main_addr = start
                    if note:
                        note("主模块已就位：0x%X（%s）" % (start, info))
                    return start
                if note:
                    note("等待游戏加载…（%s）" % last)
            except LinkError as e:
                last = short_err(e)
            time.sleep(interval)
        raise LinkError("等游戏加载超时（%d 秒，%s）" % (timeout, last))

    # ---------- 准备
    def prepare(self, note=None):
        self.diag = []
        # 和 switch_memlink_demo 的 GdbLink 一样：连上先放行。stub 连上时目标是停着的，
        # 不放行的话，还没加载完的游戏永远不会继续加载（等 main 会超时）。
        self._continue()
        self.wait_main(note=note)
        self.diag.append("主模块 0x%X" % self.main_addr)
        self._info()
        regs = self.all_regions(refresh=True)
        self.diag.append("TID %s  heap=0x%X-0x%X  alias=0x%X"
                         % ("%016X" % self.tid if self.tid else "-",
                            self.heap_addr, self.heap_end, self.alias_addr))
        self.diag.append("枚举到 %d 段映射" % len(regs))
        self._ensure_running()      # monitor 命令可能又把 CPU 挂住：最后再放行一次
        return self.pid, regs

    def build_bid(self):
        """main 后面只读段末尾的 GNU build-id note（试前几段，避免拖时间）。"""
        if not self.main_addr:
            return ""
        maps = self.maps or self.mappings()
        tried = 0
        for start, end, perms, _name in sorted(maps, key=lambda r: r[0]):
            if start <= self.main_addr or "r" not in perms.lower() \
                    or "x" in perms.lower():
                continue
            tried += 1
            if tried > 4:
                break
            if end - start < 0x200:
                continue
            try:
                tail = self.read(end - 0x200, 0x200)
            except LinkError:
                continue
            bid = bid_from_note(tail)
            if bid:
                return bid
        return ""

    def pause(self):
        with self.lock:
            try:
                self.sock.sendall(b"\x03")
                old = self.sock.gettimeout()
                self.sock.settimeout(0.4)
                end = time.time() + 1.5
                while time.time() < end:
                    try:
                        r = self._read_packet()
                    except (OSError, LinkError):
                        break
                    if r[:1] in ("T", "S", "W", "X", "N"):
                        break
                try:
                    self.sock.settimeout(old)
                except OSError:
                    pass
            except OSError:
                pass
        self.running = False
        return 0

    def resume(self):
        self._continue()
        return 0

    def close(self):
        """先放行再 detach：目标还停着就 detach，eden 的 stub 线程会退出。"""
        try:
            self._continue()
        except (LinkError, OSError):
            pass
        try:
            self.command("D", timeout=1.0)
        except (LinkError, OSError):
            pass
        try:
            self.sock.close()
        except OSError:
            pass


def heap_base_of(n):
    """heap+ 的基址：模拟器用 alias 起点，实机用堆头。"""
    if not n:
        return 0
    return getattr(n, "alias_addr", 0) or getattr(n, "heap_addr", 0) or 0


# ====================================================================== 指针表达式

class PtrExpr(object):
    """解析 [[main+041F8688]+49A0]+31CEC 这种多级指针表达式。

    规则（与 CE / JNoExs 一致）：
      main / heap      模块基址
      041F8688         没有 0x 也当十六进制
      [X]              在 X 处读 8 字节当作下一级地址
      + / -            偏移
    """

    def __init__(self, text, read64, symbols, trace=None, syntax_only=False):
        self.t = "".join(str(text).split())
        self.i = 0
        self.read64 = read64
        self.symbols = symbols
        self.depth = 0
        self.syntax_only = syntax_only
        self.trace = trace if isinstance(trace, list) else None

    def parse(self):
        if not self.t:
            raise LinkError("指针表达式是空的")
        v = self.value()
        if self.i < len(self.t):
            raise LinkError("格式有误，请检查：有多余的内容 %r"
                            % self.t[self.i:])
        return v

    def value(self):
        v = self.term()
        while self.i < len(self.t) and self.t[self.i] in "+-":
            op = self.t[self.i]
            self.i += 1
            n = self.atom()
            v = v + n if op == "+" else v - n
        return v

    def term(self):
        if self.i >= len(self.t):
            raise LinkError("表达式不完整")
        if self.t[self.i] == "[":
            self.i += 1
            inner = self.value()
            if self.i >= len(self.t) or self.t[self.i] != "]":
                raise LinkError("缺少 ]")
            self.i += 1
            if not inner:
                raise LinkError("指针为空（0）")
            self.depth += 1
            if self.syntax_only:
                v = 0x1000          # 只验证语法，不读内存
            else:
                v = self.read64(inner)
                if not v:
                    raise LinkError("第 %d 级指针读到 0（地址 0x%X）"
                                    % (self.depth, inner))
                if self.trace is not None:
                    self.trace.append("  [%d] 0x%X 处的指针 = 0x%X"
                                      % (self.depth, inner, v))
            return v
        return self.atom()

    def atom(self):
        start = self.i
        while self.i < len(self.t) and (self.t[self.i].isalnum() or
                                        self.t[self.i] in "_."):
            self.i += 1
        tok = self.t[start:self.i]
        if not tok:
            raise LinkError("缺少数值")
        low = tok.lower()
        if low in self.symbols:
            return self.symbols[low]
        try:
            return int(tok, 16)
        except ValueError:
            raise LinkError("不认识的符号：%s（只支持 main / heap 和十六进制数）" % tok)


def validate_project_expr(text):
    """只校验指针表达式语法，不读内存。返回错误文本，空串表示没问题。"""
    depth = 0
    for ch in text:
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth < 0:
                return "格式有误，请检查：括号不匹配（多了一个 ]）"
    if depth:
        return "格式有误，请检查：括号不匹配（缺少 %d 个 ]）" % depth
    try:
        PtrExpr(text, lambda _addr: 0x1000,
                {"main": 0x1000, "heap": 0x2000},
                syntax_only=True).parse()
    except LinkError as e:
        return short_err(e)
    return ""


# ====================================================================== 界面

def _install_styles(root):
    """和 NxSearch 一致：输入框/下拉框/表格聚焦变主色淡调，表格选中用主色。"""
    st = ttk.Style(root)
    theme_now = st.theme_use()
    try:
        st.theme_use("clam")
        st.theme_use(theme_now)
    except tk.TclError:
        pass
    try:
        st.element_create("NxCb.field", "from", "clam")
        st.element_create("NxCb.downarrow", "from", "clam")
        st.layout("TCombobox", [
            ("NxCb.downarrow", {"side": "right", "sticky": "ns"}),
            ("NxCb.field", {"sticky": "nswe", "children": [
                ("Combobox.padding", {"sticky": "nswe", "children": [
                    ("Combobox.textarea", {"sticky": "nswe"})]})]})])
    except tk.TclError:
        pass
    st.configure("TCombobox", padding=(3, 1), fieldbackground="#ffffff",
                 foreground="#2b3440", background="#ffffff", arrowcolor="#2b3440",
                 bordercolor=EDGE_LINE, lightcolor=EDGE_LINE, darkcolor=EDGE_LINE)
    st.map("TCombobox",
           bordercolor=[("focus", BRAND_LIGHT)],
           lightcolor=[("focus", BRAND_LIGHT)],
           darkcolor=[("focus", BRAND_LIGHT)],
           fieldbackground=[("disabled", "#f2f3f5")],
           background=[("disabled", "#f2f3f5")],
           foreground=[("disabled", "#9aa3ad")],
           arrowcolor=[("disabled", "#b8bfc6")])
    try:
        st.element_create("Nx.field", "from", "clam")
        st.layout("TEntry", [
            ("Nx.field", {"sticky": "nswe", "border": "1", "children": [
                ("Entry.padding", {"sticky": "nswe", "children": [
                    ("Entry.textarea", {"sticky": "nswe"})]})]})])
    except tk.TclError:
        pass
    st.configure("TEntry", padding=(3, 1), fieldbackground="#ffffff",
                 foreground="#2b3440", insertcolor="#2b3440",
                 bordercolor=EDGE_LINE, lightcolor=EDGE_LINE, darkcolor=EDGE_LINE)
    st.map("TEntry",
           bordercolor=[("focus", BRAND_LIGHT)],
           lightcolor=[("focus", BRAND_LIGHT)],
           darkcolor=[("focus", BRAND_LIGHT)],
           fieldbackground=[("disabled", "#f2f3f5"), ("readonly", "#f7f8fa")],
           foreground=[("disabled", "#9aa3ad")])
    global CELL_BTN_W, CELL_BTN_H
    try:
        probe = tk.Button(root, text="解锁", font=UI_FONT, padx=2, pady=0,
                          bd=1, relief="raised")
        probe.update_idletasks()
        CELL_BTN_W = max(30, int(probe.winfo_reqwidth()))
        CELL_BTN_H = max(18, int(probe.winfo_reqheight()))
        probe.destroy()
    except tk.TclError:
        pass
    row_h = max(24, CELL_BTN_H + 2)
    for name in ("Grid.Treeview", "Treeview"):
        st.configure(name, rowheight=row_h, background="#ffffff",
                     fieldbackground="#ffffff")
    try:
        st.element_create("NxTv.field", "from", "clam")
        st.layout("Treeview", [
            ("NxTv.field", {"sticky": "nswe", "border": "1", "children": [
                ("Treeview.padding", {"sticky": "nswe", "children": [
                    ("Treeview.treearea", {"sticky": "nswe"})]})]})])
    except tk.TclError:
        pass
    for name in ("Treeview", "Grid.Treeview"):
        st.configure(name, bordercolor=EDGE_LINE, lightcolor=EDGE_LINE,
                     darkcolor=EDGE_LINE)
        st.map(name, background=[("selected", BRAND)],
               foreground=[("selected", "#ffffff")],
               bordercolor=[("focus", BRAND_LIGHT)],
               lightcolor=[("focus", BRAND_LIGHT)],
               darkcolor=[("focus", BRAND_LIGHT)])
    st.configure("Grid.Treeview", rowheight=row_h, borderwidth=1, relief="solid")


class DataColumnDialog(object):
    """设置项目的「映射数据」：纯文本，每行一个「值: 描述」。

    项目映射时可以引用「数据管理」里的命名数据列；
    值里带空格的按字节数组处理。
    """

    def __init__(self, app, rows=None, size=4, hexmode=True, parent=None,
                 show_text=True, infer=False, show_text_option=True,
                 allow_ref=True, data_ref=""):
        self.app = app
        self.parent = parent or app.root
        self.size = size
        self.hexmode = hexmode
        self.infer = infer
        self.allow_ref = bool(allow_ref)
        self.data_ref = ""
        self.result = None
        self.win = tk.Toplevel(self.parent)
        self.win.title("映射数据列")
        self.win.transient(self.parent)
        self.win.resizable(True, True)
        self.win.minsize(440, 380)

        f = ttk.Frame(self.win, padding=(14, 12, 14, 10))
        f.pack(fill="both", expand=True)
        f.columnconfigure(0, weight=1)
        top = 1 if self.allow_ref else 0
        f.rowconfigure(top + 1, weight=1)

        if self.allow_ref:
            refrow = ttk.Frame(f)
            refrow.grid(row=0, column=0, sticky="we", pady=(0, 6))
            ttk.Label(refrow, text="数据管理").pack(side="left")
            self.var_ref = tk.StringVar()
            self.cb_ref = ttk.Combobox(refrow, textvariable=self.var_ref,
                                       values=self._ref_values(), width=18)
            self.cb_ref.pack(side="left", padx=(6, 4))
            self.cb_ref.bind("<<ComboboxSelected>>",
                             lambda e: self._ref_changed())
            self.cb_ref.bind("<Return>",
                             lambda e: (self._ref_changed(), "break")[1])
            self.cb_ref.bind("<FocusOut>", lambda e: self._ref_changed())
            ttk.Button(refrow, text="数据管理…",
                       command=self._open_datasets).pack(side="left")
            ttk.Button(refrow, text="清除引用",
                       command=self._clear_ref).pack(side="left", padx=(4, 0))
            ref = str(data_ref or "").strip()
            if ref.startswith("(") and ref.endswith(")"):
                ref = ref[1:-1].strip()
            self.data_ref = ref
            if ref:
                self.var_ref.set("(%s)" % ref)

        self.fmt = ttk.Label(f, text="格式 数值:描述", foreground="#6b7684")
        self.fmt.grid(row=top, column=0, sticky="w")

        wrap = ttk.Frame(f)
        wrap.grid(row=top + 1, column=0, sticky="nsew", pady=(6, 0))
        wrap.rowconfigure(0, weight=1)
        wrap.columnconfigure(0, weight=1)
        self.e_text = tk.Text(wrap, height=10, width=46, font=UI_FONT,
                              wrap="none", borderwidth=0, relief="flat",
                              undo=True, highlightthickness=1,
                              highlightbackground=EDGE_LINE,
                              highlightcolor=BRAND_LIGHT, padx=6, pady=4)
        vsb = thin_sb(wrap, "vertical", self.e_text.yview)
        hsb = thin_sb(wrap, "horizontal", self.e_text.xview)
        self.e_text.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self.e_text.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="we")
        self.e_text.bind("<KeyRelease>", lambda e: self._msg(""), add="+")

        self.msg = ttk.Label(f, text="", foreground="#cf222e")
        self.msg.grid(row=top + 2, column=0, sticky="w", pady=(4, 0))
        self.msg.grid_remove()

        self.var_text = tk.BooleanVar(value=bool(show_text))
        if show_text_option:
            self.cb_text = ttk.Checkbutton(f, text="显示描述部分",
                                           variable=self.var_text)
            self.cb_text.grid(row=top + 3, column=0, sticky="w",
                              pady=(6, 0))
            Tip(self.cb_text, "勾上：当前值显示映射数据里对应的描述；"
                              "不勾显示 HEX / 十进制数值")

        tools = ttk.Frame(f)
        tools.grid(row=top + 4, column=0, sticky="we", pady=(8, 0))
        self.btn_clear = ttk.Button(tools, text="清空", width=6,
                                    command=self._clear)
        self.btn_clear.pack(side="left")
        ttk.Button(tools, text="取消", width=8,
                   command=self._cancel).pack(side="right")
        ttk.Button(tools, text="确定", width=8,
                   command=self._ok).pack(side="right", padx=(0, 8))

        src = rows
        if self.allow_ref and self.data_ref:
            if self.data_ref in self.app.datasets:
                src = self.app.datasets[self.data_ref]
            else:
                self._msg("× 数据管理里没有「%s」" % self.data_ref)
        text = self._rows_text(src)
        if text:
            self.e_text.insert("1.0", text)
        if self.allow_ref and self.data_ref in self.app.datasets:
            self._set_ref_view(self.data_ref)

        self.win.bind("<Escape>", lambda e: self._cancel())
        self.win.protocol("WM_DELETE_WINDOW", self._cancel)
        self.win.update_idletasks()
        if self.allow_ref and self.data_ref in self.app.datasets:
            self.cb_ref.focus_set()
        else:
            self.e_text.focus_set()

    @staticmethod
    def _rows_text(rows):
        lines = []
        for r in (rows or []):
            if not isinstance(r, dict):
                continue
            v = str(r.get("value") or "").strip()
            if not v:
                continue
            label = str(r.get("label") or "").strip()
            lines.append(v if not label or label == v
                         else "%s: %s" % (v, label))
        return "\n".join(lines)

    def _ref_values(self):
        return ["(%s)" % n for n in sorted(self.app.datasets)]

    def _normalize_ref(self):
        s = self.var_ref.get().strip()
        if s.startswith("(") and s.endswith(")"):
            s = s[1:-1].strip()
        return s

    def _set_text(self, text):
        self.e_text.config(state="normal")
        self.e_text.delete("1.0", "end")
        if text:
            self.e_text.insert("1.0", text)

    def _set_ref_view(self, ref):
        opts = self.app.datasets.get(ref) or []
        self.data_ref = ref
        self.var_ref.set("(%s)" % ref)
        self._set_text(self._rows_text(opts))
        self.e_text.config(state="disabled")
        self.btn_clear.state(["disabled"])
        self.fmt.config(text="引用：%s（%d 条）" % (ref, len(opts)))
        self._msg("")

    def _detach_ref(self):
        self.data_ref = ""
        self.e_text.config(state="normal")
        self.btn_clear.state(["!disabled"])
        self.fmt.config(text="格式 数值:描述")
        self._msg("")

    def _ref_changed(self, force=False):
        if not self.allow_ref:
            return
        ref = self._normalize_ref()
        if not ref:
            self._detach_ref()
            return
        if ref not in self.app.datasets:
            self._msg("× 数据管理里没有「%s」" % ref)
            return
        if not force and ref == self.data_ref:
            return
        self._set_ref_view(ref)

    def _clear_ref(self):
        self.var_ref.set("")
        self._detach_ref()
        self.e_text.focus_set()

    def _open_datasets(self):
        DataSetDialog(self.app).show()
        self.cb_ref.configure(values=self._ref_values())
        self._ref_changed(force=True)
        try:
            self.win.grab_set()
        except tk.TclError:
            pass

    def _msg(self, text):
        self.msg.config(text=text)
        if text:
            self.msg.grid()
        else:
            self.msg.grid_remove()

    def _clear(self):
        if str(self.e_text.cget("state")) == "disabled":
            return
        self.e_text.delete("1.0", "end")
        self._msg("")
        self.e_text.focus_set()

    def _ok(self):
        if self.allow_ref:
            ref = self._normalize_ref()
            if ref:
                if ref not in self.app.datasets:
                    self._msg("× 数据管理里没有「%s」" % ref)
                    return
                opts = [dict(o) for o in self.app.datasets[ref]]
                size = 0
                if opts:
                    size, err = data_options_size(opts)
                    if err:
                        self._msg("× " + err)
                        return
                self.result = {"options": opts,
                               "show_text": bool(self.var_text.get()),
                               "size": size, "data_ref": ref}
                self.win.destroy()
                return
        opts, err, size = parse_data_text(
            self.e_text.get("1.0", "end"), self.hexmode,
            0 if self.infer else self.size)
        if err:
            self._msg("× " + err)
            return
        self.result = {"options": opts,
                       "show_text": bool(self.var_text.get()),
                       "size": size, "data_ref": ""}
        self.win.destroy()

    def _cancel(self):
        self.result = None
        self.win.destroy()

    def show(self):
        self.win.update_idletasks()
        w = max(440, self.win.winfo_reqwidth())
        h = max(380, self.win.winfo_reqheight())
        place_on_root(self.win, self.parent, w, h)
        try:
            self.win.wait_visibility()
            place_on_root(self.win, self.parent, w, h)
            self.win.grab_set()
        except tk.TclError:
            pass
        self.win.focus_force()
        if self.allow_ref and self.data_ref in self.app.datasets:
            self.cb_ref.focus_set()
        else:
            self.e_text.focus_set()
        self.app.root.wait_window(self.win)
        return self.result


class ByteArrayDialog(object):
    """字节数组项目的当前值 / 修改值输入：空格分隔，长度不限。"""

    def __init__(self, app, i, text=None):
        self.app = app
        self.i = i
        self.c = app.cheats[i]
        self.result = None
        typ = self.c.get("type") or "%s(1)" % BYTE_ARRAY
        self.n = size_of(typ)
        win = tk.Toplevel(app.root)
        self.win = win
        win.withdraw()
        win.title("输入字节数组")
        win.transient(app.root)
        win.resizable(False, False)
        body = ttk.Frame(win, padding=(14, 12))
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=self.c.get("name") or "项目",
                  font=UI_FONT).pack(anchor="w")
        ttk.Label(body, text="字节数组 · %d 字节（用空格分隔，例如 00 00 00）"
                  % self.n, foreground="#6b7684",
                  font=UI_FONT).pack(anchor="w", pady=(2, 8))
        self.text = tk.Text(body, height=4, width=48, font=MONO,
                            wrap="char", borderwidth=0, relief="flat",
                            undo=True, highlightthickness=1,
                            highlightbackground=EDGE_LINE,
                            highlightcolor=BRAND_LIGHT, padx=6, pady=4)
        self.text.pack(fill="both", expand=True)
        self.msg = ttk.Label(body, text="", foreground="#c0392b",
                             font=UI_FONT)
        self.msg.pack(anchor="w", pady=(3, 0))
        row = ttk.Frame(body)
        row.pack(fill="x", pady=(10, 0))
        ttk.Button(row, text="取消", width=8,
                   command=self._cancel).pack(side="right")
        ttk.Button(row, text="确定", width=8,
                   command=self._ok).pack(side="right", padx=(0, 6))

        cur = str(text if text is not None else self.c.get("value") or "").strip()
        if not cur and self.c.get("now"):
            cur = format_typed(typ, self.c.get("now"), True)
        if cur:
            try:
                cur = format_byte_array(parse_byte_array(cur))
            except ValueError:
                pass
            self.text.insert("1.0", cur)
        self.text.tag_add("sel", "1.0", "end-1c")
        win.bind("<Escape>", lambda e: self._cancel())
        win.bind("<Control-Return>", lambda e: self._ok())
        self.text.bind("<Return>", lambda e: (self._ok(), "break")[1])
        win.protocol("WM_DELETE_WINDOW", self._cancel)

    def _ok(self):
        text = self.text.get("1.0", "end-1c").strip()
        try:
            data = parse_byte_array(text)
            if self.n and len(data) != self.n:
                raise ValueError("需要 %d 个字节，当前 %d 个"
                                 % (self.n, len(data)))
        except ValueError as e:
            self.msg.config(text="× " + str(e))
            self.text.focus_set()
            return
        self.result = text
        self.win.destroy()

    def _cancel(self):
        self.result = None
        self.win.destroy()

    def show(self):
        win = self.win
        try:
            win.update_idletasks()
            place_on_root(win, self.app.root,
                          win.winfo_reqwidth(), win.winfo_reqheight())
            win.deiconify()
            win.wait_visibility()
        except tk.TclError:
            return self.result
        if not win.winfo_exists():
            return self.result
        try:
            place_on_root(win, self.app.root,
                          win.winfo_reqwidth(), win.winfo_reqheight())
            win.grab_set()
            win.focus_force()
            self.text.focus_set()
        except tk.TclError:
            pass
        try:
            self.app.root.wait_window(win)
        except tk.TclError:
            pass
        try:
            self.app.tree.focus_set()
        except tk.TclError:
            pass
        return self.result


class DataSetDialog(object):
    """数据管理：命名一组映射数据，项目里用 (名称) 引用。"""

    def __init__(self, app):
        self.app = app
        self.win = tk.Toplevel(app.root)
        self.win.title("数据管理")
        self.win.transient(app.root)
        self.win.minsize(480, 380)
        f = ttk.Frame(self.win, padding=(14, 12))
        f.pack(fill="both", expand=True)
        f.columnconfigure(0, weight=1)
        f.rowconfigure(1, weight=1)
        ttk.Label(f, text="命名映射数据；项目里在「引用」填 (名称) 调用",
                  foreground="#6b7684").grid(row=0, column=0, sticky="w")
        wrap = ttk.Frame(f)
        wrap.grid(row=1, column=0, sticky="nsew", pady=(6, 0))
        wrap.rowconfigure(0, weight=1)
        wrap.columnconfigure(0, weight=1)
        self.lb = tk.Listbox(wrap, font=UI_FONT, activestyle="none",
                             borderwidth=0, highlightthickness=1,
                             highlightbackground=EDGE_LINE,
                             highlightcolor=BRAND_LIGHT,
                             selectbackground=BRAND, selectforeground="#ffffff",
                             exportselection=False)
        sb = thin_sb(wrap, "vertical", self.lb.yview, width=10)
        self.lb.configure(yscrollcommand=sb.set)
        self.lb.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        self.lb.bind("<<ListboxSelect>>", lambda e: self._sel_changed())
        self.lb.bind("<Double-1>", lambda e: self._edit())
        self.info = ttk.Label(f, text="", foreground="#6b7684")
        self.info.grid(row=2, column=0, sticky="w", pady=(6, 0))
        tools = ttk.Frame(f)
        tools.grid(row=3, column=0, sticky="we", pady=(8, 0))
        ttk.Button(tools, text="新建", width=7,
                   command=self._new).pack(side="left")
        ttk.Button(tools, text="编辑数据…", width=10,
                   command=self._edit).pack(side="left", padx=4)
        ttk.Button(tools, text="重命名", width=8,
                   command=self._rename).pack(side="left")
        ttk.Button(tools, text="删除", width=7,
                   command=self._delete).pack(side="left", padx=4)
        ttk.Button(tools, text="关闭", width=7,
                   command=self.win.destroy).pack(side="right")
        self.win.bind("<Escape>", lambda e: self.win.destroy())
        self.win.protocol("WM_DELETE_WINDOW", self.win.destroy)
        self._refresh()

    def _names(self):
        return sorted(self.app.datasets)

    def _refresh(self, select=None):
        names = self._names()
        self.lb.delete(0, "end")
        for n in names:
            self.lb.insert("end", "(%s)" % n)
        if select in names:
            pos = names.index(select)
            self.lb.selection_set(pos)
            self.lb.see(pos)
        elif names:
            self.lb.selection_set(0)
        self._sel_changed()

    def _current(self):
        cur = self.lb.curselection()
        if not cur:
            return ""
        text = str(self.lb.get(cur[0])).strip()
        if text.startswith("(") and text.endswith(")"):
            text = text[1:-1]
        return text.strip()

    def _sel_changed(self):
        name = self._current()
        if not name:
            self.info.config(text="还没有命名数据；点「新建」")
        else:
            opts = self.app.datasets.get(name) or []
            self.info.config(text="%s · %d 条映射" % (name, len(opts)))

    @staticmethod
    def _clean_name(text):
        s = str(text or "").strip()
        if s.startswith("(") and s.endswith(")"):
            s = s[1:-1].strip()
        if not s:
            return "", "名称不能为空"
        if any(ch in s for ch in "()：:") or any(ch.isspace() for ch in s):
            return "", "名称不能有空格、括号或冒号"
        return s, ""

    def _new(self):
        from tkinter import simpledialog
        name = simpledialog.askstring("新建数据列", "名称（例如 aria_id）：",
                                      parent=self.win)
        if name is None:
            return
        name, err = self._clean_name(name)
        if err:
            show_error(self.win, "名称无效", err)
            return
        if name in self.app.datasets:
            show_error(self.win, "名称重复", "数据管理里已经有 %s" % name)
            return
        dlg = DataColumnDialog(self.app, [], 4, True, parent=self.win,
                               show_text=True, infer=True,
                               show_text_option=False)
        got = dlg.show()
        try:
            self.win.grab_set()
        except tk.TclError:
            pass
        if not got:
            return
        self.app.datasets[name] = got.get("options") or []
        self._refresh(select=name)

    def _edit(self):
        name = self._current()
        if not name:
            self.info.config(text="先选中一个数据列")
            return
        dlg = DataColumnDialog(self.app, self.app.datasets.get(name) or [],
                               4, True, parent=self.win,
                               show_text=True, infer=True,
                               show_text_option=False)
        got = dlg.show()
        try:
            self.win.grab_set()
        except tk.TclError:
            pass
        if not got:
            return
        self.app.datasets[name] = got.get("options") or []
        self.app.refresh_dataset(name)
        self._refresh(select=name)

    def _rename(self):
        from tkinter import simpledialog
        old = self._current()
        if not old:
            self.info.config(text="先选中一个数据列")
            return
        name = simpledialog.askstring("重命名数据列", "新名称：",
                                      initialvalue=old, parent=self.win)
        if name is None:
            return
        name, err = self._clean_name(name)
        if err:
            show_error(self.win, "名称无效", err)
            return
        if name != old and name in self.app.datasets:
            show_error(self.win, "名称重复", "数据管理里已经有 %s" % name)
            return
        self.app.rename_dataset(old, name)
        self._refresh(select=name)

    def _delete(self):
        name = self._current()
        if not name:
            self.info.config(text="先选中一个数据列")
            return
        if not ask_yesno(self.win, "删除数据列",
                         "删除「%s」？引用它的项目会保留当前映射（转为内联）。"
                         % name):
            return
        self.app.datasets.pop(name, None)
        for c in self.app.cheats:
            if c.get("data_ref") == name:
                c["data_ref"] = ""
        self.app.render_table(keep=True)
        self._refresh()

    def show(self):
        win = self.win
        try:
            win.update_idletasks()
            place_on_root(win, self.app.root,
                          max(480, win.winfo_reqwidth()),
                          max(400, win.winfo_reqheight()))
            win.wait_visibility()
        except tk.TclError:
            return
        try:
            place_on_root(win, self.app.root,
                          max(480, win.winfo_reqwidth()),
                          max(400, win.winfo_reqheight()))
            win.grab_set()
        except tk.TclError:
            pass
        win.focus_force()
        self.app.root.wait_window(win)


class EditDialog(object):
    """添加 / 编辑一个项目。

    类别：数值读取 / 数值修改/锁定 / 开关功能。
    代码 / 地址支持指针表达式（main+ / heap+ / [[...]]）和大气层金手指格式
    （04000000 0050A1B2 00000003，取第一条 0 型静态写入）。
    """

    def __init__(self, app, row=None, prefill=None):
        self.app = app
        self.editing = row is not None
        data = row if row is not None else (prefill or {})
        self._sel_in = data.get("sel") if isinstance(data.get("sel"), int) else 0
        self._value_in = str(data.get("value") or "").strip()
        self.result = None
        self.win = tk.Toplevel(app.root)
        self.win.title("编辑项目" if self.editing else "添加项目")
        self.win.transient(app.root)
        self.win.resizable(False, False)

        f = ttk.Frame(self.win, padding=(16, 14, 16, 12))
        f.pack(fill="both", expand=True)
        f.columnconfigure(1, weight=1)

        ttk.Label(f, text="描述").grid(row=0, column=0, sticky="w", pady=4)
        self.e_name = ttk.Entry(f, width=34)
        self.e_name.grid(row=0, column=1, sticky="we", padx=(8, 0), pady=4)

        krow = ttk.Frame(f)
        krow.grid(row=1, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Label(krow, text="类别").pack(side="left")
        self.kind = ttk.Combobox(krow, values=KINDS, width=16, state="readonly")
        self.kind.pack(side="left", padx=(6, 22))
        self.kind.bind("<<ComboboxSelected>>", lambda e: self._sync_kind())
        ttk.Label(krow, text="类型").pack(side="left")
        self.e_type = ttk.Combobox(krow, values=TYPES, width=12, state="readonly")
        self.e_type.pack(side="left", padx=(6, 0))
        self.e_type.set("4 字节")
        self.e_type.bind("<<ComboboxSelected>>", lambda e: self._type_changed())
        self.l_len = ttk.Label(krow, text="长度")
        self.e_len = ttk.Entry(krow, width=5)
        self.e_len.insert(0, "8")
        default_hex = True
        self.var_hex = tk.BooleanVar(value=default_hex)
        self._hex_prev = bool(default_hex)
        self.cb_hex = ttk.Checkbutton(krow, text="HEX",
                                      variable=self.var_hex,
                                      command=self._hex_changed)
        self.cb_hex.pack(side="left", padx=(14, 0))
        Tip(self.cb_hex, "整数：HEX / 十进制\n"
                         "浮点：勾上 = 原始位模式，不勾 = 十进制浮点")
        self._options = []
        self._data_ref = str(data.get("data_ref") or "")
        self._hex_saved = None
        self._type_saved = None

        ttk.Label(f, text="代码 / 地址").grid(row=2, column=0, columnspan=2,
                                              sticky="w", pady=(6, 0))
        self.e_code = tk.Text(f, height=4, width=40, font=UI_FONT, wrap="none",
                              borderwidth=0, relief="flat", undo=True,
                              highlightthickness=1,
                              highlightbackground=EDGE_LINE,
                              highlightcolor=BRAND_LIGHT, padx=4, pady=3)
        self.e_code.grid(row=3, column=0, columnspan=2, sticky="we", pady=(2, 4))
        self.e_code.bind("<KeyRelease>", lambda e: self._preview_soon())
        self.e_code.bind("<<Paste>>", lambda e: self._preview_soon())
        self.e_code.bind("<FocusOut>", lambda e: self._preview())

        self.l_value = ttk.Label(f, text="锁定值")
        self.l_value.grid(row=4, column=0, sticky="w", pady=4)
        self.e_value = ttk.Entry(f, width=34, font=UI_FONT)
        self.e_value.grid(row=4, column=1, sticky="we", padx=(8, 0), pady=4)

        self.l_off = ttk.Label(f, text="关值")
        self.l_off.grid(row=5, column=0, sticky="w", pady=4)
        self.e_off = ttk.Entry(f, width=34, font=UI_FONT)
        self.e_off.grid(row=5, column=1, sticky="we", padx=(8, 0), pady=4)

        self.var_data = tk.BooleanVar(value=False)
        self.var_text = tk.BooleanVar(value=False)
        self.var_mode = tk.StringVar(value="修改")

        self.mrow = ttk.Frame(f)
        self.mrow.grid(row=5, column=0, columnspan=2, sticky="we", pady=4)
        self.mleft = ttk.Frame(self.mrow)
        self.mleft.pack(side="left")
        ttk.Label(self.mleft, text="方式").pack(side="left")
        ttk.Radiobutton(self.mleft, text="修改", variable=self.var_mode,
                        value="修改").pack(side="left", padx=(8, 0))
        lock_rb = ttk.Radiobutton(self.mleft, text="锁定",
                                  variable=self.var_mode, value="锁定")
        lock_rb.pack(side="left", padx=(8, 0))
        Tip(lock_rb, "修改：点一次发送一次修改值\n锁定：持续锁定修改值")

        self.drow = ttk.Frame(self.mrow)
        self.drow.pack(side="right")
        self.cb_data = ttk.Checkbutton(self.drow, text="设置映射数据",
                                       variable=self.var_data,
                                       command=self._sync_data)
        self.cb_data.pack(side="left")
        Tip(self.cb_data, "勾上表示这个地址下有一组「值: 描述」的映射数据；\n"
                          "值里带空格/逗号时按字节数组处理（如 00 00 00）；\n"
                          "勾上后才能点右边的「映射数据列…」")
        self.btn_data = ttk.Button(self.drow, text="映射数据列…",
                                   command=self._edit_data)
        self.btn_data.pack(side="left", padx=(10, 0))

        self.msg = ttk.Label(f, text="", foreground="#6b7684", wraplength=340,
                             justify="left")
        self.msg.grid(row=6, column=0, columnspan=2, sticky="w", pady=(2, 0))
        self.msg.grid_remove()

        bar = ttk.Frame(f)
        bar.grid(row=7, column=0, columnspan=2, sticky="e", pady=(8, 0))
        ttk.Button(bar, text="取消", width=8,
                   command=self._cancel).pack(side="right")
        ttk.Button(bar, text=("保存" if self.editing else "添加"), width=8,
                   command=self._ok).pack(side="right", padx=(0, 8))

        if data:
            self.e_name.insert(0, data.get("name") or "")
            if isinstance(data.get("hex"), bool):
                self.var_hex.set(data["hex"])
            self.var_text.set(bool(data.get("show_text")))
            kind = norm_kind(data.get("kind"))
            self.kind.set(kind)
            if data.get("mode") in MODES:
                self.var_mode.set(data["mode"])
            self.e_code.insert("1.0", trim_project_code(
                data.get("code") or data.get("expr") or "", kind))
            raw_typ = str(data.get("type") or "4 字节")
            if is_byte_array_type(raw_typ):
                self.e_type.set(BYTE_ARRAY)
                self.e_len.delete(0, "end")
                self.e_len.insert(0, str(byte_array_size(raw_typ) or 8))
            else:
                self.e_type.set(raw_typ if raw_typ in TYPES else "4 字节")
            self.e_value.insert(0, data.get("value") or "")
            self.e_off.insert(0, data.get("off_value") or "0000")
            self._options = [{"value": str(o.get("value") or ""),
                              "label": str(o.get("label") or "")}
                             for o in (data.get("options") or [])
                             if isinstance(o, dict) and o.get("value")]
        else:
            self.kind.set(KINDS[0])
            self.e_off.insert(0, "0000")

        if self._options:
            self.var_data.set(True)
        self._sync_kind()
        self.win.bind("<Escape>", lambda e: self._cancel())
        self.win.protocol("WM_DELETE_WINDOW", self._cancel)
        self.win.update_idletasks()

    def _sync_kind(self):
        kind = self.kind.get()
        if kind == "开关功能":
            self.l_value.config(text="开值")
            self.l_value.grid()
            self.e_value.grid()
            self.l_off.grid()
            self.e_off.grid()
            self.mrow.grid_remove()
        elif kind == "数值修改/锁定":
            self.l_value.config(text="修改值")
            self.l_value.grid()
            self.e_value.grid()
            self.l_off.grid_remove()
            self.e_off.grid_remove()
            self.mrow.grid()
            self.drow.pack(side="right")
            if not self.mleft.winfo_manager():
                self.mleft.pack(side="left", before=self.drow)
        else:
            # 数值读取：纯读取；映射勾选/按钮放右侧
            self.l_value.grid_remove()
            self.e_value.grid_remove()
            self.l_off.grid_remove()
            self.e_off.grid_remove()
            self.mrow.grid()
            self.mleft.pack_forget()
            self.drow.pack(side="right")
        self._sync_data()

    def _type_changed(self):
        # 选浮点默认十进制显示；整数默认 HEX。字节数组固定按 HEX 显示。
        if self.e_type.get() == BYTE_ARRAY:
            self.var_hex.set(True)
        else:
            self.var_hex.set(not is_float_type(self.e_type.get()))
        self._sync_type_controls()
        self._hex_prev = bool(self.var_hex.get())

    def _sync_type_controls(self):
        ba = self.e_type.get() == BYTE_ARRAY
        if ba:
            self.l_len.pack(side="left", padx=(8, 0), before=self.cb_hex)
            self.e_len.pack(side="left", padx=(4, 0), before=self.cb_hex)
        else:
            self.l_len.pack_forget()
            self.e_len.pack_forget()
        has = (self.kind.get() in ("数值读取", "数值修改/锁定")
               and bool(self.var_data.get()))
        if has:
            self.e_type.state(["disabled"])
            self.e_len.state(["disabled"])
            self.cb_hex.state(["disabled"])
        else:
            self.e_type.state(["!disabled"])
            self.e_len.state(["!disabled"])
            self.cb_hex.state(["disabled"] if ba else ["!disabled"])

    def _hex_changed(self):
        new = bool(self.var_hex.get())
        old = getattr(self, "_hex_prev", new)
        self._hex_prev = new
        if old == new:
            return
        typ = self.e_type.get()
        if not typ or typ == BYTE_ARRAY:
            return
        fields = [self.e_value]
        if (self.kind.get() or "") == "开关功能":
            fields.append(self.e_off)
        for w in fields:
            text = w.get().strip()
            if not text:
                continue
            try:
                raw = parse_typed(text, typ, old)
                shown = format_typed(typ, raw, new)
            except ValueError:
                continue
            w.delete(0, "end")
            w.insert(0, shown)

    def _sync_data(self):
        kind = self.kind.get()
        if kind == "数值修改/锁定":
            self.cb_data.state(["!disabled"])
            has = bool(self.var_data.get())
        elif kind == "开关功能":
            has = False
        else:
            self.cb_data.state(["!disabled"])
            has = bool(self.var_data.get())
        if has:
            if self._hex_saved is None:
                self._hex_saved = bool(self.var_hex.get())
                self._type_saved = self.e_type.get()
            self.var_hex.set(True)
            if self._options:
                got_size, _err = data_options_size(self._options)
                if got_size:
                    if options_are_byte_arrays(self._options):
                        self.e_type.set(BYTE_ARRAY)
                        self.e_len.delete(0, "end")
                        self.e_len.insert(0, str(got_size))
                    else:
                        cur_typ = self.e_type.get()
                        if not (is_float_type(cur_typ)
                                and size_of(cur_typ) == got_size):
                            self.e_type.set(TYPE_NAME_OF[got_size])
        else:
            if self._hex_saved is not None:
                self.var_hex.set(self._hex_saved)
                if self._type_saved in TYPES:
                    self.e_type.set(self._type_saved)
                self._hex_saved = None
                self._type_saved = None
        self._sync_type_controls()
        if kind == "数值修改/锁定":
            if has:
                self.e_value.delete(0, "end")
                self.e_value.state(["disabled"])
                self.l_value.config(foreground="#9aa3ad")
            else:
                self.e_value.state(["!disabled"])
                self.l_value.config(foreground="#2b3440")
        else:
            self.e_value.state(["!disabled"])
            self.l_value.config(foreground="#2b3440")
        self.btn_data.state(["!disabled"] if has else ["disabled"])
        self.btn_data.config(text="映射数据列…")
        self._hex_prev = bool(self.var_hex.get())

    def _edit_data(self):
        if self.btn_data.instate(["disabled"]):
            return
        typ = self.e_type.get()
        size = size_of(typ) if typ in TYPES else 4
        dlg = DataColumnDialog(
            self.app, self._options, size, True,
            parent=self.win,
            show_text=(bool(self.var_text.get()) if self._options else True),
            infer=True, allow_ref=True, data_ref=self._data_ref)
        try:
            got = dlg.show()
        finally:
            try:
                self.win.grab_set()
            except tk.TclError:
                pass
        if not got:
            return
        self._options = got.get("options") or []
        self._data_ref = got.get("data_ref") or ""
        self.var_text.set(bool(got.get("show_text")))
        got_size = got.get("size") or 0
        if got_size and options_are_byte_arrays(self._options):
            self.e_type.set(BYTE_ARRAY)
            self.e_len.delete(0, "end")
            self.e_len.insert(0, str(got_size))
        elif got_size:
            cur_typ = self.e_type.get()
            if not (is_float_type(cur_typ)
                    and size_of(cur_typ) == got_size):
                self.e_type.set(TYPE_NAME_OF[got_size])
        self.var_data.set(True)
        self._sync_data()

    def _msg(self, text, bad=False):
        text = str(text or "")
        self.msg.config(text=text, foreground="#cf222e" if bad else "#6b7684")
        if text:
            self.msg.grid()
        else:
            self.msg.grid_remove()

    def _preview_soon(self):
        if getattr(self, "_prev_job", None):
            try:
                self.win.after_cancel(self._prev_job)
            except tk.TclError:
                pass
        self._prev_job = self.win.after(300, self._preview)

    def _preview(self):
        """自动解读代码：填类型/开值，并在下面写一行结果。"""
        self._prev_job = None
        raw = self.e_code.get("1.0", "end-1c")
        text = trim_project_code(raw, self.kind.get())
        if text != raw:
            self.e_code.delete("1.0", "end")
            self.e_code.insert("1.0", text)
            self.e_code.mark_set("insert", "end-1c")
            self.e_code.see("end")
        expr, size, value, _is_code, err = parse_project_code(text)
        if err:
            self._msg("× " + err, True)
            return
        if size and not self.var_data.get() and self.e_type.get() != BYTE_ARRAY:
            cur = self.e_type.get()
            if not (is_float_type(cur) and size_of(cur) == size):
                self.e_type.set(TYPE_NAME_OF[size])
                cur = self.e_type.get()
            if (value is not None
                    and self.kind.get() in ("开关功能", "数值修改/锁定")
                    and not self.e_value.get().strip()
                    and not is_float_type(cur)
                    and not (self.kind.get() == "数值修改/锁定"
                             and self.var_data.get())):
                use_hex = (self.var_hex.get()
                           or self.kind.get() == "数值修改/锁定")
                self.e_value.delete(0, "end")
                self.e_value.insert(0, hexs(value, size) if use_hex
                                    else str(value))
        self._msg("")

    def _ok(self):
        kind = self.kind.get() or KINDS[0]
        data_on = ((kind in ("数值读取", "数值修改/锁定"))
                   and bool(self.var_data.get()))
        ref = self._data_ref if data_on else ""
        hexmode = True if data_on else bool(self.var_hex.get())
        name = self.e_name.get().strip() or ("%s %d" % (kind,
                                                     len(self.app.cheats) + 1))
        code_text = trim_project_code(
            self.e_code.get("1.0", "end-1c"), kind)
        expr, size, code_val, _is_code, err = parse_project_code(code_text)
        if err:
            self._msg("× " + err, True)
            return
        cur_sel = self.e_type.get() or "4 字节"
        if cur_sel == BYTE_ARRAY:
            try:
                ba_n = int(self.e_len.get().strip())
            except ValueError:
                self._msg("× 字节数组长度要填数字", True)
                self.e_len.focus_set()
                return
            if not 1 <= ba_n <= 65535:
                self._msg("× 字节数组长度要在 1 ~ 65535 之间", True)
                self.e_len.focus_set()
                return
            cur_typ = "%s(%d)" % (BYTE_ARRAY, ba_n)
        else:
            cur_typ = cur_sel
        if is_byte_array_type(cur_typ):
            typ = cur_typ
        elif size:
            if is_float_type(cur_typ) and size_of(cur_typ) == size:
                typ = cur_typ
            else:
                typ = TYPE_NAME_OF[size]
        else:
            typ = cur_typ
        sz = size_of(typ)
        if data_on and self._options:
            got_size, derr = data_options_size(self._options)
            if derr:
                self._msg("× " + derr, True)
                return
            if options_are_byte_arrays(self._options):
                typ = "%s(%d)" % (BYTE_ARRAY, got_size)
                self.e_type.set(BYTE_ARRAY)
                self.e_len.delete(0, "end")
                self.e_len.insert(0, str(got_size))
            else:
                if not (is_float_type(typ) and size_of(typ) == got_size):
                    typ = TYPE_NAME_OF[got_size]
                self.e_type.set(typ)
            sz = got_size
        vtext = ""
        if kind == "开关功能":
            vtext = self.e_value.get().strip()
            if (size and not vtext and code_val is not None
                    and not is_float_type(typ)):
                vtext = hexs(code_val, size) if hexmode else str(code_val)
            if not vtext:
                self._msg("× 数值不能空", True)
                self.e_value.focus_set()
                return
            try:
                raw = parse_typed(vtext, typ, hexmode)
            except ValueError as e:
                self._msg("× " + str(e), True)
                self.e_value.focus_set()
                return
            vtext = format_typed(typ, raw, hexmode)
        off_text, opts, sel = "", [], 0
        if kind == "开关功能":
            off_text = self.e_off.get().strip() or "0"
            try:
                raw = parse_typed(off_text, typ, hexmode)
            except ValueError as e:
                self._msg("× 关值：%s" % e, True)
                self.e_off.focus_set()
                return
            off_text = format_typed(typ, raw, hexmode)
        elif kind in ("数值读取", "数值修改/锁定"):
            need = bool(self.var_data.get())
            if need:
                if not self._options:
                    self._msg("× 还没设置映射数据：点「映射数据列…」填写", True)
                    return
                opts, err = parse_data_columns(
                    [(o.get("value", ""), o.get("label", ""))
                     for o in self._options], sz, hexmode)
                if err:
                    self._msg("× " + err, True)
                    return
            if kind == "数值修改/锁定":
                if data_on:
                    # 有映射数据时不看「修改值」，按原来的目标值匹配选项
                    sel = 0
                    cur = None
                    if self._value_in:
                        try:
                            cur = parse_typed(self._value_in, typ, True)
                        except ValueError:
                            cur = None
                    if cur is not None:
                        for k, o in enumerate(opts):
                            try:
                                if parse_typed(o["value"], typ, True) == cur:
                                    sel = k
                                    break
                            except ValueError:
                                continue
                    else:
                        sel = (self._sel_in
                               if 0 <= self._sel_in < len(opts) else 0)
                    vtext = opts[sel]["value"]
                else:
                    vtext = self.e_value.get().strip()
                    if not vtext:
                        self._msg("× 修改值不能空", True)
                        self.e_value.focus_set()
                        return
                    input_hex = hexmode
                    try:
                        raw = parse_typed(vtext, typ, input_hex)
                        vtext = format_typed(typ, raw, input_hex)
                    except ValueError as e:
                        self._msg("× 修改值：%s" % e, True)
                        self.e_value.focus_set()
                        return
                    sel = 0
        self.result = {
            "name": name, "kind": kind, "expr": expr, "type": typ,
            "hex": hexmode,
            "show_text": bool(self.var_text.get()) and bool(opts),
            "data_ref": ref,
            "value": vtext, "code": code_text,
            "on_value": vtext if kind == "开关功能" else "",
            "off_value": off_text, "options": opts, "sel": sel,
            "mode": (self.var_mode.get()
                     if kind == "数值修改/锁定" else ""),
        }
        self.win.destroy()

    def _cancel(self):
        self.result = None
        self.win.destroy()

    def show(self):
        w, h = self.win.winfo_reqwidth(), self.win.winfo_reqheight()
        place_on_root(self.win, self.app.root, w, h)
        try:
            self.win.wait_visibility()
            place_on_root(self.win, self.app.root, w, h)
            self.win.grab_set()
        except tk.TclError:
            pass
        self.win.focus_force()
        self.e_name.focus_set()
        self.e_name.select_range(0, "end")
        self.app.root.wait_window(self.win)
        return self.result


class OptionPicker(object):
    """「值」列的搜索式下拉框：输入关键字过滤，回车 / 单击选择。"""

    MAX_ROWS = 12
    MAX_W = 460

    def __init__(self, app, i, labels, keys, current, on_pick,
                 x, y, cell_w=140, cell_h=22):
        self.app = app
        self.i = i
        self.labels = list(labels)
        self.keys = [str(k).lower() for k in keys]
        self.current = current
        self.on_pick = on_pick
        self.closed = False
        self.view = []
        self._rows = 0
        self._anchor = (x, y, cell_w, cell_h)
        import tkinter.font as tkfont
        self._font = tkfont.Font(font=UI_FONT)
        root = app.root
        top = tk.Toplevel(root)
        self.top = top
        top.withdraw()
        top.overrideredirect(True)
        try:
            top.attributes("-topmost", True)
        except tk.TclError:
            pass
        border = tk.Frame(top, bg=BRAND_LIGHT, bd=0)
        border.pack(fill="both", expand=True)
        inner = tk.Frame(border, bg="#ffffff")
        inner.pack(fill="both", expand=True, padx=1, pady=1)

        srow = tk.Frame(inner, bg="#ffffff")
        srow.pack(fill="x", padx=5, pady=(5, 2))
        tk.Label(srow, text="搜索", bg="#ffffff", fg="#6b7684",
                 font=UI_FONT).pack(side="left")
        self.var = tk.StringVar()
        self.ent = ttk.Entry(srow, textvariable=self.var)
        self.ent.pack(side="left", fill="x", expand=True, padx=(5, 2))

        lrow = tk.Frame(inner, bg="#ffffff")
        lrow.pack(fill="both", expand=True, padx=2, pady=(0, 3))
        self.lb = tk.Listbox(lrow, font=UI_FONT, activestyle="none",
                             borderwidth=0, highlightthickness=0,
                             exportselection=False, background="#ffffff",
                             foreground="#2b3440", selectbackground=BRAND,
                             selectforeground="#ffffff")
        self.sb = thin_sb(lrow, "vertical", self.lb.yview, width=8)
        try:
            self.sb.configure(background="#ffffff", height=1)
            self.sb.TROUGH = "#ffffff"
            self.sb._draw()
        except tk.TclError:
            pass
        self.lb.configure(yscrollcommand=self.sb.set)
        self.lb.pack(side="left", fill="both", expand=True)
        self.sb.pack(side="right", fill="y", padx=(2, 0))

        self.var.trace_add("write", lambda *a: self._filter())
        self.lb.bind("<Button-1>", self._click)
        self.lb.bind("<Return>", lambda e: self._choose_cur())
        self.lb.bind("<Escape>", lambda e: self.close())
        self.ent.bind("<Return>", lambda e: self._choose_cur())
        self.ent.bind("<Escape>", lambda e: self.close())
        self.ent.bind("<Down>", lambda e: self._move(1))
        self.ent.bind("<Up>", lambda e: self._move(-1))
        self.ent.bind("<Next>", lambda e: self._move(self.MAX_ROWS))
        self.ent.bind("<Prior>", lambda e: self._move(-self.MAX_ROWS))
        self.lb.bind("<MouseWheel>", self._wheel)
        self.top.bind("<Button-1>", self._outside, add="+")
        self._filter()
        top.deiconify()
        try:
            top.grab_set()
        except tk.TclError:
            pass
        try:
            self.ent.focus_force()
        except tk.TclError:
            pass

    def _filter(self, *a):
        q = self.var.get().strip().lower()
        self.view = [k for k, key in enumerate(self.keys)
                     if not q or q in key]
        self.lb.delete(0, "end")
        for k in self.view:
            self.lb.insert("end", self.labels[k])
        if self.view:
            try:
                pos = self.view.index(self.current)
            except ValueError:
                pos = 0
            self.lb.selection_clear(0, "end")
            self.lb.selection_set(pos)
            self.lb.activate(pos)
            self.lb.see(pos)
        self._fit()

    def _fit(self):
        rows = min(self.MAX_ROWS, max(1, len(self.view)))
        if rows != self._rows:
            self._rows = rows
            try:
                self.lb.configure(height=rows)
            except tk.TclError:
                return
        try:
            self.top.update_idletasks()
        except tk.TclError:
            return
        tw = max([self._font.measure(s) for s in self.labels] + [150]) + 58
        tw = max(tw, int(self._anchor[2]), 240)
        tw = min(tw, self.MAX_W)
        th = max(80, self.top.winfo_reqheight())
        x, y, _cw, ch = self._anchor
        sw, sh = self.top.winfo_screenwidth(), self.top.winfo_screenheight()
        if x + tw > sw - 8:
            x = max(8, sw - tw - 8)
        if y + th > sh - 8:
            y = max(8, y - th - ch)
        self.top.geometry("%dx%d+%d+%d" % (tw, th, x, y))

    def _move(self, delta):
        if not self.view:
            return "break"
        cur = self.lb.curselection()
        pos = (cur[0] if cur else 0) + delta
        pos = max(0, min(len(self.view) - 1, pos))
        self.lb.selection_clear(0, "end")
        self.lb.selection_set(pos)
        self.lb.activate(pos)
        self.lb.see(pos)
        return "break"

    def _choose_cur(self):
        cur = self.lb.curselection()
        if cur:
            self._pick_at(cur[0])
        return "break"

    def _click(self, ev):
        pos = self.lb.nearest(ev.y)
        if 0 <= pos < len(self.view):
            self._pick_at(pos)
        return "break"

    def _pick_at(self, pos):
        if not 0 <= pos < len(self.view):
            return
        k = self.view[pos]
        self.close()
        self.on_pick(k)

    def _wheel(self, ev):
        try:
            self.lb.yview_scroll(-1 if ev.delta > 0 else 1, "units")
        except tk.TclError:
            pass
        return "break"

    def _outside(self, ev):
        if ev.widget is self.top:
            self.close()

    def close(self):
        if self.closed:
            return
        self.closed = True
        if getattr(self.app, "_picker", None) is self:
            self.app._picker = None
        try:
            self.top.grab_release()
        except tk.TclError:
            pass
        try:
            self.top.destroy()
        except tk.TclError:
            pass
        try:
            self.app.tree.focus_set()
        except (tk.TclError, AttributeError):
            pass


class App(object):
    def __init__(self, root):
        self.root = root
        try:
            root.withdraw()          # 先藏起来，界面搭好再 deiconify，避免先闪一个空白小窗
        except tk.TclError:
            pass
        self._setup_fonts(root)
        _install_styles(root)
        self.n = None
        self._connecting = False
        self._busy = False
        self._last_lock = 0.0
        self._last_log = 0.0
        self._last_read = 0.0
        self._loop_job = None
        self._job_gen = 0
        self.q = queue.Queue()
        self._log_prev = {}
        self._log_err = ""
        self._log_lines = 0
        self.cheats = []
        self.datasets = {}
        self.game_tid = 0
        self.game_bid = ""
        self._sel = None
        self._picker = None
        self._cell_widgets = {}
        self._cell_rows = []
        self._header_rows = []
        self._header_boxes = {}
        self._name_overlays = {}
        self._colored_rows = []
        self._combo_pool = []
        self._btn_pool = []
        self._cell_sync_job = None
        self._drag_src = None
        self._drag_dest = None
        self._drag_level = 0
        self._drag_start = (0, 0)
        self._dragging = False
        self._drag_line = None
        root.title("%s v%s - by露易娘" % (APP_NAME, APP_VER))
        self._set_window_icon(root)
        self.conf = self._load_conf()
        geo = self.conf.get("geometry")
        if not geo:
            sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
            w, h = 900, 680
            geo = "%dx%d+%d+%d" % (w, h, max(0, (sw - w) // 2),
                                   max(0, (sh - h) // 2))
        try:
            root.geometry(geo)
        except tk.TclError:
            root.geometry("900x680")
        root.minsize(860, 560)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._load_cheats()
        self._build()
        root.after(60, self.pump)
        root.after(80, self._loop_tick)
        root.after(120, lambda: self._style_combos())
        root.after(1500, self._combos_tick)
        root.update_idletasks()
        root.deiconify()

    # ---------------------------------------------------------------- 外观
    def _set_window_icon(self, root):
        """窗口 / 任务栏图标：优先 chetasimg\app.ico。

        .ico 比 .png 旧就不用（换图后不会还显示旧图标），改用 app.png。
        两套素材都找不到时保持默认空白图标。
        """
        for d in ("chetasimg", "img"):
            ico = resource_path(os.path.join(d, "app.ico"))
            png = resource_path(os.path.join(d, "app.png"))
            if os.path.exists(ico) and (not os.path.exists(png) or
                                        os.path.getmtime(ico) >= os.path.getmtime(png)):
                try:
                    root.iconbitmap(ico)
                    root.iconbitmap(default=ico)   # 弹窗也用它
                    return
                except tk.TclError:
                    pass
        for d in ("chetasimg", "img"):
            png = resource_path(os.path.join(d, "app.png"))
            if not os.path.exists(png):
                continue
            try:
                img = tk.PhotoImage(file=png)
                side = min(img.width(), img.height())
                fac = max(1, int(round(side / 128.0)))
                if fac > 1:
                    img = img.subsample(fac, fac)
                self._icon_img = img          # 保存引用，不然会被回收
                root.iconphoto(True, img)
                return
            except tk.TclError:
                pass

    def _setup_fonts(self, root):
        import tkinter.font as tkfont
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont",
                     "TkCaptionFont", "TkSmallCaptionFont", "TkTooltipFont"):
            try:
                tkfont.nametofont(name).configure(family="Microsoft YaHei UI", size=9)
            except tk.TclError:
                pass
        try:
            tkfont.nametofont("TkFixedFont").configure(family=MONO[0], size=MONO[1])
        except tk.TclError:
            pass

    def _style_popdown(self, cb):
        try:
            tk_ = self.root.tk
            pd = str(tk_.call("ttk::combobox::PopdownWindow", cb))
            lb = pd + ".f.l"
            if not tk_.call("winfo", "exists", lb):
                return
            tk_.call(lb, "configure",
                     "-background", "#ffffff", "-foreground", "#2b3440",
                     "-selectbackground", BRAND, "-selectforeground", "#ffffff",
                     "-borderwidth", "0", "-relief", "flat",
                     "-highlightthickness", "1",
                     "-highlightbackground", BRAND_LIGHT,
                     "-highlightcolor", BRAND_LIGHT, "-activestyle", "none")
            tk_.call(lb, "configure", "-font", ("Microsoft YaHei UI", 9))
        except tk.TclError:
            pass

    def _style_combos(self, widget=None):
        stack = [widget or self.root]
        while stack:
            w = stack.pop()
            try:
                kids = w.winfo_children()
            except tk.TclError:
                continue
            for ch in kids:
                if isinstance(ch, ttk.Combobox):
                    self._style_popdown(ch)
                stack.append(ch)

    def _combos_tick(self):
        stack, new = [self.root], []
        while stack:
            w = stack.pop()
            try:
                kids = w.winfo_children()
            except tk.TclError:
                continue
            for ch in kids:
                if isinstance(ch, tk.Toplevel):
                    name = str(ch)
                    if name not in self._combo_tops:
                        self._combo_tops.add(name)
                        new.append(ch)
                stack.append(ch)
        for top in new:
            self._style_combos(top)
        self.root.after(1500, self._combos_tick)

    # ---------------------------------------------------------------- 构建界面
    def _build(self):
        bar = ttk.Frame(self.root, padding=(8, 6))
        bar.pack(fill="x")
        ttk.Label(bar, text="Switch IP").pack(side="left")
        self.ip = ttk.Entry(bar, width=16, justify="center")
        self.ip.insert(0, self.conf.get("ip") or DEFAULT_IP)
        self.ip.pack(side="left", padx=4)
        self.b_nx = ttk.Button(bar, text="Noxes连接",
                               command=lambda: self.connect("noexes"))
        self.b_nx.pack(side="left", padx=(6, 3))
        Tip(self.b_nx, "实机 · TCP 7331（JNoExs 要关掉，它只能占一条连接）")
        self.b_bot = ttk.Button(bar, text="sys-bot连接",
                                command=lambda: self.connect("botbase"))
        self.b_bot.pack(side="left", padx=3)
        Tip(self.b_bot, "实机 · TCP 6000（sys-botbase 文本协议）")
        self.b_emu = ttk.Button(bar, text="模拟器连接",
                                command=lambda: self.connect("emu"))
        self.b_emu.pack(side="left", padx=(10, 3))
        Tip(self.b_emu, "模拟器 GDB Stub · 127.0.0.1:6543（eden / yuzu 系）")
        self.b_disc = ttk.Button(bar, text="断开", command=self.disconnect,
                                 state="disabled")
        self.b_disc.pack(side="left", padx=(8, 0))
        self.l_backend = ttk.Label(bar, text="未连接", foreground="#6b7684")
        self.l_backend.pack(side="right")

        # ---- 游戏信息（TID / BID）：放在页签上面
        gbar = ttk.Frame(self.root, padding=(10, 0, 10, 3))
        gbar.pack(fill="x")
        ttk.Label(gbar, text="当前游戏", foreground="#6b7684").pack(side="left")
        self.l_tid = ttk.Label(gbar, text="TID -", font=UI_FONT, foreground="#2b3440")
        self.l_tid.pack(side="left", padx=(10, 26))
        self.l_bid = ttk.Label(gbar, text="BID -", font=UI_FONT, foreground="#2b3440")
        self.l_bid.pack(side="left")

        self._tab_bg = ttk.Style(self.root).lookup("TFrame", "background") or "#f0f0f0"
        self.tabbar = tk.Frame(self.root, bg=self._tab_bg)
        self.tabbar.pack(fill="x", padx=8, pady=(2, 0))
        self.pages = ttk.Frame(self.root)
        self.pages.pack(fill="both", expand=True, padx=8, pady=(0, 4))
        self.pages.pack_propagate(False)
        self.nb = TabHost(self.pages)
        self.t_table = ttk.Frame(self.pages, padding=8)
        self.t_log = ttk.Frame(self.pages, padding=8)
        self.t_about = ttk.Frame(self.pages, padding=8)
        self._build_table()
        self._build_log()
        self._build_about()
        self._build_tabs()
        self.render_table()

        sb = ttk.Frame(self.root)
        sb.pack(fill="x")
        self.status = _StatusBar(sb, text="就绪", anchor="w", padding=(10, 2))
        self.status.pack(side="left", fill="x", expand=True)
        self.info = ttk.Label(sb, text="main:- : heap:-",
                              foreground="#6b7684", padding=(0, 2, 10, 2))
        self.info.pack(side="right")
        self._combo_tops = set()

    def _build_tabs(self):
        self._tab_pairs = []
        for fr, text in ((self.t_table, "功能表"), (self.t_log, "读取日志"),
                         (self.t_about, "关于")):
            self.nb.add(fr, text)
            outer = tk.Frame(self.tabbar, bg="#c7ccd1")
            outer.pack(side="left", fill="y", padx=(0, 2))
            lb = tk.Label(outer, text=text, font=("Microsoft YaHei UI", 9),
                          padx=15, pady=6, cursor="hand2", bd=0, bg=self._tab_bg)
            lb.pack(padx=(1, 1), pady=(1, 0), fill="both", expand=True)
            for w in (outer, lb):
                w.bind("<Button-1>", lambda e, f=fr: self.nb.select(f))
            self._tab_pairs.append((fr, outer, lb))
        self.nb.bind("<<NotebookTabChanged>>", lambda e: self._sync_tabs())
        self._sync_tabs()

    def _sync_tabs(self):
        cur = self.nb.select()
        for fr, outer, lb in self._tab_pairs:
            if str(fr) == cur:
                outer.config(bg=BRAND_DARK)
                lb.config(bg=BRAND, fg="#FFFFFF",
                          font=("Microsoft YaHei UI", 9, "bold"))
            else:
                outer.config(bg="#c7ccd1")
                lb.config(bg=self._tab_bg, fg="#333333",
                          font=("Microsoft YaHei UI", 9))

    # ---------------------------------------------------------------- 功能表页
    def _build_table(self):
        f = self.t_table

        row = ttk.Frame(f)
        row.pack(fill="x")
        ttk.Button(row, text="添加项目", width=9,
                   command=self.new_row).pack(side="left")
        Tip(row.winfo_children()[-1],
            "弹窗添加一个项目（数值读取 / 数值修改/锁定 / 开关功能）")
        ttk.Button(row, text="上移", width=6,
                   command=lambda: self.move_row(-1)).pack(side="left", padx=(4, 0))
        ttk.Button(row, text="下移", width=6,
                   command=lambda: self.move_row(1)).pack(side="left", padx=(4, 0))
        ttk.Button(row, text="删除", width=6,
                   command=self.del_row).pack(side="left", padx=(4, 0))
        ttk.Button(row, text="编辑", width=6,
                   command=self.edit_row).pack(side="left", padx=(4, 0))
        Tip(row.winfo_children()[-1], "修改选中项目的类别 / 代码 / 数值")
        ttk.Button(row, text="数据管理", width=8,
                   command=self.manage_datasets).pack(side="left", padx=(4, 0))
        Tip(row.winfo_children()[-1],
            "管理预设的命名映射数据；项目里在「引用」填 (名称) 调用")
        ttk.Separator(row, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Button(row, text="保存", width=7,
                   command=self.export_cheats).pack(side="left")
        Tip(row.winfo_children()[-1],
            "保存成 NCT（XML）表；连上设备时默认用 TID 命名，可选目录和文件名")
        ttk.Button(row, text="加载", width=7,
                   command=self.import_cheats).pack(side="left", padx=4)
        Tip(row.winfo_children()[-1],
            "加载 NCT（XML）表，会替换当前表")

        body = ttk.Frame(f)
        body.pack(fill="both", expand=True, pady=(8, 0))
        left = ttk.Frame(body)
        left.pack(fill="both", expand=True)

        cols = ("name", "kind", "addr", "type", "value", "now", "state",
                "action")
        self.tree = ttk.Treeview(left, columns=cols, show="headings",
                                 selectmode="browse", style="Grid.Treeview")
        import tkinter.font as tkfont
        try:
            self._indent_px = max(
                8, int(tkfont.Font(root=self.root, font=UI_FONT).measure("    ")))
        except tk.TclError:
            self._indent_px = 13
        self._header_font = tkfont.Font(root=self.root, font=UI_FONT)
        for c, txt, w, stretch, anchor in (
                ("name", "描述", 90, False, "w"),
                ("kind", "类别", 124, False, "center"),
                ("addr", "地址", 120, False, "center"),
                ("type", "类型", 64, False, "center"),
                ("value", "值", 140, False, "center"),
                ("now", "当前值", 110, False, "center"),
                ("state", "状态", 84, False, "center"),
                ("action", "操作", max(42, CELL_BTN_W + 10), False, "center")):
            self.tree.heading(c, text=txt)
            min_w = {"kind": 40, "value": 120,
                     "action": max(38, CELL_BTN_W + 6)}.get(c, 40)
            self.tree.column(c, width=w, minwidth=min_w,
                             anchor=anchor, stretch=stretch)
        self.tree.heading("name", anchor="center")
        self.tree.tag_configure("header", font=UI_FONT)
        sb = attach_scroll(left, self.tree, horizontal=True)

        def ys(first, last):
            sb.set(first, last)
            self._queue_cell_sync()

        self.tree.configure(yscrollcommand=ys)
        xold = getattr(self.tree, "_xscroll_sync", None)
        if callable(xold):
            def xs(first, last):
                xold(first, last)
                self._queue_cell_sync()

            self.tree.configure(xscrollcommand=xs)
            self.tree._xscroll_sync = xs
        self.tree.bind("<Configure>", lambda e: self._queue_cell_sync(), add="+")
        self.tree.bind("<<TreeviewSelect>>",
                       lambda e: self._sync_overlays(), add="+")
        self._apply_column_widths(self.conf.get("col_widths"))
        self.tree.bind("<Button-1>", self.tree_click, add="+")
        self.tree.bind("<ButtonPress-1>", self.tree_press, add="+")
        self.tree.bind("<B1-Motion>", self.tree_drag_motion, add="+")
        self.tree.bind("<ButtonRelease-1>", self.tree_drag_release, add="+")
        self.tree.bind("<ButtonRelease-1>", self._columns_changed, add="+")
        self.tree.bind("<Double-1>", self.tree_dclick)
        self.tree.bind("<Button-3>", self.tree_popup)

        self.row_menu = tk.Menu(self.root, tearoff=0)
        self.row_menu.add_command(label="创建表头", command=self.new_header)
        self.row_menu.add_command(label="插入网站", command=self.new_link)
        self.row_menu.add_separator()
        self.row_menu.add_command(label="编辑项目", command=self.edit_row)
        self.row_menu.add_command(label="上移",
                                 command=lambda: self.move_row(-1))
        self.row_menu.add_command(label="下移",
                                 command=lambda: self.move_row(1))
        self.row_menu.add_command(label="更改颜色…", command=self.choose_color)
        self.row_menu.add_command(label="清除颜色", command=self.clear_color)
        self.row_menu.add_command(label="删除", command=self.del_row)

    def _column_widths(self):
        out = {}
        for cid in TABLE_COLUMNS:
            try:
                out[cid] = int(self.tree.column(cid, "width"))
            except tk.TclError:
                continue
        return out

    def _apply_column_widths(self, widths):
        if not isinstance(widths, dict):
            return
        for cid in TABLE_COLUMNS:
            try:
                w = int(widths.get(cid))
            except (TypeError, ValueError):
                continue
            if 20 <= w <= 3000:
                if cid == "kind":
                    w = max(w, 40)
                elif cid == "value":
                    w = max(w, 120)
                elif cid == "action":
                    w = max(w, max(38, CELL_BTN_W + 6))
                try:
                    self.tree.column(cid, width=w)
                except tk.TclError:
                    pass
        self._sync_table_scroll()

    def _sync_table_scroll(self):
        fn = getattr(self.tree, "_xscroll_sync", None)
        if callable(fn):
            try:
                fn(*self.tree.xview())
            except tk.TclError:
                pass

    def _columns_changed(self, ev=None):
        widths = self._column_widths()
        if widths != self.conf.get("col_widths"):
            self.conf["col_widths"] = widths
            self._save_conf()
        self._queue_cell_sync()

    def _row_name(self, i):
        """表格里显示的名字：缩进 + 表头展开/折叠箭头。"""
        c = self.cheats[i]
        indent = "    " * level_of(c)
        if is_header(c):
            return indent + "    " + str(c.get("name") or "表头")
        return indent + str(c.get("name") or "")

    def _visible_rows(self):
        """按折叠状态算出当前应该显示的项目下标。"""
        out = []
        hide = None
        for i, c in enumerate(self.cheats):
            lv = level_of(c)
            if hide is not None:
                if lv > hide:
                    continue
                hide = None
            out.append(i)
            if is_header(c) and not bool(c.get("open", True)):
                hide = lv
        return out

    def _subtree_end(self, i):
        """表头（或项目）及其所有缩进子项结束的位置。"""
        if not 0 <= i < len(self.cheats):
            return i
        lv = level_of(self.cheats[i])
        j = i + 1
        while j < len(self.cheats) and level_of(self.cheats[j]) > lv:
            j += 1
        return j

    def render_table(self, keep=False):
        sel = self._sel if keep else None
        self._reset_cell_widgets()
        try:
            self.tree.delete(*self.tree.get_children())
        except tk.TclError:
            return
        visible = self._visible_rows()
        self._header_rows = []
        self._colored_rows = []
        for i in visible:
            c = self.cheats[i]
            if is_header(c) or is_link(c):
                self.tree.insert("", "end", iid=str(i),
                                 values=(self._row_name(i), "", "", "",
                                         "", "", "", ""),
                                 tags=("header",))
                self._header_rows.append(
                    (str(i), i, bool(c.get("open", True)), is_link(c)))
                continue
            kind = norm_kind(c.get("kind"))
            v = self._value_cell_text(c)
            action = ""
            if kind == "数值读取":
                now = self._fmt_num(c, c.get("now"))
                state = c.get("state") or "-"
            elif kind == "数值修改/锁定":
                now = c.get("pending") or self._fmt_num(c, c.get("now"))
                state = (c.get("state") or
                         ("锁定中" if c.get("on") else "-"))
                mode = c.get("mode") if c.get("mode") in MODES else "修改"
                action = ("解锁" if c.get("on") else "锁定"
                          ) if mode == "锁定" else "修改"
            else:
                now = self._fmt_raw(c, c.get("now"))
                state = (c.get("state") or
                         ("锁定中" if c.get("on") else "-"))
                action = "关闭" if c.get("on") else "开启"
            self.tree.insert("", "end", iid=str(i),
                             values=(self._row_name(i), kind,
                                     fmt_addr(c.get("addr")),
                                     self._type_display(c), v, now, state,
                                     action))
            if norm_color(c.get("color")):
                self._colored_rows.append((str(i), i))
        if sel is not None and self.tree.exists(str(sel)):
            self.tree.selection_set(str(sel))
            self.tree.see(str(sel))
        self._cell_rows = []
        for i in visible:
            c = self.cheats[i]
            if is_header(c):
                continue
            kind = norm_kind(c.get("kind"))
            if kind in ("数值修改/锁定", "开关功能"):
                self._cell_rows.append(
                    (str(i), i, bool(kind == "数值修改/锁定"
                                     and c.get("options"))))
        self._sync_cell_widgets()
        self._queue_cell_sync()

    # ---------------------------------------------------------------- 单元格内控件
    def _reset_cell_widgets(self):
        for w in list(self._cell_widgets.values()):
            self._release_cell_widget(w)
        self._cell_widgets = {}
        for cv in list(self._header_boxes.values()):
            try:
                cv.destroy()
            except tk.TclError:
                pass
        self._header_boxes = {}
        for cv in list(self._name_overlays.values()):
            try:
                cv.destroy()
            except tk.TclError:
                pass
        self._name_overlays = {}

    def _release_cell_widget(self, w):
        try:
            if self.root.focus_get() is w:
                self.tree.focus_set()
        except tk.TclError:
            pass
        try:
            w.place_forget()
        except tk.TclError:
            pass
        if isinstance(w, ttk.Combobox):
            self._combo_pool.append(w)
        else:
            self._btn_pool.append(w)

    def _queue_cell_sync(self):
        if self._cell_sync_job is not None:
            return
        try:
            self._cell_sync_job = self.root.after_idle(self._do_cell_sync)
        except tk.TclError:
            self._cell_sync_job = None

    def _do_cell_sync(self):
        self._cell_sync_job = None
        self._sync_cell_widgets()

    def _acquire_combo(self, i):
        if self._combo_pool:
            cb = self._combo_pool.pop()
        else:
            cb = ttk.Combobox(self.tree, state="readonly", width=8)
            cb.bind("<Button-1>", self._combo_click)
            cb.bind("<Down>", self._combo_click)
            cb.bind("<Return>", self._combo_click)
            cb.bind("<space>", self._combo_click)
            cb.bind("<MouseWheel>", self._cell_wheel)
        cb._nx_i = i
        return cb

    def _acquire_button(self):
        if self._btn_pool:
            b = self._btn_pool.pop()
        else:
            b = tk.Button(self.tree, font=UI_FONT, padx=2, pady=0, bd=1,
                          relief="raised", background="#F2F4F7",
                          foreground="#000000", activebackground="#E7F1FB",
                          activeforeground="#000000", highlightthickness=0,
                          cursor="hand2", takefocus=False)
            b.configure(command=lambda w=b: self._action_click(
                getattr(w, "_nx_i", -1)))
            b.bind("<MouseWheel>", self._cell_wheel)
        return b

    def _option_labels(self, c):
        opts = c.get("options") or []
        cnt = {}
        for o in opts:
            lab = str(o.get("label") or o.get("value") or "")
            cnt[lab] = cnt.get(lab, 0) + 1
        out = []
        for o in opts:
            lab = str(o.get("label") or o.get("value") or "")
            if cnt.get(lab, 0) > 1:
                lab = "%s  (%s)" % (lab, o.get("value") or "")
            out.append(lab)
        return out

    def _fill_combo(self, cb, i):
        c = self.cheats[i]
        cb.configure(values=self._option_labels(c))
        text = self._fmt_target(c)
        if c.get("show_text"):
            mapped = self._map_target_text(c)
            if mapped:
                text = mapped
        cb.set("" if text == "-" else text)

    def _fill_button(self, b, i):
        c = self.cheats[i]
        if norm_kind(c.get("kind")) == "开关功能":
            b.configure(text="关闭" if c.get("on") else "开启",
                        foreground="#000000")
            return
        mode = c.get("mode") if c.get("mode") in MODES else "修改"
        if mode == "锁定":
            b.configure(text="解锁" if c.get("on") else "锁定",
                        foreground="#000000")
        else:
            b.configure(text="修改", foreground="#000000")

    def _sync_cell_widgets(self):
        """把值列下拉框 / 操作列按钮摆到对应格子上（滚动、改列宽都会重摆）。"""
        if not hasattr(self, "tree"):
            return
        used = set()
        rows = getattr(self, "_cell_rows", None) or []
        total = len(rows)
        try:
            y0, y1 = self.tree.yview()
            first = max(0, int(y0 * total) - 2)
            last = min(total, int(y1 * total) + 4)
        except tk.TclError:
            first, last = 0, total
        for pos, (iid, i, has_opts) in enumerate(rows):
            if not first <= pos < last:
                continue
            if not 0 <= i < len(self.cheats):
                continue
            try:
                if not self.tree.exists(iid):
                    continue
            except tk.TclError:
                return
            key = (iid, "value")
            w = self._cell_widgets.get(key)
            box = self.tree.bbox(iid, "value") if has_opts else ""
            if box:
                if not isinstance(w, ttk.Combobox):
                    if w is not None:
                        del self._cell_widgets[key]
                        self._release_cell_widget(w)
                    w = self._acquire_combo(i)
                    self._cell_widgets[key] = w
                w._nx_i = i
                self._fill_combo(w, i)
                w.place(x=box[0] + 2, y=box[1] + 1,
                        width=max(36, box[2] - 4),
                        height=max(18, box[3] - 2))
                w.lift()
                used.add(id(w))
            elif w is not None:
                del self._cell_widgets[key]
                self._release_cell_widget(w)
            key = (iid, "action")
            w = self._cell_widgets.get(key)
            box = self.tree.bbox(iid, "action")
            if box:
                if not isinstance(w, ttk.Button):
                    if w is not None:
                        del self._cell_widgets[key]
                        self._release_cell_widget(w)
                    w = self._acquire_button()
                    self._cell_widgets[key] = w
                w._nx_i = i
                self._fill_button(w, i)
                bw = min(max(26, box[2] - 6), max(26, CELL_BTN_W + 2))
                w.place(x=box[0] + (box[2] - bw) // 2, y=box[1] + 1,
                        width=bw, height=max(18, box[3] - 2))
                w.lift()
                used.add(id(w))
            elif w is not None:
                del self._cell_widgets[key]
                self._release_cell_widget(w)
        for k, w in list(self._cell_widgets.items()):
            if id(w) not in used:
                del self._cell_widgets[k]
                self._release_cell_widget(w)
        self._sync_overlays()

    def _sync_overlays(self):
        self._sync_header_boxes()
        self._sync_name_overlays()

    def _sync_header_boxes(self):
        """表头用 Canvas 覆盖整行：方框 + 完整文字，可以超出描述列。"""
        rows = getattr(self, "_header_rows", None) or []
        try:
            sel = set(self.tree.selection())
        except tk.TclError:
            return
        seen = set()
        for iid, i, open_, link in rows:
            try:
                if not self.tree.exists(iid):
                    continue
            except tk.TclError:
                return
            seen.add(iid)
            c = self.cheats[i]
            name = str(c.get("name") or "表头")
            color = norm_color(c.get("color"))
            if not color and is_link(c):
                color = "#2165B0"
            lv = level_of(c)
            selected = iid in sel
            cv = self._header_boxes.get(iid)
            if cv is None or not cv.winfo_exists():
                cv = tk.Canvas(self.tree, height=1, highlightthickness=0,
                               bd=0, takefocus=False, cursor="hand2")
                cv.bind("<ButtonPress-1>", lambda e, idx=i:
                        self._header_overlay_press(idx, e))
                cv.bind("<B1-Motion>", lambda e, idx=i:
                        self._header_overlay_motion(idx, e))
                cv.bind("<ButtonRelease-1>", lambda e, idx=i:
                        self._header_overlay_release(idx, e))
                cv.bind("<Double-1>", lambda e, idx=i:
                        self._header_overlay_double(idx, e))
                cv.bind("<Button-3>", lambda e, idx=i:
                        self._header_overlay_popup(idx, e))
                cv.bind("<MouseWheel>", self._cell_wheel)
                cv._nx_state = None
                self._header_boxes[iid] = cv
            box = self.tree.bbox(iid, "name")
            if not box:
                try:
                    cv.place_forget()
                except tk.TclError:
                    pass
                continue
            need = (lv * self._indent_px + (2 if link else self._indent_px + 4)
                    + self._header_font.measure(name) + 12)
            right = self.tree.winfo_width() - box[0] - 2
            width = max(box[2], need, right)
            h = max(20, box[3] - 1)
            state = (open_, selected, name, lv, h, color, link)
            if getattr(cv, "_nx_state", None) != state:
                cv._nx_state = state
                self._draw_header_overlay(cv, name, lv, open_, selected, h,
                                          color, link)
            cv.place(x=box[0], y=box[1], width=width, height=h)
        for iid, cv in list(self._header_boxes.items()):
            if iid in seen:
                continue
            try:
                cv.destroy()
            except tk.TclError:
                pass
            del self._header_boxes[iid]

    def _draw_header_overlay(self, cv, name, level, open_, selected, h,
                             color="", link=False):
        if selected:
            bg, fg, line = BRAND, "#FFFFFF", "#FFFFFF"
        else:
            bg, fg = "#FFFFFF", (color or "#2b3440")
            line = "#3A434D"
        outline = "#FFFFFF" if selected else "#606B78"
        cv.configure(bg=bg)
        cv.delete("all")
        if not link:
            bx = level * self._indent_px + 1
            by = max(1, (h - 13) // 2)
            cv.create_rectangle(bx, by, bx + 13, by + 13,
                                outline=outline, fill=bg, width=1)
            cy = by + 7
            cv.create_line(bx + 4, cy, bx + 11, cy, fill=line, width=1)
            if not open_:
                cv.create_line(bx + 7, by + 4, bx + 7, by + 11,
                               fill=line, width=1)
            tx = (level + 1) * self._indent_px + 4
        else:
            tx = level * self._indent_px + 2
        cv.create_text(tx, h // 2, text=name, anchor="w",
                       fill=fg, font=self._header_font)

    def _sync_name_overlays(self):
        """只给「描述」格染色：彩色行用 Canvas 画名字，其他列文字不变。"""
        rows = getattr(self, "_colored_rows", None) or []
        try:
            sel = set(self.tree.selection())
        except tk.TclError:
            return
        seen = set()
        for iid, i in rows:
            try:
                if not self.tree.exists(iid):
                    continue
            except tk.TclError:
                return
            seen.add(iid)
            if not 0 <= i < len(self.cheats):
                continue
            c = self.cheats[i]
            if is_header(c):
                continue
            color = norm_color(c.get("color"))
            if not color:
                continue
            box = self.tree.bbox(iid, "name")
            if not box:
                cv = self._name_overlays.get(iid)
                if cv is not None:
                    try:
                        cv.place_forget()
                    except tk.TclError:
                        pass
                continue
            selected = iid in sel
            name = str(c.get("name") or "")
            lv = level_of(c)
            h = max(20, box[3] - 1)
            cv = self._name_overlays.get(iid)
            if cv is None or not cv.winfo_exists():
                cv = tk.Canvas(self.tree, height=1, highlightthickness=0,
                               bd=0, takefocus=False, cursor="arrow")
                cv.bind("<ButtonPress-1>", lambda e, idx=i:
                        self._name_overlay_press(idx, e))
                cv.bind("<B1-Motion>", lambda e, idx=i:
                        self._name_overlay_motion(idx, e))
                cv.bind("<ButtonRelease-1>", lambda e, idx=i:
                        self._name_overlay_release(idx, e))
                cv.bind("<Double-1>", lambda e, idx=i:
                        self._name_overlay_double(idx, e))
                cv.bind("<Button-3>", lambda e, idx=i:
                        self._name_overlay_popup(idx, e))
                cv.bind("<MouseWheel>", self._cell_wheel)
                cv._nx_state = None
                self._name_overlays[iid] = cv
            state = (selected, name, lv, h, color)
            if getattr(cv, "_nx_state", None) != state:
                cv._nx_state = state
                self._draw_name_overlay(cv, name, lv, selected, h, color)
            cv.place(x=box[0], y=box[1], width=box[2], height=h)
        for iid, cv in list(self._name_overlays.items()):
            if iid in seen:
                continue
            try:
                cv.destroy()
            except tk.TclError:
                pass
            del self._name_overlays[iid]

    def _draw_name_overlay(self, cv, name, level, selected, h, color):
        bg = BRAND if selected else "#FFFFFF"
        fg = "#FFFFFF" if selected else color
        cv.configure(bg=bg)
        cv.delete("all")
        cv.create_text(level * self._indent_px + 2, h // 2,
                       text=name, anchor="w", fill=fg, font=UI_FONT)

    def _name_overlay_press(self, i, ev):
        if not 0 <= i < len(self.cheats):
            return "break"
        self._sel = i
        try:
            self.tree.selection_set(str(i))
            self.tree.focus_set()
        except tk.TclError:
            pass
        box = self._header_canvas_pos(i)
        if box:
            e2 = type("NxEv", (), {})()
            e2.x = box[0] + ev.x
            e2.y = box[1] + ev.y
            self.tree_press(e2)
        return "break"

    def _name_overlay_motion(self, i, ev):
        box = self._header_canvas_pos(i)
        if box:
            e2 = type("NxEv", (), {})()
            e2.x = box[0] + ev.x
            e2.y = box[1] + ev.y
            self.tree_drag_motion(e2)
        return "break"

    def _name_overlay_release(self, i, ev):
        box = self._header_canvas_pos(i)
        if box:
            e2 = type("NxEv", (), {})()
            e2.x = box[0] + ev.x
            e2.y = box[1] + ev.y
            self.tree_drag_release(e2)
        return "break"

    def _name_overlay_double(self, i, ev):
        if not 0 <= i < len(self.cheats):
            return "break"
        self._sel = i
        try:
            self.tree.selection_set(str(i))
            self.tree.focus_set()
        except tk.TclError:
            pass
        self.edit_name_cell(i, str(i))
        return "break"

    def _name_overlay_popup(self, i, ev):
        if not 0 <= i < len(self.cheats):
            return "break"
        self._popup_row_menu(i, ev.x_root, ev.y_root)
        return "break"

    def _header_canvas_pos(self, i):
        iid = str(i)
        try:
            box = self.tree.bbox(iid, "name")
        except tk.TclError:
            box = ""
        return box

    def _header_overlay_press(self, i, ev):
        if not 0 <= i < len(self.cheats):
            return "break"
        c = self.cheats[i]
        self._sel = i
        try:
            self.tree.selection_set(str(i))
            self.tree.focus_set()
        except tk.TclError:
            pass
        if not is_link(c):
            bx = level_of(c) * self._indent_px + 1
            if bx - 1 <= ev.x <= bx + 16:
                self.toggle_header(i)
                return "break"
        box = self._header_canvas_pos(i)
        if box:
            e2 = type("NxEv", (), {})()
            e2.x = box[0] + ev.x
            e2.y = box[1] + ev.y
            self.tree_press(e2)
        return "break"

    def _header_overlay_motion(self, i, ev):
        box = self._header_canvas_pos(i)
        if box:
            e2 = type("NxEv", (), {})()
            e2.x = box[0] + ev.x
            e2.y = box[1] + ev.y
            self.tree_drag_motion(e2)
        return "break"

    def _header_overlay_release(self, i, ev):
        was_drag = self._dragging
        box = self._header_canvas_pos(i)
        if box:
            e2 = type("NxEv", (), {})()
            e2.x = box[0] + ev.x
            e2.y = box[1] + ev.y
            self.tree_drag_release(e2)
        if not was_drag and 0 <= i < len(self.cheats):
            c = self.cheats[i]
            if is_link(c):
                tx = level_of(c) * self._indent_px + 2
                tw = self._header_font.measure(str(c.get("name") or ""))
                if tx <= ev.x <= tx + tw:
                    url = normalize_url(c.get("url") or
                                        c.get("name") or "")
                    if url:
                        try:
                            webbrowser.open(url)
                            self.status.config(text="已打开：%s" % url)
                        except Exception:       # noqa: BLE001
                            self.status.config(text="× 无法打开网址")
        return "break"

    def _header_overlay_double(self, i, ev):
        if not 0 <= i < len(self.cheats):
            return "break"
        if is_link(self.cheats[i]):
            return "break"        # 网址行：单击即打开，编辑走右键
        bx = level_of(self.cheats[i]) * self._indent_px + 1
        if bx - 1 <= ev.x <= bx + 16:
            return "break"
        self._sel = i
        try:
            self.tree.selection_set(str(i))
            self.tree.focus_set()
        except tk.TclError:
            pass
        self.edit_row(i)
        return "break"

    def _header_overlay_popup(self, i, ev):
        if not 0 <= i < len(self.cheats):
            return "break"
        self._popup_row_menu(i, ev.x_root, ev.y_root)
        return "break"

    def _cell_wheel(self, ev):
        try:
            self.tree.yview_scroll(-1 if ev.delta > 0 else 1, "units")
        except tk.TclError:
            pass
        return "break"

    def _combo_click(self, ev):
        i = getattr(ev.widget, "_nx_i", -1)
        if not 0 <= i < len(self.cheats):
            return "break"
        self._sel = i
        try:
            self.tree.selection_set(str(i))
        except tk.TclError:
            pass
        self.choose_option(i)
        return "break"

    def _action_click(self, i):
        if not 0 <= i < len(self.cheats):
            return
        c = self.cheats[i]
        kind = norm_kind(c.get("kind"))
        if kind == "开关功能":
            self._sel = i
            try:
                self.tree.selection_set(str(i))
                self.tree.see(str(i))
            except tk.TclError:
                pass
            self.toggle_row(i)
            return
        if kind != "数值修改/锁定":
            return
        self._sel = i
        try:
            self.tree.selection_set(str(i))
            self.tree.see(str(i))
        except tk.TclError:
            pass
        mode = c.get("mode") if c.get("mode") in MODES else "修改"
        if mode == "锁定":
            self.toggle_row(i)
        else:
            self.write_once(i)

    def _open_picker(self, i):
        if not 0 <= i < len(self.cheats):
            return
        c = self.cheats[i]
        opts = c.get("options") or []
        labels = self._option_labels(c)
        if not labels:
            self._manual_value(i)
            return
        keys = ["%s %s" % (o.get("label") or "", o.get("value") or "")
                for o in opts]
        cur = 0
        text = str(c.get("value") or "").strip()
        if text:
            hm = self._target_hexmode(c)
            try:
                want = parse_typed(text, c["type"], hm)
            except ValueError:
                want = None
            if want is not None:
                for k, o in enumerate(opts):
                    try:
                        if parse_typed(o.get("value") or "", c["type"],
                                       hm) == want:
                            cur = k
                            break
                    except ValueError:
                        continue
        if self._picker is not None:
            self._picker.close()
        try:
            self.tree.see(str(i))
            self.tree.update_idletasks()
        except tk.TclError:
            pass
        box = self.tree.bbox(str(i), "value")
        if box:
            x = self.tree.winfo_rootx() + box[0]
            y = self.tree.winfo_rooty() + box[1] + box[3]
            cw, ch = box[2], box[3]
        else:
            x, y = self.root.winfo_pointerxy()
            cw, ch = 160, 24
        self._picker = OptionPicker(self, i, labels, keys, cur,
                                    lambda k: self._pick_option(i, k),
                                    x, y, cw, ch)

    def _sel_index(self):
        sel = self.tree.selection()
        if not sel:
            return self._sel
        try:
            i = int(sel[0])
        except ValueError:
            return self._sel
        return i if 0 <= i < len(self.cheats) else self._sel

    def _drag_reset(self, clear=True):
        self._hide_drag_line()
        self._dragging = False
        try:
            self.tree.config(cursor="")
        except tk.TclError:
            pass
        if clear:
            self._drag_src = None
            self._drag_dest = None
            self._drag_level = 0

    def _hide_drag_line(self):
        if self._drag_line is not None:
            try:
                self._drag_line.place_forget()
            except tk.TclError:
                pass

    def _cell_key_at(self, iid, x):
        """按单元格实际范围判断点击落在哪一列（identify_column 在列边界有偏移）。"""
        for cid in self.tree["columns"]:
            box = self.tree.bbox(iid, cid)
            if box and box[0] <= x < box[0] + box[2]:
                return cid
        cid = self.tree.identify_column(x)
        if cid == "#0":
            return ""
        try:
            n = int(cid[1:]) - 1
        except ValueError:
            return ""
        cols = self.tree["columns"]
        return cols[n] if 0 <= n < len(cols) else ""

    def tree_press(self, ev):
        """按住行即可拖动排序；值列 / 操作列不参与。"""
        self._drag_reset()
        iid = self.tree.identify_row(ev.y)
        if not iid:
            return
        try:
            i = int(iid)
        except ValueError:
            return
        if not 0 <= i < len(self.cheats):
            return
        key = self._cell_key_at(iid, ev.x)
        if not key or key in ("action", "value"):
            return
        self._dragging = False
        self._drag_src = i
        self._drag_dest = None
        self._drag_start = (ev.x, ev.y)

    def _begin_drag(self, y):
        if self._drag_src is None or not 0 <= self._drag_src < len(self.cheats):
            self._drag_reset()
            return
        self._dragging = True
        try:
            self.tree.config(cursor="fleur")
            self.tree.selection_set(str(self._drag_src))
        except tk.TclError:
            pass
        self.status.config(text="拖动到目标位置后松开…")
        self._update_drag_line(y)

    def _drag_target(self, y):
        """算拖放目标：返回（数据下标, 缩进层级, 插入线 y）。"""
        vis = self._visible_rows()
        if not vis:
            return None
        boundary = None
        line_y = 0
        iid = self.tree.identify_row(y)
        if iid:
            try:
                i = int(iid)
            except ValueError:
                i = None
            if i is not None and i in vis:
                box = self.tree.bbox(iid)
                if not box:
                    return None
                c = self.cheats[i]
                if is_header(c):
                    top, h = box[1], box[3]
                    if top + h * 0.2 <= y <= top + h * 0.8:
                        # 拖到表头中间 = 放进这个表头
                        return i + 1, level_of(c) + 1, top + h
                pos = vis.index(i)
                mid = box[1] + box[3] // 2
                if y < mid:
                    boundary = pos
                    line_y = box[1]
                else:
                    boundary = pos + 1
                    line_y = box[1] + box[3]
        if boundary is None:
            rows = [(k, self.tree.bbox(k))
                    for k in self.tree.get_children()]
            rows = [(k, b) for k, b in rows if b]
            if not rows:
                return None
            k0, b0 = rows[0]
            k1, b1 = rows[-1]
            if y < b0[1]:
                boundary = 0
                line_y = b0[1]
            elif y > b1[1] + b1[3]:
                boundary = len(vis)
                line_y = b1[1] + b1[3]
            else:
                return None
        if boundary >= len(vis):
            dest = len(self.cheats)
            level = 0
        else:
            dest = vis[boundary]
            level = level_of(self.cheats[dest])
        level = min(level, self._max_level_before(dest))
        return dest, level, line_y

    def _update_drag_line(self, y):
        if y < 0 or y > self.tree.winfo_height():
            self._drag_dest = None
            self._hide_drag_line()
            return
        target = self._drag_target(y)
        if not target:
            self._drag_dest = None
            self._hide_drag_line()
            return
        dest, level, line_y = target
        src = self._drag_src
        if src is not None and is_header(self.cheats[src]):
            end = self._subtree_end(src)
            if src < dest < end:          # 不能拖进自己的子项
                self._drag_dest = None
                self._hide_drag_line()
                return
        self._drag_dest = dest
        self._drag_level = level
        if self._drag_line is None:
            self._drag_line = tk.Frame(self.tree, bg=BRAND, height=2)
        try:
            x = 4 + level * self._indent_px
            width = max(6, self.tree.winfo_width() - x)
            self._drag_line.place(x=x, y=max(0, line_y - 1),
                                  width=width, height=2)
            self._drag_line.lift()
        except tk.TclError:
            pass

    def tree_drag_motion(self, ev):
        if not self._dragging:
            if self._drag_src is None:
                return
            dx = abs(ev.x - self._drag_start[0])
            dy = abs(ev.y - self._drag_start[1])
            if dx <= DRAG_START_PX and dy <= DRAG_START_PX:
                return
            self._begin_drag(ev.y)
        self._update_drag_line(ev.y)
        h = self.tree.winfo_height()
        if ev.y < 0 or ev.y > h:
            return
        if ev.y < 24:
            self.tree.yview_scroll(-1, "units")
        elif ev.y > h - 24:
            self.tree.yview_scroll(1, "units")

    def tree_drag_release(self, ev):
        was_drag = self._dragging
        src, dest = self._drag_src, self._drag_dest
        level = self._drag_level
        self._drag_reset()
        if not was_drag:
            return
        if (src is None or dest is None or not 0 <= src < len(self.cheats)):
            self.status.config(text="")
            return
        item = self.cheats[src]
        new = self._move_block(src, dest, level)
        if new is None:
            self.status.config(text="")
            return
        self._sel = new
        self.render_table(keep=True)
        try:
            row = self.tree.get_children().index(str(new)) + 1
        except ValueError:
            row = new + 1
        self.status.config(text="已移动「%s」到第 %d 行"
                                % (item.get("name") or
                                   ("表头" if is_header(item) else "项目"),
                                   row))

    def _clear_selection(self):
        try:
            sel = self.tree.selection()
            if sel:
                self.tree.selection_remove(*sel)
        except tk.TclError:
            pass
        self._sel = None
        self._sync_overlays()

    def tree_click(self, ev):
        """操作列按钮 / 值列下拉 / 点空白取消选中。"""
        iid = self.tree.identify_row(ev.y)
        if not iid:
            try:
                region = self.tree.identify_region(ev.x, ev.y)
            except tk.TclError:
                region = ""
            if region in ("nothing", "cell"):
                self._clear_selection()
                return "break"
            return
        try:
            i = int(iid)
        except ValueError:
            return
        if not 0 <= i < len(self.cheats):
            return
        abox = self.tree.bbox(iid, "action")
        if abox and ev.x >= abox[0] + abox[2]:
            self._clear_selection()
            return "break"
        c = self.cheats[i]
        kind = norm_kind(c.get("kind"))
        cid = self.tree.identify_column(ev.x)
        cols = self.tree["columns"]
        try:
            n = int(cid[1:]) - 1
        except ValueError:
            n = -1
        key = cols[n] if 0 <= n < len(cols) else ""
        if is_header(c):
            if key == "name":
                box = self.tree.bbox(iid, "name")
                if box:
                    ax = box[0] + 3 + level_of(c) * self._indent_px
                    if ev.x <= ax + 15:
                        self._sel = i
                        self.toggle_header(i)
                        return
            self._sel = i
            try:
                self.tree.selection_set(iid)
            except tk.TclError:
                pass
            return
        if not key:
            self._clear_selection()
            return "break"
        if key == "action" and kind in ("数值修改/锁定", "开关功能"):
            self._action_click(i)
            return
        if key == "value" and kind == "数值修改/锁定" and c.get("options"):
            self._sel = i
            self.tree.selection_set(iid)
            self.choose_option()

    def tree_dclick(self, ev):
        iid = self.tree.identify_row(ev.y)
        if not iid:
            return
        try:
            i = int(iid)
        except ValueError:
            return
        cid = self.tree.identify_column(ev.x)
        try:
            n = int(cid[1:]) - 1
        except ValueError:
            n = -1
        cols = self.tree["columns"]
        key = cols[n] if 0 <= n < len(cols) else ""
        c = self.cheats[i]
        if key == "name":
            self._sel = i
            self.tree.selection_set(iid)
            if is_header(c) or is_link(c):
                self.edit_row(i)
            else:
                self.edit_name_cell(i, iid)
            return
        if is_header(c):
            self.toggle_header(i)
            return
        kind = norm_kind(c.get("kind"))
        if key == "action":
            return
        if key == "value" and kind == "数值修改/锁定":
            self._sel = i
            self.tree.selection_set(iid)
            if not c.get("options"):
                self.edit_value_cell(i, iid)
            return
        if key == "now":
            if kind == "数值修改/锁定":
                self._sel = i
                self.tree.selection_set(iid)
                self.edit_now_cell(i, iid)
            elif kind == "数值读取":
                self.status.config(text="数值读取项目的当前值是只读的")
            else:
                self.status.config(text="开关功能的开/关值在项目编辑里设置")
            return
        self.edit_row(i)

    def edit_name_cell(self, i, iid):
        """双击描述列：直接在格子里改名字（表头也行）。"""
        if not 0 <= i < len(self.cheats):
            return
        c = self.cheats[i]
        box = self.tree.bbox(iid, "name")
        if not box:
            return
        var = tk.StringVar(value=str(c.get("name") or ""))
        ent = ttk.Entry(self.tree, textvariable=var)
        ent.place(x=box[0], y=box[1], width=box[2], height=box[3])
        ent.lift()
        ent.focus_set()
        ent.select_range(0, "end")
        done = [False]

        def commit(e=None):
            if done[0]:
                return
            done[0] = True
            txt = " ".join(var.get().split())
            ent.destroy()
            self.tree.focus_set()
            if not txt:
                self.status.config(text="名称不能为空")
                return
            c["name"] = txt
            self._cell(i, "name", self._row_name(i))
            self._sync_name_overlays()
            self.status.config(text="已重命名为「%s」" % txt)

        def cancel(e=None):
            if done[0]:
                return
            done[0] = True
            ent.destroy()
            self.tree.focus_set()

        ent.bind("<Return>", commit)
        ent.bind("<Escape>", cancel)
        ent.bind("<FocusOut>", commit)

    def edit_now_cell(self, i, iid):
        """双击「当前值」：输入要发送的数值，只改目标值，不写内存。"""
        if not 0 <= i < len(self.cheats):
            return
        c = self.cheats[i]
        if (c.get("kind") or "") != "数值修改/锁定":
            return
        if is_byte_array_type(c.get("type")):
            text = str(c.get("pending") or "")
            if not text and c.get("now"):
                text = format_typed(c.get("type"), c["now"], True)
            if not text:
                text = str(c.get("value") or "")
            self._byte_array_dialog(i, text)
            return
        box = self.tree.bbox(iid, "now")
        if not box:
            return
        x, y, w, h = box
        cur = str(c.get("value") or "").strip()
        if not cur and c.get("now"):
            cur = format_typed(c["type"], c["now"],
                               self._target_hexmode(c))
        if cur == "-":
            cur = ""
        var = tk.StringVar(value=cur)
        ent = ttk.Entry(self.tree, textvariable=var)
        ent.place(x=x, y=y, width=w, height=h)
        ent.lift()
        ent.focus_set()
        ent.select_range(0, "end")
        done = [False]

        def commit(e=None):
            if done[0]:
                return
            done[0] = True
            txt = var.get().strip()
            ent.destroy()
            if txt:
                self._set_target_value(i, txt)

        def cancel(e=None):
            done[0] = True
            ent.destroy()

        ent.bind("<Return>", commit)
        ent.bind("<FocusOut>", commit)
        ent.bind("<Escape>", cancel)

    def edit_value_cell(self, i, iid):
        """改「值」格：修改目标值，不直接写内存。"""
        if not 0 <= i < len(self.cheats):
            return
        c = self.cheats[i]
        if (c.get("kind") or "") != "数值修改/锁定":
            return
        if is_byte_array_type(c.get("type")):
            self._byte_array_dialog(i, c.get("value") or "")
            return
        box = self.tree.bbox(iid, "value")
        if not box:
            return
        x, y, w, h = box
        cur = str(c.get("value") or "").strip()
        var = tk.StringVar(value=cur)
        ent = ttk.Entry(self.tree, textvariable=var)
        ent.place(x=x, y=y, width=w, height=h)
        ent.lift()
        ent.focus_set()
        ent.select_range(0, "end")
        done = [False]

        def commit(e=None):
            if done[0]:
                return
            done[0] = True
            txt = var.get().strip()
            ent.destroy()
            if txt:
                self._set_target_value(i, txt)

        def cancel(e=None):
            done[0] = True
            ent.destroy()

        ent.bind("<Return>", commit)
        ent.bind("<FocusOut>", commit)
        ent.bind("<Escape>", cancel)

    def _manual_value(self, i):
        if 0 <= i < len(self.cheats):
            self._sel = i
            self.tree.selection_set(str(i))
            self.tree.see(str(i))
            self.tree.update_idletasks()
            self.edit_value_cell(i, str(i))

    def _byte_array_dialog(self, i, text=None):
        if not 0 <= i < len(self.cheats):
            return
        got = ByteArrayDialog(self, i, text).show()
        if got is not None:
            self._set_target_value(i, got)

    def _set_target_value(self, i, text):
        if not 0 <= i < len(self.cheats):
            return
        c = self.cheats[i]
        if (c.get("kind") or "") != "数值修改/锁定":
            return
        hm = self._target_hexmode(c)
        try:
            raw = parse_typed(text, c["type"], hm)
        except ValueError as e:
            self.status.config(text="× " + str(e))
            return
        c["value"] = format_typed(c["type"], raw, hm)
        shown = format_typed(c["type"], raw, self._row_hex(c))
        c["pending"] = "" if shown == "-" else shown
        sel = 0
        for k, o in enumerate(c.get("options") or []):
            try:
                if parse_typed(o["value"], c["type"], hm) == raw:
                    sel = k
                    break
            except ValueError:
                continue
        c["sel"] = sel
        try:
            c["wb"] = self._row_packed(c)
        except ValueError:
            c["wb"] = b""
        self._refresh_modify_row(i, c)
        self._save_conf()
        mode = c.get("mode") if c.get("mode") in MODES else "修改"
        self.status.config(text="修改值已设为 %s（点「操作」列的「%s」）"
                                % (shown,
                                   "锁定" if mode == "锁定" else "修改"))
        self.log("%s → 修改值设为 %s" % (c["name"], shown), "ok")
        if c.get("on"):
            self.write_once(i)

    def _refresh_modify_row(self, i, c):
        """目标值变化后只更新这一行，不重建整张表。"""
        self._cell(i, "value", self._value_cell_text(c))
        self._cell(i, "now",
                   c.get("pending") or self._fmt_num(c, c.get("now")))
        self._sync_cell_widgets()

    def _write_value(self, i, text):
        """直接写内存（内部 / 测试用；当前值格现在只改目标值）。"""
        if not 0 <= i < len(self.cheats):
            return
        c = self.cheats[i]
        if is_header(c):
            self.status.config(text="表头不能写内存")
            return
        if is_link(c):
            self.status.config(text="网址行不能写内存")
            return
        if (c.get("kind") or "") == "数值读取":
            self.status.config(text="数值读取项目的当前值是只读的")
            return
        size = size_of(c["type"])
        try:
            raw = parse_typed(text, c["type"], self._row_hex(c))
        except ValueError as e:
            self.status.config(text="× " + str(e))
            return
        n = self.n
        self.status.config(text="正在写入 %s…" % c["name"])

        def job():
            addr = self.eval_pointer(c["expr"])
            n.write(addr, raw)
            # 数值修改/锁定 只单向发送，不回读
            back = (raw if (c.get("kind") or "") == "数值修改/锁定"
                    else n.read(addr, size))
            return addr, back

        def done(r):
            addr, back = r
            c["addr"] = addr
            c["now"] = back
            c["state"] = "已修改"
            c.pop("pending", None)
            shown = (self._fmt_num(c, back)
                     if (c.get("kind") or "") == "数值修改/锁定"
                     else self._fmt_raw(c, back))
            self._cell(i, "addr", fmt_addr(addr))
            self._cell(i, "now", shown)
            self._cell(i, "state", "已修改")
            self.log("%s → 0x%X 手动写入 %s"
                     % (c["name"], addr, shown), "ok")
            self.status.config(text="0x%X = %s" % (addr, shown))

        self.run(job, done, None,
                 on_error=lambda m: self.status.config(text="× " + short_err(m)))

    def tree_popup(self, ev):
        iid = self.tree.identify_row(ev.y)
        if iid:
            try:
                i = int(iid)
            except ValueError:
                return
            self._popup_row_menu(i, ev.x_root, ev.y_root)
            return
        # 表格空白处：取消选中，只允许新建（根级）表头
        try:
            self.tree.selection_remove(*self.tree.selection())
        except tk.TclError:
            pass
        self._sel = None
        self.row_menu.entryconfigure(0, state="normal")
        self.row_menu.entryconfigure(1, state="normal")
        self.row_menu.entryconfigure(3, label="编辑项目", state="disabled")
        for idx in (4, 5, 6, 7, 8):
            self.row_menu.entryconfigure(idx, state="disabled")
        self.row_menu.tk_popup(ev.x_root, ev.y_root)

    def _popup_row_menu(self, i, x_root, y_root):
        if not 0 <= i < len(self.cheats):
            return
        self._sel = i
        try:
            self.tree.selection_set(str(i))
        except tk.TclError:
            pass
        c = None
        try:
            c = self.cheats[i]
            if is_link(c):
                label = "编辑网址"
            elif is_header(c):
                label = "更改描述"
            else:
                label = "编辑项目"
            self.row_menu.entryconfigure(3, label=label)
        except (IndexError, tk.TclError):
            pass
        self.row_menu.entryconfigure(0, state="normal")
        self.row_menu.entryconfigure(1, state="normal")
        for idx in (3, 4, 5, 6, 8):
            self.row_menu.entryconfigure(idx, state="normal")
        has_color = bool(norm_color(c.get("color"))) if c else False
        self.row_menu.entryconfigure(
            7, state="normal" if has_color else "disabled")
        self.row_menu.tk_popup(x_root, y_root)

    def choose_color(self, i=None):
        """右键「更改颜色…」：系统调色板选一个行背景色。"""
        if i is None:
            i = self._sel_index()
        if i is None or not 0 <= i < len(self.cheats):
            self.status.config(text="先在表格里选一行")
            return
        from tkinter import colorchooser
        cur = norm_color(self.cheats[i].get("color")) or "#FFFFFF"
        _rgb, hexv = colorchooser.askcolor(color=cur, title="更改颜色",
                                           parent=self.root)
        if not hexv:
            return
        color = norm_color(hexv)
        if not color:
            return
        self.cheats[i]["color"] = color
        self._sel = i
        self.render_table(keep=True)
        self.status.config(text="已更改颜色：%s" % color)

    def clear_color(self, i=None):
        if i is None:
            i = self._sel_index()
        if i is None or not 0 <= i < len(self.cheats):
            return
        c = self.cheats[i]
        if not norm_color(c.get("color")):
            return
        c.pop("color", None)
        self._sel = i
        self.render_table(keep=True)
        self.status.config(text="已清除颜色")

    def _ask_header_name(self, initial=""):
        return self._ask_text("更改描述", "描述：", initial)

    def _ask_url(self, title, initial=""):
        return self._ask_text(title, "网址：", initial)

    def _ask_text(self, title, label, initial=""):
        """通用单行文本弹窗：宽 750px，可横向拉伸。"""
        win = tk.Toplevel(self.root)
        win.title(title)
        win.transient(self.root)
        win.resizable(True, False)
        body = ttk.Frame(win, padding=(14, 10, 14, 8))
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=label).pack(anchor="w")
        var = tk.StringVar(value=str(initial or ""))
        ent = ttk.Entry(body, textvariable=var)
        ent.pack(fill="x", pady=(4, 8))
        bar = ttk.Frame(body)
        bar.pack(fill="x")
        res = {"v": None}

        def ok(e=None):
            res["v"] = var.get()
            win.destroy()

        def cancel(e=None):
            win.destroy()

        ttk.Button(bar, text="取消", width=8,
                   command=cancel).pack(side="right", padx=(8, 0))
        ttk.Button(bar, text="确定", width=8,
                   command=ok).pack(side="right")
        win.bind("<Return>", ok)
        win.bind("<Escape>", cancel)
        win.protocol("WM_DELETE_WINDOW", cancel)
        w, h = 750, 110
        win.geometry("%dx%d" % (w, h))
        win.update_idletasks()
        place_on_root(win, self.root, w, h)
        try:
            win.wait_visibility()
            place_on_root(win, self.root, w, h)
            win.grab_set()
        except tk.TclError:
            pass
        ent.focus_set()
        ent.select_range(0, "end")
        self.root.wait_window(win)
        return res["v"]

    def edit_row(self, i=None):
        """弹窗编辑选中条目（新建走 new_row，弹窗里填同样的四项）。"""
        if i is None:
            i = self._sel_index()
        if i is None or not (0 <= i < len(self.cheats)):
            self.status.config(text="先在表格里选一行")
            return
        c = self.cheats[i]
        if is_link(c):
            url = self._ask_url("编辑网址",
                                c.get("url") or c.get("name") or "")
            if url is None:
                return
            url = normalize_url(url)
            if not url:
                return
            c["url"] = url
            c["name"] = url
            self.render_table(keep=True)
            self.status.config(text="网址已改为「%s」" % url)
            return
        if is_header(c):
            name = self._ask_header_name(c.get("name") or "")
            if name is None:
                return
            name = " ".join(name.split())
            if not name:
                return
            c["name"] = name
            self.render_table(keep=True)
            self.status.config(text="表头描述已改为「%s」" % name)
            return
        if c.get("on"):
            self.status.config(text="这一条正在锁值，先点「解锁」再改")
            return
        got = EditDialog(self, c).show()
        if not got:
            return
        old_expr, old_type = c["expr"], c["type"]
        c.update(got)
        c["wb"] = b""
        c.pop("pending", None)
        if got["expr"] != old_expr or got["type"] != old_type:   # 换了指针/宽度：旧地址作废
            c["addr"] = 0
            c["now"] = b""
            c["state"] = ""
        self._sel = i
        self.render_table(keep=True)
        self._save_conf()
        self.status.config(text="已保存：%s（%s）" % (got["name"], got["expr"]))
        self.refresh_addresses()

    def new_header(self):
        """右键「创建表头」：在选中行上方插入一个分组表头。"""
        i = self._sel_index()
        if i is None:
            i = len(self.cheats)
        lv = level_of(self.cheats[i]) if i < len(self.cheats) else 0
        from tkinter import simpledialog
        name = simpledialog.askstring("创建表头", "表头名称：",
                                      initialvalue="新表头",
                                      parent=self.root)
        if name is None:
            return
        name = " ".join(name.split()) or "新表头"
        self.cheats.insert(i, {"header": True, "name": name,
                               "open": True, "level": lv})
        normalize_levels(self.cheats)
        self._sel = i
        self.render_table(keep=True)
        self.status.config(text="已创建表头「%s」" % name)

    def new_link(self):
        """右键「插入网站」：插入一行表头样式的网址链接。"""
        i = self._sel_index()
        if i is None:
            i = len(self.cheats)
        lv = level_of(self.cheats[i]) if i < len(self.cheats) else 0
        url = self._ask_url("插入网站", "")
        if url is None:
            return
        url = normalize_url(url)
        if not url:
            return
        self.cheats.insert(i, {"link": True, "name": url, "url": url,
                               "level": lv})
        normalize_levels(self.cheats)
        self._sel = i
        self.render_table(keep=True)
        self.status.config(text="已插入网站「%s」" % url)

    def new_row(self):
        got = EditDialog(self, None).show()
        if not got:
            return
        got["on"] = False
        self.cheats.append(got)
        self._sel = len(self.cheats) - 1
        self.render_table(keep=True)
        self._save_conf()
        self.status.config(text="已添加：%s" % got["name"])
        self.refresh_addresses()

    def del_row(self):
        i = self._sel_index()
        if i is None:
            self.status.config(text="先在表格里选一行")
            return
        c = self.cheats[i]
        if is_header(c):
            lv = level_of(c)
            j = i + 1
            while j < len(self.cheats) and level_of(self.cheats[j]) > lv:
                self.cheats[j]["level"] = level_of(self.cheats[j]) - 1
                j += 1
            del self.cheats[i]
            self._sel = min(i, len(self.cheats) - 1) if self.cheats else None
            self.render_table(keep=True)
            self.status.config(text="已删除表头（子项保留）")
            return
        if c.get("on"):
            self.status.config(text="这一条正在锁值，先解锁再删")
            return
        del self.cheats[i]
        self._sel = min(i, len(self.cheats) - 1) if self.cheats else None
        self.render_table(keep=True)
        self.status.config(text="已删除")

    def _open_ancestors(self, i):
        """确保第 i 项所属的表头都是展开的（拖进折叠表头时自动展开）。"""
        if not 0 <= i < len(self.cheats):
            return
        lv = level_of(self.cheats[i])
        j = i - 1
        while j >= 0 and lv > 0:
            p = self.cheats[j]
            if is_header(p) and level_of(p) == lv - 1:
                p["open"] = True
                lv = level_of(p)
            j -= 1

    def _max_level_before(self, dest, items=None):
        """插到 dest 前面允许的最大缩进：上一个表头里才能 +1。"""
        items = self.cheats if items is None else items
        if dest <= 0 or not items:
            return 0
        p = items[min(dest - 1, len(items) - 1)]
        lv = level_of(p)
        return lv + 1 if is_header(p) else lv

    def _move_block(self, src, dest, level):
        """把 src 这一块（表头连同子项）移到 dest 前，缩进到 level。"""
        if not 0 <= src < len(self.cheats):
            return None
        end = self._subtree_end(src)
        if src < dest < end:              # 不能拖进自己的子项
            return None
        block = self.cheats[src:end]
        rest = self.cheats[:src] + self.cheats[end:]
        if dest > src:
            dest -= end - src
        dest = max(0, min(dest, len(rest)))
        level = max(0, min(level, self._max_level_before(dest, rest)))
        delta = level - level_of(block[0])
        for x in block:
            x["level"] = level_of(x) + delta
        self.cheats[:] = rest[:dest] + block + rest[dest:]
        normalize_levels(self.cheats)
        self._open_ancestors(dest)
        return dest

    def _move_sibling(self, i, delta):
        """上移/下移：只在同级兄弟之间移动，保持缩进。"""
        if not 0 <= i < len(self.cheats):
            return None
        lv = level_of(self.cheats[i])
        if delta < 0:
            j = i - 1
            while j >= 0 and level_of(self.cheats[j]) > lv:
                j -= 1
            if j < 0 or level_of(self.cheats[j]) != lv:
                return None
            return self._move_block(i, j, lv)
        j = self._subtree_end(i)
        if j >= len(self.cheats) or level_of(self.cheats[j]) != lv:
            return None
        return self._move_block(i, self._subtree_end(j), lv)

    def move_row(self, delta):
        i = self._sel_index()
        if i is None:
            return
        new = self._move_sibling(i, delta)
        if new is None:
            return
        self._sel = new
        self.render_table(keep=True)
        self.status.config(text="已移动「%s」"
                                % (self.cheats[new].get("name") or "项目"))

    # ---------------------------------------------------------------- 开关 / 读写
    def _need_link(self):
        if not self.n:
            self.status.config(text="先连接（Noexes / sys-botbase / 模拟器）")
            return False
        return True

    def eval_pointer(self, text, trace=None):
        n = self.n
        if not n:
            raise LinkError("先连接")
        syms = {"main": getattr(n, "main_addr", 0) or 0,
                "heap": heap_base_of(n)}
        if not syms["main"]:
            raise LinkError("还不知道 main 地址（先连接）")

        def read64(a):
            d = n.read(a, 8)
            if len(d) < 8:
                raise LinkError("读 0x%X 失败" % a)
            return struct.unpack("<Q", d[:8])[0]

        addr = PtrExpr(text, read64, syms, trace).parse()
        if trace is not None:
            trace.append("  = 0x%X（%s）" % (addr, text))
        return addr

    def _row_value_text(self, c):
        if (c.get("kind") or "") == "开关功能":
            return c.get("on_value") or c.get("value") or "1"
        return c.get("value") or "0"

    def _row_hex(self, c):
        v = c.get("hex")
        return v if isinstance(v, bool) else True

    def _fmt_num(self, c, raw):
        """只显示数字 / 浮点（数值读取的当前值列）。"""
        if not raw:
            return "-"
        return format_typed(c["type"], raw, self._row_hex(c))

    def _map_text(self, c, raw):
        """当前值 → 映射描述；没有匹配返回空串。"""
        if not raw or not c.get("options"):
            return ""
        size = size_of(c["type"])
        buf = bytes(raw[:size]).ljust(size, b"\x00")
        for o in c["options"]:
            try:
                if parse_typed(o["value"], c["type"], self._row_hex(c)) == buf:
                    return o["label"]
            except (ValueError, KeyError):
                continue
        return ""

    def _fmt_raw(self, c, raw):
        """读回来的字节 → 数字，或按「显示描述部分」映射成描述。"""
        if not raw:
            return "-"
        if c.get("show_text"):
            text = self._map_text(c, raw)
            if text:
                return text
        return self._fmt_num(c, raw)

    def _target_hexmode(self, c):
        """修改值解析/显示进制：映射和字节数组固定 HEX，其余跟 HEX 勾选。"""
        if c.get("options") or is_byte_array_type(c.get("type")):
            return True
        return bool(self._row_hex(c))

    def _map_target_text(self, c):
        """修改值 → 选项描述；不在映射里返回空串。"""
        if not c.get("options"):
            return ""
        text = str(c.get("value") or "").strip()
        if not text:
            return ""
        hm = self._target_hexmode(c)
        try:
            raw = parse_typed(text, c["type"], hm)
        except ValueError:
            return ""
        for o in c["options"]:
            try:
                if parse_typed(o["value"], c["type"], hm) == raw:
                    return o["label"]
            except ValueError:
                continue
        return ""

    def _type_display(self, c):
        typ = str(c.get("type") or "")
        return BYTE_ARRAY if is_byte_array_type(typ) else typ

    def _value_cell_text(self, c):
        """「值」列要显示的文字（表格 / 局部刷新共用）。"""
        kind = norm_kind(c.get("kind"))
        if kind == "开关功能":
            return "%s / %s" % (
                self._fmt_text(c, c.get("on_value") or c.get("value")),
                self._fmt_text(c, c.get("off_value")))
        if kind == "数值修改/锁定":
            v = self._fmt_target(c)
            if c.get("show_text"):
                mapped = self._map_target_text(c)
                if mapped:
                    v = mapped
            if c.get("options"):
                v = (v + " ▾") if v not in ("", "-") else "▾"
            return v
        if c.get("show_text"):
            return self._map_text(c, c.get("now")) or "-"
        return "-"

    def _fmt_target(self, c):
        text = str(c.get("value") or "").strip()
        if not text:
            return "-"
        try:
            raw = parse_typed(text, c["type"], self._target_hexmode(c))
        except ValueError:
            return text
        return format_typed(c["type"], raw, self._row_hex(c))

    def _fmt_text(self, c, text):
        """项目里存的数值文本 → 按项目进制显示（开关的开/关值用）。"""
        text = str(text or "").strip()
        if not text:
            return "-"
        try:
            raw = parse_typed(text, c["type"], self._row_hex(c))
        except ValueError:
            return text
        return format_typed(c["type"], raw, self._row_hex(c))

    def _row_packed(self, c):
        if (c.get("kind") or "") == "数值修改/锁定":
            return parse_typed(self._row_value_text(c), c["type"],
                               self._target_hexmode(c))
        return parse_typed(self._row_value_text(c), c["type"],
                           self._row_hex(c))

    def toggle_header(self, i):
        if not 0 <= i < len(self.cheats):
            return
        c = self.cheats[i]
        if not is_header(c):
            return
        c["open"] = not bool(c.get("open", True))
        if not c["open"]:
            end = self._subtree_end(i)
            if self._sel is not None and i < self._sel < end:
                self._sel = i
        self.render_table(keep=True)
        self.status.config(text="%s：%s"
                                % (c.get("name") or "表头",
                                   "已展开" if c["open"] else "已折叠"))

    def toggle_row(self, i):
        if not 0 <= i < len(self.cheats):
            return
        c = self.cheats[i]
        if is_header(c):
            self.toggle_header(i)
            return
        if is_link(c):
            return
        if not self._need_link():
            self.render_table(keep=True)
            return
        if (c.get("kind") or "") == "数值读取":
            self.status.config(text="数值读取项目不写内存，用「读取一次」刷新当前值")
            return
        if (c.get("kind") or "") == "数值修改/锁定":
            if (c.get("mode") or "修改") == "修改":
                self.status.config(
                    text="这个项目是「修改」方式，请点「操作」列的「修改」")
                return
        if c.get("on"):
            self._disable_rows([i])
        else:
            self._enable_rows([i])

    def menu_toggle(self):
        i = self._sel_index()
        if i is not None:
            self.toggle_row(i)

    def choose_option(self, i=None):
        """数值修改/锁定项目：弹出搜索式下拉，选中就改值 / 写入。"""
        if i is None:
            i = self._sel_index()
        if i is None:
            self.status.config(text="先在表格里选一行")
            return
        if not 0 <= i < len(self.cheats):
            return
        c = self.cheats[i]
        if (c.get("kind") or "") != "数值修改/锁定":
            self.status.config(text="这个项目不是数值修改/锁定")
            return
        if not c.get("options"):
            self._manual_value(i)
            return
        self._open_picker(i)

    def _pick_option(self, i, k):
        if not 0 <= i < len(self.cheats):
            return
        c = self.cheats[i]
        opts = c.get("options") or []
        if not 0 <= k < len(opts):
            return
        c["sel"] = k
        c["value"] = opts[k]["value"]
        shown = self._fmt_target(c)
        c["pending"] = "" if shown == "-" else shown
        try:
            c["wb"] = self._row_packed(c)
        except ValueError:
            c["wb"] = b""
        self._refresh_modify_row(i, c)
        self._save_conf()
        self.status.config(text="已选择：%s（%s）"
                                % (opts[k]["label"], opts[k]["value"]))
        self.log("%s → 选择 %s（值 %s）"
                 % (c["name"], opts[k]["label"], opts[k]["value"]), "ok")
        if c.get("on"):
            self.write_once()

    def _enable_rows(self, idxs):
        n = self.n
        if not n:
            return
        items = []
        for i in idxs:
            if not 0 <= i < len(self.cheats):
                continue
            c = self.cheats[i]
            if is_header(c) or is_link(c):
                continue
            try:
                data = self._row_packed(c)
            except ValueError as e:
                self.status.config(text="× %s：%s" % (c["name"], e))
                continue
            items.append((i, c, data))
        if not items:
            return
        self.status.config(text="正在写入…")

        def job():
            out = []
            for i, c, data in items:
                try:
                    addr = self.eval_pointer(c["expr"])
                    size = len(data)
                    # 数值修改/锁定 解锁只是停止锁定，不需要读原值
                    old = (b"" if (c.get("kind") or "") == "数值修改/锁定"
                           else n.read(addr, size))
                    n.write(addr, data)
                    back = (data if (c.get("kind") or "") == "数值修改/锁定"
                            else n.read(addr, size))
                    out.append((i, addr, old, back, data, ""))
                except Exception as e:          # noqa: BLE001
                    out.append((i, 0, b"", b"", b"", short_err(e)))
            return out

        def done(res):
            ok = 0
            for i, addr, old, back, data, err in res:
                c = self.cheats[i]
                if err:
                    c["state"] = "× " + err[:18]
                    self.log("× %s 写入失败：%s" % (c["name"], err), "err")
                    continue
                c["on"] = True
                c["orig"] = old
                c["orig_addr"] = addr
                c["addr"] = addr
                c["now"] = back
                c["wb"] = data
                c["state"] = "锁定中"
                c.pop("pending", None)
                ok += 1
                if (c.get("kind") or "") == "数值修改/锁定":
                    self.log("已锁定 %s → 0x%X = %s"
                             % (c["name"], addr,
                                format_typed(c["type"], back, self._row_hex(c))), "ok")
                else:
                    self.log("已启用 %s → 0x%X = %s（原值 %s）"
                             % (c["name"], addr,
                                format_typed(c["type"], back, self._row_hex(c)),
                                old.hex(" ").upper()), "ok")
            self.render_table(keep=True)
            self._last_lock = 0.0
            self.status.config(text="已启用 %d 条（每 %d ms 锁一次；点「解锁」停止）"
                                    % (ok, self._lock_ms()))

        self.run(job, done, None,
                 on_error=lambda m: self.status.config(text="× " + short_err(m)))

    def _disable_rows(self, idxs):
        n = self.n
        items = []
        for i in idxs:
            if not 0 <= i < len(self.cheats):
                continue
            c = self.cheats[i]
            if not c.get("on"):
                continue
            c["on"] = False              # 先停锁，免得定时器把刚写的值又覆盖掉
            is_switch = (c.get("kind") or "") == "开关功能"
            offb = None
            if is_switch:
                try:
                    offb = parse_typed(c.get("off_value") or "0",
                                       c["type"], self._row_hex(c))
                except ValueError:
                    offb = b"\x00" * size_of(c["type"])
            items.append((i, c, offb))
        self.render_table(keep=True)
        if not items:
            return
        if not n:
            self.status.config(text="已停止（没有连接）")
            return

        def job():
            out = []
            for i, c, offb in items:
                addr = c.get("orig_addr") or 0
                if offb is not None:            # 开关：关值
                    if not addr:
                        out.append((i, 0, False, None))
                        continue
                    try:
                        n.write(addr, offb)
                        out.append((i, addr, True, offb))
                    except Exception:       # noqa: BLE001
                        out.append((i, addr, False, None))
                    continue
                if (c.get("kind") or "") == "数值修改/锁定":
                    out.append((i, 0, True, None))   # 只停止锁定，不写回原值
                    continue
                orig = c.get("orig")
                if not orig or not addr:
                    out.append((i, 0, False, None))
                    continue
                try:
                    n.write(addr, orig)
                    out.append((i, addr, True, None))
                except Exception:           # noqa: BLE001
                    out.append((i, addr, False, None))
            return out

        def done(res):
            ok = 0
            for i, addr, good, wrote in res:
                c = self.cheats[i]
                is_switch = (c.get("kind") or "") == "开关功能"
                if good:
                    ok += 1
                    c.pop("pending", None)
                    if is_switch and wrote is not None:
                        c["state"] = "已关闭"
                        c["now"] = wrote
                        self.log("已关闭 %s，0x%X ← %s"
                                 % (c["name"], addr, wrote.hex(" ").upper()), "ok")
                    elif (c.get("kind") or "") == "数值修改/锁定":
                        c["state"] = "未锁定"
                        self.log("已停止锁定 %s" % c["name"], "ok")
                    else:
                        c["state"] = "未锁定"
                        c["now"] = c.get("orig") or c.get("now")
                        self.log("已关闭 %s，0x%X 写回原值 %s"
                                 % (c["name"], addr,
                                    (c.get("orig") or b"").hex(" ").upper()), "ok")
                else:
                    c["state"] = "关闭失败" if is_switch else "还原失败"
                    self.log("× %s %s失败" % (c["name"], "关闭" if is_switch else "还原"),
                             "err")
                c["orig"] = b""
                c["orig_addr"] = 0
            self.render_table(keep=True)
            self.status.config(text="已停止/关闭 %d 个项目（成功 %d 个）"
                                    % (len(res), ok))

        self.run(job, done, "正在停止/关闭…",
                 on_error=lambda m: self.status.config(text="× " + short_err(m)))

    def enable_all(self):
        if not self._need_link():
            return
        self._enable_rows([i for i in range(len(self.cheats))
                           if not self.cheats[i].get("on")
                           and not is_header(self.cheats[i])
                           and not is_link(self.cheats[i])])

    def disable_all(self):
        self._disable_rows([i for i in range(len(self.cheats))])

    def write_once(self, i=None):
        if i is None:
            i = self._sel_index()
        if i is None:
            self.status.config(text="先在表格里选一行")
            return
        if not self._need_link():
            return
        c = self.cheats[i]
        if is_header(c):
            self.status.config(text="表头不能写内存")
            return
        if is_link(c):
            self.status.config(text="网址行没有写入值")
            return
        if (c.get("kind") or "") == "数值读取":
            self.status.config(text="数值读取项目没有写入值，用「读取一次」")
            return
        try:
            data = self._row_packed(c)
        except ValueError as e:
            self.status.config(text="× " + str(e))
            return
        n = self.n
        self.status.config(text="正在写入 %s…" % c["name"])

        def job():
            addr = self.eval_pointer(c["expr"])
            n.write(addr, data)
            back = (data if (c.get("kind") or "") == "数值修改/锁定"
                    else n.read(addr, len(data)))
            return addr, back

        def done(r):
            addr, back = r
            c["addr"] = addr
            c["now"] = back
            c["state"] = "已修改"
            c.pop("pending", None)
            self.render_table(keep=True)
            shown = format_typed(c["type"], back, self._row_hex(c))
            self.log("%s → 0x%X 写入一次：%s"
                     % (c["name"], addr, shown), "ok")
            self.status.config(text="已写入 0x%X = %s" % (addr, shown))

        self.run(job, done, None,
                 on_error=lambda m: self.status.config(text="× " + short_err(m)))

    def read_once(self):
        i = self._sel_index()
        if i is None:
            self.status.config(text="先在表格里选一行")
            return
        if not self._need_link():
            return
        c = self.cheats[i]
        if is_header(c):
            self.status.config(text="表头没有可读取的数值")
            return
        if is_link(c):
            self.status.config(text="网址行没有可读取的数值")
            return
        size = size_of(c["type"])
        n = self.n
        self.status.config(text="正在读取 %s…" % c["name"])

        def job():
            addr = self.eval_pointer(c["expr"])
            raw = n.read(addr, size)
            return addr, raw

        def done(r):
            addr, raw = r
            c["addr"] = addr
            c["now"] = raw
            c["state"] = "已读取"
            self.render_table(keep=True)
            shown = format_typed(c["type"], raw, self._row_hex(c))
            self.log("%s → 0x%X = %s（字节 %s）"
                     % (c["name"], addr, shown,
                        raw.hex(" ").upper()), "val")
            self.status.config(text="0x%X = %s" % (addr, shown))

        self.run(job, done, None,
                 on_error=lambda m: self.status.config(text="× " + short_err(m)))

    def copy_row_addr(self):
        i = self._sel_index()
        if i is None:
            return
        c = self.cheats[i]
        if not c.get("addr"):
            self.status.config(text="还没有地址（先读取一次）")
            return
        txt = "%X" % c["addr"]
        self.root.clipboard_clear()
        self.root.clipboard_append(txt)
        self.status.config(text="已复制地址 " + txt)

    def row_to_log(self):
        i = self._sel_index()
        if i is None:
            return
        c = self.cheats[i]
        self.log_expr.delete(0, "end")
        self.log_expr.insert(0, c["expr"])
        self.nb.select(self.t_log)
        self.status.config(text="日志目标已设为 " + c["expr"])

    # ---------------------------------------------------------------- 日志页
    def _build_log(self):
        f = self.t_log
        row = ttk.Frame(f)
        row.pack(fill="x")
        ttk.Label(row, text="目标指针").pack(side="left")
        self.log_expr = ttk.Entry(row, font=UI_FONT)
        self.log_expr.pack(side="left", fill="x", expand=True, padx=4)
        self.log_expr.insert(0, self.conf.get("log_expr") or TEST_EXPR)
        self.log_expr.bind("<Return>", lambda e: self.log_once())
        ttk.Button(row, text="用选中行", width=9,
                   command=self.log_use_selected).pack(side="left")
        ttk.Button(row, text="记一次", width=8,
                   command=self.log_once).pack(side="left", padx=4)
        ttk.Button(row, text="加入数据表", width=10,
                   command=self.log_add_to_table).pack(side="left")

        row2 = ttk.Frame(f)
        row2.pack(fill="x", pady=(6, 0))
        self.log_auto = tk.BooleanVar(value=bool(self.conf.get("log_auto", True)))
        ttk.Checkbutton(row2, text="定时读取", variable=self.log_auto).pack(side="left")
        Tip(row2.winfo_children()[-1], "按下面的间隔自动读 2 字节数值并记录")
        ttk.Label(row2, text="间隔").pack(side="left", padx=(12, 2))
        self.log_ms = ttk.Entry(row2, width=6)
        self.log_ms.insert(0, str(self.conf.get("log_ms") or 500))
        self.log_ms.pack(side="left")
        ttk.Label(row2, text="ms").pack(side="left", padx=(2, 0))
        self.log_change_only = tk.BooleanVar(
            value=bool(self.conf.get("log_change_only", True)))
        ttk.Checkbutton(row2, text="只在变化时记录",
                        variable=self.log_change_only).pack(side="left", padx=(14, 0))
        Tip(row2.winfo_children()[-1],
            "勾上：值没变就不写日志（状态行仍会更新）；\n不勾：每次读取都记一行")
        self.log_scroll = tk.BooleanVar(value=True)
        ttk.Checkbutton(row2, text="自动滚动",
                        variable=self.log_scroll).pack(side="left", padx=(14, 0))
        ttk.Button(row2, text="清空", width=6,
                   command=self.log_clear).pack(side="right")
        ttk.Button(row2, text="复制全部", width=9,
                   command=self.log_copy).pack(side="right", padx=4)

        self.log_lbl = ttk.Label(f, text="还没读取过", foreground="#6b7684")
        self.log_lbl.pack(fill="x", pady=(6, 0))

        wrap = ttk.Frame(f)
        wrap.pack(fill="both", expand=True, pady=(6, 0))
        self.logw = tk.Text(wrap, height=18, font=MONO, wrap="none",
                            background="#ffffff", foreground="#2b3440",
                            borderwidth=0, relief="flat", state="disabled",
                            highlightthickness=1,
                            highlightbackground=EDGE_LINE,
                            highlightcolor=BRAND_LIGHT, padx=6, pady=4)
        self.logw.tag_config("dim", foreground="#8a93a0")
        self.logw.tag_config("ok", foreground="#1a7f37")
        self.logw.tag_config("val", foreground="#12324f")
        self.logw.tag_config("chg", foreground=BRAND)
        self.logw.tag_config("err", foreground="#cf222e")
        vsb = thin_sb(wrap, "vertical", self.logw.yview)
        hsb = thin_sb(wrap, "horizontal", self.logw.xview)
        self.logw.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self.logw.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="we")
        wrap.rowconfigure(0, weight=1)
        wrap.columnconfigure(0, weight=1)

        if not self.conf.get("log_expr"):
            self.conf["log_expr"] = TEST_EXPR

    def log(self, text, tag=None):
        try:
            self.logw.config(state="normal")
            self.logw.insert("end", time.strftime("[%H:%M:%S] ") + text + "\n",
                             tag or ())
            self._log_lines += 1
            if self._log_lines > 3000:          # 太长就砍掉最早的 1000 行
                self.logw.delete("1.0", "1001.0")
                self._log_lines -= 1000
            if self.log_scroll.get():
                self.logw.see("end")
            self.logw.config(state="disabled")
        except tk.TclError:
            pass

    def log_clear(self):
        try:
            self.logw.config(state="normal")
            self.logw.delete("1.0", "end")
            self.logw.config(state="disabled")
        except tk.TclError:
            pass
        self._log_lines = 0
        self._log_prev = {}
        self._log_err = ""
        self.log_lbl.config(text="日志已清空")

    def log_copy(self):
        try:
            text = self.logw.get("1.0", "end").strip()
        except tk.TclError:
            return
        if not text:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.status.config(text="已复制 %d 行日志" % len(text.splitlines()))

    def log_use_selected(self):
        i = self._sel_index()
        if i is None:
            self.status.config(text="先在功能表里选一行")
            return
        c = self.cheats[i]
        self.log_expr.delete(0, "end")
        self.log_expr.insert(0, c["expr"])
        self.status.config(text="日志目标已设为 " + c["expr"])

    def log_add_to_table(self):
        """弹窗把日志目标地址加进数据表（可填映射数据、勾选显示描述部分）。"""
        expr = self.log_expr.get().strip()
        if not expr:
            self.status.config(text="日志目标是空的")
            return
        preset = {
            "name": "数值读取 %d" % (len(self.cheats) + 1),
            "kind": "数值读取", "expr": expr, "type": "2 字节",
            "hex": True, "show_text": False,
            "value": "", "code": expr, "on_value": "", "off_value": "",
            "options": [], "sel": 0, "on": False,
        }
        got = EditDialog(self, prefill=preset).show()
        if not got:
            return
        got["on"] = False
        self.cheats.append(got)
        self._sel = len(self.cheats) - 1
        self.render_table(keep=True)
        self.nb.select(self.t_table)
        self.status.config(text="已加入数据表：%s" % got["name"])
        self.log("加入数据表：%s → %s" % (got["name"], got["expr"]), "ok")
        self.refresh_addresses()

    def log_once(self):
        if not self._need_link():
            return
        text = self.log_expr.get().strip()
        if not text:
            self.status.config(text="日志目标是空的")
            return
        n = self.n

        def job():
            try:
                addr = self.eval_pointer(text)
                raw = n.read(addr, 2)
                return addr, raw, ""
            except Exception as e:          # noqa: BLE001
                return 0, None, short_err(e)

        def done(r):
            addr, raw, err = r
            self._log_result(text, addr, raw, err, force=True)
            if err:
                self.status.config(text="× " + err)
            else:
                self.status.config(text="已记录：%s = %s"
                                        % (text, hexs(int.from_bytes(raw, "little"), 2)))

        self.run(job, done, "正在读取…", on_error=None)

    def _log_result(self, expr, addr, raw, err, force=False):
        """固定的「指针 → 2 字节数值」日志格式（变化方向 + 差值）。

        force=True：手动读的时候即使没变化也记一行。
        """
        if err:
            if err != self._log_err:
                self._log_err = err
                self.log("× %s 读取失败：%s" % (expr, err), "err")
            self.log_lbl.config(text="读取失败：%s" % err)
            return
        self._log_err = ""
        if not raw:
            return
        v = int.from_bytes(raw, "little")
        h = hexs(v, len(raw))
        prev = self._log_prev.get(expr)
        self._log_prev[expr] = v
        same = prev == v
        self.log_lbl.config(
            text="%s  上次读取 0x%X = %s（%s）"
                 % (time.strftime("%H:%M:%S"), addr, h,
                    "未变" if same else "变化"))
        if same and self.log_change_only.get() and not force:
            return
        if prev is None:
            mark, tag = "首次", "val"
        elif same:
            mark, tag = "未变", "val"
        elif v > prev:
            mark, tag = "↑ +%d" % (v - prev), "chg"
        else:
            mark, tag = "↓ -%d" % (prev - v), "chg"
        self.log("%s → 0x%X = %s (%d)   %s" % (expr, addr, h, v, mark), tag)

    # ---------------------------------------------------------------- 关于
    def _about_pic(self, names, want=132):
        """读关于页的图片（优先 chetasimg），缩到 want 左右。Tk 只能整数倍缩小。"""
        for rel in names:
            path = resource_path(rel)
            if not os.path.exists(path):
                continue
            try:
                img = tk.PhotoImage(file=path)
            except tk.TclError:
                continue
            side = min(img.width(), img.height())
            fac = max(1, int(round(side / float(want))))
            if fac > 1:
                img = img.subsample(fac, fac)
            return img
        return None

    def _build_about(self):
        f = self.t_about
        bg = ttk.Style().lookup("TFrame", "background") or "#f0f0f0"

        head = tk.Frame(f, bg=bg)
        head.pack(fill="x", pady=(10, 6))
        logo = self._about_pic((os.path.join("chetasimg", "app.png"),
                                os.path.join("img", "app.png")), 132)
        art = self._about_pic((os.path.join("chetasimg", "img.png"),
                               os.path.join("img", "img.png")), 132)
        if logo:
            self._about_logo = logo            # 防止被回收
            tk.Label(head, image=logo, bg=bg, bd=0).pack(side="left", padx=(12, 0))
        if art:
            self._about_art = art
            tk.Label(head, image=art, bg=bg, bd=0).pack(side="right", padx=(0, 12))
        mid = tk.Frame(head, bg=bg)
        mid.pack(side="left", fill="both", expand=True)
        tk.Label(mid, text=APP_NAME, font=("Microsoft YaHei UI", 18, "bold"),
                 bg=bg).pack(pady=(26, 2))
        tk.Label(mid, text="v%s　by 露易娘 Ruimusume" % APP_VER,
                 foreground="#6b7684", font=("Microsoft YaHei UI", 10),
                 bg=bg).pack()

        for line in (
                "一个 Switch 金手指表小工具：同一张表、同一个指针表达式，三种连接方式。",
                "实机：Noexes（TCP 7331）/ sys-botbase（TCP 6000）",
                "模拟器：eden / yuzu 系 GDB Stub（127.0.0.1:6543）",
                "数值读取自动刷新；数值修改/锁定用「操作」列的按钮写入 / 锁定；开关功能用「操作」列开启 / 关闭。",
                "日志页可定时读取任意指针的 2 字节数值，只在变化时记录。",
                "指针支持 main / heap + 多级 [ ]，例：[[main+041F8688]+49A0]+31CEC"):
            tk.Label(f, text=line, font=("Microsoft YaHei UI", 10), bg=bg,
                     wraplength=760).pack(fill="x", pady=2)
        ttk.Separator(f).pack(fill="x", pady=(16, 10), padx=60)
        row = tk.Frame(f, bg=bg)
        row.pack()
        tk.Label(row, text="开发　", font=("Microsoft YaHei UI", 10),
                 bg=bg).pack(side="left")
        lb = tk.Label(row, text="露易娘 Ruimusume",
                      font=("Microsoft YaHei UI", 10, "underline"),
                      fg="#1a6fd4", bg=bg, cursor="hand2")
        lb.pack(side="left")
        lb.bind("<Button-1>", lambda e: webbrowser.open("https://github.com/Ruimusume"))
        tk.Label(f, text="配置保存在 NxCheats.json（脚本 / exe 旁边）",
                 foreground="#6b7684", font=("Microsoft YaHei UI", 9),
                 bg=bg).pack(pady=(10, 0))

    # ---------------------------------------------------------------- 连接
    def _ui_state(self):
        connected = self.n is not None
        busy = self._connecting
        st = "disabled" if (connected or busy) else "normal"
        for w in (self.ip, self.b_nx, self.b_bot, self.b_emu):
            try:
                w.config(state=st)
            except tk.TclError:
                pass
        try:
            self.b_disc.config(state="normal" if connected else "disabled")
        except tk.TclError:
            pass

    def connect(self, kind):
        if self.n is not None or self._connecting:
            return
        host = self.ip.get().strip() or DEFAULT_IP
        self.conf["ip"] = host
        self._save_conf()
        self._connecting = True
        self._ui_state()
        label = {"noexes": "Noexes %s:%d" % (host, NOEXES_PORT),
                 "botbase": "sys-botbase %s:%d" % (host, BOTBASE_PORT),
                 "emu": "模拟器 GDB %s:%d" % (GDB_HOST, GDB_PORT)}[kind]
        self.status.config(text="正在连接 " + label + "…")
        self.log("正在连接 " + label + " …", "dim")

        if kind == "emu":
            def job():
                link = GdbEmu()
                try:
                    link.prepare(note=lambda s: self.q.put(("status", s)))
                except Exception:
                    link.close()            # 半开的 GDB 连接要收干净
                    raise
                return link
        elif kind == "botbase":
            def job():
                link = Botbase(host)
                try:
                    link.prepare()
                except Exception:
                    link.close()
                    raise
                return link
        else:
            def job():
                link = Noexes(host)
                try:
                    link.prepare()
                except Exception:
                    link.close()            # 不关就会占着 Noexes 那唯一一条连接
                    raise
                return link

        self.run(job, self._on_connected, None, on_error=self._on_connect_fail)

    def _on_connected(self, link):
        self._connecting = False
        self.n = link
        self._ui_state()
        self._set_info()
        self.status.config(text="已连接：" + link.name, foreground=BRAND)
        self.log("已连接 %s" % link.name, "ok")
        self.log("  TID  = %s" % (("%016X" % link.tid) if link.tid else "-"))
        self.log("  MAIN = 0x%X" % (link.main_addr or 0))
        heap = heap_base_of(link)
        self.log("  HEAP = %s" % (("0x%X" % heap) if heap else "-"))
        if getattr(link, "bid", ""):
            self.log("  BID  = %s" % link.bid)
        for line in (getattr(link, "diag", None) or []):
            self.log("  " + str(line), "dim")      # 附加 / 映射过程，排错时有用
        self.render_table(keep=True)
        if not getattr(link, "bid", ""):
            # 三种后端都要抓 BID：实机先试只读段末尾，很快；找不到才小范围扫
            self._scan_bid(link)
        self._self_check(link)
        self._last_read = time.time()
        self.refresh_addresses(force=True)      # 新连接（可能换了游戏进程）全部重算

    def _self_check(self, link):
        """连上后验一次：main 能不能读、表里第一条指针能不能走通。

        失败不弹窗，只写日志：这样能分清是「连接 / 读内存不通」还是「指针偏移
        不是这个游戏 / 版本」。
        """
        main = getattr(link, "main_addr", 0) or 0
        row = next((c for c in self.cheats
                    if not is_header(c) and not is_link(c)), None)
        expr = str(row.get("expr") or "").strip() if row else ""
        size = size_of(row["type"]) if row else 2
        kind = (row.get("kind") or "") if row else ""
        n = self.n

        def job():
            out = {"main": "", "addr": 0, "raw": b"", "err": ""}
            if main:
                try:
                    n.read(main, 4)
                    out["main"] = "main 0x%X 可读" % main
                except Exception as e:          # noqa: BLE001
                    out["main"] = "main 0x%X 读不了：%s" % (main, short_err(e))
            if expr:
                try:
                    addr = self.eval_pointer(expr)
                    out["addr"] = addr
                    if kind != "数值修改/锁定":     # 该类别连接时也不抓值
                        out["raw"] = n.read(addr, size)
                except Exception as e:          # noqa: BLE001
                    out["err"] = short_err(e)
            return out

        def done(r):
            if r["main"]:
                self.log("自检：" + r["main"],
                         "ok" if "可读" in r["main"] else "err")
            if not expr:
                return
            if r["err"]:
                self.log("× 自检：%s 解析失败：%s" % (expr, r["err"]), "err")
                self.status.config(text="指针自检失败：%s" % r["err"])
            else:
                if kind == "数值修改/锁定":
                    self.log("自检：%s → 0x%X（仅解析地址，不读数值）"
                             % (expr, r["addr"]), "ok")
                    return
                v = int.from_bytes(r["raw"], "little")
                self.log("自检：%s → 0x%X = %s"
                         % (expr, r["addr"], hexs(v, len(r["raw"]))), "ok")

        self.run(job, done, None, on_error=None)

    def _scan_bid(self, link):
        """BID 只影响显示，慢一点没关系，丢后台读。"""
        def job():
            try:
                return link.build_bid() or ""
            except Exception:               # noqa: BLE001
                return ""

        def done(bid):
            if not bid or self.n is not link:
                return
            link.bid = bid
            self.log("  BID  = %s" % bid, "dim")
            self._set_info()

        self.run(job, done, None, on_error=None)

    def _on_connect_fail(self, msg):
        self._connecting = False
        self.n = None
        self._ui_state()
        self._set_info()
        self.status.config(text="× " + short_err(msg))
        self.log("× 连接失败：" + str(msg).replace("\n", " "), "err")
        show_error(self.root, "连接失败", msg)

    def _set_info(self):
        n = self.n
        if not n:
            self.l_tid.config(text="TID -")
            self.l_bid.config(text="BID -")
            self.info.config(text="main:- : heap:-")
            self.l_backend.config(text="未连接")
            return
        tid = "%016X" % n.tid if n.tid else "-"
        bid = (getattr(n, "bid", "") or "-").upper()
        self.l_tid.config(text="TID " + tid)
        self.l_bid.config(text="BID " + bid)
        heap = heap_base_of(n)
        parts = ["main:%s" % (("0x%X" % n.main_addr) if n.main_addr else "-"),
                 "heap:%s" % (("0x%X" % heap) if heap else "-")]
        self.info.config(text=" : ".join(parts))
        self.l_backend.config(text=n.name)

    def disconnect(self):
        if self._connecting:
            return
        link = self.n
        if not link:
            self._ui_state()
            return
        self.n = None
        self._job_gen += 1              # 旧任务的回调作废
        enabled = [c for c in self.cheats if c.get("on")]
        for c in self.cheats:
            c["on"] = False
        self.render_table(keep=True)
        self._ui_state()
        self._set_info()

        restorable = [c for c in enabled
                      if c.get("orig_addr") and c.get("orig")]
        if not restorable:
            self._close_link(link)
            self.status.config(text="已断开")
            self.log("已断开", "dim")
            return

        self.status.config(text="正在还原 %d 条原值再断开…" % len(restorable))

        def job():
            ok = 0
            for c in restorable:
                addr, orig = c.get("orig_addr") or 0, c.get("orig")
                if not addr or not orig:
                    continue
                try:
                    link.write(addr, orig)
                    ok += 1
                except Exception:           # noqa: BLE001
                    pass
            return ok

        def done(ok):
            self._close_link(link)
            self.log("断开前还原了 %d / %d 条原值" % (ok, len(restorable)),
                     "ok" if ok == len(restorable) else "err")
            self.status.config(text="已断开（还原 %d / %d 条）"
                                    % (ok, len(restorable)))

        self.run(job, done, None, on_error=lambda m: self._close_link(link))

    def _close_link(self, link):
        try:
            link.close()
        except Exception:                   # noqa: BLE001
            pass
        self._ui_state()
        self._set_info()
        for c in self.cheats:
            c["on"] = False
            c["orig"] = b""
            c["orig_addr"] = 0
            c["state"] = "-"
            c.pop("pending", None)
        self.render_table(keep=True)

    def on_close(self):
        """关窗口：能还原就还原，然后记下配置。"""
        try:
            self.conf["geometry"] = self.root.geometry()
            self.conf["col_widths"] = self._column_widths()
            self.conf["ip"] = self.ip.get().strip()
            self.conf["log_ms"] = self.log_ms.get().strip() or "500"
            self.conf["log_expr"] = self.log_expr.get().strip()
            self.conf["log_auto"] = bool(self.log_auto.get())
            self.conf["log_change_only"] = bool(self.log_change_only.get())
            self._save_conf()
        except (tk.TclError, ValueError):
            pass
        link = self.n
        self.n = None
        if link:
            enabled = [c for c in self.cheats if c.get("on")]

            def job():
                for c in enabled:
                    addr, orig = c.get("orig_addr") or 0, c.get("orig")
                    if not addr or not orig:
                        continue
                    try:
                        link.write(addr, orig)
                    except Exception:           # noqa: BLE001
                        pass

            t = threading.Thread(target=job, daemon=True)
            t.start()
            t.join(1.5)
            try:
                link.close()
            except Exception:               # noqa: BLE001
                pass
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    # ---------------------------------------------------------------- 后台队列
    def run(self, fn, done=None, busy=None, on_error=None):
        if busy:
            self.status.config(text=busy)
        gen = self._job_gen

        def work():
            try:
                r = fn()
            except (LinkError, ValueError, OSError) as e:
                if gen != self._job_gen:
                    return
                msg = str(e) or e.__class__.__name__
                self.q.put(("err", on_error or (lambda m: None), msg))
                return
            except Exception as e:                  # noqa: BLE001
                import traceback
                traceback.print_exc()
                if gen != self._job_gen:
                    return
                self.q.put(("err", on_error or (lambda m: None),
                            "%s: %s" % (type(e).__name__, e)))
                return
            if gen != self._job_gen:
                return
            self.q.put(("done", done, r))

        threading.Thread(target=work, daemon=True).start()

    def pump(self):
        for _ in range(120):
            try:
                item = self.q.get_nowait()
            except queue.Empty:
                break
            try:
                kind = item[0]
                if kind == "status":
                    self.status.config(text=item[1])
                elif kind == "done":
                    cb = item[1]
                    if cb:
                        cb(item[2])
                elif kind == "err":
                    cb = item[1]
                    if cb:
                        cb(item[2])
                    else:
                        self.status.config(text="× " + short_err(item[2]))
                elif kind == "loop":
                    self._loop_done(item[1])
                elif kind == "log":
                    self.log(item[1], item[2] if len(item) > 2 else None)
            except Exception:                   # noqa: BLE001
                pass
        self.root.after(60, self.pump)

    # ---------------------------------------------------------------- 锁值 / 日志循环
    @staticmethod
    def _ms(entry, default):
        try:
            return max(50, int(entry.get()))
        except (ValueError, tk.TclError):
            return default

    def _lock_ms(self):
        return LOCK_MS

    def _log_ms(self):
        return self._ms(self.log_ms, 500)

    def _read_ms(self):
        return AUTO_READ_MS

    def _loop_tick(self):
        self._loop_job = None
        try:
            if self.n is not None and not self._busy:
                now = time.time()
                acts = []
                if now - self._last_lock >= self._lock_ms() / 1000.0:
                    acts = [(i, c) for i, c in enumerate(self.cheats)
                            if c.get("on")]
                    if acts:
                        self._last_lock = now
                expr = self.log_expr.get().strip()
                logit = bool(self.log_auto.get() and expr and
                             now - self._last_log >= self._log_ms() / 1000.0)
                if logit:
                    self._last_log = now
                reads = []
                addrs = []
                if now - self._last_read >= self._read_ms() / 1000.0:
                    reads = [(i, c) for i, c in enumerate(self.cheats)
                             if (c.get("kind") or KINDS[0]) == "数值读取"
                             and not c.get("on")
                             and str(c.get("expr") or "").strip()]
                    # 修改/锁定行也要跟地址：只重算指针，不刷新当前值
                    addrs = [(i, c) for i, c in enumerate(self.cheats)
                             if (c.get("kind") or "") == "数值修改/锁定"
                             and not c.get("on")
                             and str(c.get("expr") or "").strip()]
                    if reads or addrs:
                        self._last_read = now
                if acts or logit or reads or addrs:
                    self._busy = True
                    threading.Thread(target=self._loop_thread,
                                     args=(acts, expr if logit else None,
                                           reads, addrs),
                                     daemon=True).start()
        except tk.TclError:
            pass
        finally:
            try:
                self._loop_job = self.root.after(80, self._loop_tick)
            except tk.TclError:
                pass

    def _loop_thread(self, acts, log_expr, reads=None, addrs=None):
        """锁值 / 日志 / 数值刷新循环的线程入口：结果必须投回队列。"""
        try:
            res = self._loop_work(acts, log_expr, reads, addrs)
        except Exception as e:                  # noqa: BLE001
            res = {"rows": [], "reads": [], "addrs": [], "log": None,
                   "expr": log_expr or "", "fatal": short_err(e)}
        self.q.put(("loop", res))

    def _loop_work(self, acts, log_expr, reads=None, addrs=None):
        n = self.n
        res = {"rows": [], "reads": [], "addrs": [], "log": None,
               "expr": log_expr or ""}
        if n is None:
            return res
        for i, c in acts:
            try:
                data = c.get("wb")
                if not data:
                    raise ValueError("锁定值还没准备好，先解锁再锁定")
                addr = self.eval_pointer(c["expr"])
                n.write(addr, data)
                # 数值修改/锁定 只单向发送，不回读
                raw = (data if (c.get("kind") or "") == "数值修改/锁定"
                       else n.read(addr, len(data)))
                res["rows"].append((i, addr, raw, ""))
            except Exception as e:              # noqa: BLE001
                res["rows"].append((i, 0, None, short_err(e)))
        if log_expr:
            try:
                addr = self.eval_pointer(log_expr)
                raw = n.read(addr, 2)
                res["log"] = (addr, raw, "")
            except Exception as e:              # noqa: BLE001
                res["log"] = (0, None, short_err(e))
        for i, c in (reads or []):
            try:
                addr = self.eval_pointer(c["expr"])
                raw = n.read(addr, size_of(c["type"]))
                res["reads"].append((i, addr, raw, ""))
            except Exception as e:              # noqa: BLE001
                res["reads"].append((i, 0, None, short_err(e)))
        for i, c in (addrs or []):
            try:
                a = self.eval_pointer(c["expr"])
                res["addrs"].append((i, a, ""))
            except Exception as e:              # noqa: BLE001
                res["addrs"].append((i, 0, short_err(e)))
        return res

    def _loop_done(self, res):
        self._busy = False
        if res.get("fatal"):
            self.log("× 锁值循环出错：%s" % res["fatal"], "err")
        for i, addr, raw, err in res.get("rows", []):
            if not 0 <= i < len(self.cheats):
                continue
            c = self.cheats[i]
            if not c.get("on"):          # 已经解锁：忽略旧的锁值结果
                continue
            if err:
                c["state"] = "× " + err[:18]
                self._cell(i, "state", c["state"])
                if self._log_err != err:
                    self._log_err = err
                    self.log("× %s 锁值失败：%s" % (c["name"], err), "err")
                continue
            c["addr"] = addr
            kind = c.get("kind") or ""
            if kind != "数值修改/锁定":
                c["now"] = raw
                self._cell(i, "now", self._fmt_raw(c, raw))
            c["state"] = "锁定中"
            self._cell(i, "addr", fmt_addr(addr))
            self._cell(i, "state", "锁定中")
        for i, addr, raw, err in res.get("reads", []):
            if not 0 <= i < len(self.cheats):
                continue
            c = self.cheats[i]
            if err:
                if c.get("_read_err") != err:
                    c["_read_err"] = err
                    self.log("× %s 刷新失败：%s" % (c["name"], err), "err")
                c["state"] = "× " + err[:18]
                self._cell(i, "state", c["state"])
                continue
            c.pop("_read_err", None)
            c["addr"] = addr
            c["now"] = raw or b""
            kind = c.get("kind") or ""
            state = "已读取" if kind == "数值读取" else (c.get("state") or "-")
            if str(state).startswith("×"):
                state = "-"
            c["state"] = state
            self._cell(i, "addr", fmt_addr(addr))
            if not (kind == "数值修改/锁定" and c.get("pending")):
                self._cell(i, "now", self._fmt_num(c, raw))
            if kind == "数值读取":
                self._cell(i, "value",
                           (self._map_text(c, raw)
                            if c.get("show_text") else "") or "-")
            self._cell(i, "state", state)
        for i, addr, err in res.get("addrs", []):
            if err or not addr or not 0 <= i < len(self.cheats):
                continue
            c = self.cheats[i]
            if c.get("on"):          # 锁值中的行由锁值循环更新地址
                continue
            if c.get("addr") != addr:
                c["addr"] = addr
                self._cell(i, "addr", fmt_addr(addr))
        lg = res.get("log")
        if lg:
            self._log_result(res.get("expr", ""), lg[0], lg[1], lg[2])

    def _cell(self, i, col, text):
        iid = str(i)
        try:
            if self.tree.exists(iid):
                self.tree.set(iid, col, text)
        except tk.TclError:
            pass

    def refresh_addresses(self, force=False):
        """把每行的指针表达式解析成地址（顺带读一次当前值），填进表格。

        force=True（连接设备 / 「刷新地址」按钮）：已有地址也重算；
        其他情况只补还没算过的行。锁值中的行由锁值循环自己更新，跳过。
        """
        if not self.n:                     # 没连接就静默跳过，别把状态栏的提示顶掉
            return
        n = self.n
        rows = []
        for i, c in enumerate(self.cheats):
            if not str(c.get("expr") or "").strip() or c.get("on"):
                continue
            if force or not c.get("addr"):
                rows.append((i, c))
        if not rows:
            return
        self.status.config(text="正在解析地址…")

        def job():
            out = []
            for i, c in rows:
                try:
                    a = self.eval_pointer(c["expr"])
                except Exception as e:              # noqa: BLE001
                    out.append((i, 0, b"", short_err(e)))
                    continue
                raw, rerr = b"", ""
                if (c.get("kind") or "") != "数值修改/锁定":   # 该类别只算地址
                    try:
                        raw = n.read(a, size_of(c["type"]))
                    except Exception as e:              # noqa: BLE001
                        rerr = short_err(e)
                out.append((i, a, raw, rerr))
            return out

        def done(res):
            ok = 0
            for i, a, raw, err in res:
                if not 0 <= i < len(self.cheats):
                    continue
                c = self.cheats[i]
                if not a:
                    c["addr"] = 0
                    c["now"] = b""
                    self._cell(i, "addr", "-")
                    if not ((c.get("kind") or "") == "数值修改/锁定"
                            and c.get("pending")):
                        self._cell(i, "now", "-")
                    if (c.get("kind") or "") == "数值读取":
                        self._cell(i, "value", "-")
                    continue
                c["addr"] = a
                c["now"] = raw or b""
                self._cell(i, "addr", fmt_addr(a))
                kind = c.get("kind") or ""
                if kind == "数值读取":
                    self._cell(i, "now", self._fmt_num(c, raw))
                    self._cell(i, "value",
                               (self._map_text(c, raw)
                                if c.get("show_text") else "") or "-")
                elif kind == "数值修改/锁定":
                    if not c.get("pending"):
                        self._cell(i, "now", self._fmt_num(c, raw))
                else:
                    self._cell(i, "now", self._fmt_raw(c, raw))
                ok += 1
            self.status.config(text="解析地址：%d / %d 条成功" % (ok, len(res)))

        self.run(job, done, None,
                 on_error=lambda m: self.status.config(text="× " + short_err(m)))

    # ---------------------------------------------------------------- 导入 / 导出
    def _last_dir(self):
        d = self.conf.get("last_dir")
        return d if d and os.path.isdir(d) else HERE

    def import_cheats(self):
        """加载 NCT（XML）；会替换当前表。"""
        from tkinter import filedialog
        path = filedialog.askopenfilename(
            parent=self.root, title="加载 NCT 表", initialdir=self._last_dir(),
            filetypes=[("NCT 表", "*.nct"), ("所有文件", "*.*")])
        if not path:
            return
        meta = {}
        try:
            items = load_nct(path, meta)
        except (OSError, ValueError, ET.ParseError) as e:
            show_error(self.root, "加载失败", str(e))
            return
        if not items:
            show_error(self.root, "加载失败", "文件里没有可用的项目")
            return
        if self.cheats and not ask_yesno(
                self.root, "加载",
                "载入会替换当前表（现有 %d 个项目），继续？" % len(self.cheats)):
            return
        self.cheats = items
        self.datasets = meta.get("datasets") or {}
        game = meta.get("game") or {}
        try:
            self.game_tid = int(str(game.get("tid") or "0"), 16)
        except ValueError:
            self.game_tid = 0
        self.game_bid = str(game.get("bid") or "")
        self._sel = 0
        self.render_table(keep=True)
        if meta.get("columns"):
            self._apply_column_widths(meta["columns"])
            self.conf["col_widths"] = self._column_widths()
        self.conf["last_dir"] = os.path.dirname(path)
        self._save_conf()
        self.status.config(text="已加载 %d 个项目" % len(items))
        self.log("已从 %s 加载 %d 个项目"
                 % (os.path.basename(path), len(items)), "ok")
        self.refresh_addresses()

    def manage_datasets(self):
        DataSetDialog(self).show()
        self.render_table(keep=True)

    def refresh_dataset(self, name):
        """数据管理里的一组数据改了：同步所有引用它的项目。"""
        opts = [dict(o) for o in (self.datasets.get(name) or [])]
        for c in self.cheats:
            if c.get("data_ref") != name:
                continue
            c["options"] = [dict(o) for o in opts]
            if c["options"]:
                c["sel"] = min(max(0, int(c.get("sel") or 0)),
                               len(c["options"]) - 1)
            else:
                c["sel"] = 0
            got_size, err = data_options_size(opts)
            if not err and got_size:
                if options_are_byte_arrays(opts):
                    c["type"] = "%s(%d)" % (BYTE_ARRAY, got_size)
                elif not (is_float_type(c.get("type"))
                          and size_of(c.get("type")) == got_size):
                    c["type"] = TYPE_NAME_OF[got_size]
            if c["options"]:
                cur_ok = False
                try:
                    want = parse_typed(c.get("value") or "", c["type"], True)
                    for o in c["options"]:
                        if parse_typed(o["value"], c["type"], True) == want:
                            cur_ok = True
                            break
                except ValueError:
                    cur_ok = False
                if not cur_ok:
                    c["value"] = c["options"][0]["value"]
                    c["sel"] = 0
                    c.pop("pending", None)
            try:
                c["wb"] = self._row_packed(c)
            except (ValueError, KeyError):
                c["wb"] = b""
        self.render_table(keep=True)

    def rename_dataset(self, old, new):
        if old not in self.datasets or not new or new in self.datasets:
            return
        self.datasets[new] = self.datasets.pop(old)
        for c in self.cheats:
            if c.get("data_ref") == old:
                c["data_ref"] = new
        self.render_table(keep=True)

    def export_cheats(self):
        """保存为 NCT（XML）；文件名默认用当前设备的 TID。"""
        from tkinter import filedialog
        if not self.cheats:
            self.status.config(text="表里没有项目")
            return
        n = self.n
        conn_tid = int(getattr(n, "tid", 0) or 0) if n else 0
        conn_bid = str(getattr(n, "bid", "") or "") if n else ""
        tid = conn_tid or self.game_tid
        bid = conn_bid or self.game_bid
        path = filedialog.asksaveasfilename(
            parent=self.root, title="保存 NCT 表", initialdir=self._last_dir(),
            initialfile=table_default_name(conn_tid), defaultextension=".nct",
            filetypes=[("NCT 表", "*.nct"), ("所有文件", "*.*")])
        if not path:
            return
        try:
            save_nct(path, self.cheats, tid, bid,
                     self._column_widths(), self.datasets)
        except OSError as e:
            show_error(self.root, "保存失败", str(e))
            return
        self.conf["last_dir"] = os.path.dirname(path)
        self._save_conf()
        self.status.config(text="已保存到 " + path)
        self.log("已保存 %d 个项目到 %s（TID %s）"
                 % (len(self.cheats), os.path.basename(path),
                    ("%016X" % tid) if tid else "-"), "ok")

    # ---------------------------------------------------------------- 配置
    def _load_conf(self):
        try:
            with open(CONF, encoding="utf-8") as fp:
                d = json.load(fp)
                return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _load_cheats(self):
        items = self.conf.get("cheats")
        if isinstance(items, list) and items:
            # 旧版把表存在 config 里：读一次 + 备份成文件，之后配置不再存表
            bak = os.path.join(HERE, "NxCheats_old_cheats.json")
            if not os.path.exists(bak):
                try:
                    with open(bak, "w", encoding="utf-8") as fp:
                        json.dump({"cheats": items}, fp, ensure_ascii=False,
                                  indent=2)
                except OSError:
                    pass
            for it in items:
                got = entry_from_dict(it, "项目")
                if got:
                    self.cheats.append(got)
        self._sel = 0

    def _save_conf(self):
        # 项目表不进 config：用工具栏的「保存 / 加载」管理
        self.conf.pop("cheats", None)
        for old in ("lock_ms", "read_ms", "hex", "auto_read"):
            self.conf.pop(old, None)
        try:
            with open(CONF, "w", encoding="utf-8") as fp:
                json.dump(self.conf, fp, ensure_ascii=False, indent=2)
        except OSError:
            pass


def main():
    root = tk.Tk()
    root.withdraw()                  # 避免 Tk 默认小窗先闪一下
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
