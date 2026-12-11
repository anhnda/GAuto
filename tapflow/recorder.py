"""Ghi lại thao tác bạn chơi trong BlueStacks.

Nguyên lý:
  * `adb shell getevent` phát ra các cú chạm của thiết bị cảm ứng ảo "BlueStacks Virtual Touch"
    (không cần quyền macOS nào). Toạ độ thô được đổi sang pixel màn hình nhờ bước hiệu chuẩn.
  * Một luồng chụp màn hình chạy liên tục vào bộ đệm vòng. Mỗi cú chạm lấy khung hình hoàn tất
    ngay TRƯỚC lúc chạm làm ảnh "trước". Ảnh "sau" của bước i chính là ảnh "trước" của bước i+1.
"""
from __future__ import annotations

import collections
import datetime
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass
from typing import Callable, Deque, List, Optional, Tuple

import cv2
import numpy as np

from .adb import ADB, AdbError, Device, _run

# Có thể có hoặc không có tiền tố "/dev/input/eventN:" (getevent bỏ nó khi chỉ theo dõi một thiết bị)
LINE_RE = re.compile(r"^\[\s*([\d.]+)\]\s+(?:\S+:\s+)?(\S+)\s+(\S+)\s+(\S+)\s*$")
CALIB_PATH = os.path.join(os.path.expanduser("~"), ".tapflow", "touch.json")


# --------------------------------------------------------------------------
# Thiết bị cảm ứng và hiệu chuẩn
# --------------------------------------------------------------------------
@dataclass
class TouchDevice:
    path: str
    name: str
    xmin: int
    xmax: int
    ymin: int
    ymax: int


def find_touch_device(serial: str) -> TouchDevice:
    out = _run(["-s", serial, "shell", "getevent", "-lp"], timeout=15).decode("utf-8", "replace")
    axis = r"%s\s*:\s*(?:value\s+-?\d+,\s*)?min\s+(-?\d+),\s*max\s+(-?\d+)"
    for block in re.split(r"(?m)^add device \d+:\s*", out):
        if "ABS_MT_POSITION_X" not in block:
            continue
        path = block.split()[0] if block.split() else ""
        name_m = re.search(r'name:\s+"([^"]*)"', block)
        mx = re.search(axis % "ABS_MT_POSITION_X", block)
        my = re.search(axis % "ABS_MT_POSITION_Y", block)
        if path and mx and my:
            return TouchDevice(path, name_m.group(1) if name_m else "?",
                               int(mx.group(1)), int(mx.group(2)),
                               int(my.group(1)), int(my.group(2)))
    raise AdbError("Không tìm thấy thiết bị cảm ứng đa điểm (ABS_MT_POSITION_X) trong `getevent -lp`.")


@dataclass
class Calib:
    swap: bool
    flip_x: bool
    flip_y: bool
    xmin: int
    xmax: int
    ymin: int
    ymax: int
    width: int
    height: int

    def to_screen(self, rx: int, ry: int) -> Tuple[int, int]:
        fx = (rx - self.xmin) / float(max(1, self.xmax - self.xmin))
        fy = (ry - self.ymin) / float(max(1, self.ymax - self.ymin))
        sx, sy = (fy, fx) if self.swap else (fx, fy)
        if self.flip_x:
            sx = 1.0 - sx
        if self.flip_y:
            sy = 1.0 - sy
        x = int(round(min(max(sx, 0.0), 1.0) * (self.width - 1)))
        y = int(round(min(max(sy, 0.0), 1.0) * (self.height - 1)))
        return x, y


def _calib_key(serial: str, size: Tuple[int, int]) -> str:
    return "%s|%dx%d" % (serial, size[0], size[1])


