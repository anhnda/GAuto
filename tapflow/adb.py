"""Backend ADB: chụp màn hình và gửi thao tác tới BlueStacks (hoặc emulator Android bất kỳ).

Toạ độ luôn là pixel của màn hình Android theo hướng hiện tại (vd 1440x2560 khi game đứng dọc),
trùng với kích thước ảnh mà capture() trả về.
"""
from __future__ import annotations

import os
import re
import struct
import subprocess
from typing import List, Optional, Tuple

import cv2
import numpy as np

ADB = os.environ.get("ADB", "adb")


class AdbError(RuntimeError):
    pass


class RawFormatError(AdbError):
    """Dữ liệu screencap raw không đúng định dạng mong đợi."""


def _run(args: List[str], timeout: float = 30.0) -> bytes:
    cmd = [ADB] + list(args)
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except FileNotFoundError:
        raise AdbError(
            "Không tìm thấy lệnh 'adb'. Cài bằng: brew install android-platform-tools "
            "(hoặc đặt biến môi trường ADB trỏ tới file adb)."
        )
    except subprocess.TimeoutExpired:
        raise AdbError("adb quá thời gian chờ: " + " ".join(cmd))
    if p.returncode != 0:
        err = p.stderr.decode("utf-8", "replace").strip()
        raise AdbError("adb lỗi (%s): %s" % (" ".join(args), err))
    return p.stdout


def list_serials() -> List[str]:
    out = _run(["devices"], timeout=15).decode("utf-8", "replace")
    serials = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            serials.append(parts[0])
    return serials


def pick_serial() -> str:
    serials = list_serials()
    if not serials:
        raise AdbError(
            "Không có thiết bị adb nào. Bật ADB trong BlueStacks (Settings > Advanced), "
            "khởi động lại BlueStacks rồi chạy: adb connect 127.0.0.1:5555"
        )
    for s in serials:
        if s.startswith("emulator-"):
            return s
    return serials[0]


class Device:
    """Một thiết bị Android qua adb. method: 'raw' | 'png' | 'auto'."""

    def __init__(self, serial: Optional[str] = None, method: str = "auto"):
        self.serial = serial or pick_serial()
        self.method = method

    # ---- lệnh adb cơ bản -------------------------------------------------
    def _adb(self, *args: str, timeout: float = 30.0) -> bytes:
        return _run(["-s", self.serial] + list(args), timeout=timeout)

    def shell(self, *args: str) -> str:
        return self._adb("shell", *args).decode("utf-8", "replace")

    # ---- chụp màn hình ---------------------------------------------------
    def capture(self, method: Optional[str] = None) -> np.ndarray:
        """Trả về ảnh BGR (numpy) kích thước = màn hình Android hiện tại."""
        m = method or self.method
        if m == "png":
            return self._capture_png()
        if m == "raw":
            return self._capture_raw()
        try:
            return self._capture_raw()
        except RawFormatError:
            self.method = "png"
            return self._capture_png()

    def _capture_raw(self) -> np.ndarray:
        data = self._adb("exec-out", "screencap", timeout=20.0)
        if len(data) < 16:
            raise RawFormatError("screencap raw quá ngắn (%d byte)" % len(data))
        w, h, fmt = struct.unpack("<III", data[:12])
        need = w * h * 4
        # Android cũ: header 12 byte; Android 10+: 16 byte (thêm colorspace)
        off = len(data) - need
        if w <= 0 or h <= 0 or off not in (12, 16) or fmt not in (1, 2):
            raise RawFormatError(
                "Định dạng raw lạ: %dx%d fmt=%d, tổng %d byte" % (w, h, fmt, len(data))
            )
        arr = np.frombuffer(data, dtype=np.uint8, count=need, offset=off).reshape(h, w, 4)
        return cv2.cvtColor(arr, cv2.COLOR_RGBA2BGR)

    def _capture_png(self) -> np.ndarray:
        data = self._adb("exec-out", "screencap", "-p", timeout=20.0)
        img = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise AdbError("Không giải mã được ảnh PNG từ screencap")
        return img

    # ---- thao tác --------------------------------------------------------
    def tap(self, x: int, y: int) -> None:
        self._adb("shell", "input", "tap", str(int(x)), str(int(y)))

    def swipe(self, x1: int, y1: int, x2: int, y2: int, ms: int = 300) -> None:
        self._adb(
            "shell", "input", "swipe",
            str(int(x1)), str(int(y1)), str(int(x2)), str(int(y2)), str(int(ms)),
        )

    def key(self, name: str) -> None:
        """name: BACK, HOME, ENTER hoặc mã số keyevent."""
        self._adb("shell", "input", "keyevent", str(name))

    def foreground(self) -> Optional[Tuple[str, str]]:
        """(tên gói, activity) của cửa sổ đang có focus, vd ('com.xxx.game', 'com.xxx.MainActivity')."""
        out = self.shell("dumpsys", "window")
        m = re.search(r"mCurrentFocus=Window\{\S+ u\d+ ([\w.]+)/([\w.$]+)\}", out)
        return (m.group(1), m.group(2)) if m else None
