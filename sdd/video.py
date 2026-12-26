"""录屏的存储格式与抽帧。纯 Python，无外部依赖（打包版无需用户安装 ffmpeg）。

格式：Motion-JPEG AVI（RIFF/AVI 1.0，带 idx1 索引）。
- Windows 的"媒体播放器/电影和电视"、VLC、浏览器外的大多数播放器都能直接播放；
- 每帧是一张独立 JPEG，程序内拖动预览/抽帧时可以 O(1) 随机读取任意一帧，无需解码器。

给模型的输入：模型多数只接收图片，所以把录屏压缩成"有界的代表帧序列"（默认最多 8 帧），
按时间排序、标注时间戳：首帧 + 末帧 + 画面变化最大的时刻 + 均匀补齐 + 用户圈画过的帧。
"""
from __future__ import annotations

import os
import struct
from typing import Iterable, Optional


def _chunk_hdr(fourcc: bytes, size: int) -> bytes:
    return fourcc + struct.pack("<I", size)


class AviWriter:
    """流式写 MJPEG AVI。写完调用 close(real_fps) 回填帧数与真实帧率。"""

    def __init__(self, path: str, width: int, height: int, fps: float):
        self.path = path
        self.w, self.h = width, height
        self.fps = fps
        self.f = open(path, "wb")
        self.index = []           # (offset_from_movi_fourcc, size)
        self.max_frame = 0
        try:
            self._write_headers(0, fps)
            self.movi_list_pos = self.f.tell()
            self.f.write(b"LIST" + b"\0\0\0\0" + b"movi")
            self.movi_fourcc_pos = self.movi_list_pos + 8
        except Exception:
            self.abort()
            raise

    def _headers(self, nframes: int, fps: float) -> bytes:
        us_per_frame = int(round(1_000_000 / max(0.01, fps)))
        rate_scale = 1000
        rate = int(round(fps * rate_scale))
        avih = struct.pack("<IIIIIIIIII4I", us_per_frame, 0, 0, 0x10, nframes, 0, 1,
                           max(self.max_frame, 1 << 16), self.w, self.h, 0, 0, 0, 0)
        strh = (b"vids" + b"MJPG" + struct.pack("<IHHIIIIIIIIhhhh", 0, 0, 0, 0, rate_scale, rate, 0, nframes,
                                                max(self.max_frame, 1 << 16), 0xFFFFFFFF, 0,
                                                0, 0, self.w, self.h))
        strf = struct.pack("<IiiHH4sIiiII", 40, self.w, self.h, 1, 24, b"MJPG", self.w * self.h * 3, 0, 0, 0, 0)
        strl = (b"strl" + _chunk_hdr(b"strh", len(strh)) + strh + _chunk_hdr(b"strf", len(strf)) + strf)
        hdrl = (b"hdrl" + _chunk_hdr(b"avih", len(avih)) + avih + _chunk_hdr(b"LIST", len(strl)) + strl)
        return b"RIFF\0\0\0\0AVI " + _chunk_hdr(b"LIST", len(hdrl)) + hdrl

    def _write_headers(self, nframes, fps):
        self.f.seek(0)
        self.f.write(self._headers(nframes, fps))

    def add_jpeg(self, data: bytes):
        pos = self.f.tell()
        self.f.write(_chunk_hdr(b"00dc", len(data)))
        self.f.write(data)
        if len(data) % 2:
            self.f.write(b"\0")
        self.index.append((pos - self.movi_fourcc_pos, len(data)))
        self.max_frame = max(self.max_frame, len(data))

    @property
    def count(self):
        return len(self.index)

    def close(self, real_fps: Optional[float] = None):
        end = self.f.tell()
        self.f.seek(self.movi_list_pos + 4)
        self.f.write(struct.pack("<I", end - self.movi_list_pos - 8))
        self.f.seek(end)
        idx = b"".join(b"00dc" + struct.pack("<III", 0x10, off, size) for off, size in self.index)
        self.f.write(_chunk_hdr(b"idx1", len(idx)) + idx)
        total = self.f.tell()
        self._write_headers(len(self.index), real_fps or self.fps)  # 头部长度固定，原位回填
        self.f.seek(4)
        self.f.write(struct.pack("<I", total - 8))
        self.f.close()

    def abort(self):
        try:
            self.f.close()
        finally:
            if os.path.exists(self.path):
                os.remove(self.path)


