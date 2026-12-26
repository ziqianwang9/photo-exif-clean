"""照片元数据体检与零损清理核心（仅用 Python 标准库）。

设计原则：
1. 只删除文件容器里的元数据段（JPEG APP1/APP13/COM、PNG tEXt/iTXt/zTXt/eXIf/tIME、
   WebP EXIF/XMP），不解码、不重编码图像数据。
2. 因此「除元数据段外的每一个字节」都与原图完全一致，画质零损失。
3. 永不覆盖原图，只输出干净副本。
"""
from __future__ import annotations

import hashlib
import re
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path

CATEGORIES = {
    "gps": "GPS 精确定位",
    "device": "设备信息（型号 / 序列号）",
    "time": "拍摄时间",
    "author": "作者 / 版权 / 备注",
    "xmp": "XMP / IPTC 扩展信息",
    "comment": "注释与文本块",
}
DEFAULT_CATEGORIES = tuple(CATEGORIES.keys())

SUPPORTED_EXT = {".jpg", ".jpeg", ".png", ".webp"}

# TIFF / EXIF 标签分组
_EXIF_DEVICE_TAGS = {
    0x010F: "厂商 Make",
    0x0110: "机型 Model",
    0x0131: "软件 Software",
    0xA430: "机主名称 CameraOwnerName",
    0xA431: "机身序列号 BodySerialNumber",
    0xA433: "镜头厂商 LensMake",
    0xA434: "镜头型号 LensModel",
    0xA435: "镜头序列号 LensSerialNumber",
    0xC612: "固件版本 Firmware",
}
_EXIF_TIME_TAGS = {
    0x0132: "修改时间 DateTime",
    0x9003: "原始拍摄时间 DateTimeOriginal",
    0x9004: "数字化时间 DateTimeDigitized",
    0xA002: None,
}
_EXIF_AUTHOR_TAGS = {
    0x010E: "图片描述 ImageDescription",
    0x013B: "作者 Artist",
    0x8298: "版权 Copyright",
    0x9C9B: "标题 XPTitle",
    0x9C9C: "备注 XPComment",
    0x9C9D: "作者 XPAuthor",
    0x9C9E: "关键词 XPKeywords",
    0x9C9F: "主题 XPSubject",
    0x9286: "用户备注 UserComment",
}
_GPS_TAGS = {
    1: "GPS 纬度基准",
    2: "GPS 纬度",
    3: "GPS 经度基准",
    4: "GPS 经度",
    5: "GPS 海拔基准",
    6: "GPS 海拔",
    7: "GPS 时间戳",
    18: "GPS 地图基准",
    29: "GPS 日期",
}

_TIFF_TYPE_SIZE = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4}

EXIF_HEADER = b"Exif\x00\x00"
XMP_HEADER = b"http://ns.adobe.com/xap/1.0/\x00"
PSIRB_HEADER = b"Photoshop 3.0\x00"


@dataclass
class Finding:
    category: str
    label: str
    value: str


@dataclass
class ScanResult:
    path: str
    fmt: str
    size: int
    findings: list[Finding] = field(default_factory=list)
    error: str = ""

    @property
    def categories(self) -> set[str]:
        return {f.category for f in self.findings}

    @property
    def risk(self) -> str:
        if self.error:
            return "error"
        c = self.categories
        if "gps" in c:
            return "high"
        if c & {"device", "author", "xmp"}:
            return "medium"
        if c:
            return "low"
        return "clean"


@dataclass
class CleanResult:
    ok: bool
    out_path: str = ""
    message: str = ""
    before_hash: str = ""
    after_hash: str = ""
    removed_bytes: int = 0