def save_calib(serial: str, calib: Calib) -> None:
    os.makedirs(os.path.dirname(CALIB_PATH), exist_ok=True)
    data = {}
    if os.path.exists(CALIB_PATH):
        try:
            with open(CALIB_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
        except ValueError:
            data = {}
    data[_calib_key(serial, (calib.width, calib.height))] = asdict(calib)
    with open(CALIB_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def load_calib(serial: str, size: Tuple[int, int]) -> Optional[Calib]:
    if not os.path.exists(CALIB_PATH):
        return None
    try:
        with open(CALIB_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except ValueError:
        return None
    d = data.get(_calib_key(serial, size))
    return Calib(**d) if d else None


def calibrate_from(td: TouchDevice, gestures: list, size: Tuple[int, int]) -> Calib:
    """3 cú chạm: góc trên-trái (A), trên-phải (B), dưới-trái (C) của màn hình game."""
    def frac(g):
        rx, ry = g.raw_down
        return ((rx - td.xmin) / float(max(1, td.xmax - td.xmin)),
                (ry - td.ymin) / float(max(1, td.ymax - td.ymin)))

    a, b, c = [frac(g) for g in gestures[:3]]
    abx, aby = b[0] - a[0], b[1] - a[1]
    acx, acy = c[0] - a[0], c[1] - a[1]
    if max(abs(abx), abs(aby)) < 0.2 or max(abs(acx), abs(acy)) < 0.2:
        raise ValueError("Ba điểm chạm quá gần nhau, hãy chạm sát ba góc.")
    if abs(abx) >= abs(aby):
        swap = False
        flip_x = abx < 0
        if abs(acy) < abs(acx):
            raise ValueError("Hai hướng không vuông góc, hãy thử lại đúng thứ tự trên-trái, trên-phải, dưới-trái.")
        flip_y = acy < 0
    else:
        swap = True
        flip_x = aby < 0
        if abs(acx) < abs(acy):
            raise ValueError("Hai hướng không vuông góc, hãy thử lại đúng thứ tự trên-trái, trên-phải, dưới-trái.")
        flip_y = acx < 0
    return Calib(swap, flip_x, flip_y, td.xmin, td.xmax, td.ymin, td.ymax, size[0], size[1])


# --------------------------------------------------------------------------
# Luồng sự kiện chạm
# --------------------------------------------------------------------------
@dataclass
class Gesture:
    t_down: float                      # thời điểm trên máy Mac (time.monotonic)
    t_up: float
    raw_down: Tuple[int, int]
    raw_up: Tuple[int, int]


class TouchStream:
    def __init__(self, serial: str, td: TouchDevice, on_gesture: Callable[[Gesture], None],
                 tty: bool = False):
        self.serial = serial
        self.td = td
        self.on_gesture = on_gesture
        self.tty = tty
        self.proc: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None
        self._stopped = False

    def start(self) -> None:
        args = [ADB, "-s", self.serial, "shell"]
        if self.tty:
            args.append("-tt")
        args += ["getevent", "-lt", self.td.path]
        self.proc = subprocess.Popen(
            args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            stdin=subprocess.PIPE if self.tty else subprocess.DEVNULL,
            text=True, bufsize=1, errors="replace",
        )
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stopped = True
        if self.proc is not None:
            if self.proc.poll() is None:
                self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except Exception:
                self.proc.kill()

    def _read(self) -> None:
        cur_x = cur_y = None
        down = False
        start = None
        t_down = 0.0
        slot = 0
        for line in iter(self.proc.stdout.readline, ""):
            if self._stopped:
                break
            m = LINE_RE.match(line.strip())
            if not m:
                continue
            now = time.monotonic()
            _ts, _etype, code, val = m.groups()
            try:
                if code == "ABS_MT_SLOT":
                    slot = int(val, 16)
                    continue
                if slot != 0:                       # bỏ qua ngón thứ hai trở đi
                    continue
                if code == "ABS_MT_POSITION_X":
                    cur_x = int(val, 16)
                elif code == "ABS_MT_POSITION_Y":
                    cur_y = int(val, 16)
                elif code == "BTN_TOUCH":
                    if val == "DOWN":
                        down = True
                        t_down = now
                        start = None
                    elif val == "UP" and down:
                        down = False
                        if cur_x is not None and cur_y is not None:
                            s = start or (cur_x, cur_y)
                            self._emit(Gesture(t_down, now, s, (cur_x, cur_y)))
                elif code == "SYN_REPORT":
                    if down and start is None and cur_x is not None and cur_y is not None:
                        start = (cur_x, cur_y)
            except ValueError:
                continue

    def _emit(self, g: Gesture) -> None:
        try:
            self.on_gesture(g)
        except Exception as e:                       # không để lỗi callback làm chết luồng đọc
            print("Lỗi xử lý cú chạm: %s" % e, flush=True)


# --------------------------------------------------------------------------
# Bộ đệm khung hình
# --------------------------------------------------------------------------
@dataclass
class Frame:
    t0: float          # bắt đầu lệnh chụp
    t1: float          # chụp xong
    img: np.ndarray


class FrameBuffer:
    def __init__(self, dev: Device, maxlen: int = 8):
        self.dev = dev
        self.buf: Deque[Frame] = collections.deque(maxlen=maxlen)
        self.lock = threading.Lock()
        self.error: Optional[Exception] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _loop(self) -> None:
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                img = self.dev.capture()
            except Exception as e:
                self.error = e
                time.sleep(0.5)
                continue
            t1 = time.monotonic()
            with self.lock:
                self.buf.append(Frame(t0, t1, img))

    def latest(self) -> Optional[Frame]:
        with self.lock:
            return self.buf[-1] if self.buf else None

    def latest_before(self, t: float) -> Optional[Frame]:
        """Khung hình đã chụp XONG trước thời điểm t."""
        with self.lock:
            best = None
            for f in self.buf:
                if f.t1 <= t:
                    best = f
            return best


# --------------------------------------------------------------------------
# Phiên ghi
# --------------------------------------------------------------------------
def _save_png(path: str, img: np.ndarray) -> None:
    cv2.imwrite(path, img, [cv2.IMWRITE_PNG_COMPRESSION, 1])


class RecordSession:
    def __init__(self, dev: Device, calib: Calib, out_dir: str, tty: bool = False,
                 log: Callable[[str], None] = print, use_stdin: bool = True,
                 on_step: Optional[Callable[[dict], None]] = None):
        self.dev = dev
        self.calib = calib
        self.out_dir = out_dir
        self.tty = tty
        self.log = log
        self.steps: List[dict] = []
        self._n = 0
        self._lock = threading.Lock()
        self._last_t = 0.0
        self.frames: Optional[FrameBuffer] = None
        self.touch: Optional[TouchStream] = None
        self.use_stdin = use_stdin
        self.on_step = on_step
        self._stop = threading.Event()
        self.package = None

    def stop(self) -> None:
        """Yêu cầu dừng ghi (gọi từ luồng khác, vd GUI)."""
        self._stop.set()

    def snapshot(self) -> None:
        self._snapshot()

    def run(self, max_minutes: Optional[float] = None) -> str:
        os.makedirs(self.out_dir, exist_ok=True)
        self.log("Đang khởi động bộ chụp màn hình...")
        self.frames = FrameBuffer(self.dev)
        self.frames.start()
        t = time.monotonic()
        while self.frames.latest() is None and time.monotonic() - t < 15:
            time.sleep(0.1)
        if self.frames.latest() is None:
            self.frames.stop()
            raise AdbError("Không chụp được khung hình nào: %s" % self.frames.error)

        td = find_touch_device(self.dev.serial)
        try:
            self.package = self.dev.foreground()
        except AdbError:
            self.package = None
        self.t_start = time.monotonic()
        self._last_t = self.t_start
        self.touch = TouchStream(self.dev.serial, td, self._on_gesture, tty=self.tty)
        self.touch.start()
        if self.use_stdin:
            threading.Thread(target=self._stdin_loop, daemon=True).start()

        self.log("ĐANG GHI. Hãy chơi trong BlueStacks. Enter = chụp ngay một màn; Ctrl+C = dừng và lưu.")
        try:
            while not self._stop.is_set():
                self._stop.wait(0.2)
                if max_minutes and time.monotonic() - self.t_start > max_minutes * 60:
                    self.log("Hết thời gian ghi.")
                    break
        except KeyboardInterrupt:
            self.log("Đã dừng ghi.")
        finally:
            self.touch.stop()
        path = self._finalize()
        self.frames.stop()
        return path

    # ---- sự kiện ---------------------------------------------------------
    def _stdin_loop(self) -> None:
        try:
            for _ in sys.stdin:
                self._snapshot()
        except Exception:
            pass

    def _snapshot(self) -> None:
        fr = self.frames.latest() if self.frames else None
        if fr is None:
            return
        with self._lock:
            self._n += 1
            n = self._n
            fname = "step_%03d_snapshot.png" % n
            _save_png(os.path.join(self.out_dir, fname), fr.img)
            st = {"n": n, "kind": "snapshot", "frame": fname}
            self.steps.append(st)
        if self.on_step:
            self.on_step(st)
        self.log("[#%d] chụp màn hình thủ công" % n)

    def _on_gesture(self, g: Gesture) -> None:
        c = self.calib
        x, y = c.to_screen(*g.raw_down)
        x2, y2 = c.to_screen(*g.raw_up)
        dur = g.t_up - g.t_down
        dist = math.hypot(x2 - x, y2 - y)
        if dist > 0.03 * max(c.width, c.height):
            kind = "swipe"
        elif dur >= 0.6:
            kind = "long_press"
        else:
            kind = "tap"

        fr = self.frames.latest_before(g.t_down) or self.frames.latest()
        with self._lock:
            self._n += 1
            n = self._n
            gap = max(0.0, g.t_down - self._last_t)
            self._last_t = g.t_up
            fname = None
            age = None
            if fr is not None:
                fname = "step_%03d_before.png" % n
                _save_png(os.path.join(self.out_dir, fname), fr.img)
                age = g.t_down - fr.t1
            step = {
                "n": n, "kind": kind, "x": x, "y": y, "x2": x2, "y2": y2,
                "duration_ms": int(dur * 1000), "gap_s": round(gap, 2),
                "frame": fname, "frame_age_s": round(age, 2) if age is not None else None,
            }
            self.steps.append(step)
        if self.on_step:
            self.on_step(step)
        msg = "[#%d] %s (%d,%d)" % (n, kind, x, y)
        if kind == "swipe":
            msg += " → (%d,%d)" % (x2, y2)
        msg += "  nghỉ %.1fs" % gap
        if age is not None and age > 1.5:
            msg += "  [khung cũ %.1fs, có thể lệch]" % age
        self.log(msg)

    # ---- kết thúc --------------------------------------------------------
    def _finalize(self) -> str:
        fr = self.frames.latest() if self.frames else None
        final = None
        if fr is not None:
            final = "final.png"
            _save_png(os.path.join(self.out_dir, final), fr.img)
        h, w = (fr.img.shape[:2] if fr is not None else (self.calib.height, self.calib.width))
        with self._lock:
            draft = {
                "version": 1,
                "created": datetime.datetime.now().isoformat(timespec="seconds"),
                "serial": self.dev.serial,
                "package": self.package[0] if self.package else None,
                "activity": self.package[1] if self.package else None,
                "screen": [w, h],
                "steps": self.steps,
                "final": final,
            }
        path = os.path.join(self.out_dir, "draft.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(draft, f, ensure_ascii=False, indent=2)
        self.log("Đã lưu %d bước vào %s" % (len(self.steps), self.out_dir))
        return path