class AviReader:
    """读取（我们自己写的或通用的）MJPEG AVI：随机访问第 i 帧的 JPEG 字节。"""

    def __init__(self, path: str):
        self.path = path
        self.offsets = []         # (absolute_data_offset, size)
        self.fps = 0.0
        self.w = self.h = 0
        with open(path, "rb") as f:
            data_head = f.read(12)
            if data_head[:4] != b"RIFF" or data_head[8:12] != b"AVI ":
                raise ValueError("不是 AVI 文件")
            self._scan(f, 12, os.path.getsize(path))

    def _scan(self, f, start, end):
        pos = start
        while pos + 8 <= end:
            f.seek(pos)
            hdr = f.read(8)
            if len(hdr) < 8:
                break
            fourcc, size = hdr[:4], struct.unpack("<I", hdr[4:])[0]
            if fourcc == b"LIST":
                kind = f.read(4)
                if kind in (b"hdrl", b"strl", b"movi"):
                    self._scan(f, pos + 12, pos + 8 + size)
            elif fourcc == b"avih":
                v = struct.unpack("<IIIIIIIIII", f.read(40))
                self.fps = 1_000_000 / v[0] if v[0] else 0.0
                self.w, self.h = v[8], v[9]
            elif fourcc[2:] in (b"dc", b"db"):
                self.offsets.append((pos + 8, size))
            pos += 8 + size + (size & 1)

    def __len__(self):
        return len(self.offsets)

    def frame(self, i: int) -> bytes:
        off, size = self.offsets[i]
        with open(self.path, "rb") as f:
            f.seek(off)
            return f.read(size)

    def frames(self, idxs: Iterable[int]) -> list[bytes]:
        out = []
        with open(self.path, "rb") as f:
            for i in idxs:
                off, size = self.offsets[i]
                f.seek(off)
                out.append(f.read(size))
        return out


def signature_diff(a: Optional[bytes], b: bytes) -> float:
    """两帧缩略灰度签名的平均绝对差（0~255）。"""
    if a is None or len(a) != len(b):
        return 255.0
    return sum(abs(x - y) for x, y in zip(a, b)) / max(1, len(b))


def select_frames(n_frames: int, diffs: list, max_n: int = 8, forced: Iterable[int] = ()) -> list[int]:
    """从 n_frames 帧里选出最多 max_n 个代表帧（升序）。
    diffs[i] = 第 i 帧相对前一帧的变化量。优先级：用户圈画过的帧 > 首末帧 > 变化峰值 > 均匀补齐。
    选中的帧之间保持最小间隔，避免挤在一次变化附近。"""
    if n_frames <= 0:
        return []
    max_n = max(1, max_n)
    if n_frames <= max_n:
        return list(range(n_frames))
    forced = sorted({i for i in forced if 0 <= i < n_frames})[:max_n]
    chosen = set(forced)
    for i in (0, n_frames - 1):
        if len(chosen) < max_n:
            chosen.add(i)
    gap = max(1, n_frames // (max_n * 2))
    ranked = sorted(range(1, n_frames), key=lambda i: -(diffs[i] if i < len(diffs) else 0))
    for i in ranked:
        if len(chosen) >= max_n:
            break
        if (diffs[i] if i < len(diffs) else 0) <= 0.5:
            break
        if all(abs(i - c) >= gap for c in chosen):
            chosen.add(i)
    while len(chosen) < max_n:  # 均匀补齐：每次取离已选帧最远的那一帧
        best = max((i for i in range(n_frames) if i not in chosen),
                   key=lambda i: min(abs(i - c) for c in chosen))
        chosen.add(best)
    return sorted(chosen)


def frame_time(frame_times: list, i: int, fps: float) -> float:
    if 0 <= i < len(frame_times):
        return frame_times[i]
    return i / max(0.01, fps)
