"""Tab Ghi: ghi thao tác chạm trong BlueStacks, xem lại từng bước, tạo script nháp."""
from __future__ import annotations

import datetime
import json
import os
import shutil
from typing import Callable, Dict, List, Optional

import cv2
from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit,
                               QPushButton, QSpinBox, QVBoxLayout, QWidget)

from ..adb import Device
from ..draft import draft_to_script
from ..recorder import RecordSession, load_calib


class RecordWorker(QThread):
    log = Signal(str)
    step = Signal(object)          # dict một bước vừa ghi
    done = Signal(str)             # đường dẫn draft.json
    failed = Signal(str)

    def __init__(self, serial: Optional[str], out_dir: str, minutes: Optional[float], parent=None):
        super().__init__(parent)
        self.serial = serial
        self.out_dir = out_dir
        self.minutes = minutes
        self.session: Optional[RecordSession] = None

    def stop(self) -> None:
        if self.session is not None:
            self.session.stop()

    def snapshot(self) -> None:
        if self.session is not None:
            self.session.snapshot()

    def run(self) -> None:
        try:
            dev = Device(self.serial)
            frame = dev.capture()
            h, w = frame.shape[:2]
            calib = load_calib(dev.serial, (w, h))
            if calib is None:
                self.failed.emit("Chưa có hiệu chuẩn cho %s %dx%d.\nChạy một lần trong terminal: tapflow calibrate"
                                 % (dev.serial, w, h))
                return
            self.session = RecordSession(dev, calib, self.out_dir, tty=False, log=self.log.emit,
                                         use_stdin=False, on_step=self.step.emit)
            path = self.session.run(max_minutes=self.minutes)
            self.done.emit(path)
        except Exception as e:
            self.failed.emit(str(e))


