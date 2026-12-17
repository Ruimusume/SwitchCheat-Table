import ctypes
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

try:
    from ctypes import wintypes as wt
except ImportError:
    wt = None

APP_NAME = "Switch Cheats Table (Noexes / sys-botbase / Emu)"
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
SWITCH_KIND = "开关功能"
ASM_KIND = "多代码开关（ASM）"
SWITCH_CHEAT_KIND = "Switch金手指"
KINDS = ("数值读取", "数值修改/锁定", SWITCH_KIND, ASM_KIND,
         SWITCH_CHEAT_KIND)
MODES = ("修改", "锁定")
KIND_ALIASES = {"下拉列表": "数值修改/锁定",
                "ASM开关": ASM_KIND, "多代码开关": ASM_KIND,
                "Swtich金手指": SWITCH_CHEAT_KIND}
KIND_DISPLAY = {ASM_KIND: "ASM开关"}


def norm_kind(kind):
    """旧类别兼容：下拉列表 → 数值修改/锁定。"""
    k = KIND_ALIASES.get(str(kind or ""), str(kind or ""))
    return k if k in KINDS else KINDS[0]


def is_switch_kind(kind):
    """开关功能 / 多代码开关（ASM）：左关右开、单按钮切换。"""
    return norm_kind(kind) in (SWITCH_KIND, ASM_KIND)


def is_asm_kind(kind):
    return norm_kind(kind) == ASM_KIND


def is_switch_cheat_kind(kind):
    return norm_kind(kind) == SWITCH_CHEAT_KIND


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


if getattr(sys, "frozen", False):      # 打包成 exe 后：配置放在 exe 旁边
    HERE = os.path.dirname(os.path.abspath(sys.executable))
else:
    HERE = os.path.dirname(os.path.abspath(__file__))
CONF = os.path.join(HERE, "SwitchCheatsTable.json")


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
    """连接 / 协议层面的错误（UI 统一捕获后提示）。"""

    def __init__(self, msg, rc=None):
        Exception.__init__(self, msg)
        self.rc = rc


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


def _split_expr_space_value(line):
    """尝试把「指针表达式 十六进制数值」拆开（Tab / 空格分隔）。

    不是这种写法时返回 ("", "")；普通带空格的表达式如「main + 100」不会误判。
    """
    parts = str(line or "").rsplit(None, 1)
    if len(parts) != 2:
        return "", ""
    cand_expr, cand_val = parts[0].strip(), parts[1].strip()
    vt = cand_val.replace("_", "")
    if vt.lower().startswith("0x"):
        vt = vt[2:]
    if not vt or not re.match(r"^[0-9A-Fa-f]+$", vt):
        return "", ""
    expr = "".join(cand_expr.split())
    if not expr or validate_project_expr(expr):
        return "", ""
    return expr, cand_val


def _strip_code_lines(text):
    """按行去掉 # 注释和空行，返回清理后的非空行。"""
    lines = []
    for rawline in str(text or "").splitlines():
        s = rawline.split("#", 1)[0].strip()
        if s:
            lines.append(s)
    return lines


def _all_code_words(lines):
    """每一行都是 8 位十六进制金手指字时返回合并后的字列表，否则返回 None。"""
    words = []
    for ln in lines:
        toks = ln.split()
        if not all(CODE_WORD.match(t) for t in toks):
            return None
        words.extend(toks)
    return words


def parse_project_code(text):
    """解析项目的「代码 / 地址」输入。

    两种写法都支持：
      1) 指针表达式：[[main+041F8688]+49A0]+31CEC、main+100、heap+1200
      2) 大气层金手指：04000000 0050A1B2 00000003（只取第一条 0 型静态写入）

    返回 (expr, size, value, is_code, err)。size=0 表示是指针表达式。
    """
    lines = _strip_code_lines(text)
    if not lines:
        return "", 0, None, False, "代码 / 地址是空的"
    words = _all_code_words(lines)
    if words is not None:
        if not words:
            return "", 0, None, True, "代码是空的"
        return _parse_cheat_words(words)
    for ln in lines:
        sp_expr, sp_val = _split_expr_space_value(ln)
        if sp_expr:
            return "", 0, None, False, (
                "格式有误：地址后面的数值 %s 只支持在「开关功能」里使用"
                % sp_val)
    expr = "".join(str(text).split())
    verr = validate_project_expr(expr)
    if verr:
        return "", 0, None, False, verr
    return expr, 0, None, False, ""