# ---------------------------------------------------------------------- EXIF 解析
def _read_ifd(data: bytes, offset: int, endian: str) -> list[tuple[int, int, int, bytes]]:
    """读取一个 IFD，返回 [(tag, type, count, value_field_bytes)]。"""
    out: list[tuple[int, int, int, bytes]] = []
    if offset < 0 or offset + 2 > len(data):
        return out
    count = struct.unpack_from(endian + "H", data, offset)[0]
    pos = offset + 2
    for _ in range(count):
        if pos + 12 > len(data):
            break
        tag, typ, cnt = struct.unpack_from(endian + "HHI", data, pos)
        out.append((tag, typ, cnt, data[pos + 8:pos + 12]))
        pos += 12
    return out


def _entry_value(data: bytes, typ: int, cnt: int, field: bytes, endian: str) -> bytes:
    size = _TIFF_TYPE_SIZE.get(typ, 1)
    total = size * cnt
    if total <= 4:
        return field[:total]
    off = struct.unpack_from(endian + "I", field, 0)[0]
    if off < 0 or off + total > len(data):
        return b""
    return data[off:off + total]


def _decode_value(data: bytes, typ: int, cnt: int, raw: bytes, endian: str) -> str:
    try:
        if typ == 2:  # ASCII
            return raw.split(b"\x00", 1)[0].decode("utf-8", errors="replace").strip()
        if typ == 1 or typ == 7:  # BYTE / UNDEFINED
            if not raw or all(b == 0 for b in raw):
                return "(空)"
            if raw.startswith(b"ASCII\x00\x00\x00"):
                return raw[8:].split(b"\x00", 1)[0].decode("utf-8", errors="replace").strip()
            if cnt <= 64:
                return raw.hex(" ").upper()
            return f"({cnt} 字节二进制数据)"
        if typ == 3:  # SHORT
            vals = struct.unpack(endian + "H" * min(cnt, 16), raw[:2 * min(cnt, 16)])
            return ", ".join(str(v) for v in vals)
        if typ == 4:  # LONG
            vals = struct.unpack(endian + "I" * min(cnt, 16), raw[:4 * min(cnt, 16)])
            return ", ".join(str(v) for v in vals)
        if typ == 9:  # SLONG
            vals = struct.unpack(endian + "i" * min(cnt, 16), raw[:4 * min(cnt, 16)])
            return ", ".join(str(v) for v in vals)
        if typ == 5 or typ == 10:  # RATIONAL / SRATIONAL
            fmt = "I" if typ == 5 else "i"
            parts = []
            for i in range(min(cnt, 8)):
                chunk = raw[i * 8:(i + 1) * 8]
                if len(chunk) < 8:
                    break
                num, den = struct.unpack(endian + fmt + fmt, chunk)
                parts.append(f"{num}/{den}")
            return ", ".join(parts)
    except Exception:
        pass
    return f"({cnt} 项)"


def _gps_to_decimal(raw: bytes, cnt: int, endian: str) -> str:
    try:
        vals = []
        for i in range(min(cnt, 3)):
            num, den = struct.unpack_from(endian + "II", raw, i * 8)
            vals.append(num / den if den else 0.0)
        if len(vals) == 3:
            return f"{vals[0] + vals[1] / 60 + vals[2] / 3600:.6f}°"
    except Exception:
        pass
    return ""


