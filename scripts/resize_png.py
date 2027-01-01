#!/usr/bin/env python3
"""仅用标准库：python3 scripts/resize_png.py 文件夹

将指定目录下的 PNG 保存到项目的 output/resized_162/，不递归、不修改原图。
每次运行新建一个子目录，避免覆盖其他批次的同名图片。
等比例缩放、透明补边到 162×162；输出严格小于 16000 字节。
支持 PNG 的全部标准颜色类型、位深和 Adam7；APNG 取默认静态图。
超过大小限制时减少颜色，有损；不保留 EXIF、ICC 等元数据。
"""

import argparse
from collections import Counter
import math
from pathlib import Path
import struct
import sys
import tempfile
import zlib

SIGNATURE = b"\x89PNG\r\n\x1a\n"
SIZE = 162
LIMIT = 16000


def paeth(a, b, c):
    p = a + b - c
    da, db, dc = abs(p - a), abs(p - b), abs(p - c)
    return a if da <= db and da <= dc else b if db <= dc else c


def read_png(path):
    data = path.read_bytes()
    if data[:8] != SIGNATURE:
        raise ValueError("不是 PNG 文件")
    pos, chunks, ended = 8, [], False
    header = palette = transparency = None
    while pos < len(data):
        if pos + 12 > len(data):
            raise ValueError("PNG 数据块被截断")
        length = struct.unpack_from(">I", data, pos)[0]
        kind = data[pos + 4:pos + 8]
        end = pos + 8 + length
        if end + 4 > len(data):
            raise ValueError("PNG 数据块长度错误")
        body = data[pos + 8:end]
        crc = zlib.crc32(kind + body) & 0xFFFFFFFF
        if crc != struct.unpack_from(">I", data, end)[0]:
            raise ValueError("PNG CRC 校验失败")
        if header is None and kind != b"IHDR":
            raise ValueError("PNG 缺少头部")
        if kind == b"IHDR":
            if header is not None or length != 13:
                raise ValueError("PNG 头部错误")
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"PLTE":
            if not length or length % 3 or length > 768:
                raise ValueError("调色板错误")
            palette = [tuple(body[i:i + 3]) for i in range(0, length, 3)]
        elif kind == b"tRNS":
            transparency = body
        elif kind == b"IDAT":
            chunks.append(body)
        elif kind == b"IEND":
            ended = True
            break
        elif not kind[0] & 32:
            raise ValueError("不支持的 PNG 关键数据块")
        pos = end + 4
    if header is None or not chunks or not ended:
        raise ValueError("PNG 不完整")
    width, height, depth, color, compression, filtering, interlace = header
    depths = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8),
              4: (8, 16), 6: (8, 16)}
    if (depth not in depths.get(color, ()) or compression or filtering
            or interlace not in (0, 1)):
        raise ValueError("PNG 格式参数错误")
    # Bound decoded memory before allocating or decompressing untrusted input.
    if not width or not height or width * height > 25_000_000:
        raise ValueError("图片尺寸为空或超过 2500 万像素")
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]
    if color == 3 and (palette is None or len(palette) > 2 ** depth):
        raise ValueError("索引 PNG 缺少有效调色板")
    key = None
    if transparency is not None:
        if color == 3:
            if len(transparency) > len(palette):
                raise ValueError("透明调色板长度错误")
        elif color in (0, 2) and len(transparency) == channels * 2:
            key = struct.unpack(">" + "H" * channels, transparency)
        else:
            raise ValueError("透明数据块错误")
    passes = ([(0, 0, 1, 1)] if interlace == 0 else
              [(0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
               (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2)])
    layouts = []
    for x0, y0, dx, dy in passes:
        pw = max(0, (width - x0 + dx - 1) // dx)
        ph = max(0, (height - y0 + dy - 1) // dy)
        if pw and ph:
            layouts.append((x0, y0, dx, dy, pw, ph, (pw * channels * depth + 7) // 8))
    expected = sum(ph * (stride + 1) for _, _, _, _, _, ph, stride in layouts)
    decoder = zlib.decompressobj()
    raw = decoder.decompress(b"".join(chunks), expected + 1)
    if len(raw) != expected or not decoder.eof or decoder.unused_data:
        raise ValueError("PNG 解压后的长度错误或数据损坏")
    rgba = bytearray(width * height * 4)
    cursor, bpp, maximum = 0, max(1, (channels * depth + 7) // 8), (1 << depth) - 1
    for x0, y0, dx, dy, pw, ph, stride in layouts:
        previous = bytearray(stride)
        for py in range(ph):
            filter_type = raw[cursor]
            row = bytearray(raw[cursor + 1:cursor + 1 + stride])
            cursor += stride + 1
            if filter_type > 4:
                raise ValueError("无效 PNG 行过滤器")
            if filter_type:
                for i in range(stride):
                    a = row[i - bpp] if i >= bpp else 0
                    b = previous[i]
                    c = previous[i - bpp] if i >= bpp else 0
                    predictor = (a if filter_type == 1 else b if filter_type == 2
                                 else (a + b) // 2 if filter_type == 3 else paeth(a, b, c))
                    row[i] = (row[i] + predictor) & 255
            previous = row
            if depth == 8:
                values = row
            elif depth == 16:
                values = struct.unpack(">" + "H" * (pw * channels), row)
            else:
                values = [(row[i * depth // 8] >> (8 - depth - i * depth % 8)) & maximum
                          for i in range(pw * channels)]
            for px in range(pw):
                samples = tuple(values[px * channels:(px + 1) * channels])
                if color == 3:
                    index = samples[0]
                    if index >= len(palette):
                        raise ValueError("调色板索引越界")
                    r, g, b = palette[index]
                    a = transparency[index] if transparency and index < len(transparency) else 255
                else:
                    scaled = tuple((v * 255 + maximum // 2) // maximum for v in samples)
                    if color in (0, 4):
                        r = g = b = scaled[0]
                    else:
                        r, g, b = scaled[:3]
                    a = scaled[-1] if color in (4, 6) else 0 if samples == key else 255
                offset = ((y0 + py * dy) * width + x0 + px * dx) * 4
                rgba[offset:offset + 4] = bytes((r, g, b, a))
    return width, height, rgba


def axis_weights(source, target):
    result = []
    for p in range(target):
        if target < source:
            left, right = p * source / target, (p + 1) * source / target
            weights = [(i, (min(right, i + 1) - max(left, i)) / (right - left))
                       for i in range(int(left), min(source, math.ceil(right)))]
        else:
            center = max(0, min(source - 1, (p + 0.5) * source / target - 0.5))
            i = int(center)
            weights = [(i, 1 - (center - i)), (min(source - 1, i + 1), center - i)]
        result.append(weights)
    return result


def resize(width, height, rgba):
    scale = SIZE / max(width, height)
    nw, nh = max(1, round(width * scale)), max(1, round(height * scale))
    xweights, yweights = axis_weights(width, nw), axis_weights(height, nh)
    left, top = (SIZE - nw) // 2, (SIZE - nh) // 2
    output = [(0, 0, 0, 0)] * (SIZE * SIZE)
    cache = {}
    for y, yw in enumerate(yweights):
        needed = {sy for sy, weight in yw if weight}
        cache = {sy: row for sy, row in cache.items() if sy in needed}
        for sy in needed - cache.keys():
            row = []
            for xw in xweights:
                r = g = b = a = 0.0
                for sx, weight in xw:
                    i = (sy * width + sx) * 4
                    alpha = rgba[i + 3] * weight
                    r += rgba[i] * alpha
                    g += rgba[i + 1] * alpha
                    b += rgba[i + 2] * alpha
                    a += alpha
                row.append((r, g, b, a))
            cache[sy] = row
        for x in range(nw):
            r = g = b = a = 0.0
            for sy, weight in yw:
                if not weight:
                    continue
                pr, pg, pb, pa = cache[sy][x]
                r += pr * weight
                g += pg * weight
                b += pb * weight
                a += pa * weight
            # Premultiplied alpha prevents transparent pixels from creating dark fringes.
            if round(a):
                output[(top + y) * SIZE + left + x] = (round(r / a), round(g / a), round(b / a), round(a))
    return output


def chunk(kind, body):
    return (struct.pack(">I", len(body)) + kind + body
            + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF))


def encode(rows, depth, color, palette=None):
    header = struct.pack(">IIBBBBB", SIZE, SIZE, depth, color, 0, 0, 0)
    result = SIGNATURE + chunk(b"IHDR", header)
    if palette is not None:
        result += chunk(b"PLTE", bytes(c for p in palette for c in p[:3]))
        result += chunk(b"tRNS", bytes(p[3] for p in palette))
    bpp = 4 if color == 6 else 1
    previous = bytes(len(rows[0]))
    filtered = []
    for row in rows:
        choices = [row]
        choices.append(bytes((v - (row[i - bpp] if i >= bpp else 0)) & 255 for i, v in enumerate(row)))
        choices.append(bytes((v - previous[i]) & 255 for i, v in enumerate(row)))
        choices.append(bytes((v - ((row[i - bpp] if i >= bpp else 0) + previous[i]) // 2) & 255
                             for i, v in enumerate(row)))
        choices.append(bytes((v - paeth(row[i - bpp] if i >= bpp else 0, previous[i],
                                       previous[i - bpp] if i >= bpp else 0)) & 255
                             for i, v in enumerate(row)))
        selected = min(range(5), key=lambda k: sum(min(v, 256 - v) for v in choices[k]))
        filtered.append(bytes((selected,)) + choices[selected])
        previous = row
    raw = b"".join(b"\0" + row for row in rows)
    packed = min(zlib.compress(raw, 9), zlib.compress(b"".join(filtered), 9), key=len)
    return result + chunk(b"IDAT", packed) + chunk(b"IEND", b"")


def indexed(pixels, limit):
    # Keep fully transparent padding separate so quantization cannot make it opaque.
    histogram = Counter(p for p in pixels if p[3])
    boxes = [list(histogram)] if histogram else []
    def split_axis(box):
        ranges = [max(p[c] * (p[3] / 255 if c < 3 else 1) for p in box)
                  - min(p[c] * (p[3] / 255 if c < 3 else 1) for p in box) for c in range(4)]
        return max(range(4), key=lambda c: ranges[c]), max(ranges)
    while len(boxes) < limit - 1:
        candidates = [(split_axis(box)[1] * math.sqrt(sum(histogram[p] for p in box)), i)
                      for i, box in enumerate(boxes) if len(box) > 1]
        if not candidates:
            break
        _, i = max(candidates)
        box = boxes.pop(i)
        axis, _ = split_axis(box)
        box.sort(key=lambda p: p[axis] * (p[3] if axis < 3 else 255))
        midpoint = sum(histogram[p] for p in box) / 2
        count, cut = 0, 1
        for cut, p in enumerate(box[:-1], 1):
            count += histogram[p]
            if count >= midpoint:
                break
        boxes.extend((box[:cut], box[cut:]))
    palette, mapping = [(0, 0, 0, 0)], {(0, 0, 0, 0): 0}
    for box in boxes:
        count = sum(histogram[p] for p in box)
        alpha = sum(histogram[p] * p[3] for p in box)
        rgb = tuple(round(sum(histogram[p] * p[3] * p[c] for p in box) / alpha) for c in range(3))
        index = len(palette)
        palette.append(rgb + (round(alpha / count),))
        mapping.update((p, index) for p in box)
    depth = next(d for d in (1, 2, 4, 8) if len(palette) <= 2 ** d)
    rows = []
    for y in range(SIZE):
        row = bytearray((SIZE * depth + 7) // 8)
        for x in range(SIZE):
            row[x * depth // 8] |= mapping[pixels[y * SIZE + x]] << (8 - depth - x * depth % 8)
        rows.append(bytes(row))
    return encode(rows, depth, 3, palette)


def convert(path):
    pixels = resize(*read_png(path))
    rows = [bytes(c for p in pixels[y * SIZE:(y + 1) * SIZE] for c in p) for y in range(SIZE)]
    result = encode(rows, 8, 6)
    if len(result) < LIMIT:
        return result
    for colors in (256, 128, 64, 32, 16):
        result = indexed(pixels, colors)
        if len(result) < LIMIT:
            return result
    raise ValueError("无法压缩到 16 KB 以下")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", type=Path, help="包含 PNG 的文件夹")
    args = parser.parse_args()
    if not args.folder.is_dir():
        parser.error("参数必须是存在的文件夹")
    files = sorted(p for p in args.folder.iterdir() if p.is_file() and p.suffix.lower() == ".png")
    if not files:
        parser.error("文件夹中没有 PNG 文件")
    root = Path(__file__).resolve().parents[1] / "output" / "resized_162"
    root.mkdir(parents=True, exist_ok=True)
    output = Path(tempfile.mkdtemp(dir=root, prefix=f"{args.folder.resolve().name}-"))
    failed = 0
    for path in files:
        temporary = None
        try:
            result = convert(path)
            with tempfile.NamedTemporaryFile(dir=output, suffix=".tmp", delete=False) as f:
                temporary = Path(f.name)
                f.write(result)
            temporary.replace(output / path.name)
            print(f"OK  {path.name}: 162×162, {len(result)} 字节")
        except (OSError, ValueError, zlib.error) as exc:
            failed += 1
            print(f"失败 {path.name}: {exc}", file=sys.stderr)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    print(f"输出：{output.resolve()}；成功 {len(files) - failed}，失败 {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
