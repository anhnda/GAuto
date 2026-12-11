"""Các luồng nền: chụp một ảnh, chạy kịch bản (để giao diện không bị đơ)."""
from __future__ import annotations

import os
import time
from typing import Optional

import cv2
from PySide6.QtCore import QThread, Signal

from ..adb import Device
from ..runner import Runner
from ..script import load_script


class CaptureWorker(QThread):
    done = Signal(object)          # ảnh BGR (numpy)
    failed = Signal(str)

    def __init__(self, serial: Optional[str], parent=None):
        super().__init__(parent)
        self.serial = serial

    def run(self) -> None:
        try:
            dev = Device(self.serial)
            self.done.emit(dev.capture())
        except Exception as e:
            self.failed.emit(str(e))


class RunWorker(QThread):
    log = Signal(str)
    frame = Signal(object)         # ảnh xem trước đã thu nhỏ
    step = Signal(str)             # loc của bước đang chạy
    finished_run = Signal(bool)

    def __init__(self, script_path: str, serial: Optional[str], loops: Optional[int],
                 minutes: Optional[float], forever: bool, dry: bool, verbose: bool,
                 runs_dir: str, parent=None):
        super().__init__(parent)
        self.script_path = script_path
        self.serial = serial
        self.loops = loops
        self.minutes = minutes
        self.forever = forever
        self.dry = dry
        self.verbose = verbose
        self.runs_dir = runs_dir
        self.runner: Optional[Runner] = None
        self._last_emit = 0.0
        self.emit_frames = True        # tắt để đỡ tốn CPU khi ẩn ảnh màn hình

    def stop(self) -> None:
        if self.runner is not None:
            self.runner.stop()

    def _on_frame(self, frame) -> None:
        if not self.emit_frames:
            return
        now = time.monotonic()
        if now - self._last_emit < 0.4:
            return
        self._last_emit = now
        small = cv2.resize(frame, None, fx=0.35, fy=0.35, interpolation=cv2.INTER_AREA)
        self.frame.emit(small)

    def run(self) -> None:
        ok = False
        try:
            script = load_script(self.script_path)
            dev = Device(self.serial or script.serial, script.capture_method)
            os.makedirs(self.runs_dir, exist_ok=True)
            self.runner = Runner(
                script, dev, dry_run=self.dry, verbose=self.verbose, runs_dir=self.runs_dir,
                log_cb=self.log.emit, frame_cb=self._on_frame, step_cb=self.step.emit,
            )
            ok = self.runner.run(loops=self.loops, minutes=self.minutes, forever=self.forever)
        except Exception as e:
            self.log.emit("Lỗi: %s" % e)
        self.finished_run.emit(ok)