def parse_exif(exif_payload: bytes) -> list[Finding]:
    """解析 EXIF（含 Exif IFD 与 GPS IFD），兼容 JPEG APP1 的 Exif\\0\\0 前缀与 PNG/WebP 的裸 TIFF。"""
    findings: list[Finding] = []
    tiff = exif_payload[len(EXIF_HEADER):] if exif_payload.startswith(EXIF_HEADER) else exif_payload
    if len(tiff) < 8:
        return findings
    bo = tiff[:2]
    if bo == b"II":
        endian = "<"
    elif bo == b"MM":
        endian = ">"
    else:
        return findings
    if struct.unpack_from(endian + "H", tiff, 2)[0] != 42:
        return findings
    ifd0_off = struct.unpack_from(endian + "I", tiff, 4)[0]

    def walk(entries: list[tuple[int, int, int, bytes]], mapping: dict, cat: str) -> None:
        for tag, typ, cnt, field in entries:
            label = mapping.get(tag)
            if label is None:
                continue
            raw = _entry_value(tiff, typ, cnt, field, endian)
            val = _decode_value(tiff, typ, cnt, raw, endian)
            if val and val != "(空)":
                findings.append(Finding(cat, label, val[:120]))

    ifd0 = _read_ifd(tiff, ifd0_off, endian)
    all_tags = {**_EXIF_DEVICE_TAGS, **_EXIF_TIME_TAGS, **_EXIF_AUTHOR_TAGS}
    for tag, typ, cnt, field in ifd0:
        if tag in (0x8769, 0x8825, 0xA005):  # 指针
            continue
        label = all_tags.get(tag)
        if label is None:
            continue
        raw = _entry_value(tiff, typ, cnt, field, endian)
        val = _decode_value(tiff, typ, cnt, raw, endian)
        if val and val != "(空)":
            cat = "device" if tag in _EXIF_DEVICE_TAGS else ("time" if tag in _EXIF_TIME_TAGS else "author")
            findings.append(Finding(cat, label, val[:120]))

    # 子 IFD
    for tag, typ, cnt, field in ifd0:
        if tag not in (0x8769, 0x8825, 0xA005) or typ != 4:
            continue
        sub_off = struct.unpack_from(endian + "I", field, 0)[0]
        sub = _read_ifd(tiff, sub_off, endian)
        if tag == 0x8825:  # GPS
            gps_parts = {}
            for t, ty, c, f in sub:
                raw = _entry_value(tiff, ty, c, f, endian)
                label = _GPS_TAGS.get(t)
                if t in (2, 4) and ty == 5:
                    dec = _gps_to_decimal(raw, c, endian)
                    if dec:
                        gps_parts[t] = dec
                elif label:
                    val = _decode_value(tiff, ty, c, raw, endian)
                    if val:
                        gps_parts[t] = val
            if 2 in gps_parts or 4 in gps_parts:
                lat = gps_parts.get(2, "?") + ("N" if str(gps_parts.get(1, "N")).upper().startswith("N") else "S")
                lon = gps_parts.get(4, "?") + ("E" if str(gps_parts.get(3, "E")).upper().startswith("E") else "W")
                findings.append(Finding("gps", "GPS 经纬度", f"{lat}, {lon}"))
            for t, label in _GPS_TAGS.items():
                if t in (2, 4):
                    continue
                if t in gps_parts:
                    findings.append(Finding("gps", label, gps_parts[t][:120]))
        else:  # Exif IFD / Interop IFD
            mapping = {**_EXIF_DEVICE_TAGS, **_EXIF_TIME_TAGS, **_EXIF_AUTHOR_TAGS}
            for t, ty, c, f in sub:
                label = mapping.get(t)
                if label is None:
                    continue
                raw = _entry_value(tiff, ty, c, f, endian)
                val = _decode_value(tiff, ty, c, raw, endian)
                if val and val != "(空)":
                    cat = "device" if t in _EXIF_DEVICE_TAGS else ("time" if t in _EXIF_TIME_TAGS else "author")
                    findings.append(Finding(cat, label, val[:120]))
    return findings