def parse_switch_code(text):
    """开关功能的「代码 / 地址」解析。

    在普通指针表达式 / 大气层金手指代码之外，支持表达式后面用 Tab、冒号或
    空格跟一个十六进制数值，并自动按数值位数确定字节宽度：

        [[main+041F8688]+4AD0]+5ED0A\t7800
        [[main+041F8688]+4AD0]+5ED0A:7800
        [[main+041F8688]+4AD0]+5ED0A 7800

    返回 (expr, size, value, is_code, err)。size=0 表示没带字节宽度。
    """
    lines = _strip_code_lines(text)
    if not lines:
        return "", 0, None, False, "代码 / 地址是空的"
    words = _all_code_words(lines)
    if words is not None:
        if not words:
            return "", 0, None, True, "代码是空的"
        return _parse_cheat_words(words)
    line = lines[0]
    marks = [(line.find(sep), sep) for sep in (":", "\t")
             if line.find(sep) >= 0]
    if marks:
        pos, _sep = min(marks)
        expr_part, val_part = line[:pos].strip(), line[pos + 1:].strip()
    else:
        expr_part, val_part = line, ""
        sp_expr, sp_val = _split_expr_space_value(line)
        if sp_expr:
            expr_part, val_part = sp_expr, sp_val
    expr = "".join(expr_part.split())
    verr = validate_project_expr(expr)
    if verr:
        return "", 0, None, False, verr
    if not val_part:
        return expr, 0, None, False, ""
    vt = val_part.strip().replace("_", "")
    if vt.lower().startswith("0x"):
        vt = vt[2:]
    if not vt or not re.match(r"^[0-9A-Fa-f]+$", vt):
        return "", 0, None, False, "数值不是十六进制：%s" % val_part
    size = _fit_size((len(vt) + 1) // 2)
    if not size:
        return "", 0, None, False, "数值超过 8 字节"
    return expr, size, int(vt, 16), False, ""


def _asm_entry(expr, width, val):
    typ = TYPE_NAME_OF.get(width)
    if not typ:
        return None, "不支持的字节宽度：%d" % width
    return {"expr": expr, "type": typ, "value": hexs(val, width)}, ""


def _parse_cheat_writes(words):
    """走一遍大气层金手指词表，取出全部写入操作（可多段）。

    返回 (writes, err)，writes 是 [(expr, width, value), ...]。
    支持 0 型静态写入、4/5/7 型寄存器运算和 6 型写内存。
    """
    cur = {}
    writes = []
    i, n = 0, len(words)
    steps = 0
    while i < n:
        steps += 1
        if steps > 256:
            return [], "代码太长（超过 256 条）"
        w = int(words[i], 16)
        t = (w >> 28) & 0xF
        width = (w >> 24) & 0xF or 4
        m = (w >> 20) & 0xF
        r = (w >> 16) & 0xF
        if t == 0x0:                 # 静态写入
            if i + 1 >= n:
                return [], "0 型代码不完整（缺偏移）"
            off = ((w & 0xFF) << 32) | int(words[i + 1], 16)
            if m not in (0, 1):
                return [], "只支持 main（0）/ heap（1）区域"
            base = "main" if m == 0 else "heap"
            need = 4 if width == 8 else 3
            if i + need > n:
                return [], "0 型代码不完整（缺写入值）"
            val = int(words[i + 2], 16)
            if width == 8:
                val = (val << 32) | int(words[i + 3], 16)
            writes.append(("%s+%X" % (base, off), width, val))
            i += need
            continue
        if t == 0x4:                 # 寄存器 = 常数
            if i + 2 >= n:
                return [], "4 型代码不完整"
            cur[r] = "%X" % ((int(words[i + 1], 16) << 32) | int(words[i + 2], 16))
            i += 3
            continue
        if t == 0x5:                 # 寄存器 = 读内存（指针）
            if i + 1 >= n:
                return [], "5 型代码不完整（缺偏移）"
            mode = (w >> 12) & 0xF
            off = ((w & 0xFF) << 32) | int(words[i + 1], 16)
            if mode == 0:
                base = {0: "main", 1: "heap"}.get(m)
                if not base:
                    return [], "只支持 main / heap 起始"
                cur[r] = "[%s+%X]" % (base, off)
            elif mode == 1:
                if r not in cur:
                    return [], "R%d 还没赋值" % r
                cur[r] = "[%s+%X]" % (cur[r], off)
            elif mode == 2:
                rr = (w >> 8) & 0xF
                if rr not in cur:
                    return [], "R%d 还没赋值" % rr
                cur[r] = "[%s+%X]" % (cur[rr], off)
            else:
                return [], "5 型只支持模式 0/1/2"
            i += 2
            continue
        if t == 0x7:                 # 寄存器运算（老式）
            c = (w >> 12) & 0xF
            if i + 1 >= n or r not in cur:
                return [], "7 型代码不完整或寄存器未赋值"
            val = int(words[i + 1], 16)
            if c == 0:
                cur[r] = "%s+%X" % (cur[r], val)
            elif c == 1:
                cur[r] = "%s-%X" % (cur[r], val)
            else:
                return [], "7 型只支持加 / 减"
            i += 2
            continue
        if t == 0x6:                 # 把值写进寄存器指向的地址
            if i + 2 >= n or r not in cur:
                return [], "6 型代码不完整或寄存器未赋值"
            if (w >> 8) & 0xF:
                return [], "6 型暂不支持偏移寄存器"
            val = (int(words[i + 1], 16) << 32) | int(words[i + 2], 16)
            writes.append((cur[r], width, val))
            i += 3
            continue
        return [], "暂不支持 %X 型代码" % t
    if not writes:
        return [], "代码里没有可用的写入地址"
    return writes, ""


def parse_asm_code(text):
    """解析多代码开关（ASM）的代码 / 地址（多行、多地址）。

    支持：
      - 大气层金手指静态写入（04000000 addr value / 08000000 addr v1 v2）
        与指针链写入（58000000 ... 64000000 ...），可多行多段
      - 每行一个「指针表达式 + 值」（Tab / 冒号 / 空格分隔）

    返回 (writes, err)，writes = [{"expr", "type", "value"}, ...]。
    """
    lines = _strip_code_lines(text)
    if not lines:
        return [], "代码 / 地址是空的"
    writes = []
    words = _all_code_words(lines)
    if words is not None:
        raw_writes, err = _parse_cheat_writes(words)
        if err:
            return [], err
        for expr, width, val in raw_writes:
            entry, eerr = _asm_entry(expr, width, val)
            if eerr:
                return [], eerr
            writes.append(entry)
        return writes, ""
    for no, ln in enumerate(lines, 1):
        if all(CODE_WORD.match(t) for t in ln.split()):
            raw_writes, err = _parse_cheat_writes(ln.split())
            if err:
                return [], "第 %d 行：%s" % (no, err)
            for expr, width, val in raw_writes:
                entry, eerr = _asm_entry(expr, width, val)
                if eerr:
                    return [], "第 %d 行：%s" % (no, eerr)
                writes.append(entry)
            continue
        expr, size, val, _is, err = parse_switch_code(ln)
        if err:
            return [], "第 %d 行：%s" % (no, err)
        if not size or val is None:
            return [], "第 %d 行：缺少数值（每行都要有地址和值）" % no
        typ = TYPE_NAME_OF.get(size)
        if not typ:
            return [], "第 %d 行：不支持的字节宽度" % no
        writes.append({"expr": expr, "type": typ, "value": hexs(val, size)})
    if not writes:
        return [], "代码里没有可用的地址"
    return writes, ""


def switch_opcode_len(words, i):
    """Switch 金手指指令占多少个 32 位字；不完整或未知返回 0。"""
    left = len(words) - i
    if left <= 0:
        return 0
    w = words[i]
    t, width = w >> 28, (w >> 24) & 0xF

    def vm_int(bits):
        return 2 if bits == 8 else 1

    if t in (0x0, 0x1):
        n = 2 + vm_int(width)
    elif t in (0x2, 0x8):
        n = 1
    elif t == 0x3:
        n = 2 if width == 0 else 1
    elif t in (0x4, 0x6):
        n = 3
    elif t in (0x5, 0x7):
        n = 2
    elif t == 0x9:
        n = 1 + (vm_int(width) if (w >> 8) & 0xF else 0)
    elif t == 0xA:
        n = 2 if (w >> 8) & 0xF in (2, 4, 5) else 1
    elif t == 0xC:
        sub = (w >> 24) & 0xF
        if sub == 0:
            x = (w >> 8) & 0xF
            n = (1 + vm_int((w >> 20) & 0xF) if x == 4
                 else (2 if x in (0, 2) else 1))
        elif sub in (1, 2, 3):
            n = 1
        elif sub == 4:
            n = 3
        else:
            return 0
    elif t == 0xF:
        if (w >> 24) & 0xF != 0xF:
            return 0
        sub = (w >> 20) & 0xF
        if sub in (0, 1):
            n = 1
        elif sub == 0xF:
            n = 2 if (w >> 8) & 0xF in (0, 2) else 1
        else:
            return 0
    else:
        return 0
    return n if n <= left else 0


def _sw_is_code_store(w):
    return (w & 0xFFFEFF00) == 0x04000000


def switch_parse_code_patch(words):
    """Breeze 的代码补丁格式：C046E5E0 原指令… 20000000 后写补丁值。

    返回 patches 列表（header / offset / original / hack），不是这种格式返回 None。
    """
    n = len(words)
    if not n:
        return None
    i = 0
    if words[0] >> 28 == 0x8:
        i = 1
    elif n >= 3 and words[0] >> 24 == 0xC4:
        i = 3
    if i >= n or words[i] != 0xC046E5E0:
        return None
    i += 1
    patches = []
    while i < n and words[i] != 0x20000000:
        if i + 3 > n or not _sw_is_code_store(words[i]):
            return None
        p = {"header": words[i], "offset": words[i + 1],
             "original": words[i + 2], "hack": 0}
        if any(q["header"] == p["header"] and q["offset"] == p["offset"]
               for q in patches):
            return None
        patches.append(p)
        i += 3
    if i >= n or not patches:
        return None
    i += 1
    written = [False] * len(patches)
    while i < n:
        step = switch_opcode_len(words, i)
        if step == 0:
            return None
        if step == 3 and _sw_is_code_store(words[i]):
            for k, p in enumerate(patches):
                if p["header"] == words[i] and p["offset"] == words[i + 1]:
                    p["hack"] = words[i + 2]
                    written[k] = True
        i += step
    if not all(written):
        return None
    return patches


def _parse_switch_cheat_text(text):
    """Switch 金手指文本 → (title, words, err)。支持单条 [名称] 块，可省略名称。"""
    raw = str(text or "")
    blocks, loose = [], []
    cur = None
    for lineno, rawline in enumerate(raw.splitlines(), 1):
        line = rawline.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        m = re.match(r"^\[(.*)\]$", line)
        if m:
            cur = {"name": m.group(1).strip(), "words": []}
            blocks.append(cur)
            continue
        if re.match(r"^\{.*\}$", line):
            return "", [], "暂不支持主代码（{…}）"
        code_part = line.split("//", 1)[0].strip()
        if not code_part:
            continue
        for tok in code_part.split():
            if not re.fullmatch(r"[0-9A-Fa-f]{8}", tok):
                return "", [], ("第 %d 行不是有效的 Switch 金手指码：%s"
                               % (lineno, rawline.strip()))
            (cur["words"] if cur is not None else loose).append(int(tok, 16))
    if blocks:
        if loose:
            return "", [], "金手指码要写在 [名称] 下面"
        if len(blocks) > 1:
            return "", [], "一次只能填一条 Switch 金手指（检测到多个 [名称]）"
        if not blocks[0]["words"]:
            return "", [], "金手指代码是空的"
        return blocks[0]["name"], blocks[0]["words"], ""
    if not loose:
        return "", [], "金手指代码是空的"
    return "", loose, ""


def _sw_cond(c, a, b):
    if c == 1:
        return a > b
    if c == 2:
        return a >= b
    if c == 3:
        return a < b
    if c == 4:
        return a <= b
    if c == 5:
        return a == b
    if c == 6:
        return a != b
    raise ValueError("不支持的条件码 %d" % c)


def _sw_math(op, a, b, width):
    if width not in (1, 2, 4, 8):
        raise ValueError("不支持的运算宽度 %d" % width)
    bits = width * 8
    mask = (1 << bits) - 1
    a &= mask
    if op in (10, 11, 12, 13):
        if width == 4:
            fmt = "<f"
        elif width == 8:
            fmt = "<d"
        else:
            raise ValueError("浮点运算需要 4 或 8 字节")
        fa = struct.unpack(fmt, a.to_bytes(width, "little"))[0]
        fb = struct.unpack(fmt, (b & mask).to_bytes(width, "little"))[0]
        if op == 10:
            v = fa + fb
        elif op == 11:
            v = fa - fb
        elif op == 12:
            v = fa * fb
        else:
            if fb == 0:
                raise ValueError("浮点除以 0")
            v = fa / fb
        return int.from_bytes(struct.pack(fmt, v), "little")
    b &= mask
    if op == 0:
        v = a + b
    elif op == 1:
        v = a - b
    elif op == 2:
        v = a * b
    elif op == 3:
        v = a << (b & 63)
    elif op == 4:
        v = a >> (b & 63)
    elif op == 5:
        v = a & b
    elif op == 6:
        v = a | b
    elif op == 7:
        v = ~a
    elif op == 8:
        v = a ^ b
    elif op == 9:
        v = a
    else:
        raise ValueError("不支持的运算 %d" % op)
    return v & mask


class SwitchCheatProgram(object):
    """一条 Switch（Atmosphère / Breeze）金手指代码。"""

    def __init__(self, text):
        title, words, err = _parse_switch_cheat_text(text)
        if err:
            raise ValueError(err)
        if not words:
            raise ValueError("金手指代码是空的")
        self.title = title
        self.words = words
        self.ops = []
        i = 0
        while i < len(words):
            step = switch_opcode_len(words, i)
            if not step:
                raise ValueError("第 %d 个字的指令不完整或暂不支持" % i)
            self.ops.append((i, step, words[i]))
            i += step
        self.cond = {}       # 条件开始下标 -> (else 下标或 None, 结束下标)
        self.else_end = {}   # else 下标 -> 结束下标
        self.loops = {}      # 循环开始 <-> 循环结束
        stack = []
        for idx, (_pos, step, w) in enumerate(self.ops):
            t = w >> 28
            sub = (w >> 24) & 0xF
            if t in (0x1, 0x8) or (t == 0xC and sub in (0, 4)):
                stack.append(["cond", idx, None])
            elif t == 0x3 and sub == 0:
                stack.append(["loop", idx, None])
            elif t == 0x2:
                if not stack or stack[-1][0] != "cond":
                    raise ValueError("条件结束指令没有对应的条件开始")
                if sub == 1:
                    if stack[-1][2] is not None:
                        raise ValueError("同一个条件块里有多个 else")
                    stack[-1][2] = idx
                elif sub == 0:
                    _tag, open_idx, else_idx = stack.pop()
                    self.cond[open_idx] = (else_idx, idx)
                    if else_idx is not None:
                        self.else_end[else_idx] = idx
                else:
                    raise ValueError("不支持的条件结束类型 %X" % sub)
            elif t == 0x3 and sub == 1:
                if not stack or stack[-1][0] != "loop":
                    raise ValueError("循环结束没有对应的循环开始")
                _tag, open_idx, _else = stack.pop()
                self.loops[open_idx] = idx
                self.loops[idx] = open_idx
        if stack:
            raise ValueError("条件块或循环缺少结束（例如 20000000）")
        self.patches = switch_parse_code_patch(words) or []

    def _cond_false_next(self, idx):
        else_idx, end_idx = self.cond.get(idx, (None, None))
        if end_idx is None:
            raise ValueError("条件块不匹配")
        return (else_idx + 1) if else_idx is not None else (end_idx + 1)

    def run(self, read, write, main_addr, heap_addr, alias_addr=0,
            step_limit=200000, write_log=None):
        """执行一遍金手指（读/写通过传入的 read / write 回调）。"""
        masks = {1: 0xFF, 2: 0xFFFF, 4: 0xFFFFFFFF,
                 8: 0xFFFFFFFFFFFFFFFF}

        def base(m):
            if m == 0:
                return main_addr or 0
            if m == 1:
                return heap_addr or 0
            if m == 2:
                return alias_addr or heap_addr or 0
            return 0

        def load(addr, width):
            if not addr:
                raise ValueError("地址为 0，无法读取")
            if width not in masks:
                raise ValueError("不支持的读取宽度 %d" % width)
            data = read(int(addr), width)
            if data is None or len(data) < width:
                raise ValueError("读取内存失败 0x%X" % int(addr))
            return int.from_bytes(data[:width], "little")

        def store(addr, width, value):
            if not addr:
                raise ValueError("地址为 0，无法写入")
            if width not in masks:
                raise ValueError("不支持的写入宽度 %d" % width)
            val = int(value) & masks[width]
            write(int(addr), val.to_bytes(width, "little"))
            if write_log is not None:
                write_log.append((int(addr), width, val))

        regs = [0] * 16
        saved = [0] * 16
        statics = {}
        words = self.words
        ops = self.ops
        idx = 0
        steps = 0
        while idx < len(ops):
            steps += 1
            if steps > step_limit:
                raise ValueError("金手指执行步数过多，可能有死循环")
            pos, _step, w = ops[idx]
            t = w >> 28
            sub = (w >> 24) & 0xF
            if t == 0x0:                         # 静态写入
                width = sub or 4
                m = (w >> 20) & 0xF
                r = (w >> 16) & 0xF
                a40 = ((w & 0xFF) << 32) | words[pos + 1]
                val = words[pos + 2]
                if width == 8:
                    val = (val << 32) | words[pos + 3]
                store(base(m) + regs[r] + a40, width, val)
                idx += 1
            elif t == 0x1:                       # 内存条件块
                width = sub or 4
                m = (w >> 20) & 0xF
                cnd = (w >> 16) & 0xF
                xtype = (w >> 12) & 0xF
                r = (w >> 8) & 0xF
                a40 = ((w & 0xFF) << 32) | words[pos + 1]
                val = words[pos + 2]
                if width == 8:
                    val = (val << 32) | words[pos + 3]
                if xtype == 0:
                    at = base(m) + a40
                elif xtype == 1:
                    at = base(m) + regs[r] + a40
                else:
                    raise ValueError("1 型条件不支持操作数类型 %d" % xtype)
                mask = masks.get(width)
                if not mask:
                    raise ValueError("不支持的读取宽度 %d" % width)
                if not _sw_cond(cnd, load(at, width) & mask, val & mask):
                    idx = self._cond_false_next(idx)
                    continue
                idx += 1
            elif t == 0x8:                       # 按键条件块：开=锁定，视为满足
                idx += 1
            elif t == 0x2:                       # 条件结束 / else
                if sub == 1:
                    idx = self.else_end.get(idx, idx) + 1
                else:
                    idx += 1
            elif t == 0x3:                       # 循环
                if sub == 0:
                    r = (w >> 16) & 0xF
                    regs[r] = words[pos + 1] & 0xFFFFFFFFFFFFFFFF
                    end = self.loops.get(idx)
                    if end is None:
                        raise ValueError("循环不匹配")
                    idx = (end + 1) if regs[r] == 0 else (idx + 1)
                elif sub == 1:
                    r = (w >> 16) & 0xF
                    regs[r] = (regs[r] - 1) & 0xFFFFFFFFFFFFFFFF
                    start = self.loops.get(idx)
                    if start is None:
                        raise ValueError("循环不匹配")
                    idx = (start + 1) if regs[r] != 0 else (idx + 1)
                else:
                    idx += 1
            elif t == 0x4:                       # 寄存器 = 常数
                r = (w >> 16) & 0xF
                regs[r] = (words[pos + 1] << 32) | words[pos + 2]
                idx += 1
            elif t == 0x5:                       # 寄存器 = 内存
                width = sub or 4
                m = (w >> 20) & 0xF
                r = (w >> 16) & 0xF
                mode = (w >> 12) & 0xF
                sreg = (w >> 8) & 0xF
                a40 = ((w & 0xFF) << 32) | words[pos + 1]
                if mode == 0:
                    at = base(m) + a40
                elif mode == 1:
                    at = regs[r] + a40
                elif mode == 2:
                    at = regs[sreg] + a40
                elif mode == 3:
                    at = base(m) + regs[sreg] + a40
                else:
                    raise ValueError("5 型加载不支持模式 %d" % mode)
                mask = masks.get(width)
                if not mask:
                    raise ValueError("不支持的读取宽度 %d" % width)
                regs[r] = load(at, width) & mask
                idx += 1
            elif t == 0x6:                       # 寄存地址写常数
                width = sub or 4
                r = (w >> 16) & 0xF
                inc = (w >> 12) & 0xF
                use = (w >> 8) & 0xF
                o = (w >> 4) & 0xF
                val = (words[pos + 1] << 32) | words[pos + 2]
                at = regs[r] + (regs[o] if use else 0)
                store(at, width, val)
                if inc:
                    regs[r] = (regs[r] + width) & 0xFFFFFFFFFFFFFFFF
                idx += 1
            elif t == 0x7:                       # 旧式寄存器运算
                width = sub or 4
                r = (w >> 16) & 0xF
                op = (w >> 12) & 0xF
                regs[r] = _sw_math(op, regs[r], words[pos + 1], width)
                idx += 1
            elif t == 0x9:                       # 寄存器运算
                width = sub or 4
                op = (w >> 20) & 0xF
                r = (w >> 16) & 0xF
                s = (w >> 12) & 0xF
                imm = (w >> 8) & 0xF
                s2 = (w >> 4) & 0xF
                if imm:
                    if width == 8:
                        b = (words[pos + 1] << 32) | words[pos + 2]
                    else:
                        b = words[pos + 1]
                else:
                    b = regs[s2]
                regs[r] = _sw_math(op, regs[s], b, width)
                idx += 1
            elif t == 0xA:                       # 寄存器写入内存
                width = sub or 4
                s = (w >> 20) & 0xF
                r = (w >> 16) & 0xF
                inc = (w >> 12) & 0xF
                otype = (w >> 8) & 0xF
                x = (w >> 4) & 0xF
                a36 = ((w & 0xF) << 32) | words[pos + 1] \
                    if otype in (2, 4, 5) else 0
                if otype == 0:
                    at = regs[r]
                elif otype == 1:
                    at = regs[r] + regs[x]
                elif otype == 2:
                    at = regs[r] + a36
                elif otype == 3:
                    at = base(x) + regs[r]
                elif otype == 4:
                    at = base(x) + a36
                elif otype == 5:
                    at = base(x) + a36 + regs[r]
                else:
                    raise ValueError("A 型写入不支持偏移类型 %d" % otype)
                store(at, width, regs[s])
                if inc:
                    regs[r] = (regs[r] + width) & 0xFFFFFFFFFFFFFFFF
                idx += 1
            elif t == 0xC:
                if sub == 0:                     # C0 寄存器条件块
                    width = (w >> 20) & 0xF
                    cnd = (w >> 16) & 0xF
                    s = (w >> 12) & 0xF
                    xtype = (w >> 8) & 0xF
                    low = w & 0xFF
                    bits = width if width in (1, 2, 4, 8) else 8
                    mask = masks[bits]
                    if xtype == 0:
                        m = (low >> 4) & 0xF
                        a40 = ((low & 0xF) << 32) | words[pos + 1]
                        rhs = load(base(m) + a40, bits)
                    elif xtype == 1:
                        m = (low >> 4) & 0xF
                        rhs = load(base(m) + regs[low & 0xF], bits)
                    elif xtype == 2:
                        rr = (low >> 4) & 0xF
                        a40 = ((low & 0xF) << 32) | words[pos + 1]
                        rhs = load(regs[rr] + a40, bits)
                    elif xtype == 3:
                        rr = (low >> 4) & 0xF
                        rhs = load(regs[rr] + regs[low & 0xF], bits)
                    elif xtype == 4:
                        if bits == 8:
                            rhs = (words[pos + 1] << 32) | words[pos + 2]
                        else:
                            rhs = words[pos + 1]
                    elif xtype == 5:
                        rhs = regs[(low >> 4) & 0xF]
                    else:
                        raise ValueError("C0 条件不支持操作数类型 %d" % xtype)
                    if not _sw_cond(cnd, regs[s] & mask, rhs & mask):
                        idx = self._cond_false_next(idx)
                        continue
                    idx += 1
                elif sub == 1:                  # 保存 / 恢复寄存器
                    d = (w >> 16) & 0xF
                    s = (w >> 8) & 0xF
                    op = (w >> 4) & 0xF
                    if op == 0:
                        regs[d] = saved[s]
                    elif op == 1:
                        saved[d] = regs[s]
                    elif op == 2:
                        saved[d] = 0
                    elif op == 3:
                        regs[d] = 0
                    idx += 1
                elif sub == 2:                  # 按掩码保存 / 恢复寄存器
                    op = (w >> 20) & 0xF
                    bm = w & 0xFFFF
                    for b in range(16):
                        if not (bm & (1 << b)):
                            continue
                        if op == 0:
                            regs[b] = saved[b]
                        elif op == 1:
                            saved[b] = regs[b]
                        elif op == 2:
                            saved[b] = 0
                        elif op == 3:
                            regs[b] = 0
                    idx += 1
                elif sub == 3:                  # 静态寄存器
                    sidx = (w >> 4) & 0xFF
                    r = w & 0xF
                    if sidx < 0x80:
                        regs[r] = statics.get(sidx, 0)
                    else:
                        statics[sidx - 0x80] = regs[r]
                    idx += 1
                elif sub == 4:                  # 扩展按键条件：视为满足
                    idx += 1
                else:
                    raise ValueError("暂不支持 C%X 指令" % sub)
            elif t == 0xF:
                idx += 1                        # 暂停 / 恢复等扩展：忽略
            else:
                raise ValueError("暂不支持 %X 型指令" % t)
        return len(ops)


def restore_switch_code_patches(n, patches):
    """关掉 Switch 金手指时把代码补丁的原始指令写回（当前内存仍等于补丁值才写）。

    返回 (已还原条数, 跳过条数)。
    """
    main = getattr(n, "main_addr", 0) or 0
    restored = skipped = 0
    for p in patches or []:
        if p.get("hack") == p.get("original"):
            continue
        header = p.get("header") or 0
        if ((header >> 16) & 0xF) != 0:
            skipped += 1                  # R1 等寄存器相对补丁需要主代码，无法还原
            continue
        rel = ((header & 0xFF) << 32) | (p.get("offset") or 0)
        addr = main + rel
        if not main or not addr:
            skipped += 1
            continue
        try:
            cur = n.read(addr, 4)
            if cur is None or len(cur) < 4:
                skipped += 1
                continue
            if int.from_bytes(cur[:4], "little") != p.get("hack"):
                continue
            n.write(addr, struct.pack("<I", p.get("original") or 0))
            restored += 1
        except Exception:                   # noqa: BLE001
            skipped += 1
    return restored, skipped


def restore_switch_cheat(n, c):
    """恢复一条 Switch 金手指：优先写回开启时保存的原值，否则还原代码补丁。"""
    saved = c.get("_sw_saved") or []
    if saved:
        restored = skipped = 0
        for addr, raw in reversed(saved):
            try:
                n.write(addr, raw)
                restored += 1
            except Exception:                   # noqa: BLE001
                skipped += 1
        return restored, skipped
    prog = c.get("_sw_prog") or SwitchCheatProgram(c.get("code") or "")
    return restore_switch_code_patches(n, prog.patches)


def parse_kind_code(text, kind):
    """按项目类别解析「代码 / 地址」：开关功能多支持 expr:值 / expr<Tab>值 / expr 值。"""
    if norm_kind(kind) == SWITCH_KIND:
        return parse_switch_code(text)
    return parse_project_code(text)


def switch_has_off(c):
    """开关类项目有没有「关闭」侧：开关看关值，ASM 看关代码。"""
    if is_asm_kind(c.get("kind")):
        return bool(str(c.get("off_code") or "").strip())
    return bool(str(c.get("off_value") or "").strip())


def switch_button_text(c):
    """开关功能操作列按钮文字：有关闭侧且当前处于启用后，显示「关闭」。"""
    if switch_has_off(c) and c.get("sw_on"):
        return "关闭"
    return "启用"


def switch_side_type(c, enable):
    """开关功能某一侧的写入类型：开用 type，关用 off_type（缺省跟开相同）。"""
    on_typ = (c.get("type") if (c.get("type") in TYPES
                                or is_byte_array_type(c.get("type")))
              else "4 字节")
    if enable:
        return on_typ
    off_typ = c.get("off_type")
    if off_typ in TYPES or is_byte_array_type(off_typ):
        return off_typ
    return on_typ


def switch_side_expr(c, enable):
    """开关功能某一侧的指针表达式：关代码为空时和开共用同一个地址。"""
    on_expr = str(c.get("expr") or "").strip()
    if enable:
        return on_expr
    return str(c.get("off_expr") or "").strip() or on_expr


def asm_side_writes(c, enable):
    """多代码开关（ASM）某一侧的写入列表（按代码文本懒解析）。"""
    key = "on_writes" if enable else "off_writes"
    raw = c.get("code") if enable else c.get("off_code")
    code = str(raw or "").strip()
    arr = c.get(key)
    if isinstance(arr, list) and (arr or not code):
        return arr
    writes = []
    if code:
        parsed, err = parse_asm_code(code)
        if not err:
            writes = parsed
    c[key] = writes
    return writes


def trim_project_code(text, kind="数值读取"):
    """多段地址 / 表达式只保留第一段。

    金手指代码：保留第一段指针链；数值读取会去掉最后的写入行。
    普通表达式：只保留第一行。
    多代码开关（ASM）：保留全部行（清理注释 / 空行 / 行首尾空白）。
    """
    raw = str(text or "")
    lines = _strip_code_lines(text)
    if not lines:
        return raw
    if is_asm_kind(kind) or is_switch_cheat_kind(kind):
        return "\n".join(lines)
    if _all_code_words(lines) is None:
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
    off_code = str(it.get("off_code") or "").strip()
    off_expr = str(it.get("off_expr") or "").strip()
    hexv = it.get("hex")
    if not isinstance(hexv, bool):
        hexv = bool(default_hex)
    if kind == SWITCH_CHEAT_KIND:
        code = trim_project_code(
            str(it.get("code") or it.get("expr") or "").strip(), kind)
        if not code:
            return None
        try:
            prog = SwitchCheatProgram(code)
        except ValueError:
            return None
        return {
            "name": str(it.get("name") or prog.title or fallback_name),
            "kind": kind, "expr": "", "type": "4 字节", "hex": hexv,
            "show_text": False, "value": "", "code": code,
            "on_value": "", "off_value": "", "off_code": "",
            "off_expr": "", "off_type": "", "on_writes": [],
            "off_writes": [], "options": [], "sel": 0, "mode": "",
            "on": False, "sw_on": False, "addr_ok": None, "addr_err": "",
        }
    on_writes, off_writes = [], []
    if kind == ASM_KIND:
        if code:
            code = trim_project_code(code, kind)
            got_writes, cerr = parse_asm_code(code)
            if not cerr:
                on_writes = got_writes
        elif expr:
            got_writes, cerr = parse_asm_code(expr)
            if not cerr:
                on_writes = got_writes
        if not on_writes:
            return None
        if not expr:
            expr = on_writes[0]["expr"]
        if off_code:
            off_code = trim_project_code(off_code, kind)
            got_off, oerr = parse_asm_code(off_code)
            if not oerr:
                off_writes = got_off
            else:
                off_code = ""
    else:
        if code:
            code = trim_project_code(code, kind)
            if kind == SWITCH_KIND:
                got_expr, _sz, _val, _is, cerr = parse_switch_code(code)
            else:
                got_expr, _sz, _val, _is, cerr = parse_project_code(code)
            if not cerr and (_is or not expr):
                expr = got_expr
        if not expr:
            return None
    off_size, off_code_val = 0, None
    if kind == SWITCH_KIND and off_code:
        off_code = trim_project_code(off_code, kind)
        got_off, off_size, off_code_val, _ois, oerr = parse_switch_code(off_code)
        if not oerr and not off_expr:
            off_expr = got_off
    typ = it.get("type") if it.get("type") in TYPES else "4 字节"
    if kind == ASM_KIND and on_writes:
        wt = on_writes[0].get("type")
        if wt in TYPES:
            typ = wt
    mode = (it.get("mode") if it.get("mode") in MODES
            else ("锁定" if raw_kind == "下拉列表" else "修改"))
    if kind != "数值修改/锁定":
        mode = ""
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
    value = str(it.get("value") or "0")
    on_value = str(it.get("on_value") or "")
    off_value = str(it.get("off_value") or "")
    off_type = str(it.get("off_type") or "")
    if kind == SWITCH_KIND:
        if not on_value and str(it.get("value") or "") != "":
            on_value = value
        value = on_value
        if off_code_val is not None and off_size and not off_value:
            off_value = hexs(off_code_val, off_size) if hexv else str(off_code_val)
        if not (off_type in TYPES or is_byte_array_type(off_type)):
            if off_size and off_value:
                off_type = TYPE_NAME_OF.get(off_size, typ)
            elif off_value:
                off_type = typ
            else:
                off_type = ""
        if not off_value:
            off_code, off_expr, off_type = "", "", ""
    elif kind == ASM_KIND:
        value = ""
        on_value = off_value = ""
        off_expr = off_type = ""
        if not off_writes:
            off_code = ""
    else:
        off_code = off_expr = off_type = ""
    return {
        "name": str(it.get("name") or fallback_name),
        "kind": kind, "expr": expr, "type": typ,
        "hex": hexv,
        "show_text": bool(it.get("show_text")),
        "value": value,
        "code": code,
        "on_value": on_value,
        "off_value": off_value,
        "off_code": off_code if is_switch_kind(kind) else "",
        "off_expr": off_expr if kind == SWITCH_KIND else "",
        "off_type": off_type if kind == SWITCH_KIND else "",
        "on_writes": on_writes,
        "off_writes": off_writes,
        "options": opts, "sel": sel, "mode": mode, "on": False,
        "sw_on": False, "addr_ok": None, "addr_err": "",
    }


def entry_to_dict(c):
    """内部项目 → 可写进 JSON 的纯数据。"""
    kind = norm_kind(c.get("kind"))
    mode = c.get("mode") if c.get("mode") in MODES else "修改"
    if kind != "数值修改/锁定":
        mode = ""
    off_code = c.get("off_code") or ""
    off_expr = c.get("off_expr") or ""
    off_type = c.get("off_type") or ""
    if not is_switch_kind(kind):
        off_code = off_expr = off_type = ""
    elif kind == ASM_KIND:
        off_expr = off_type = ""
    value = c.get("value") or ("" if kind in (ASM_KIND, SWITCH_CHEAT_KIND)
                                else "0")
    return {"name": c.get("name") or "项目",
            "kind": kind,
            "expr": c.get("expr") or "",
            "type": c.get("type") if c.get("type") in TYPES else "4 字节",
            "hex": c.get("hex") if isinstance(c.get("hex"), bool) else True,
            "show_text": bool(c.get("show_text")),
            "value": value,
            "code": c.get("code") or "",
            "on_value": c.get("on_value") or "",
            "off_value": c.get("off_value") or "",
            "off_code": off_code,
            "off_expr": off_expr,
            "off_type": off_type,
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
        if kind == SWITCH_KIND and switch_has_off(c):
            off_typ = c.get("off_type")
            if off_typ in TYPES or is_byte_array_type(off_typ):
                attrs["offType"] = off_typ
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
        if is_switch_kind(kind):
            off_src = str(c.get("off_code") or c.get("off_expr") or "")
            off_code_text = (trim_project_code(off_src, kind)
                             if off_src.strip() else "")
            if off_code_text:
                ET.SubElement(p, "OffCode").text = off_code_text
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
        # 开关功能还支持 expr:值 / expr<Tab>值 / expr 空格式值 和 <OffCode>。
        code = trim_project_code(
            (p.findtext("Code") or p.findtext("Expr") or "").strip(), kind)
        if not code:
            continue
        if kind == SWITCH_CHEAT_KIND:
            try:
                SwitchCheatProgram(code)
            except ValueError as e:
                raise ValueError("项目 %r 的金手指代码无效：%s"
                                 % (p.get("name") or "项目", e))
            expr = ""
            on_writes = []
            off_writes = []
            perr = ""
        elif kind == ASM_KIND:
            on_writes, perr = parse_asm_code(code)
            expr = on_writes[0]["expr"] if on_writes else ""
            if not perr and on_writes:
                wt = on_writes[0].get("type")
                if wt in TYPES:
                    typ = wt
        else:
            on_writes = []
            expr, _sz, _val, _is_code, perr = parse_kind_code(code, kind)
        if perr:
            raise ValueError("项目 %r 的代码无效：%s"
                             % (p.get("name") or "项目", perr))
        off_code, off_expr, off_type = "", "", ""
        off_size, off_code_val = 0, None
        off_writes = []
        if is_switch_kind(kind):
            off_code = trim_project_code(
                (p.findtext("OffCode") or "").strip(), kind)
            if off_code:
                if kind == ASM_KIND:
                    off_writes, oerr = parse_asm_code(off_code)
                    if oerr:
                        raise ValueError("项目 %r 的关代码无效：%s"
                                         % (p.get("name") or "项目", oerr))
                else:
                    off_expr, off_size, off_code_val, _ois, oerr = parse_switch_code(off_code)
                    if oerr:
                        raise ValueError("项目 %r 的关代码无效：%s"
                                         % (p.get("name") or "项目", oerr))
        mode = (p.get("mode") if p.get("mode") in MODES
                else ("锁定" if raw_kind == "下拉列表" else "修改"))
        if kind != "数值修改/锁定":
            mode = ""
        hexv = (p.get("hex") or "1") not in ("0", "false", "False")
        if kind == SWITCH_KIND:
            if not value_text.strip():
                value_text = p.findtext("OnValue") or ""
            on_text = p.findtext("OnValue") or ""
            if not on_text.strip():
                on_text = value_text
            value_text = on_text
            off_text = p.findtext("OffValue") or ""
            if off_code_val is not None and off_size and not off_text.strip():
                off_text = hexs(off_code_val, off_size) if hexv else str(off_code_val)
            raw_off_typ = str(p.get("offType") or "")
            if not (raw_off_typ in TYPES or is_byte_array_type(raw_off_typ)):
                if off_size and off_text.strip():
                    raw_off_typ = TYPE_NAME_OF.get(off_size, typ)
                elif off_text.strip():
                    raw_off_typ = typ
                else:
                    raw_off_typ = ""
            if not off_text.strip():
                off_code, off_expr, raw_off_typ = "", "", ""
            off_type = raw_off_typ
        elif kind == ASM_KIND:
            value_text = ""
            on_text = ""
            off_text = ""
            off_expr = off_type = ""
            if not off_writes:
                off_code = ""
        elif kind == SWITCH_CHEAT_KIND:
            value_text = ""
            on_text = ""
            off_text = ""
            off_writes = []
        else:
            off_text = p.findtext("OffValue") or ""
            on_text = ""
            off_writes = []
        c = {
            "name": p.get("name") or "项目",
            "kind": kind, "type": typ,
            "hex": hexv,
            "show_text": (p.get("showText") or "0") in ("1", "true", "True"),
            "expr": expr,
            "code": code,
            "value": value_text,
            "on_value": (on_text if kind == SWITCH_KIND else ""),
            "off_value": off_text,
            "off_code": off_code,
            "off_expr": off_expr,
            "off_type": off_type,
            "on_writes": on_writes,
            "off_writes": off_writes,
            "options": opts, "sel": sel, "mode": mode, "on": False,
            "sw_on": False, "addr_ok": None, "addr_err": "",
            "data_ref": ref,
            "color": norm_color(p.get("color")),
        }
        try:
            c["level"] = max(0, int(p.get("level") or 0))
        except ValueError:
            c["level"] = 0
        if expr or kind == SWITCH_CHEAT_KIND:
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

    def __init__(self):
        self.pages = []
        self.cur = None
        self.cb = None

    def add(self, page):
        self.pages.append(page)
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


# ====================================================================== Noexes 协议

PORT = NOEXES_PORT
GECKO = 8192
CMD_STATUS, CMD_POKE8, CMD_POKE16, CMD_POKE32, CMD_POKE64 = 1, 2, 3, 4, 5
CMD_READ, CMD_WRITE, CMD_CONTINUE, CMD_ATTACH = 6, 7, 8, 10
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

        必须串行（@_atomic）：一条 TCP 连接只有一份接收缓冲，锁值循环、
        自动刷新、BID 扫描、用户点「读取一次」都会同时进来；不发锁的话两个线程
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

# ---- 模拟器直读：fastmem 内存镜像 + ReadProcessMemory（和 NxSearch.pyw 一致） ----
k32 = None
if wt is not None:
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    except (AttributeError, OSError):
        k32 = None
if k32 is not None:
    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = (("dwSize", wt.DWORD), ("cntUsage", wt.DWORD),
                    ("th32ProcessID", wt.DWORD),
                    ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                    ("th32ModuleID", wt.DWORD), ("cntThreads", wt.DWORD),
                    ("th32ParentProcessID", wt.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wt.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260))

    k32.ReadProcessMemory.argtypes = (wt.HANDLE, ctypes.c_void_p,
                                      ctypes.c_void_p, ctypes.c_size_t,
                                      ctypes.POINTER(ctypes.c_size_t))
    k32.ReadProcessMemory.restype = wt.BOOL
    k32.WriteProcessMemory.argtypes = (wt.HANDLE, ctypes.c_void_p,
                                       ctypes.c_void_p, ctypes.c_size_t,
                                       ctypes.POINTER(ctypes.c_size_t))
    k32.WriteProcessMemory.restype = wt.BOOL
    k32.OpenProcess.argtypes = (wt.DWORD, wt.BOOL, wt.DWORD)
    k32.OpenProcess.restype = wt.HANDLE
    k32.CloseHandle.argtypes = (wt.HANDLE,)
    k32.CloseHandle.restype = wt.BOOL
    k32.CreateToolhelp32Snapshot.argtypes = (wt.DWORD, wt.DWORD)
    k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
    k32.Process32FirstW.argtypes = (wt.HANDLE, ctypes.POINTER(_PROCESSENTRY32W))
    k32.Process32FirstW.restype = wt.BOOL
    k32.Process32NextW.argtypes = (wt.HANDLE, ctypes.POINTER(_PROCESSENTRY32W))
    k32.Process32NextW.restype = wt.BOOL


def find_process(*names):
    """按 exe 名找模拟器进程（Task Manager 里那个名字），返回 (pid, exe) 或 (0, "")。"""
    if k32 is None:
        return 0, ""
    TH32CS_SNAPPROCESS = 0x2
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == wt.HANDLE(-1).value:
        return 0, ""
    entry = _PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
    want = [n.lower() for n in names]
    found = (0, "")
    try:
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            exe = entry.szExeFile
            low = exe.lower()
            if low in want or (not found[0] and any(low.startswith(w.split(".")[0])
                                                    for w in want)):
                found = (entry.th32ProcessID, exe)
                if low in want:
                    break
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return found


class GdbEmu(object):
    """eden / yuzu 系模拟器的 GDB Remote Serial Protocol 客户端。

    映射来自 monitor 扩展 `qRcmd,mappings`：
        0x0084a96000 - 0x0085bccfff r-x Code ----- [0, 0]
    """

    GDB_PORT = GDB_PORT
    PACKET = 0x4000          # qSupported 报的 PacketSize=4000（16 KB）
    PROC_NAMES = ("eden.exe", "yuzu.exe", "lichii.exe", "eglantine.exe",
                  "ryujinx.exe", "sudachi.exe", "suyu.exe")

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
        self._heap_direct_cache = None
        self.tid = 0
        self.pid = 0
        self.bid = ""
        self.regions = []
        self.diag = []
        self.running = True
        self._resumed = False
        self._alive = True
        self._watch_stop = threading.Event()
        self._watch_thread = None
        self.auto_resume_count = 0
        self._code = []
        self.host_base = 0
        self.guest_size = 1 << 39
        self.hproc = None
        self.pid_host = 0
        self.proc_name = ""
        self.mirror_note = ""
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
        try:
            self.command("?", timeout=3)
        except LinkError:
            pass
        self._open_mirror()
        if self.hproc:
            self.name = "模拟器直读"

    # ---------- RSP
    def _send(self, payload):
        data = payload.encode()
        self.sock.sendall(b"$" + data + b"#%02x" % (sum(data) & 0xFF))

    def _fill(self):
        chunk = self.sock.recv(65536)
        if not chunk:
            self._alive = False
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
                self._alive = False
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

    def _poll_packets(self, timeout=0.2):
        """非阻塞收包：只解析已经到达的完整包，超时返回空列表。"""
        with self.lock:
            if not self.sock or not self._alive:
                return []
            out = []
            old = self.sock.gettimeout()
            try:
                self.sock.settimeout(timeout)
                try:
                    chunk = self.sock.recv(65536)
                except socket.timeout:
                    return []
                except OSError:
                    self._alive = False
                    return []
                if not chunk:
                    self._alive = False
                    return []
                self.buf += chunk
                while True:
                    while self.buf[:1] in (b"+", b"-"):
                        self.buf = self.buf[1:]
                    if not self.buf.startswith(b"$"):
                        idx = self.buf.find(b"$")
                        if idx < 0:
                            self.buf = b""
                            break
                        self.buf = self.buf[idx:]
                    end = self.buf.find(b"#", 1)
                    if end < 0 or len(self.buf) < end + 3:
                        break
                    payload = self.buf[1:end].decode("ascii", "replace")
                    self.buf = self.buf[end + 3:]
                    try:
                        self.sock.sendall(b"+")
                    except OSError:
                        pass
                    out.append(payload)
            finally:
                try:
                    self.sock.settimeout(old)
                except OSError:
                    pass
            return out

    def _start_stop_watcher(self):
        if self._watch_thread is not None and self._watch_thread.is_alive():
            return
        self._watch_stop.clear()
        self._watch_thread = threading.Thread(
            target=self._stop_watch_loop, daemon=True)
        self._watch_thread.start()

    def _stop_watch_loop(self):
        """放行后监听 GDB 停止包：游戏意外停住（如未映射访问）时自动再 c。"""
        while not self._watch_stop.is_set() and self._alive:
            try:
                packets = self._poll_packets(0.2)
            except Exception:                   # noqa: BLE001
                break
            for pkt in packets:
                if not pkt:
                    continue
                if pkt[0] in "WX":              # 游戏进程结束
                    self._alive = False
                    return
                if pkt[0] not in "TS":
                    continue
                self.auto_resume_count += 1
                self.diag.append("自动继续运行 #%d（%s）"
                                 % (self.auto_resume_count, pkt[:40]))
                with self.lock:
                    try:
                        self._send("c")
                        self._resumed = True
                    except OSError:
                        self._alive = False
                        return
            if not self._watch_stop.is_set():
                self._watch_stop.wait(0.05)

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
        self._resumed = True

    def _ensure_running(self):
        if getattr(self, "running", True) is False:
            return
        self._continue()

    # ---------- 地址换算
    def _heap_direct(self):
        """Heap 区间在 mappings 里直接映射了吗？

        Lichii 的 Heap 是可直接读的真实区间（内存里的指针值也指向这里），alias
        只是另一块窗口；eden 的 Heap 是逻辑地址、mappings 里没有，真正可读的是
        往下 4 GB 的 alias 窗口。有 Heap 映射就不要再换算到 alias。
        """
        if self._heap_direct_cache is not None:
            return self._heap_direct_cache
        h0, h1 = self.heap_addr or 0, self.heap_end or 0
        if not (h0 and h1 > h0) or not self.maps:
            return False
        ok = False
        for a, b, perm, _name in self.maps:
            if perm != "Free" and "r" in perm.lower() and a < h1 and b > h0:
                ok = True
                break
        self._heap_direct_cache = ok
        return ok

    def _mirror_addr(self, addr):
        """堆地址的另一块映射窗口（Heap ↔ alias）；不在 Heap 区间就原样返回。

        读写都先试原地址、失败再用这个地址兜底，不依赖布局探测结果（兼容
        Eden 与 Lichii 两种堆窗口）。
        """
        h0, h1 = self.heap_addr or 0, self.heap_end or 0
        a0 = self.alias_addr or 0
        if h0 and h1 > h0 and h0 <= addr < h1:
            if a0:
                return addr - (h0 - a0)
            # info 里没有 Alias 行：窗口就在逻辑堆下面 4 GB
            return addr - 0x100000000
        return addr

    def _xlate(self, addr):
        """主窗口地址：Heap 直接映射时用原地址（Lichii），否则换算到 alias（Eden）。"""
        if self._heap_direct():
            return addr
        return self._mirror_addr(addr)

    # ---------- 直读镜像（fastmem + ReadProcessMemory） ----------
    def _open_mirror(self):
        """monitor get fastmem 拿宿主内存镜像，用 ReadProcessMemory 直读模拟器内存。"""
        self.host_base = 0
        self.guest_size = 1 << 39
        self.hproc = None
        self.pid_host = 0
        self.proc_name = ""
        self.mirror_note = ""
        if k32 is None:
            self.mirror_note = "当前系统不支持直读镜像（无 kernel32）"
            return
        text = self.monitor("get fastmem") or self.monitor("fastmem")
        m = re.search(r"(?:0x)?([0-9A-Fa-f]{6,})\s*-\s*(?:0x)?([0-9A-Fa-f]{6,})",
                      text)
        if not m:
            self.mirror_note = ("模拟器不支持 fastmem（拿不到内存镜像地址）：%s"
                                % (text.strip()[:160] or "没有回包"))
            return
        self.host_base = int(m.group(1), 16)
        self.guest_size = max(1, int(m.group(2), 16) - self.host_base)
        pid, exe = find_process(*self.PROC_NAMES)
        if not pid:
            self.mirror_note = ("找不到模拟器进程（%s）——直读需要打开模拟器的进程"
                                % " / ".join(self.PROC_NAMES[:3]))
            return
        h = k32.OpenProcess(0x0400 | 0x0010 | 0x0020 | 0x0008, False, pid)
        if not h:
            self.mirror_note = ("OpenProcess(%s, pid=%d) 失败：%d"
                                % (exe, pid, ctypes.get_last_error()))
            return
        self.hproc, self.pid_host, self.proc_name = h, pid, exe
        self.mirror_note = "直读镜像 0x%X（%s pid %d）" % (self.host_base, exe, pid)

    def _in_code(self, addr, size):
        for a, b in self._code:
            if addr < b and a < addr + size:
                return True
        return False

    def _rpm_at(self, addr, n):
        """从镜像的 guest 地址 addr 读 n 字节；读不到返回 None。"""
        if not self.hproc or n <= 0 or addr < 0 or addr + n > self.guest_size:
            return None
        tls = getattr(self, "_tls", None)
        if tls is None:
            tls = self._tls = threading.local()
        buf = getattr(tls, "buf", None)
        if buf is None or len(buf) < n:
            buf = ctypes.create_string_buffer(max(n, 0x10000))
            tls.buf = buf
        got = ctypes.c_size_t()
        ok = k32.ReadProcessMemory(self.hproc,
                                   ctypes.c_void_p(self.host_base + addr),
                                   buf, n, ctypes.byref(got))
        if not ok or got.value != n:
            return None
        return ctypes.string_at(ctypes.addressof(buf), n)

    def _rpm(self, addr, n):
        """ReadProcessMemory 读镜像：先直接地址，读不到再试 alias；失败退回 GDB。"""
        if not self.hproc or n <= 0:
            return None
        data = self._rpm_at(addr, n)
        if data is not None:
            return data
        alt = self._mirror_addr(addr)
        if alt != addr:
            return self._rpm_at(alt, n)
        return None

    # ---------- 内存（有直读镜像走 RPM，失败再退回 GDB 包） ----------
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

    def _gdb_read(self, addr, size):
        """先按给的地址读；失败且是逻辑堆地址时，再换 alias 试一次。"""
        try:
            return self._read_at(addr, size)
        except LinkError:
            alt = self._mirror_addr(addr)
            if alt == addr:
                raise
            return self._read_at(alt, size)

    def read(self, addr, size):
        data = self._rpm(addr, size)
        if data is not None:
            return data
        return self._gdb_read(addr, size)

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

    def _gdb_write(self, addr, data):
        try:
            self._write_at(addr, data)
        except LinkError:
            alt = self._mirror_addr(addr)
            if alt == addr:
                raise
            self._write_at(alt, data)

    def write(self, addr, data):
        data = bytes(data)
        if self.hproc and not self._in_code(addr, len(data)):
            xs = [addr]
            alt = self._mirror_addr(addr)
            if alt != addr:
                xs.append(alt)
            for x in xs:
                if 0 <= x and x + len(data) <= self.guest_size:
                    buf = ctypes.create_string_buffer(data, len(data))
                    wrote = ctypes.c_size_t()
                    ok = k32.WriteProcessMemory(
                        self.hproc, ctypes.c_void_p(self.host_base + x),
                        buf, len(data), ctypes.byref(wrote))
                    if ok and wrote.value == len(data):
                        return
        self._gdb_write(addr, data)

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
        self._heap_direct_cache = None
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
        self._heap_direct_cache = None
        return text

    # ---------- 准备（按 emuhost 的稳定流程：先等游戏就绪，再只放行一次） ----------
    def prepare(self, note=None):
        self.diag = []
        # 连上时目标通常停在 GDB stub 的初始挂起处：先在暂停状态查询 info / mappings，
        # 等到出现游戏主模块（>=64KB 的可执行段）再继续；期间绝不提前放行。
        regs = []
        start = 0
        info = ""
        while True:
            if not self._alive:
                raise LinkError("模拟器关闭了 GDB 连接")
            self._info()
            regs = self.all_regions(refresh=True)
            if not self._alive:
                raise LinkError("模拟器关闭了 GDB 连接")
            code = sorted([r for r in self.maps
                           if r[2] != "Free" and "x" in r[2].lower()],
                          key=lambda r: r[0])
            if code:
                # 第一个可执行段是 rtld，第二个才是主模块（和 Breeze/emuhost 一致）
                start, stop, _perm, name = code[1] if len(code) > 1 else code[0]
                info = "%s %.1f MB" % (name, (stop - start) / 1048576.0)
                break
            if note:
                note("等待游戏加载…（映射 %d 段）" % len(regs))
            time.sleep(1.0)
        self.main_addr = start
        self.diag.append("主模块 0x%X（%s）" % (start, info))
        self.diag.append("TID %s  heap=0x%X-0x%X  alias=0x%X"
                         % ("%016X" % self.tid if self.tid else "-",
                            self.heap_addr, self.heap_end, self.alias_addr))
        self.diag.append("枚举到 %d 段映射" % len(regs))
        if not self.hproc:
            self._open_mirror()
        self._code = [(r.addr, r.end) for r in regs if r.perm & 4]
        if self.mirror_note:
            self.diag.append(self.mirror_note)
        self._ensure_running()      # 只放行一次；之后由后台监听停止包并自动续跑
        self._start_stop_watcher()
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
            size = end - start
            if size < 0x200:
                continue
            # build-id note 在段末尾附近，不一定正好落在最后 0x200 字节
            window = min(size, 0x10000)
            try:
                tail = self.read(end - window, window)
            except LinkError:
                continue
            bid = bid_from_note(tail)
            if bid:
                return bid
        return ""

    def resume(self):
        self._continue()
        return 0

    def close(self):
        """关连接：先停停止包监听、收掉直读句柄；目标还停着先放行，再 detach。"""
        self._watch_stop.set()
        t = self._watch_thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(1.0)
        self._watch_thread = None
        if self.hproc:
            try:
                k32.CloseHandle(self.hproc)
            except (OSError, AttributeError):
                pass
            self.hproc = None
        try:
            if self.sock:
                if not self._resumed:
                    self._continue()
                try:
                    self.command("D", timeout=1.0)
                except (LinkError, OSError):
                    pass
                self.sock.close()
        except (OSError, AttributeError):
            pass
        self.sock = None


def heap_base_of(n):
    """heap+ 的基址：Heap 直接映射时用 Heap 起点，否则用 alias 起点；实机用堆头。"""
    if not n:
        return 0
    hd = getattr(n, "_heap_direct", None)
    if callable(hd):
        try:
            if hd():
                return getattr(n, "heap_addr", 0) or 0
        except Exception:               # noqa: BLE001
            pass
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

    类别：数值读取 / 数值修改/锁定 / 开关功能 / 多代码开关（ASM）。
    代码 / 地址支持指针表达式（main+ / heap+ / [[...]]）和大气层金手指格式
    （04000000 0050A1B2 00000003，取第一条 0 型静态写入）。
    开关功能：左关、右开两个代码 / 地址输入，支持 expr<Tab>值 / expr:值 /
    expr 值，自动按代码字节长度确定类型并把值填进数值。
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
        self._body = f

        ttk.Label(f, text="描述").grid(row=0, column=0, sticky="w", pady=4)
        self.e_name = ttk.Entry(f, width=34)
        self.e_name.grid(row=0, column=1, sticky="we", padx=(8, 0), pady=4)

        krow = ttk.Frame(f)
        krow.grid(row=1, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Label(krow, text="类别").pack(side="left")
        self.kind = ttk.Combobox(krow, values=KINDS, width=16, state="readonly")
        self.kind.pack(side="left", padx=(6, 22))
        self.kind.bind("<<ComboboxSelected>>", lambda e: self._sync_kind())
        self.type_box = ttk.Frame(krow)
        self.type_box.pack(side="left")
        self.l_type = ttk.Label(self.type_box, text="类型")
        self.l_type.pack(side="left")
        self.e_type = ttk.Combobox(self.type_box, values=TYPES, width=12, state="readonly")
        self.e_type.pack(side="left", padx=(6, 0))
        self.e_type.set("4 字节")
        self.e_type.bind("<<ComboboxSelected>>", lambda e: self._type_changed())
        self.l_len = ttk.Label(self.type_box, text="长度")
        self.e_len = ttk.Entry(self.type_box, width=5)
        self.e_len.insert(0, "8")
        default_hex = True
        self.var_hex = tk.BooleanVar(value=default_hex)
        self._hex_prev = bool(default_hex)
        self.cb_hex = ttk.Checkbutton(self.type_box, text="HEX",
                                      variable=self.var_hex,
                                      command=self._hex_changed)
        self.cb_hex.pack(side="left", padx=(14, 0))
        Tip(self.cb_hex, "整数：HEX / 十进制\n"
                         "浮点：勾上 = 原始位模式，不勾 = 十进制浮点")
        self._options = []
        self._data_ref = str(data.get("data_ref") or "")
        self._hex_saved = None
        self._type_saved = None

        self.l_code = ttk.Label(f, text="代码 / 地址")
        self.l_code.grid(row=2, column=0, columnspan=2,
                         sticky="w", pady=(6, 0))
        self.e_code_wrap, self.e_code, self.e_code_sb = self._make_code_text(f)
        self.e_code_wrap.grid(row=3, column=0, columnspan=2, sticky="we",
                              pady=(2, 4))
        self.e_code.bind("<KeyRelease>", lambda e: self._preview_soon())
        self.e_code.bind("<<Paste>>", lambda e: self._preview_soon())
        self.e_code.bind("<FocusOut>", lambda e: self._preview())

        # 修改值：和开关功能数值框同款（前缀标签在框内，与代码框对齐）
        self.e_value_box, self.e_value, self.l_value = self._make_value_field(
            self.e_code_wrap, label="修改值")
        self.e_value_box.grid(row=1, column=0, sticky="we", pady=(3, 0))

        # 开关功能：左右两个输入，左关（选填）、右开（必填）
        self.sw_frame = ttk.Frame(f)
        self.sw_frame.columnconfigure(0, weight=1, uniform="sw")
        self.sw_frame.columnconfigure(1, weight=1, uniform="sw")
        self.l_sw_off = ttk.Label(self.sw_frame, text="代码/地址 关闭（选填）")
        self.l_sw_off.grid(row=0, column=0, sticky="w", padx=(0, 5))
        self.l_sw_on = ttk.Label(self.sw_frame, text="代码/地址 开启（必填）")
        self.l_sw_on.grid(row=0, column=1, sticky="w", padx=(5, 0))

        self.sw_off_wrap, self.sw_off_code, self.sw_off_sb = \
            self._make_code_text(self.sw_frame, height=3)
        self.sw_off_wrap.grid(row=1, column=0, sticky="we", padx=(0, 5),
                              pady=(2, 0))
        self.sw_on_wrap, self.sw_on_code, self.sw_on_sb = \
            self._make_code_text(self.sw_frame, height=3)
        self.sw_on_wrap.grid(row=1, column=1, sticky="we", padx=(5, 0),
                             pady=(2, 0))
        for w, which in ((self.sw_on_code, "on"),
                         (self.sw_off_code, "off")):
            w.bind("<KeyRelease>", lambda e, k=which: self._preview_soon(k))
            w.bind("<<Paste>>", lambda e, k=which: self._preview_soon(k))
            w.bind("<FocusOut>", lambda e, k=which: self._preview(k))

        self.sw_off_row, self.sw_off_value, self.l_sw_off_val = \
            self._make_value_field(self.sw_off_wrap)
        self.sw_off_row.grid(row=1, column=0, sticky="we", pady=(3, 0))
        self.sw_on_row, self.sw_on_value, self.l_sw_on_val = \
            self._make_value_field(self.sw_on_wrap)
        self.sw_on_row.grid(row=1, column=0, sticky="we", pady=(3, 0))
        self._sw_off_type = ""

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
            raw_typ = str(data.get("type") or "4 字节")
            if is_byte_array_type(raw_typ):
                self.e_type.set(BYTE_ARRAY)
                self.e_len.delete(0, "end")
                self.e_len.insert(0, str(byte_array_size(raw_typ) or 8))
            else:
                self.e_type.set(raw_typ if raw_typ in TYPES else "4 字节")
            code_src = data.get("code") or data.get("expr") or ""
            if is_switch_kind(kind):
                self.sw_on_code.insert("1.0",
                                       trim_project_code(code_src, kind))
                off_src = data.get("off_code") or data.get("off_expr") or ""
                self.sw_off_code.insert("1.0",
                                        trim_project_code(off_src, kind))
                if kind == SWITCH_KIND:
                    self.sw_on_value.insert(
                        0, str(data.get("on_value") or data.get("value") or ""))
                    self.sw_off_value.insert(0, str(data.get("off_value") or ""))
                    ot = str(data.get("off_type") or "")
                    if ot in TYPES or is_byte_array_type(ot):
                        self._sw_off_type = ot
            else:
                self.e_code.insert("1.0", trim_project_code(code_src, kind))
                self.e_value.insert(0, data.get("value") or "")
            self._options = [{"value": str(o.get("value") or ""),
                              "label": str(o.get("label") or "")}
                             for o in (data.get("options") or [])
                             if isinstance(o, dict) and o.get("value")]
        else:
            self.kind.set(KINDS[0])

        if self._options:
            self.var_data.set(True)
        self._sync_kind()
        self.win.bind("<Escape>", lambda e: self._cancel())
        self.win.protocol("WM_DELETE_WINDOW", self._cancel)
        self.win.update_idletasks()

    def _make_code_text(self, parent, width=40, height=4):
        """代码输入框 + 行数超过当前高度时才显示的竖向滚动条。"""
        wrap = ttk.Frame(parent)
        wrap.columnconfigure(0, weight=1)
        wrap.columnconfigure(1, minsize=10)
        txt = tk.Text(wrap, height=height, width=width, font=UI_FONT,
                      wrap="none", borderwidth=0, relief="flat", undo=True,
                      highlightthickness=1, highlightbackground=EDGE_LINE,
                      highlightcolor=BRAND_LIGHT, padx=4, pady=3)
        sb = thin_sb(wrap, "vertical", txt.yview, width=8)
        sb.configure(height=1)          # 否则 Canvas 默认高度会把输入框撑高
        txt.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns", padx=(2, 0))
        sb.grid_remove()

        def sync_visibility():
            try:
                lines = int(txt.index("end-1c").split(".")[0])
                need = lines > int(txt.cget("height"))
            except (tk.TclError, ValueError):
                need = False
            try:
                if need:
                    sb.grid()
                else:
                    sb.grid_remove()
            except tk.TclError:
                pass

        def on_scroll(first, last):
            sb.set(first, last)
            sync_visibility()

        def on_modified(event=None):
            try:
                if not txt.edit_modified():
                    return
                txt.edit_modified(False)
            except tk.TclError:
                return
            sync_visibility()

        txt.configure(yscrollcommand=on_scroll)
        txt.bind("<<Modified>>", on_modified, add="+")
        txt._nx_sync_scroll = sync_visibility
        return wrap, txt, sb

    def _make_value_field(self, parent, label="数值"):
        """数值输入框：带前缀文字，外框宽度和上方代码框对齐。"""
        box = tk.Frame(parent, bg="#ffffff", highlightthickness=1,
                       highlightbackground=EDGE_LINE, highlightcolor=BRAND_LIGHT,
                       bd=0, takefocus=0)
        lbl = tk.Label(box, text=label, font=UI_FONT, bg="#ffffff",
                       fg="#6b7684")
        lbl.pack(side="left", padx=(5, 0))
        ent = tk.Entry(box, font=UI_FONT, relief="flat", bd=0,
                       highlightthickness=0, bg="#ffffff", fg="#2b3440",
                       insertbackground="#2b3440")
        ent.pack(side="left", fill="x", expand=True, padx=(5, 4), pady=2)
        ent.bind("<FocusIn>", lambda e, f=box:
                 f.configure(highlightbackground=BRAND_LIGHT))
        ent.bind("<FocusOut>", lambda e, f=box:
                 f.configure(highlightbackground=EDGE_LINE))
        return box, ent, lbl

    def _sync_kind(self):
        kind = self.kind.get()
        prev = getattr(self, "_last_kind", None)
        old_rect = self._current_rect()
        is_sw = kind in (SWITCH_KIND, ASM_KIND)
        prev_sw = prev in (SWITCH_KIND, ASM_KIND)
        is_sc = kind == SWITCH_CHEAT_KIND
        if is_sw and not prev_sw:
            # 单框切到开关类：把已填的内容带到「开」框
            if not self.sw_on_code.get("1.0", "end-1c").strip():
                old = self.e_code.get("1.0", "end-1c")
                if old.strip():
                    self.sw_on_code.insert("1.0", old)
            if (kind == SWITCH_KIND and not self.sw_on_value.get().strip()
                    and self.e_value.get().strip()):
                self.sw_on_value.insert(0, self.e_value.get().strip())
        elif prev_sw and not is_sw:
            if not self.e_code.get("1.0", "end-1c").strip():
                old = self.sw_on_code.get("1.0", "end-1c")
                if old.strip():
                    self.e_code.insert("1.0", old)
            if (not is_sc and not self.e_value.get().strip()
                    and self.sw_on_value.get().strip()):
                self.e_value.insert(0, self.sw_on_value.get().strip())
        self._last_kind = kind
        self._body.configure(padding=((16, 10, 16, 10)
                                      if (is_sw or is_sc)
                                      else (16, 14, 16, 12)))
        self.l_code.config(text=("金手指代码" if is_sc else "代码 / 地址"))
        if is_sc:
            self.e_code.configure(height=8)
        else:
            self.e_code.configure(height=4)
        try:
            self.e_code._nx_sync_scroll()
        except (AttributeError, tk.TclError):
            pass
        self.msg.configure(wraplength=(600 if (is_sw or is_sc) else 340))
        if kind == ASM_KIND or is_sc:
            self.type_box.pack_forget()
        elif not self.type_box.winfo_manager():
            self.type_box.pack(side="left")
        if is_sw:
            self.l_code.grid_remove()
            self.e_code_wrap.grid_remove()
            self.mrow.grid_remove()
            self.sw_frame.grid(row=2, column=0, columnspan=2, sticky="we",
                               pady=(4, 0))
            if kind == ASM_KIND:
                self.sw_off_row.grid_remove()
                self.sw_on_row.grid_remove()
            else:
                self.sw_off_row.grid(row=1, column=0, sticky="we",
                                     pady=(3, 0))
                self.sw_on_row.grid(row=1, column=0, sticky="we",
                                    pady=(3, 0))
        elif is_sc:
            self.sw_frame.grid_remove()
            self.l_code.grid()
            self.e_code_wrap.grid()
            self.e_value_box.grid_remove()
            self.mrow.grid_remove()
        elif kind == "数值修改/锁定":
            self.sw_frame.grid_remove()
            self.l_code.grid()
            self.e_code_wrap.grid()
            self.e_value_box.grid(row=1, column=0, sticky="we", pady=(3, 0))
            self.mrow.grid()
            self.drow.pack(side="right")
            if not self.mleft.winfo_manager():
                self.mleft.pack(side="left", before=self.drow)
        else:
            # 数值读取：纯读取；映射勾选/按钮放右侧
            self.sw_frame.grid_remove()
            self.l_code.grid()
            self.e_code_wrap.grid()
            self.e_value_box.grid_remove()
            self.mrow.grid()
            self.mleft.pack_forget()
            self.drow.pack(side="right")
        self._sync_data()
        if old_rect is not None:
            self.win.after_idle(lambda r=old_rect: self._recenter_window(r))

    def _recenter_window(self, old_rect):
        """类别切换后窗口尺寸变了：保持中心不变，向左右两边展开/收缩。"""
        x0, y0, ow, oh = old_rect
        try:
            if not self.win.winfo_exists():
                return
            self.win.update_idletasks()
            nw, nh = self.win.winfo_reqwidth(), self.win.winfo_reqheight()
            nx = x0 + (ow - nw) // 2
            ny = y0 + (oh - nh) // 2
            self.win.geometry("%dx%d+%d+%d" % (nw, nh, nx, ny))
        except tk.TclError:
            pass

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
        if (self.kind.get() or "") == "开关功能":
            off_typ = self._sw_off_type or typ
            pairs = [(self.sw_on_value, typ), (self.sw_off_value, off_typ)]
        else:
            pairs = [(self.e_value, typ)]
        for w, t in pairs:
            if not t or t == BYTE_ARRAY:
                continue
            text = w.get().strip()
            if not text:
                continue
            try:
                raw = parse_typed(text, t, old)
                shown = format_typed(t, raw, new)
            except ValueError:
                continue
            w.delete(0, "end")
            w.insert(0, shown)

    def _sync_data(self):
        kind = self.kind.get()
        if kind == "数值修改/锁定":
            self.cb_data.state(["!disabled"])
            has = bool(self.var_data.get())
        elif kind in (SWITCH_KIND, ASM_KIND, SWITCH_CHEAT_KIND):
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
        if kind == "数值修改/锁定" and has:
            self.e_value.configure(state="normal")
            self.e_value.delete(0, "end")
            self.e_value.configure(state="disabled")
            self.l_value.config(foreground="#9aa3ad")
        else:
            self.e_value.configure(state="normal")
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

    def _current_rect(self):
        """当前窗口位置与客户区尺寸（已显示时）；未显示返回 None。"""
        try:
            if self.win.winfo_exists() and self.win.winfo_ismapped():
                g = self.win.geometry()
                mm = re.match(r"^\d+x\d+([+-]-?\d+)([+-]-?\d+)", g)
                if mm:
                    return (int(mm.group(1)), int(mm.group(2)),
                            self.win.winfo_width(),
                            self.win.winfo_height())
        except tk.TclError:
            pass
        return None

    def _msg(self, text, bad=False):
        text = str(text or "")
        old_rect = self._current_rect()
        self.msg.config(text=text, foreground="#cf222e" if bad else "#6b7684")
        if text:
            self.msg.grid()
        else:
            self.msg.grid_remove()
        if old_rect is not None:
            self.win.after_idle(lambda r=old_rect: self._recenter_window(r))

    def _preview_soon(self, which=None):
        if getattr(self, "_prev_job", None):
            try:
                self.win.after_cancel(self._prev_job)
            except tk.TclError:
                pass
        self._prev_job = self.win.after(300, lambda: self._preview(which))

    @staticmethod
    def _set_entry_text(entry, text):
        entry.delete(0, "end")
        entry.insert(0, text)

    def _code_value_text(self, value, size):
        """代码里带的数值 → 数值框文字（跟随 HEX 勾选）。"""
        return hexs(value, size) if self.var_hex.get() else str(value)

    def _preview_switch_side(self, enable):
        """预览开关类的一侧：自动设置类型和数值（ASM 只校验多地址代码），返回错误文本。"""
        kind = self.kind.get() or SWITCH_KIND
        w = self.sw_on_code if enable else self.sw_off_code
        text = trim_project_code(w.get("1.0", "end-1c"), kind)
        if not text:
            if not enable:
                self._sw_off_type = ""
            return ""
        if kind == ASM_KIND:
            _writes, err = parse_asm_code(text)
            if err:
                return ("× " + err) if enable else ("× 关：" + err)
            return ""
        _expr, size, value, _is_code, err = parse_switch_code(text)
        if err:
            return ("× " + err) if enable else ("× 关：" + err)
        if enable:
            if size:
                cur = self.e_type.get()
                if not (is_float_type(cur) and size_of(cur) == size) \
                        and not is_byte_array_type(cur):
                    self.e_type.set(TYPE_NAME_OF[size])
                    self._sync_type_controls()
            if value is not None and size:
                self._set_entry_text(self.sw_on_value,
                                     self._code_value_text(value, size))
        else:
            if size:
                self._sw_off_type = TYPE_NAME_OF[size]
            if value is not None and size:
                shown = (hexs(value, size) if self.var_hex.get()
                         else str(value))
                self._set_entry_text(self.sw_off_value, shown)
        return ""

    def _preview(self, which=None):
        """自动解读代码：填类型/值；开关类左右两侧各自解析。"""
        self._prev_job = None
        if (self.kind.get() or "") in (SWITCH_KIND, ASM_KIND):
            sides = ([True] if which == "on" else
                     [False] if which == "off" else [True, False])
            errs = []
            for enable in sides:
                e = self._preview_switch_side(enable)
                if e:
                    errs.append(e)
            if errs:
                self._msg(errs[0], True)
            else:
                self._msg("")
            return
        raw = self.e_code.get("1.0", "end-1c")
        text = trim_project_code(raw, self.kind.get())
        if text != raw:
            self.e_code.delete("1.0", "end")
            self.e_code.insert("1.0", text)
            self.e_code.mark_set("insert", "end-1c")
            self.e_code.see("end")
        if self.kind.get() == SWITCH_CHEAT_KIND:
            try:
                SwitchCheatProgram(text)
            except ValueError as e:
                self._msg("× " + str(e), True)
                return
            self._msg("")
            return
        _expr, size, value, _is_code, err = parse_project_code(text)
        if err:
            self._msg("× " + err, True)
            return
        if size and not self.var_data.get() and self.e_type.get() != BYTE_ARRAY:
            cur = self.e_type.get()
            if not (is_float_type(cur) and size_of(cur) == size):
                self.e_type.set(TYPE_NAME_OF[size])
                cur = self.e_type.get()
            if (value is not None
                    and self.kind.get() == "数值修改/锁定"
                    and not self.e_value.get().strip()
                    and not is_float_type(cur)
                    and not self.var_data.get()):
                use_hex = (self.var_hex.get()
                           or self.kind.get() == "数值修改/锁定")
                self.e_value.delete(0, "end")
                self.e_value.insert(0, hexs(value, size) if use_hex
                                    else str(value))
        self._msg("")

    def _pick_type(self, size):
        """根据类型下拉框、字节数组长度和代码宽度确定实际类型；错误时返回 None。"""
        cur_sel = self.e_type.get() or "4 字节"
        if cur_sel == BYTE_ARRAY:
            try:
                ba_n = int(self.e_len.get().strip())
            except ValueError:
                self._msg("× 字节数组长度要填数字", True)
                self.e_len.focus_set()
                return None
            if not 1 <= ba_n <= 65535:
                self._msg("× 字节数组长度要在 1 ~ 65535 之间", True)
                self.e_len.focus_set()
                return None
            cur_typ = "%s(%d)" % (BYTE_ARRAY, ba_n)
        else:
            cur_typ = cur_sel
        if is_byte_array_type(cur_typ):
            return cur_typ
        if size:
            if is_float_type(cur_typ) and size_of(cur_typ) == size:
                return cur_typ
            return TYPE_NAME_OF[size]
        return cur_typ

    def _ok(self):
        kind = self.kind.get() or KINDS[0]
        if kind == SWITCH_CHEAT_KIND:
            self._ok_switch_cheat()
            return
        if kind == ASM_KIND:
            self._ok_asm()
            return
        if kind == SWITCH_KIND:
            self._ok_switch()
            return
        data_on = ((kind in ("数值读取", "数值修改/锁定"))
                   and bool(self.var_data.get()))
        ref = self._data_ref if data_on else ""
        hexmode = True if data_on else bool(self.var_hex.get())
        name = self.e_name.get().strip() or ("%s %d" % (kind,
                                                     len(self.app.cheats) + 1))
        code_text = trim_project_code(
            self.e_code.get("1.0", "end-1c"), kind)
        expr, size, _code_val, _is_code, err = parse_project_code(code_text)
        if err:
            self._msg("× " + err, True)
            return
        typ = self._pick_type(size)
        if typ is None:
            return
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
        vtext, opts, sel = "", [], 0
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
            "on_value": "", "off_value": "",
            "off_code": "", "off_expr": "", "off_type": "",
            "options": opts, "sel": sel,
            "mode": (self.var_mode.get()
                     if kind == "数值修改/锁定" else ""),
        }
        self.win.destroy()

    def _ok_switch(self):
        """开关功能：左关右开，各自解析代码 / 地址；关侧空 = 没有关闭侧。"""
        name = self.e_name.get().strip() or ("%s %d" % (
            "开关功能", len(self.app.cheats) + 1))
        hexmode = bool(self.var_hex.get())
        on_code = trim_project_code(
            self.sw_on_code.get("1.0", "end-1c"), "开关功能")
        on_expr, on_size, on_code_val, _is, err = parse_switch_code(on_code)
        if err:
            self._msg("× " + err, True)
            return
        on_type = self._pick_type(on_size)
        if on_type is None:
            return
        on_text = self.sw_on_value.get().strip()
        if not on_text and on_size and on_code_val is not None:
            on_text = (hexs(on_code_val, on_size) if hexmode
                       else str(on_code_val))
        if not on_text:
            self._msg("× 开值不能空", True)
            self.sw_on_value.focus_set()
            return
        try:
            raw = parse_typed(on_text, on_type, hexmode)
        except ValueError as e:
            self._msg("× 开值：" + str(e), True)
            self.sw_on_value.focus_set()
            return
        on_text = format_typed(on_type, raw, hexmode)

        off_code = trim_project_code(
            self.sw_off_code.get("1.0", "end-1c"), "开关功能")
        off_expr, off_code_size, off_code_val = "", 0, None
        if off_code:
            off_expr, off_code_size, off_code_val, _ois, oerr = parse_switch_code(off_code)
            if oerr:
                self._msg("× 关：" + oerr, True)
                return
        off_text = self.sw_off_value.get().strip()
        if (not off_text and off_code and off_code_size
                and off_code_val is not None):
            off_text = (hexs(off_code_val, off_code_size) if hexmode
                        else str(off_code_val))
        off_type = ""
        if not off_code and not off_text:
            # 关闭没有填写任何内容：没有关闭侧，不分配关闭按钮
            off_code, off_expr, off_text = "", "", ""
        else:
            if not off_text:
                self._msg("× 关值不能空", True)
                self.sw_off_value.focus_set()
                return
            if off_code_size:
                off_type = TYPE_NAME_OF[off_code_size]
            elif (self._sw_off_type in TYPES
                  or is_byte_array_type(self._sw_off_type)):
                off_type = self._sw_off_type
            else:
                off_type = on_type
            try:
                raw_off = parse_typed(off_text, off_type, hexmode)
            except ValueError as e:
                self._msg("× 关值：" + str(e), True)
                self.sw_off_value.focus_set()
                return
            off_text = format_typed(off_type, raw_off, hexmode)
            if not off_expr:
                off_expr = on_expr
        self.result = {
            "name": name, "kind": "开关功能", "expr": on_expr,
            "type": on_type, "hex": hexmode,
            "show_text": False, "data_ref": "",
            "value": on_text, "code": on_code,
            "on_value": on_text, "off_value": off_text,
            "off_code": off_code, "off_expr": off_expr,
            "off_type": off_type,
            "options": [], "sel": 0, "mode": "",
        }
        self.win.destroy()

    def _ok_asm(self):
        """多代码开关（ASM）：左关（选填）/右开（必填），每行一个地址 + 值。"""
        name = self.e_name.get().strip() or ("%s %d" % (
            ASM_KIND, len(self.app.cheats) + 1))
        on_code = trim_project_code(
            self.sw_on_code.get("1.0", "end-1c"), ASM_KIND)
        on_writes, err = parse_asm_code(on_code)
        if err:
            self._msg("× " + err, True)
            self.sw_on_code.focus_set()
            return
        off_code = trim_project_code(
            self.sw_off_code.get("1.0", "end-1c"), ASM_KIND)
        off_writes = []
        if off_code:
            off_writes, oerr = parse_asm_code(off_code)
            if oerr:
                self._msg("× 关：" + oerr, True)
                self.sw_off_code.focus_set()
                return
        else:
            off_code = ""
        self.result = {
            "name": name, "kind": ASM_KIND,
            "expr": on_writes[0]["expr"],
            "type": on_writes[0]["type"] if on_writes else "4 字节",
            "hex": True, "show_text": False, "data_ref": "",
            "value": "", "code": on_code,
            "on_value": "", "off_value": "",
            "off_code": off_code, "off_expr": "", "off_type": "",
            "on_writes": on_writes, "off_writes": off_writes,
            "options": [], "sel": 0, "mode": "",
            "addr_ok": None, "addr_err": "",
        }
        self.win.destroy()

    def _ok_switch_cheat(self):
        """Switch 金手指：直接保存整段金手指代码，不需要地址 / 数值。"""
        code = trim_project_code(
            self.e_code.get("1.0", "end-1c"), SWITCH_CHEAT_KIND)
        try:
            prog = SwitchCheatProgram(code)
        except ValueError as e:
            self._msg("× " + str(e), True)
            self.e_code.focus_set()
            return
        name = (self.e_name.get().strip() or prog.title
                or ("%s %d" % (SWITCH_CHEAT_KIND,
                               len(self.app.cheats) + 1)))
        self.result = {
            "name": name, "kind": SWITCH_CHEAT_KIND, "expr": "",
            "type": "4 字节", "hex": True,
            "show_text": False, "data_ref": "",
            "value": "", "code": code,
            "on_value": "", "off_value": "",
            "off_code": "", "off_expr": "", "off_type": "",
            "on_writes": [], "off_writes": [],
            "options": [], "sel": 0, "mode": "", "on": False,
            "addr_ok": None, "addr_err": "",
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

    def __init__(self, app, labels, keys, current, on_pick,
                 x, y, cell_w=140, cell_h=22):
        self.app = app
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
        self._refresh_on = True
        self._last_lock = 0.0
        self._last_read = 0.0
        self._loop_job = None
        self._switch_cheat_lock = threading.Lock()
        self._job_gen = 0
        self.q = queue.Queue()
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
        self._asm_addr_overlays = {}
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
        """窗口 / 任务栏图标：读 img 目录的 app.ico / app.png。

        .ico 比 .png 旧就不用（换图后不会还显示旧图标），改用 app.png。
        两套素材都找不到时保持默认空白图标。
        """
        ico = resource_path(os.path.join("img", "app.ico"))
        png = resource_path(os.path.join("img", "app.png"))
        if os.path.exists(ico) and (not os.path.exists(png) or
                                    os.path.getmtime(ico) >= os.path.getmtime(png)):
            try:
                root.iconbitmap(ico)
                root.iconbitmap(default=ico)   # 弹窗也用它
                return
            except tk.TclError:
                pass
        if os.path.exists(png):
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
        self.b_bot = ttk.Button(bar, text="sys-bot连接",
                                command=lambda: self.connect("botbase"))
        self.b_bot.pack(side="left", padx=3)
        self.b_emu = ttk.Button(bar, text="模拟器连接",
                                command=lambda: self.connect("emu"))
        self.b_emu.pack(side="left", padx=(10, 3))
        Tip(self.b_emu, "模拟器开启GDB端口6543")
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
        self.nb = TabHost()
        self.t_table = ttk.Frame(self.pages, padding=8)
        self.t_about = ttk.Frame(self.pages, padding=8)
        self._build_table()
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
        for fr, text in ((self.t_table, "功能表"), (self.t_about, "关于")):
            self.nb.add(fr)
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
            "弹窗添加一个项目（数值读取 / 数值修改/锁定 / 开关功能 / 多代码开关（ASM））")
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
        self.b_refresh = ttk.Button(row, text="停止刷新", width=10,
                                    command=self.toggle_global_refresh)
        self.b_refresh.pack(side="left", padx=(4, 0))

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
            kind_label = KIND_DISPLAY.get(kind, kind)
            v = self._value_cell_text(c)
            action = ""
            if kind == "数值读取":
                now = self._fmt_num(c, c.get("now"))
                state = c.get("state") or "-"
                action = self._action_text(c)
            elif kind == "数值修改/锁定":
                now = c.get("pending") or self._fmt_num(c, c.get("now"))
                state = (c.get("state") or
                         ("锁定中" if c.get("on") else "-"))
                mode = c.get("mode") if c.get("mode") in MODES else "修改"
                action = ("解锁" if c.get("on") else "锁定"
                          ) if mode == "锁定" else "修改"
            elif kind == SWITCH_CHEAT_KIND:
                now = "-"
                state = "开" if c.get("on") else "关"
                action = "关" if c.get("on") else "开"
            else:
                now = self._fmt_switch_now(c)
                state = c.get("state") or ""
                if state in ("", "-"):
                    state = "关闭"
                action = switch_button_text(c)
            self.tree.insert("", "end", iid=str(i),
                             values=(self._row_name(i), kind_label,
                                     self._addr_cell_text(c),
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
            if is_header(c) or is_link(c):
                continue
            kind = norm_kind(c.get("kind"))
            if kind in ("数值读取", "数值修改/锁定", SWITCH_KIND, ASM_KIND,
                        SWITCH_CHEAT_KIND):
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
        for cv in list(self._asm_addr_overlays.values()):
            try:
                cv.destroy()
            except tk.TclError:
                pass
        self._asm_addr_overlays = {}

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

    def _action_text(self, c):
        """操作列单个按钮的文字。"""
        kind = norm_kind(c.get("kind"))
        if kind == "数值读取":
            return "停止" if self._row_refresh_on(c) else "刷新"
        if kind == SWITCH_CHEAT_KIND:
            return "关" if c.get("on") else "开"
        if is_switch_kind(kind):
            return switch_button_text(c)
        mode = c.get("mode") if c.get("mode") in MODES else "修改"
        if mode == "锁定":
            return "解锁" if c.get("on") else "锁定"
        return "修改"

    def _row_refresh_on(self, c):
        """这一行数值读取当前是否在自动刷新。"""
        return bool(self._refresh_on and not c.get("paused"))

    def _sync_refresh_button(self):
        try:
            self.b_refresh.configure(
                text="停止刷新" if self._refresh_on else "开始刷新")
        except (AttributeError, tk.TclError):
            pass

    def _refresh_action_cell(self, i, c):
        text = self._action_text(c)
        self._cell(i, "action", text)
        w = self._cell_widgets.get((str(i), "action"))
        if isinstance(w, tk.Button):
            w.configure(text=text)

    def toggle_row_refresh(self, i=None):
        """数值读取：单行切换 停止 / 刷新。"""
        if i is None:
            i = self._sel_index()
        if i is None or not 0 <= i < len(self.cheats):
            return
        c = self.cheats[i]
        if norm_kind(c.get("kind")) != "数值读取":
            return
        name = c.get("name") or ""
        if self._row_refresh_on(c):
            c["paused"] = True
            msg = "已停止刷新：%s" % name
        else:
            c["paused"] = False
            if not self._refresh_on:
                self._refresh_on = True
                self._sync_refresh_button()
            self._last_read = 0.0
            msg = "开始刷新：%s" % name
        self._refresh_action_cell(i, c)
        self.status.config(text=msg)

    def toggle_global_refresh(self):
        """停止 / 开始全部数值读取类型的刷新。"""
        self._refresh_on = not self._refresh_on
        on = self._refresh_on
        for i, c in enumerate(self.cheats):
            if norm_kind(c.get("kind")) != "数值读取":
                continue
            c["paused"] = not on
            self._refresh_action_cell(i, c)
        self._sync_refresh_button()
        if on:
            self._last_read = 0.0
        self.status.config(
            text="全部数值读取：%s" % ("开始刷新" if on else "已停止刷新"))

    def _place_action_button(self, key, i, text, x, y, w, h, used):
        b = self._cell_widgets.get(key)
        if not isinstance(b, tk.Button):
            if b is not None:
                del self._cell_widgets[key]
                self._release_cell_widget(b)
            b = self._acquire_button()
            self._cell_widgets[key] = b
        b._nx_i = i
        b.configure(text=text, foreground="#000000")
        b.place(x=x, y=y, width=w, height=h)
        b.lift()
        used.add(id(b))
        return b

    def _release_action_key(self, key):
        w = self._cell_widgets.pop(key, None)
        if w is not None:
            self._release_cell_widget(w)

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
            box = self.tree.bbox(iid, "action")
            c = self.cheats[i]
            if box:
                y = box[1] + 1
                h = max(18, box[3] - 2)
                bw = min(max(26, box[2] - 6), max(26, CELL_BTN_W + 2))
                self._place_action_button(
                    key, i, self._action_text(c),
                    box[0] + (box[2] - bw) // 2, y, bw, h, used)
            else:
                self._release_action_key(key)
        for k, w in list(self._cell_widgets.items()):
            if id(w) not in used:
                del self._cell_widgets[k]
                self._release_cell_widget(w)
        self._sync_overlays()

    def _sync_overlays(self):
        self._sync_header_boxes()
        self._sync_name_overlays()
        self._sync_asm_addr_overlays()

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
                        self._overlay_popup(idx, e))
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

    def _sync_asm_addr_overlays(self):
        """ASM 开关地址列显示「失败」时用红色文字覆盖层（只染这一格）。"""
        rows = []
        for i, c in enumerate(self.cheats):
            if is_header(c) or is_link(c):
                continue
            if is_asm_kind(c.get("kind")) and c.get("addr_ok") is False:
                rows.append((str(i), i))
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
            box = self.tree.bbox(iid, "addr")
            if not box:
                cv = self._asm_addr_overlays.get(iid)
                if cv is not None:
                    try:
                        cv.place_forget()
                    except tk.TclError:
                        pass
                continue
            seen.add(iid)
            selected = iid in sel
            cv = self._asm_addr_overlays.get(iid)
            if cv is None or not cv.winfo_exists():
                cv = tk.Canvas(self.tree, height=1, highlightthickness=0,
                               bd=0, takefocus=False, cursor="arrow")
                cv.bind("<ButtonPress-1>", lambda e, idx=i:
                        self._asm_addr_select(idx))
                cv.bind("<Double-1>", lambda e, idx=i:
                        self._asm_addr_double(idx))
                cv.bind("<Button-3>", lambda e, idx=i:
                        self._popup_row_menu(idx, e.x_root, e.y_root))
                cv.bind("<MouseWheel>", self._cell_wheel)
                self._asm_addr_overlays[iid] = cv
            h = max(20, box[3] - 1)
            state = (selected, box[2], h)
            if getattr(cv, "_nx_state", None) != state:
                cv._nx_state = state
                cv.configure(bg=(BRAND if selected else "#FFFFFF"))
                cv.delete("all")
                cv.create_text(max(1, box[2] // 2), h // 2, text="失败",
                               fill=("#FFFFFF" if selected else "#CF222E"),
                               font=UI_FONT, anchor="center")
            cv.place(x=box[0], y=box[1], width=box[2], height=h)
        for iid, cv in list(self._asm_addr_overlays.items()):
            if iid in seen:
                continue
            try:
                cv.destroy()
            except tk.TclError:
                pass
            del self._asm_addr_overlays[iid]

    def _asm_addr_select(self, i):
        if 0 <= i < len(self.cheats):
            self._overlay_select(i)

    def _asm_addr_double(self, i):
        if not 0 <= i < len(self.cheats):
            return "break"
        self._overlay_select(i)
        self.edit_row(i)
        return "break"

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
                        self._overlay_popup(idx, e))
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

    def _overlay_select(self, i):
        self._sel = i
        try:
            self.tree.selection_set(str(i))
            self.tree.focus_set()
        except tk.TclError:
            pass

    def _overlay_tree_event(self, i, ev):
        box = self._header_canvas_pos(i)
        if not box:
            return None
        e2 = type("NxEv", (), {})()
        e2.x = box[0] + ev.x
        e2.y = box[1] + ev.y
        return e2

    def _overlay_popup(self, i, ev):
        if not 0 <= i < len(self.cheats):
            return "break"
        self._popup_row_menu(i, ev.x_root, ev.y_root)
        return "break"

    def _name_overlay_press(self, i, ev):
        if not 0 <= i < len(self.cheats):
            return "break"
        self._overlay_select(i)
        e2 = self._overlay_tree_event(i, ev)
        if e2:
            self.tree_press(e2)
        return "break"

    def _name_overlay_motion(self, i, ev):
        e2 = self._overlay_tree_event(i, ev)
        if e2:
            self.tree_drag_motion(e2)
        return "break"

    def _name_overlay_release(self, i, ev):
        e2 = self._overlay_tree_event(i, ev)
        if e2:
            self.tree_drag_release(e2)
        return "break"

    def _name_overlay_double(self, i, ev):
        if not 0 <= i < len(self.cheats):
            return "break"
        self._overlay_select(i)
        self.edit_name_cell(i, str(i))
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
        self._overlay_select(i)
        if not is_link(c):
            bx = level_of(c) * self._indent_px + 1
            if bx - 1 <= ev.x <= bx + 16:
                self.toggle_header(i)
                return "break"
        e2 = self._overlay_tree_event(i, ev)
        if e2:
            self.tree_press(e2)
        return "break"

    def _header_overlay_motion(self, i, ev):
        e2 = self._overlay_tree_event(i, ev)
        if e2:
            self.tree_drag_motion(e2)
        return "break"

    def _header_overlay_release(self, i, ev):
        was_drag = self._dragging
        e2 = self._overlay_tree_event(i, ev)
        if e2:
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
        self._overlay_select(i)
        self.edit_row(i)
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
        if kind == "数值读取":
            self._sel = i
            try:
                self.tree.selection_set(str(i))
                self.tree.see(str(i))
            except tk.TclError:
                pass
            self.toggle_row_refresh(i)
            return
        if kind == SWITCH_CHEAT_KIND:
            self._sel = i
            try:
                self.tree.selection_set(str(i))
                self.tree.see(str(i))
            except tk.TclError:
                pass
            if c.get("on"):
                self._unlock_switch_cheat(i)
            else:
                self._lock_switch_cheat(i)
            return
        if is_switch_kind(kind):
            self._sel = i
            try:
                self.tree.selection_set(str(i))
                self.tree.see(str(i))
            except tk.TclError:
                pass
            # 单个按钮切换：有关闭侧时，启用后按钮变「关闭」，再点发送关闭并变回「启用」
            self.send_switch(i, enable=not (switch_has_off(c) and c.get("sw_on")))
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
        self._picker = OptionPicker(self, labels, keys, cur,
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
            _k0, b0 = rows[0]
            _k1, b1 = rows[-1]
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
        if key == "action":
            if kind == "数值修改/锁定":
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
                self.status.config(text="开关功能的开/关代码和数值在项目编辑里设置")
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

    def _inline_target_editor(self, i, box, cur):
        """在单元格上放一个临时 Entry，提交后只改目标值。"""
        x, y, w, h = box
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
        cur = str(c.get("value") or "").strip()
        if not cur and c.get("now"):
            cur = format_typed(c["type"], c["now"],
                               self._target_hexmode(c))
        if cur == "-":
            cur = ""
        self._inline_target_editor(i, box, cur)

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
        self._inline_target_editor(i, box, str(c.get("value") or "").strip())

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
            if is_switch_cheat_kind(c.get("kind")):
                self.status.config(text="这一条正在锁定，先点「关」再改")
            else:
                self.status.config(text="这一条正在锁值，先点「解锁」再改")
            return
        got = EditDialog(self, c).show()
        if not got:
            return
        old_expr, old_type = c["expr"], c["type"]
        old_kind = norm_kind(c.get("kind"))
        old_code = c.get("code") or ""
        old_off = (c.get("off_expr"), c.get("off_type"),
                   c.get("off_value"), c.get("off_code"))
        c.update(got)
        c["wb"] = b""
        c.pop("pending", None)
        c.pop("_sw_saved", None)
        new_kind = norm_kind(c.get("kind"))
        new_off = (c.get("off_expr"), c.get("off_type"),
                   c.get("off_value"), c.get("off_code"))
        new_code = c.get("code") or ""
        if (got["expr"] != old_expr or got["type"] != old_type
                or old_code != new_code):   # 换了代码/指针/宽度：旧地址作废
            c["addr"] = 0
            c["now"] = b""
            c["state"] = "关闭" if is_switch_kind(new_kind) else ""
            c.pop("now_type", None)
            if is_switch_kind(new_kind) or is_switch_kind(old_kind):
                c["sw_on"] = False
        elif old_kind != new_kind:
            c["now"] = b""
            c["state"] = "关闭" if is_switch_kind(new_kind) else ""
            c.pop("now_type", None)
            c["sw_on"] = False
        elif is_switch_kind(new_kind) and old_off != new_off:
            c["now"] = b""
            c["state"] = "关闭"
            c.pop("now_type", None)
            c["sw_on"] = False
        if new_kind == ASM_KIND:
            c["addr_ok"] = None
            c["addr_err"] = ""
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
        got["sw_on"] = False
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

    def _asm_check_addrs(self, c):
        """校验 ASM 开关的全部地址能否解析，返回 (ok, err)。"""
        writes = list(asm_side_writes(c, True))
        if switch_has_off(c):
            writes.extend(asm_side_writes(c, False))
        if not writes:
            return False, "没有可读取的地址"
        for w in writes:
            expr = str((w or {}).get("expr") or "").strip()
            if not expr:
                return False, "代码里没有地址"
            try:
                self.eval_pointer(expr)
            except Exception as e:          # noqa: BLE001
                return False, short_err(e)
        return True, ""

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

    def _fmt_switch_now(self, c):
        """开关功能「当前值」列：显示最后一次单向发送的数值（ASM 不适用）。"""
        if is_asm_kind(c.get("kind")):
            return "-"
        raw = c.get("now")
        if not raw:
            return "-"
        typ = c.get("now_type")
        if not (typ in TYPES or is_byte_array_type(typ)):
            typ = switch_side_type(c, True)
        return format_typed(typ, raw, self._row_hex(c))

    def _fmt_side_text(self, c, enable, text):
        """开关功能某一侧的数值文本 → 按该侧类型 / 项目进制显示。"""
        text = str(text or "").strip()
        if not text:
            return "-"
        typ = switch_side_type(c, enable)
        try:
            raw = parse_typed(text, typ, self._row_hex(c))
        except ValueError:
            return text
        return format_typed(typ, raw, self._row_hex(c))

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

    def _addr_cell_text(self, c):
        """地址列：普通类别显示地址；ASM 开关显示地址解析 成功 / 失败。"""
        if is_asm_kind(c.get("kind")):
            ok = c.get("addr_ok")
            if ok is True:
                return "读取成功"
            if ok is False:
                return "失败"
            return "-"
        if is_switch_cheat_kind(c.get("kind")):
            return "-"
        return fmt_addr(c.get("addr"))

    def _type_display(self, c):
        if is_asm_kind(c.get("kind")) or is_switch_cheat_kind(c.get("kind")):
            return "-"
        typ = str(c.get("type") or "")
        return BYTE_ARRAY if is_byte_array_type(typ) else typ

    def _value_cell_text(self, c):
        """「值」列要显示的文字（表格 / 局部刷新共用）。"""
        kind = norm_kind(c.get("kind"))
        if kind == ASM_KIND:
            on_n = len(asm_side_writes(c, True))
            if not switch_has_off(c):
                return "%d 个地址" % on_n
            return "%d / %d 个地址" % (on_n, len(asm_side_writes(c, False)))
        if kind == "开关功能":
            on_txt = self._fmt_side_text(
                c, True, c.get("on_value") or c.get("value"))
            if not switch_has_off(c):
                return on_txt
            off_txt = self._fmt_side_text(c, False, c.get("off_value"))
            return "%s / %s" % (on_txt, off_txt)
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

    def _fmt_text(self, c, text, typ=None):
        """项目里存的数值文本 → 按项目进制显示（可按指定类型）。"""
        text = str(text or "").strip()
        if not text:
            return "-"
        use_typ = typ or c.get("type") or "4 字节"
        try:
            raw = parse_typed(text, use_typ, self._row_hex(c))
        except ValueError:
            return text
        return format_typed(use_typ, raw, self._row_hex(c))

    def _row_packed(self, c):
        hexmode = (self._target_hexmode(c)
                   if (c.get("kind") or "") == "数值修改/锁定"
                   else self._row_hex(c))
        return parse_typed(self._row_value_text(c), c["type"], hexmode)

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
        kind = norm_kind(c.get("kind"))
        if kind == "数值读取":
            self.status.config(text="数值读取项目不写内存，用「读取一次」刷新当前值")
            return
        if is_switch_cheat_kind(kind):
            self.status.config(text="Switch 金手指请点「操作」列的「开」/「关」")
            return
        if is_switch_kind(kind):
            self.status.config(text="%s是单个按钮切换：点「启用」/「关闭」"
                                    % ("ASM 开关" if kind == ASM_KIND else "开关功能"))
            return
        if kind == "数值修改/锁定":
            if (c.get("mode") or "修改") == "修改":
                self.status.config(
                    text="这个项目是「修改」方式，请点「操作」列的「修改」")
                return
        if c.get("on"):
            self._disable_rows([i])
        else:
            self._enable_rows([i])

    def send_switch(self, i, enable=True):
        """开关类：单向发送一次开（启用）或关（关闭），不锁定、不回读。"""
        if not 0 <= i < len(self.cheats):
            return
        c = self.cheats[i]
        if is_header(c) or is_link(c):
            return
        kind = norm_kind(c.get("kind"))
        if not is_switch_kind(kind):
            return
        if not self._need_link():
            return
        if kind == ASM_KIND:
            self._send_asm(i, enable)
            return
        if enable:
            expr = switch_side_expr(c, True)
            typ = switch_side_type(c, True)
            text = str(c.get("on_value") or c.get("value") or "").strip()
            word = "启用"
        else:
            if not switch_has_off(c):
                self.status.config(text="这一条没有填写关闭值，只有启用")
                return
            expr = switch_side_expr(c, False)
            typ = switch_side_type(c, False)
            text = str(c.get("off_value") or "").strip()
            word = "关闭"
        if not str(expr or "").strip():
            self.status.config(text="× 没有可用的代码 / 地址")
            return
        if not text:
            self.status.config(text="× 没有可发送的数值")
            return
        try:
            data = parse_typed(text, typ, self._row_hex(c))
        except ValueError as e:
            self.status.config(text="× " + str(e))
            return
        n = self.n
        self.status.config(text="正在%s %s…" % (word, c["name"]))

        def job():
            addr = self.eval_pointer(expr)
            n.write(addr, data)
            return addr

        def done(addr):
            if enable:
                c["addr"] = addr
                self._cell(i, "addr", fmt_addr(addr))
            c["now"] = data
            c["now_type"] = typ
            c["state"] = "开启" if enable else "关闭"
            # 单个按钮切换：只有有关闭侧时，启用后按钮才变「关闭」
            c["sw_on"] = bool(enable and switch_has_off(c))
            self._cell(i, "now", self._fmt_switch_now(c))
            self._cell(i, "state", c["state"])
            self._cell(i, "action", switch_button_text(c))
            self._sync_cell_widgets()
            shown = format_typed(typ, data, self._row_hex(c))
            self.status.config(text="已%s 0x%X = %s" % (word, addr, shown))

        self.run(job, done, None,
                 on_error=lambda m: self.status.config(text="× " + short_err(m)))

    def _send_asm(self, i, enable):
        """多代码开关（ASM）：一次性把所有地址的开/关值写一遍，不锁定、不回读。"""
        c = self.cheats[i]
        if enable:
            writes = asm_side_writes(c, True)
            word = "启用"
        else:
            if not switch_has_off(c):
                self.status.config(text="这一条没有填写关闭代码，只有启用")
                return
            writes = asm_side_writes(c, False)
            word = "关闭"
        if not writes:
            self.status.config(text="× 没有可发送的代码")
            return
        items = []
        for w in writes:
            w = w or {}
            expr = str(w.get("expr") or "").strip()
            typ = w.get("type")
            typ = (typ if (typ in TYPES or is_byte_array_type(typ))
                   else "4 字节")
            text = str(w.get("value") or "").strip()
            if not expr or not text:
                self.status.config(text="× 代码格式不完整")
                return
            try:
                data = parse_typed(text, typ, True)
            except ValueError as e:
                self.status.config(text="× " + str(e))
                return
            items.append((expr, data))
        n = self.n
        self.status.config(text="正在%s %s…" % (word, c["name"]))

        def job():
            out = []
            for expr, data in items:
                addr = self.eval_pointer(expr)
                n.write(addr, data)
                out.append((addr, data))
            return out

        def done(res):
            c["state"] = "开启" if enable else "关闭"
            c["sw_on"] = bool(enable and switch_has_off(c))
            self._cell(i, "state", c["state"])
            self._cell(i, "action", switch_button_text(c))
            self._sync_cell_widgets()
            self.status.config(text="已%s %s（%d 个地址）"
                                    % (word, c["name"], len(res)))

        self.run(job, done, None,
                 on_error=lambda m: self.status.config(text="× " + short_err(m)))

    def _switch_program(self, c):
        code = str(c.get("code") or "")
        prog = c.get("_sw_prog")
        if prog is not None and c.get("_sw_prog_code") == code:
            return prog
        prog = SwitchCheatProgram(code)
        c["_sw_prog"] = prog
        c["_sw_prog_code"] = code
        return prog

    def _exec_switch_cheat(self, c, n):
        prog = self._switch_program(c)
        main = getattr(n, "main_addr", 0) or 0
        if not main:
            raise LinkError("还不知道 main 地址（先连接）")
        heap = getattr(n, "heap_addr", 0) or 0
        alias = getattr(n, "alias_addr", 0) or 0
        return prog.run(n.read, n.write, main, heap, alias)

    def _lock_switch_cheat(self, i):
        """Switch 金手指「开」：立刻执行一遍并进入 300ms 锁定循环。"""
        if not 0 <= i < len(self.cheats):
            return
        c = self.cheats[i]
        if not is_switch_cheat_kind(c.get("kind")):
            return
        if not self._need_link():
            return
        try:
            prog = self._switch_program(c)
        except ValueError as e:
            self.status.config(text="× " + str(e))
            return
        n = self.n
        self.status.config(text="正在开启 %s…" % c["name"])

        def job():
            main = getattr(n, "main_addr", 0) or 0
            if not main:
                raise LinkError("还不知道 main 地址（先连接）")
            heap = getattr(n, "heap_addr", 0) or 0
            alias = getattr(n, "alias_addr", 0) or 0
            saved = []
            seen = set()

            def save_write(addr, data):
                if addr not in seen:
                    old = n.read(addr, len(data))
                    if old is None or len(old) < len(data):
                        raise ValueError("写之前读不到 0x%X" % addr)
                    saved.append((addr, bytes(old[:len(data)])))
                    seen.add(addr)
                n.write(addr, data)

            try:
                with self._switch_cheat_lock:
                    prog.run(n.read, save_write, main, heap, alias)
            except Exception:
                for addr, raw in reversed(saved):
                    try:
                        n.write(addr, raw)
                    except Exception:           # noqa: BLE001
                        pass
                raise
            return prog, saved

        def done(res):
            _prog, saved = res
            c["on"] = True
            c["_sw_saved"] = saved
            c["state"] = "开"
            self._cell(i, "state", "开")
            self._cell(i, "action", "关")
            self._sync_cell_widgets()
            self._last_lock = 0.0
            self.status.config(text="已开 %s" % c["name"])

        self.run(job, done, None,
                 on_error=lambda m: self.status.config(text="× " + short_err(m)))

    def _unlock_switch_cheat(self, i):
        """Switch 金手指「关」：停止锁定并还原开启前的原值 / 原指令。"""
        if not 0 <= i < len(self.cheats):
            return
        c = self.cheats[i]
        if not is_switch_cheat_kind(c.get("kind")) or not c.get("on"):
            return
        c["on"] = False                    # 先停掉锁定循环
        c["state"] = "关"
        self._cell(i, "state", "关")
        self._cell(i, "action", "开")
        self._sync_cell_widgets()
        n = self.n
        if not n:
            self.status.config(text="已关 %s" % c["name"])
            return
        self.status.config(text="正在关闭 %s…" % c["name"])

        def job():
            with self._switch_cheat_lock:
                return restore_switch_cheat(n, c)

        def done(res):
            restored, skipped = res
            c.pop("_sw_saved", None)
            note = ("；还原 %d 条原值" % restored) if restored else ""
            if skipped:
                note += "（%d 条无法还原）" % skipped
            self.status.config(text="已关 %s%s" % (c["name"], note))

        self.run(job, done, None,
                 on_error=lambda m: self.status.config(
                     text="× 还原失败：" + short_err(m)))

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
        if c.get("on"):
            self.write_once()

    def _enable_rows(self, idxs):
        """数值修改/锁定（方式=锁定）：持续写入目标值。"""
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
            if norm_kind(c.get("kind")) != "数值修改/锁定":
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
                    n.write(addr, data)
                    # 单向发送：只发不回读，也不保存原值
                    out.append((i, addr, data, ""))
                except Exception as e:          # noqa: BLE001
                    out.append((i, 0, b"", short_err(e)))
            return out

        def done(res):
            ok = 0
            for i, addr, data, err in res:
                c = self.cheats[i]
                if err:
                    c["state"] = "× " + err[:18]
                    continue
                c["on"] = True
                c["orig"] = b""
                c["orig_addr"] = 0
                c["addr"] = addr
                c["now"] = data
                c["wb"] = data
                c["state"] = "锁定中"
                c.pop("pending", None)
                ok += 1
            self.render_table(keep=True)
            self._last_lock = 0.0
            self.status.config(text="已锁定 %d 条（每 %d ms 锁一次；点「解锁」停止）"
                                    % (ok, self._lock_ms()))

        self.run(job, done, None,
                 on_error=lambda m: self.status.config(text="× " + short_err(m)))

    def _disable_rows(self, idxs):
        """数值修改/锁定（方式=锁定）：停止锁定，不写回任何值。"""
        items = []
        for i in idxs:
            if not 0 <= i < len(self.cheats):
                continue
            c = self.cheats[i]
            if not c.get("on"):
                continue
            if norm_kind(c.get("kind")) != "数值修改/锁定":
                continue
            c["on"] = False          # 先停锁，免得定时器把刚写的值又覆盖掉
            items.append((i, c))
        self.render_table(keep=True)
        if not items:
            return
        for i, c in items:
            c["state"] = "未锁定"
            c["orig"] = b""
            c["orig_addr"] = 0
            if c.get("wb"):
                c["now"] = c["wb"]
            c.pop("pending", None)
        self.render_table(keep=True)
        self.status.config(text="已停止锁定 %d 个项目" % len(items))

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
            self.status.config(text="0x%X = %s" % (addr, shown))

        self.run(job, done, None,
                 on_error=lambda m: self.status.config(text="× " + short_err(m)))

    # ---------------------------------------------------------------- 关于
    def _about_pic(self, names, size=72):
        """读关于页的图片（img 目录）；用 Pillow 平滑缩到指定大小。"""
        try:
            from PIL import Image, ImageTk
        except ImportError:
            return self._about_pic_tk(names, size)
        for rel in names:
            path = resource_path(rel)
            if not os.path.exists(path):
                continue
            try:
                im = Image.open(path).convert("RGBA")
                side = max(im.size) or 1
                scale = size / float(side)
                want = (max(1, int(round(im.width * scale))),
                        max(1, int(round(im.height * scale))))
                if want != im.size:
                    resample = getattr(Image, "Resampling", Image).LANCZOS
                    im = im.resize(want, resample)
                return ImageTk.PhotoImage(im)
            except Exception:               # noqa: BLE001
                continue
        return None

    def _about_pic_tk(self, names, size=72):
        """没有 Pillow 时的后备：Tk 只能整数倍 subsample。"""
        for rel in names:
            path = resource_path(rel)
            if not os.path.exists(path):
                continue
            try:
                img = tk.PhotoImage(file=path)
            except tk.TclError:
                continue
            side = min(img.width(), img.height())
            fac = max(1, int(round(side / float(size))))
            if fac > 1:
                img = img.subsample(fac, fac)
            return img
        return None

    def _build_about(self):
        f = self.t_about
        bg = ttk.Style().lookup("TFrame", "background") or "#f0f0f0"

        head = tk.Frame(f, bg=bg)
        head.pack(fill="x", pady=(18, 0))
        tk.Label(head, text=APP_NAME, font=("Microsoft YaHei UI", 17, "bold"),
                 bg=bg).pack()
        tk.Label(head, text="v%s  ·  by 露易娘 Ruimusume" % APP_VER,
                 foreground="#6b7684", font=("Microsoft YaHei UI", 10),
                 bg=bg).pack(pady=(4, 0))

        body = tk.Frame(f, bg=bg)
        body.pack(pady=(18, 0))
        logo = self._about_pic((os.path.join("img", "app.png"),), 72)
        art = self._about_pic((os.path.join("img", "img.png"),), 72)
        if logo:
            self._about_logo = logo            # 防止被回收
            tk.Label(body, image=logo, bg=bg, bd=0).pack(side="left", padx=(0, 26))
        info = tk.Frame(body, bg=bg)
        info.pack(side="left")
        for line in (
                "Noexes（7331） / sys-botbase（6000） / 模拟器 GDB（6543）",
                "数值读取 · 数值修改/锁定 · 开关功能 · ASM 开关 · Switch 金手指"):
            tk.Label(info, text=line, font=("Microsoft YaHei UI", 10),
                     foreground="#2b3440", bg=bg).pack(pady=2)
        if art:
            self._about_art = art
            tk.Label(body, image=art, bg=bg, bd=0).pack(side="left", padx=(26, 0))

        ttk.Separator(f).pack(fill="x", pady=(20, 12), padx=110)
        row = tk.Frame(f, bg=bg)
        row.pack()
        tk.Label(row, text="开发　", font=("Microsoft YaHei UI", 10),
                 bg=bg).pack(side="left")
        lb = tk.Label(row, text="露易娘 Ruimusume",
                      font=("Microsoft YaHei UI", 10, "underline"),
                      fg="#1a6fd4", bg=bg, cursor="hand2")
        lb.pack(side="left")
        lb.bind("<Button-1>", lambda e: webbrowser.open("https://github.com/Ruimusume"))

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
                 "emu": "模拟器 %s:%d" % (GDB_HOST, GDB_PORT)}[kind]
        self.status.config(text="正在连接 " + label + "…")

        if kind == "emu":
            def job():
                while True:
                    link = None
                    try:
                        link = GdbEmu()
                        link.prepare(
                            note=lambda s: self.q.put(("status", s)))
                        return link
                    except Exception as e:      # noqa: BLE001
                        if link is not None:
                            try:
                                link.close()
                            except Exception:   # noqa: BLE001
                                pass
                        msg = short_err(e)
                        if "连不上模拟器" in msg:
                            msg = "等待模拟器开启 GDB 端口 %d…" % GDB_PORT
                        else:
                            msg = "等待模拟器 / 游戏加载…（%s）" % msg
                        self.q.put(("status", msg))
                        time.sleep(1.0)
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
        self.render_table(keep=True)
        if not getattr(link, "bid", ""):
            # 三种后端都要抓 BID：实机先试只读段末尾，很快；找不到才小范围扫
            self._scan_bid(link)
        self._self_check(link)
        self._last_read = time.time()
        self.refresh_addresses(force=True)      # 新连接（可能换了游戏进程）全部重算

    def _self_check(self, link):
        """连上后验一次表里第一条指针能不能走通；失败只在状态栏提示。"""
        row = next((c for c in self.cheats
                    if not is_header(c) and not is_link(c)), None)
        expr = str(row.get("expr") or "").strip() if row else ""
        if not expr:
            return

        def job():
            try:
                self.eval_pointer(expr)
                return ""
            except Exception as e:              # noqa: BLE001
                return short_err(e)

        def done(err):
            if err:
                self.status.config(text="指针自检失败：%s" % err)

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
            self._set_info()

        self.run(job, done, None, on_error=None)

    def _on_connect_fail(self, msg):
        self._connecting = False
        self.n = None
        self._ui_state()
        self._set_info()
        self.status.config(text="× " + short_err(msg))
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

    def _restore_enabled_rows(self, link, rows):
        """断开 / 关窗前：还原普通锁定行和 Switch 金手指。"""
        for c in rows:
            if is_switch_cheat_kind(c.get("kind")):
                continue
            addr, orig = c.get("orig_addr") or 0, c.get("orig")
            if not addr or not orig:
                continue
            try:
                link.write(addr, orig)
            except Exception:               # noqa: BLE001
                pass
        for c in rows:
            if not is_switch_cheat_kind(c.get("kind")):
                continue
            try:
                with self._switch_cheat_lock:
                    restore_switch_cheat(link, c)
            except Exception:               # noqa: BLE001
                pass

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
        cheat_rows = [c for c in enabled
                      if is_switch_cheat_kind(c.get("kind"))]
        for c in self.cheats:
            c["on"] = False
            c["sw_on"] = False
            if is_switch_kind(c.get("kind")):
                c["state"] = "关闭"
            if is_switch_cheat_kind(c.get("kind")):
                c["state"] = "关"
            if is_asm_kind(c.get("kind")):
                c["addr_ok"] = None
                c["addr_err"] = ""
        self.render_table(keep=True)
        self._ui_state()
        self._set_info()

        restorable = [c for c in enabled
                      if c.get("orig_addr") and c.get("orig")
                      and not is_switch_cheat_kind(c.get("kind"))]
        if not restorable and not cheat_rows:
            self._close_link(link)
            self.status.config(text="已断开")
            return

        self.status.config(text="正在还原 %d 条项目再断开…"
                                % (len(restorable) + len(cheat_rows)))

        def job():
            self._restore_enabled_rows(link, enabled)

        def done(_res):
            self._close_link(link)
            self.status.config(text="已断开")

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
            c["sw_on"] = False
            c["orig"] = b""
            c["orig_addr"] = 0
            c["state"] = ("关闭" if is_switch_kind(c.get("kind"))
                          else ("关" if is_switch_cheat_kind(c.get("kind"))
                                else "-"))
            if is_asm_kind(c.get("kind")):
                c["addr_ok"] = None
                c["addr_err"] = ""
            c.pop("_sw_saved", None)
            c.pop("now_type", None)
            c.pop("pending", None)
        self.render_table(keep=True)

    def on_close(self):
        """关窗口：能还原就还原，然后记下配置。"""
        try:
            self.conf["geometry"] = self.root.geometry()
            self.conf["col_widths"] = self._column_widths()
            self.conf["ip"] = self.ip.get().strip()
            self._save_conf()
        except (tk.TclError, ValueError):
            pass
        link = self.n
        self.n = None
        if link:
            enabled = [c for c in self.cheats if c.get("on")]

            def job():
                self._restore_enabled_rows(link, enabled)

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
            except Exception:                   # noqa: BLE001
                pass
        self.root.after(60, self.pump)

    # ---------------------------------------------------------------- 锁值 / 自动刷新循环
    def _lock_ms(self):
        return LOCK_MS

    def _read_ms(self):
        return AUTO_READ_MS

    def _loop_tick(self):
        self._loop_job = None
        try:
            if self.n is not None and not self._busy:
                now = time.time()
                acts = []
                cheat_acts = []
                if now - self._last_lock >= self._lock_ms() / 1000.0:
                    acts = [(i, c) for i, c in enumerate(self.cheats)
                            if c.get("on") and not is_switch_cheat_kind(c.get("kind"))]
                    cheat_acts = [(i, c) for i, c in enumerate(self.cheats)
                                  if c.get("on") and is_switch_cheat_kind(c.get("kind"))]
                    if acts or cheat_acts:
                        self._last_lock = now
                reads = []
                if (self._refresh_on
                        and now - self._last_read >= self._read_ms() / 1000.0):
                    # 只有「数值读取」需要定时刷新；其他类型的地址只在连接 / 添加 /
                    # 编辑时解析一次，避免实机每 300ms 被指针读取拖卡
                    reads = [(i, c) for i, c in enumerate(self.cheats)
                             if (c.get("kind") or KINDS[0]) == "数值读取"
                             and not c.get("on")
                             and not c.get("paused")
                             and str(c.get("expr") or "").strip()]
                    if reads:
                        self._last_read = now
                if acts or cheat_acts or reads:
                    self._busy = True
                    threading.Thread(target=self._loop_thread,
                                     args=(acts, reads, cheat_acts),
                                     daemon=True).start()
        except tk.TclError:
            pass
        finally:
            try:
                self._loop_job = self.root.after(80, self._loop_tick)
            except tk.TclError:
                pass

    def _loop_thread(self, acts, reads=None, cheats=None):
        """锁值 / 数值刷新 / Switch 金手指循环的线程入口：结果必须投回队列。"""
        try:
            res = self._loop_work(acts, reads, cheats)
        except Exception as e:                  # noqa: BLE001
            res = {"rows": [], "reads": [], "cheats": [],
                   "fatal": short_err(e)}
        self.q.put(("loop", res))

    def _loop_work(self, acts, reads=None, cheats=None):
        n = self.n
        res = {"rows": [], "reads": [], "cheats": []}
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
                res["rows"].append((i, addr, data, ""))
            except Exception as e:              # noqa: BLE001
                res["rows"].append((i, 0, None, short_err(e)))
        for i, c in (reads or []):
            try:
                addr = self.eval_pointer(c["expr"])
                raw = n.read(addr, size_of(c["type"]))
                res["reads"].append((i, addr, raw, ""))
            except Exception as e:              # noqa: BLE001
                res["reads"].append((i, 0, None, short_err(e)))
        for i, c in (cheats or []):
            try:
                with self._switch_cheat_lock:
                    if not c.get("on"):
                        continue
                    self._exec_switch_cheat(c, n)
                res["cheats"].append((i, ""))
            except Exception as e:              # noqa: BLE001
                res["cheats"].append((i, short_err(e)))
        return res

    def _loop_done(self, res):
        self._busy = False
        if res.get("fatal"):
            self.status.config(text="× 锁值循环出错：%s" % res["fatal"])
        for i, addr, raw, err in res.get("rows", []):
            if not 0 <= i < len(self.cheats):
                continue
            c = self.cheats[i]
            if not c.get("on"):          # 已经解锁：忽略旧的锁值结果
                continue
            if err:
                c["state"] = "× " + err[:18]
                self._cell(i, "state", c["state"])
                continue
            c["addr"] = addr
            c["state"] = "锁定中"
            self._cell(i, "addr", fmt_addr(addr))
            self._cell(i, "state", "锁定中")
        for i, addr, raw, err in res.get("reads", []):
            if not 0 <= i < len(self.cheats):
                continue
            c = self.cheats[i]
            if err:
                c["state"] = "× " + err[:18]
                self._cell(i, "state", c["state"])
                continue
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
        for i, err in res.get("cheats", []):
            if not 0 <= i < len(self.cheats):
                continue
            c = self.cheats[i]
            if not c.get("on"):
                continue
            if err:
                st = "× " + err[:18]
                if c.get("state") != st:
                    c["state"] = st
                    self._cell(i, "state", st)
            else:
                if c.get("state") != "开":
                    c["state"] = "开"
                    self._cell(i, "state", "开")

    def _cell(self, i, col, text):
        iid = str(i)
        try:
            if self.tree.exists(iid):
                self.tree.set(iid, col, text)
        except tk.TclError:
            pass

    def refresh_addresses(self, force=False):
        """把每行的指针表达式解析成地址（顺带读一次当前值），填进表格。

        force=True（连接设备）：已有地址也重算一次；
        其他情况只补还没算过的行。之后不再定时重算（只有「数值读取」每
        300ms 刷新时顺带更新地址）。锁值中的行由锁值循环自己更新，跳过。
        ASM 开关只校验全部地址能否解析，地址列显示 成功 / 失败。
        """
        if not self.n:                     # 没连接就静默跳过，别把状态栏的提示顶掉
            return
        n = self.n
        rows = []
        for i, c in enumerate(self.cheats):
            if c.get("on"):
                continue
            if is_asm_kind(c.get("kind")):
                if not str(c.get("code") or "").strip():
                    continue
                if force or c.get("addr_ok") is None:
                    rows.append((i, c))
                continue
            if not str(c.get("expr") or "").strip():
                continue
            if force or not c.get("addr"):
                rows.append((i, c))
        if not rows:
            return
        self.status.config(text="正在解析地址…")

        def job():
            out = []
            for i, c in rows:
                if is_asm_kind(c.get("kind")):
                    aok, aerr = self._asm_check_addrs(c)
                    out.append((i, 1 if aok else 0, b"",
                                "" if aok else (aerr or "地址读取失败")))
                    continue
                try:
                    a = self.eval_pointer(c["expr"])
                except Exception as e:              # noqa: BLE001
                    out.append((i, 0, b"", short_err(e)))
                    continue
                raw, rerr = b"", ""
                if (c.get("kind") or "") not in ("数值修改/锁定",
                                                 SWITCH_KIND, ASM_KIND):
                    try:                            # 单向类别只算地址，不读值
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
                kind = c.get("kind") or ""
                if is_asm_kind(kind):
                    good = bool(a) and not err
                    c["addr"] = 0
                    c["addr_ok"] = good
                    c["addr_err"] = "" if good else (err or "地址读取失败")
                    self._cell(i, "addr", "读取成功" if good else "失败")
                    self._sync_asm_addr_overlays()
                    if good:
                        ok += 1
                    continue
                if not a:
                    c["addr"] = 0
                    self._cell(i, "addr", "-")
                    if kind not in (SWITCH_KIND, ASM_KIND):
                        c["now"] = b""
                        if not ((kind == "数值修改/锁定")
                                and c.get("pending")):
                            self._cell(i, "now", "-")
                    if kind == "数值读取":
                        self._cell(i, "value", "-")
                    continue
                c["addr"] = a
                self._cell(i, "addr", fmt_addr(a))
                if kind == "数值读取":
                    c["now"] = raw or b""
                    self._cell(i, "now", self._fmt_num(c, raw))
                    self._cell(i, "value",
                               (self._map_text(c, raw)
                                if c.get("show_text") else "") or "-")
                elif kind == "数值修改/锁定":
                    c["now"] = raw or b""
                    if not c.get("pending"):
                        self._cell(i, "now", self._fmt_num(c, raw))
                elif kind == SWITCH_KIND:
                    pass                              # 单向类别：只更新地址
                else:
                    c["now"] = raw or b""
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
        for old in ("lock_ms", "read_ms", "hex", "auto_read",
                    "log_ms", "log_expr", "log_auto", "log_change_only"):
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