class RecordPanel(QWidget):
    image = Signal(object)                 # ảnh BGR cần hiện ở khung xem
    overlays_changed = Signal(list)
    busy_changed = Signal(bool)
    script_ready = Signal(str)             # đường dẫn script.yaml vừa tạo

    NORMAL, OPTIONAL, SKIP = "normal", "optional", "skip"

    def __init__(self, get_root: Callable[[], Optional[str]], get_serial: Callable[[], Optional[str]],
                 parent=None):
        super().__init__(parent)
        self.get_root = get_root
        self.get_serial = get_serial
        self.worker: Optional[RecordWorker] = None
        self.out_dir: Optional[str] = None
        self.steps: List[dict] = []
        self.mark: Dict[int, str] = {}
        self._build_ui()

    # ---- giao diện -------------------------------------------------------
    def _build_ui(self) -> None:
        v = QVBoxLayout(self)
        v.setContentsMargins(4, 4, 4, 4)
        v.addWidget(QLabel(
            "Bấm 'Bắt đầu ghi', rồi chơi trong BlueStacks như bình thường. Mỗi cú chạm/vuốt được ghi lại "
            "kèm ảnh màn hình ngay trước đó. Bấm 'Dừng', xem lại các bước rồi 'Tạo script nháp'."))
        v.itemAt(0).widget().setWordWrap(True)

        form = QFormLayout()
        self.ed_name = QLineEdit(datetime.datetime.now().strftime("rec_%Y%m%d_%H%M%S"))
        form.addRow("Tên bản ghi", self.ed_name)
        self.sp_minutes = QDoubleSpinBox()
        self.sp_minutes.setRange(0, 600)
        self.sp_minutes.setSpecialValueText("không giới hạn")
        self.sp_minutes.setSuffix(" phút")
        form.addRow("Tự dừng sau", self.sp_minutes)
        v.addLayout(form)

        row = QHBoxLayout()
        self.btn_start = QPushButton("● Bắt đầu ghi")
        self.btn_start.clicked.connect(self.start)
        self.btn_stop = QPushButton("■ Dừng và lưu")
        self.btn_stop.clicked.connect(self.stop)
        self.btn_stop.setEnabled(False)
        self.btn_snap = QPushButton("Chụp màn hình")
        self.btn_snap.setToolTip("Lưu thêm một ảnh màn hình hiện tại vào bản ghi (không phải thao tác)")
        self.btn_snap.clicked.connect(self.snapshot)
        self.btn_snap.setEnabled(False)
        for b in (self.btn_start, self.btn_stop, self.btn_snap):
            row.addWidget(b)
        row.addStretch(1)
        v.addLayout(row)

        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._on_row)
        v.addWidget(self.list, 1)

        row = QHBoxLayout()
        self.btn_opt = QPushButton("Tuỳ chọn")
        self.btn_opt.setToolTip("Chỉ bấm nếu mẫu xuất hiện trong ~5 giây, không thì bỏ qua (vd hộp Xác nhận)")
        self.btn_opt.clicked.connect(lambda: self._toggle(self.OPTIONAL))
        self.btn_skip = QPushButton("Bỏ bước")
        self.btn_skip.setToolTip("Không đưa bước này vào script")
        self.btn_skip.clicked.connect(lambda: self._toggle(self.SKIP))
        row.addWidget(self.btn_opt)
        row.addWidget(self.btn_skip)
        row.addStretch(1)
        row.addWidget(QLabel("Ô cắt"))
        self.sp_cw = QSpinBox()
        self.sp_cw.setRange(60, 2000)
        self.sp_cw.setValue(400)
        self.sp_ch = QSpinBox()
        self.sp_ch.setRange(60, 2000)
        self.sp_ch.setValue(200)
        row.addWidget(self.sp_cw)
        row.addWidget(QLabel("×"))
        row.addWidget(self.sp_ch)
        v.addLayout(row)

        self.btn_make = QPushButton("Tạo script nháp")
        self.btn_make.clicked.connect(self.make_script)
        self.btn_make.setEnabled(False)
        v.addWidget(self.btn_make)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(110)
        v.addWidget(self.log)

    # ---- ghi -------------------------------------------------------------
    def is_recording(self) -> bool:
        return self.worker is not None

    def start(self) -> None:
        root = self.get_root()
        name = self.ed_name.text().strip()
        if not root or not name or not all(c.isalnum() or c in "_-" for c in name):
            QMessageBox.warning(self, "Tên không hợp lệ", "Tên bản ghi chỉ gồm chữ, số, '_' hoặc '-'.")
            return
        out = os.path.join(root, name)
        if os.path.exists(os.path.join(out, "draft.json")):
            QMessageBox.warning(self, "Đã tồn tại", "Bản ghi '%s' đã có. Đổi tên khác." % name)
            return
        self.out_dir = out
        self.steps = []
        self.mark = {}
        self.list.clear()
        self.log.clear()
        self.overlays_changed.emit([])
        w = RecordWorker(self.get_serial(), out, self.sp_minutes.value() or None, self)
        w.log.connect(self.log.appendPlainText)
        w.step.connect(self._on_step)
        w.done.connect(self._on_done)
        w.failed.connect(self._on_failed)
        w.finished.connect(self._on_finished)
        self.worker = w
        self._set_busy(True)
        self.log.appendPlainText("Đang khởi động…")
        w.start()

    def stop(self) -> None:
        if self.worker is not None:
            self.btn_stop.setEnabled(False)
            self.btn_snap.setEnabled(False)
            self.worker.stop()

    def snapshot(self) -> None:
        if self.worker is not None:
            self.worker.snapshot()

    def stop_and_wait(self) -> None:
        if self.worker is not None:
            self.worker.stop()
            self.worker.wait(15000)

    def _set_busy(self, busy: bool) -> None:
        self.btn_start.setEnabled(not busy)
        self.btn_stop.setEnabled(busy)
        self.btn_snap.setEnabled(busy)
        self.ed_name.setEnabled(not busy)
        self.sp_minutes.setEnabled(not busy)
        self.busy_changed.emit(busy)

    def _on_step(self, st: dict) -> None:
        self.steps.append(st)
        self.mark[st["n"]] = self.NORMAL
        self.list.addItem(QListWidgetItem(self._text(st)))
        self.list.setCurrentRow(self.list.count() - 1)

    def _on_done(self, path: str) -> None:
        self.log.appendPlainText("Đã lưu: %s" % path)
        self.btn_make.setEnabled(any(s["kind"] != "snapshot" for s in self.steps))

    def _on_failed(self, msg: str) -> None:
        QMessageBox.warning(self, "Không ghi được", msg)

    def _on_finished(self) -> None:
        w = self.worker
        self.worker = None
        if w is not None:
            w.deleteLater()
        self._set_busy(False)

    # ---- xem lại ---------------------------------------------------------
    def _text(self, st: dict) -> str:
        n, k = st["n"], st["kind"]
        tag = {self.OPTIONAL: "[tuỳ chọn] ", self.SKIP: "[bỏ] "}.get(self.mark.get(n, self.NORMAL), "")
        if k == "snapshot":
            return "%s#%d  ảnh chụp tay" % (tag, n)
        s = "%s#%d  %s (%d,%d)" % (tag, n, k, st["x"], st["y"])
        if k == "swipe":
            s += " → (%d,%d)" % (st["x2"], st["y2"])
        return s + "  nghỉ %.1fs" % st.get("gap_s", 0.0)

    def _on_row(self, row: int) -> None:
        if row < 0 or row >= len(self.steps) or not self.out_dir:
            return
        st = self.steps[row]
        fname = st.get("frame")
        if not fname:
            return
        img = cv2.imread(os.path.join(self.out_dir, fname), cv2.IMREAD_COLOR)
        if img is None:
            return
        self.image.emit(img)
        ov = []
        if st["kind"] in ("tap", "long_press"):
            ov.append((st["x"] - 40, st["y"] - 40, 80, 80, "#ef4444", "#%d" % st["n"]))
        elif st["kind"] == "swipe":
            ov.append((st["x"] - 30, st["y"] - 30, 60, 60, "#ef4444", "bắt đầu"))
            ov.append((st["x2"] - 30, st["y2"] - 30, 60, 60, "#22c55e", "kết thúc"))
        self.overlays_changed.emit(ov)

    def _toggle(self, what: str) -> None:
        row = self.list.currentRow()
        if row < 0 or self.worker is not None:
            return
        st = self.steps[row]
        if st["kind"] == "snapshot":
            return
        n = st["n"]
        self.mark[n] = self.NORMAL if self.mark.get(n) == what else what
        self.list.item(row).setText(self._text(st))

    # ---- tạo script ------------------------------------------------------
    def make_script(self) -> None:
        if not self.out_dir or self.worker is not None:
            return
        dpath = os.path.join(self.out_dir, "draft.json")
        if not os.path.exists(dpath):
            QMessageBox.warning(self, "Thiếu bản ghi", "Không thấy draft.json. Hãy ghi và Dừng trước.")
            return
        skip = {n for n, m in self.mark.items() if m == self.SKIP}
        optional = {n for n, m in self.mark.items() if m == self.OPTIONAL}
        try:
            if skip:
                orig = os.path.join(self.out_dir, "draft.orig.json")
                if not os.path.exists(orig):
                    shutil.copyfile(dpath, orig)
                with open(orig, "r", encoding="utf-8") as f:
                    d = json.load(f)
                d["steps"] = [s for s in d["steps"] if s["n"] not in skip]
                with open(dpath, "w", encoding="utf-8") as f:
                    json.dump(d, f, ensure_ascii=False, indent=2)
            name = os.path.basename(os.path.abspath(self.out_dir))
            path = draft_to_script(self.out_dir, name=name, crop_w=self.sp_cw.value(),
                                   crop_h=self.sp_ch.value(), optional=optional)
        except Exception as e:
            QMessageBox.critical(self, "Không tạo được script", str(e))
            return
        self.log.appendPlainText("Đã tạo: %s" % path)
        self.script_ready.emit(os.path.abspath(path))