def parse_xmp(payload: bytes) -> list[Finding]:
    """从 XMP 文本中挑出常见隐私字段，不依赖 XML 库容错。"""
    findings: list[Finding] = []
    try:
        text = payload.decode("utf-8", errors="replace")
    except Exception:
        return findings
    patterns = [
        ("gps", "XMP GPS 纬度", r'exif:GPSLatitude["\'>]\s*([^<\s"]+)'),
        ("gps", "XMP GPS 经度", r'exif:GPSLongitude["\'>]\s*([^<\s"]+)'),
        ("author", "XMP 作者", r'<dc:creator>.*?<rdf:li>([^<]+)'),
        ("author", "XMP 标题", r'<dc:title>.*?<rdf:li>([^<]+)'),
        ("time", "XMP 创建时间", r'<photoshop:DateCreated>([^<]+)'),
        ("device", "XMP 编辑软件", r'<xmp:CreatorTool>([^<]+)'),
        ("xmp", "XMP 文档 ID", r'<xmpMM:DocumentID>([^<]+)'),
        ("xmp", "XMP 地点", r'<photoshop:City>([^<]+)'),
    ]
    for cat, label, pat in patterns:
        m = re.search(pat, text, re.S | re.I)
        if m:
            val = m.group(1).strip()
            if val:
                findings.append(Finding(cat, label, val[:120]))
    if not findings and "<x:xmpmeta" in text or (not findings and "<rdf:RDF" in text):
        findings.append(Finding("xmp", "XMP 扩展元数据", "含编辑历史 / 文档标识等"))
    return findings


# ---------------------------------------------------------------------- JPEG
def _jpeg_segments(data: bytes) -> tuple[list[tuple[int, bytes, int, int]], int]:
    """解析 JPEG 段。返回 [(marker, payload, seg_start, seg_end), ...] 与第一个 SOS 起点。"""
    segs: list[tuple[int, bytes, int, int]] = []
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        return segs, -1
    pos = 2
    first_sos = -1
    while pos + 1 < len(data):
        if data[pos] != 0xFF:
            pos += 1
            continue
        while pos < len(data) and data[pos] == 0xFF:
            pos += 1
        if pos >= len(data):
            break
        marker = data[pos]
        pos += 1
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            continue
        if marker == 0xD9:  # EOI
            break
        if pos + 2 > len(data):
            break
        length = struct.unpack_from(">H", data, pos)[0]
        if length < 2 or pos + length > len(data):
            break
        payload = data[pos + 2:pos + length]
        segs.append((marker, payload, pos - 2, pos + length))
        if marker == 0xDA and first_sos < 0:
            first_sos = pos - 2
        pos += length
        # SOS 之后是熵编码数据，扫描到下一个非 FF00 / 非 RST 的 marker
        if marker == 0xDA:
            while pos + 1 < len(data):
                if data[pos] == 0xFF:
                    nxt = data[pos + 1]
                    if nxt == 0x00 or (0xD0 <= nxt <= 0xD7):
                        pos += 2
                        continue
                    break
                pos += 1
    return segs, first_sos


def _jpeg_meta_category(marker: int, payload: bytes) -> str | None:
    if marker == 0xE1:
        if payload.startswith(EXIF_HEADER):
            return "exif"
        if payload.startswith(XMP_HEADER):
            return "xmp"
        return None
    if marker == 0xED and payload.startswith(PSIRB_HEADER):
        return "iptc"
    if marker == 0xFE:
        return "comment"
    return None


def _scan_jpeg(data: bytes, result: ScanResult) -> None:
    segs, _ = _jpeg_segments(data)
    for marker, payload, _, _ in segs:
        kind = _jpeg_meta_category(marker, payload)
        if kind == "exif":
            result.findings.extend(parse_exif(payload))
        elif kind == "xmp":
            result.findings.extend(parse_xmp(payload[len(XMP_HEADER):]))
        elif kind == "iptc":
            result.findings.append(Finding("xmp", "IPTC / Photoshop 元数据", "含作者、地点、编辑记录等"))
        elif kind == "comment":
            txt = payload.decode("utf-8", errors="replace").strip()
            if txt:
                result.findings.append(Finding("comment", "JPEG 注释", txt[:120]))


def _clean_jpeg(data: bytes, cats: set[str]) -> tuple[bytes, int]:
    segs, _ = _jpeg_segments(data)
    if not segs:
        return data, 0
    removed = 0
    keep = bytearray(data[:2])  # SOI
    pos = 2
    for marker, payload, start, end in segs:
        if start > pos:
            keep.extend(data[pos:start])
        kind = _jpeg_meta_category(marker, payload)
        drop = False
        if kind == "exif":
            drop = bool(cats & {"gps", "device", "time", "author"})
        elif kind == "xmp":
            drop = "xmp" in cats or bool(cats & {"gps", "author", "time"})
        elif kind == "iptc":
            drop = "xmp" in cats or "author" in cats
        elif kind == "comment":
            drop = "comment" in cats
        if drop:
            removed += end - start
        else:
            keep.extend(data[start:end])
        pos = end
    if pos < len(data):
        keep.extend(data[pos:])
    return bytes(keep), removed


# ---------------------------------------------------------------------- PNG
def _png_chunks(data: bytes) -> list[tuple[bytes, bytes, int, int]]:
    """返回 [(type, chunk_data, start, end)]。"""
    chunks = []
    pos = 8
    while pos + 12 <= len(data):
        length = struct.unpack_from(">I", data, pos)[0]
        ctype = data[pos + 4:pos + 8]
        end = pos + 12 + length
        if end > len(data):
            break
        chunks.append((ctype, data[pos + 8:pos + 8 + length], pos, end))
        pos = end
        if ctype == b"IEND":
            break
    return chunks


_PNG_META = {b"tEXt", b"iTXt", b"zTXt", b"eXIf", b"tIME"}


def _scan_png(data: bytes, result: ScanResult) -> None:
    for ctype, cdata, _, _ in _png_chunks(data):
        if ctype == b"eXIf":
            result.findings.extend(parse_exif(cdata))
        elif ctype == b"tEXt":
            key, _, val = cdata.partition(b"\x00")
            k = key.decode("latin-1", errors="replace")
            v = val.decode("utf-8", errors="replace")
            if "xml" in k.lower():
                result.findings.extend(parse_xmp(val))
            else:
                cat = "time" if "time" in k.lower() else ("author" if k.lower() in ("author", "title", "description", "copyright", "artist") else "comment")
                result.findings.append(Finding(cat, "PNG 文本 " + k, v[:120]))
        elif ctype == b"iTXt":
            key, _, rest = cdata.partition(b"\x00")
            k = key.decode("latin-1", errors="replace")
            if "xml" in k.lower() or b"<x:xmpmeta" in rest or b"<rdf:RDF" in rest:
                result.findings.extend(parse_xmp(rest))
            else:
                result.findings.append(Finding("comment", "PNG 国际文本 " + k, rest.decode("utf-8", errors="replace")[:120]))
        elif ctype == b"zTXt":
            key, _, rest = cdata.partition(b"\x00")
            k = key.decode("latin-1", errors="replace")
            try:
                val = zlib.decompress(rest[1:])
                if b"<x:xmpmeta" in val or b"<rdf:RDF" in val:
                    result.findings.extend(parse_xmp(val))
                else:
                    result.findings.append(Finding("comment", "PNG 压缩文本 " + k, val.decode("utf-8", errors="replace")[:120]))
            except Exception:
                result.findings.append(Finding("comment", "PNG 压缩文本 " + k, "(压缩数据)"))
        elif ctype == b"tIME":
            if len(cdata) >= 7:
                y, mo, d, h, mi, s = struct.unpack_from(">HBBBBB", cdata)
                result.findings.append(Finding("time", "PNG 最后修改时间", f"{y:04d}-{mo:02d}-{d:02d} {h:02d}:{mi:02d}:{s:02d}"))


def _clean_png(data: bytes, cats: set[str]) -> tuple[bytes, int]:
    chunks = _png_chunks(data)
    removed = 0
    keep = bytearray(data[:8])
    pos = 8
    for ctype, _, start, end in chunks:
        if start > pos:
            keep.extend(data[pos:start])
        drop = False
        if ctype == b"eXIf":
            drop = bool(cats & {"gps", "device", "time", "author"})
        elif ctype in (b"tEXt", b"iTXt", b"zTXt"):
            drop = "comment" in cats or "xmp" in cats or bool(cats & {"gps", "author", "time"})
        elif ctype == b"tIME":
            drop = "time" in cats
        if drop:
            removed += end - start
        else:
            keep.extend(data[start:end])
        pos = end
    if pos < len(data):
        keep.extend(data[pos:])
    return bytes(keep), removed


# ---------------------------------------------------------------------- WebP
def _webp_chunks(data: bytes) -> list[tuple[bytes, bytes, int, int]]:
    chunks = []
    pos = 12
    while pos + 8 <= len(data):
        ctype = data[pos:pos + 4]
        size = struct.unpack_from("<I", data, pos + 4)[0]
        pad = size & 1
        end = pos + 8 + size + pad
        if end > len(data):
            break
        chunks.append((ctype, data[pos + 8:pos + 8 + size], pos, end))
        pos = end
    return chunks


def _scan_webp(data: bytes, result: ScanResult) -> None:
    for ctype, cdata, _, _ in _webp_chunks(data):
        if ctype == b"EXIF":
            result.findings.extend(parse_exif(cdata))
        elif ctype == b"XMP ":
            result.findings.extend(parse_xmp(cdata))


def _clean_webp(data: bytes, cats: set[str]) -> tuple[bytes, int]:
    chunks = _webp_chunks(data)
    removed = 0
    keep = bytearray(data[:12])  # RIFF + size + WEBP
    pos = 12
    drop_exif = bool(cats & {"gps", "device", "time", "author"})
    drop_xmp = "xmp" in cats or bool(cats & {"gps", "author", "time"})
    for ctype, _, start, end in chunks:
        if start > pos:
            keep.extend(data[pos:start])
        drop = (ctype == b"EXIF" and drop_exif) or (ctype == b"XMP " and drop_xmp)
        if drop:
            removed += end - start
        else:
            keep.extend(data[start:end])
        pos = end
    if pos < len(data):
        keep.extend(data[pos:])
    # 同步更新 VP8X 标志位（bit3=EXIF, bit4=XMP）与 RIFF 长度
    out = bytearray(keep)
    for ctype, cdata, start, end in _webp_chunks(bytes(out)):
        if ctype == b"VP8X" and cdata:
            flags = cdata[0]
            if drop_exif:
                flags &= ~0x08
            if drop_xmp:
                flags &= ~0x10
            out[start + 8] = flags
            break
    if len(out) >= 8:
        struct.pack_into("<I", out, 4, len(out) - 8)
    return bytes(out), removed


# ---------------------------------------------------------------------- 对外接口
def detect_format(data: bytes) -> str:
    if data.startswith(b"\xff\xd8"):
        return "jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "webp"
    return ""


def image_data_hash(data: bytes, fmt: str) -> str:
    """只哈希「图像数据 + 保留段」，用于证明清理前后像素编码数据零改动。"""
    h = hashlib.sha256()
    if fmt == "jpeg":
        segs, _ = _jpeg_segments(data)
        for marker, payload, _, _ in segs:
            # 跳过所有可能被清理的元数据段
            if _jpeg_meta_category(marker, payload) is not None and (
                marker == 0xE1 or marker == 0xED or marker == 0xFE
            ):
                continue
            h.update(bytes([marker]))
            h.update(payload)
        # 熵编码数据（第一个 SOS 之后到 EOI）
        _, first_sos = _jpeg_segments(data)
        if first_sos >= 0:
            eoi = data.rfind(b"\xff\xd9")
            h.update(data[first_sos:eoi if eoi > first_sos else len(data)])
    elif fmt == "png":
        for ctype, cdata, _, _ in _png_chunks(data):
            if ctype not in _PNG_META:
                h.update(ctype)
                h.update(cdata)
    elif fmt == "webp":
        for ctype, cdata, _, _ in _webp_chunks(data):
            if ctype in (b"EXIF", b"XMP "):
                continue
            h.update(ctype)
            # VP8X 的 flags 低 5 位含 EXIF/XMP/ICCP 存在标志，清理后按规范更新，
            # 不属于图像数据，故跳过首字节再哈希。
            h.update(cdata[1:] if ctype == b"VP8X" else cdata)
    return h.hexdigest()


def scan_file(path: str | Path) -> ScanResult:
    p = Path(path)
    try:
        data = p.read_bytes()
    except Exception as exc:
        return ScanResult(str(p), "", 0, [], f"读取失败：{exc}")
    fmt = detect_format(data)
    if not fmt:
        return ScanResult(str(p), "", len(data), [], "不支持的格式（仅 JPG / PNG / WebP）")
    res = ScanResult(str(p), fmt, len(data))
    if fmt == "jpeg":
        _scan_jpeg(data, res)
    elif fmt == "png":
        _scan_png(data, res)
    else:
        _scan_webp(data, res)
    # 合并重复项
    seen = set()
    uniq = []
    for f in res.findings:
        key = (f.category, f.label, f.value)
        if key not in seen:
            seen.add(key)
            uniq.append(f)
    res.findings = uniq
    return res


def clean_file(path: str | Path, out_path: str | Path, cats: set[str] | tuple = DEFAULT_CATEGORIES) -> CleanResult:
    """把清理结果写到 out_path，绝不修改 path。"""
    src = Path(path)
    dst = Path(out_path)
    cats = set(cats)
    try:
        data = src.read_bytes()
    except Exception as exc:
        return CleanResult(False, message=f"读取失败：{exc}")
    fmt = detect_format(data)
    if not fmt:
        return CleanResult(False, message="不支持的格式")
    before_hash = image_data_hash(data, fmt)
    if fmt == "jpeg":
        cleaned, removed = _clean_jpeg(data, cats)
    elif fmt == "png":
        cleaned, removed = _clean_png(data, cats)
    else:
        cleaned, removed = _clean_webp(data, cats)
    after_hash = image_data_hash(cleaned, fmt)
    if before_hash != after_hash:
        return CleanResult(False, message="安全校验失败：图像数据发生变化，已中止写入")
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.resolve() == src.resolve():
            return CleanResult(False, message="安全保护：拒绝覆盖原图")
        dst.write_bytes(cleaned)
    except Exception as exc:
        return CleanResult(False, message=f"写入失败：{exc}")
    return CleanResult(True, str(dst), f"已移除 {removed:,} 字节元数据", before_hash, after_hash, removed)


def unique_output_path(src: Path, out_dir: Path) -> Path:
    """在 out_dir 下生成不覆盖已有文件的输出路径。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    candidate = out_dir / src.name
    if not candidate.exists():
        return candidate
    stem, suffix = src.stem, src.suffix
    i = 1
    while True:
        candidate = out_dir / f"{stem}_{i}{suffix}"
        if not candidate.exists():
            return candidate
        i += 1


def unique_sibling_path(src: Path, out_suffix: str = "_clean") -> Path:
    """在原图同目录生成带后缀、不覆盖已有文件的干净副本路径。"""
    suffix = out_suffix or "_clean"
    candidate = src.with_name(src.stem + suffix + src.suffix)
    if not candidate.exists():
        return candidate
    i = 1
    while True:
        candidate = src.with_name(f"{src.stem}{suffix}_{i}{src.suffix}")
        if not candidate.exists():
            return candidate
        i += 1


def collect_images(targets: list[str]) -> list[Path]:
    """展开用户选中的文件或文件夹，返回去重后的照片路径列表。"""
    out: list[Path] = []
    seen: set[str] = set()
    for t in targets:
        p = Path(t)
        if p.is_dir():
            items = sorted(p.rglob("*"))
        elif p.is_file():
            items = [p]
        else:
            continue
        for f in items:
            if not f.is_file() or f.suffix.lower() not in SUPPORTED_EXT:
                continue
            key = str(f.resolve()).lower()
            if key not in seen:
                seen.add(key)
                out.append(f)
    return out
