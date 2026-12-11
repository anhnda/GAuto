"""Quản lý state: tạo từ vùng chọn trên ảnh chụp, chỉnh ngưỡng/ROI, Test match."""
from __future__ import annotations

import os
import re
from typing import Callable, List, Optional, Tuple

import cv2
import numpy as np
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QCheckBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QInputDialog,
                               QLabel, QListWidget, QMessageBox, QPushButton, QSpinBox,
                               QVBoxLayout, QWidget)

from ..model import ScriptDoc
from ..vision import Match, Matcher, StateSpec
from .imageview import bgr_to_qimage

NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")


class StatesPanel(QWidget):
    changed = Signal()
    capture_requested = Signal()
    overlays_changed = Signal(list)

    def __init__(self, get_frame: Callable[[], Optional[np.ndarray]],
                 get_selection: Callable[[], Optional[Tuple[int, int, int, int]]], parent=None):
        super().__init__(parent)
        self.get_frame = get_frame
        self.get_selection = get_selection
        self.doc: Optional[ScriptDoc] = None
        self._loading = False
        self._last_match: Optional[Match] = None
        self._build_ui()

    # ---- giao diện -------------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(4, 4, 4, 4)

        row = QHBoxLayout()
        b = QPushButton("Chụp màn hình")
        b.clicked.connect(lambda: self.capture_requested.emit())
        row.addWidget(b)
        b = QPushButton("Tạo state từ vùng chọn…")
        b.clicked.connect(self.create_from_selection)
        row.addWidget(b)
        b = QPushButton("Thêm mẫu cho state đang chọn")
        b.setToolTip("Cắt vùng chọn làm thêm một ảnh mẫu cho state này (vd cùng nhân vật ở trạng thái khác). "
                     "Khớp mẫu nào cũng tính là thấy state.")
        b.clicked.connect(self.add_variant)
        row.addWidget(b)
        b = QPushButton("Xoá state")
        b.clicked.connect(self.delete_state)
        row.addWidget(b)
        root.addLayout(row)
        root.addWidget(QLabel("Kéo chuột trên ảnh bên phải để chọn vùng, rồi bấm 'Tạo state từ vùng chọn'."))

        self.list = QListWidget()
        self.list.currentItemChanged.connect(lambda cur, prev: self._populate(cur.text() if cur else None))
        root.addWidget(self.list, 1)

        self.detail = QWidget()
        form = QFormLayout(self.detail)
        self.preview = QLabel("(chưa chọn state)")
        self.preview.setMinimumHeight(70)
        form.addRow("Template", self.preview)
        self.lbl_variants = QLabel("")
        form.addRow("Số mẫu", self.lbl_variants)

        self.th = QDoubleSpinBox()
        self.th.setRange(0.30, 1.00)
        self.th.setDecimals(2)
        self.th.setSingleStep(0.01)
        self.th.valueChanged.connect(self._on_th)
        form.addRow("Ngưỡng khớp", self.th)

        self.chk_roi = QCheckBox("Giới hạn vùng tìm (ROI)")
        self.chk_roi.clicked.connect(self._on_roi_clicked)   # chỉ khi người dùng bấm
        form.addRow(self.chk_roi)
        self.roi_spins: List[QSpinBox] = []
        roi_row = QHBoxLayout()
        for lab in ("x", "y", "w", "h"):
            sp = QSpinBox()
            sp.setRange(0, 20000)
            sp.valueChanged.connect(self._on_roi_value)
            self.roi_spins.append(sp)
            roi_row.addWidget(QLabel(lab))
            roi_row.addWidget(sp)
        holder = QWidget()
        holder.setLayout(roi_row)
        roi_row.setContentsMargins(0, 0, 0, 0)
        form.addRow("ROI", holder)

        btn_row = QHBoxLayout()
        b = QPushButton("Test match trên ảnh hiện tại")
        b.clicked.connect(self.test_match)
        btn_row.addWidget(b)
        b = QPushButton("ROI quanh chỗ khớp")
        b.clicked.connect(self.roi_from_match)
        btn_row.addWidget(b)
        b = QPushButton("ROI từ vùng chọn")
        b.clicked.connect(self.roi_from_selection)
        btn_row.addWidget(b)
        hold2 = QWidget()
        hold2.setLayout(btn_row)
        btn_row.setContentsMargins(0, 0, 0, 0)
        form.addRow(hold2)

        self.result = QLabel("")
        self.result.setWordWrap(True)
        form.addRow(self.result)
        root.addWidget(self.detail)

    # ---- nạp -------------------------------------------------------------
    def set_doc(self, doc: Optional[ScriptDoc]) -> None:
        self.doc = doc
        self.refresh_list()

    def refresh_list(self, select: Optional[str] = None) -> None:
        self.list.blockSignals(True)
        self.list.clear()
        if self.doc is not None:
            for n in self.doc.states:
                self.list.addItem(n)
        self.list.blockSignals(False)
        names = list(self.doc.states) if self.doc else []
        if select in names:
            self.list.setCurrentRow(names.index(select))
        elif names:
            self.list.setCurrentRow(0)
        else:
            self._populate(None)

    def _name(self) -> Optional[str]:
        it = self.list.currentItem()
        return it.text() if it else None

    def _spec(self) -> Optional[dict]:
        n = self._name()
        return self.doc.states.get(n) if (self.doc and n) else None

    def _load_template(self, spec: dict) -> Optional[np.ndarray]:
        path = os.path.join(self.doc.templates_dir(), str(spec.get("template", "")))
        return cv2.imread(path, cv2.IMREAD_COLOR)

    def _populate(self, name: Optional[str]) -> None:
        self._loading = True
        try:
            self._populate_inner(name)
        finally:
            self._loading = False

    def _populate_inner(self, name: Optional[str]) -> None:
        self.result.setText("")
        self.overlays_changed.emit([])
        spec = self.doc.states.get(name) if (self.doc and name) else None
        self.detail.setEnabled(spec is not None)
        if spec is None:
            self.preview.setText("(chưa chọn state)")
            return
        self.th.setValue(float(spec.get("threshold", 0.85)))
        roi = spec.get("roi")
        self.chk_roi.setChecked(bool(roi))
        if roi:
            for sp, v in zip(self.roi_spins, roi):
                sp.setValue(int(v))
        self._sync_spins_enabled()
        img = self._load_template(spec)
        if img is None:
            self.preview.setText("Không đọc được file: %s" % spec.get("template"))
        else:
            pix = QPixmap.fromImage(bgr_to_qimage(img)).scaled(
                300, 120, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            self.preview.setPixmap(pix)
            self.preview.setToolTip("%s (%dx%d)" % (spec.get("template"), img.shape[1], img.shape[0]))
        nv = len(spec.get("variants") or [])
        self.lbl_variants.setText("%d (1 chính + %d bổ sung)" % (1 + nv, nv))

    # ---- chỉnh sửa -------------------------------------------------------
    def _on_th(self, v: float) -> None:
        spec = self._spec()
        if self._loading or spec is None:
            return
        spec["threshold"] = round(float(v), 2)
        self.changed.emit()

    def _sync_spins_enabled(self) -> None:
        on = self.chk_roi.isChecked()
        for sp in self.roi_spins:
            sp.setEnabled(on)

    def _default_roi(self) -> List[int]:
        ref = self.doc.ref_size() if self.doc else None
        w, h = ref if ref else (1440, 2560)
        return [0, 0, int(w), int(h)]

    def _on_roi_clicked(self, checked: bool) -> None:
        spec = self._spec()
        if spec is None:
            return
        if checked:
            vals = [sp.value() for sp in self.roi_spins]
            if vals[2] <= 0 or vals[3] <= 0:          # chưa có giá trị: mặc định cả màn hình
                vals = self._default_roi()
                self._loading = True
                try:
                    for sp, v in zip(self.roi_spins, vals):
                        sp.setValue(v)
                finally:
                    self._loading = False
            spec["roi"] = vals
        else:
            spec.pop("roi", None)
        self._sync_spins_enabled()
        self._show_roi_warning()
        self.changed.emit()

    def _on_roi_value(self, *_args) -> None:
        spec = self._spec()
        if self._loading or spec is None or not self.chk_roi.isChecked():
            return
        spec["roi"] = [sp.value() for sp in self.roi_spins]
        self._show_roi_warning()
        self.changed.emit()

    @staticmethod
    def _roi_warning(tpl, roi) -> str:
        if tpl is None or not roi:
            return ""
        th, tw = tpl.shape[:2]
        if roi[2] < tw or roi[3] < th:
            return ("⚠ ROI (%dx%d) nhỏ hơn template (%dx%d) nên không bao giờ khớp. "
                    "Mở rộng ROI hoặc tắt 'Giới hạn vùng tìm'." % (roi[2], roi[3], tw, th))
        return ""

    def _show_roi_warning(self) -> None:
        spec = self._spec()
        if spec is None:
            return
        tpl = self._load_template(spec)
        self.result.setText(self._roi_warning(tpl, spec.get("roi")))

    def _fit_roi(self, x: int, y: int, w: int, h: int) -> Tuple[int, int, int, int]:
        """Mở rộng ROI quanh tâm để luôn chứa vừa template (+ lề 40px mỗi phía), không vượt khỏi màn hình."""
        spec = self._spec()
        tpl = self._load_template(spec) if spec else None
        if tpl is None:
            return x, y, w, h
        th, tw = tpl.shape[:2]
        ref = self.doc.ref_size() if self.doc else None
        fw, fh = ref if ref else (max(x + w, tw), max(y + h, th))
        mg = 40
        nw, nh = max(w, tw + 2 * mg), max(h, th + 2 * mg)
        nw, nh = min(nw, fw), min(nh, fh)
        cx, cy = x + w / 2.0, y + h / 2.0
        nx = int(round(min(max(0.0, cx - nw / 2.0), fw - nw)))
        ny = int(round(min(max(0.0, cy - nh / 2.0), fh - nh)))
        return nx, ny, int(nw), int(nh)

    def _set_roi(self, x: int, y: int, w: int, h: int) -> None:
        spec = self._spec()
        if spec is None:
            return
        x, y, w, h = self._fit_roi(x, y, w, h)
        self._loading = True
        try:
            self.chk_roi.setChecked(True)
            for sp, v in zip(self.roi_spins, (x, y, w, h)):
                sp.setValue(int(v))
        finally:
            self._loading = False
        spec["roi"] = [int(x), int(y), int(w), int(h)]
        self._sync_spins_enabled()
        self._show_roi_warning()
        self.changed.emit()

    def roi_from_selection(self) -> None:
        sel = self.get_selection()
        if sel is None or self._spec() is None:
            QMessageBox.information(self, "ROI", "Hãy chọn một state và kéo chọn một vùng trên ảnh.")
            return
        sx, sy, sw, sh = sel
        frame = self.get_frame()
        ref = self.doc.ref_size() if self.doc else None
        if frame is not None and ref:                  # đổi từ pixel ảnh sang độ phân giải tham chiếu
            kx, ky = ref[0] / float(frame.shape[1]), ref[1] / float(frame.shape[0])
            sx, sw, sy, sh = int(sx * kx), int(sw * kx), int(sy * ky), int(sh * ky)
        self._set_roi(sx, sy, sw, sh)

    def roi_from_match(self) -> None:
        m = self._last_match
        frame = self.get_frame()
        if m is None or frame is None or self._spec() is None:
            QMessageBox.information(self, "ROI", "Bấm 'Test match' trước (cần ảnh chụp và state).")
            return
        fh, fw = frame.shape[:2]
        x, y, w, h = m.box
        mg = 80
        rx, ry = max(0, x - mg), max(0, y - mg)
        rx2, ry2 = min(fw, x + w + mg), min(fh, y + h + mg)
        ref = self.doc.ref_size()
        if ref:                        # ROI lưu theo độ phân giải tham chiếu
            kx, ky = ref[0] / float(fw), ref[1] / float(fh)
            rx, rx2 = int(rx * kx), int(rx2 * kx)
            ry, ry2 = int(ry * ky), int(ry2 * ky)
        self._set_roi(rx, ry, rx2 - rx, ry2 - ry)

    # ---- test match ------------------------------------------------------
    def test_match(self) -> None:
        spec = self._spec()
        frame = self.get_frame()
        if spec is None:
            return
        if frame is None:
            QMessageBox.information(self, "Test match", "Chưa có ảnh. Bấm 'Chụp màn hình' trước.")
            return
        img = self._load_template(spec)
        if img is None:
            QMessageBox.warning(self, "Test match", "Không đọc được file template.")
            return
        roi = tuple(int(v) for v in spec["roi"]) if spec.get("roi") else None
        extra = []
        for vf in spec.get("variants") or []:
            vimg = cv2.imread(os.path.join(self.doc.templates_dir(), str(vf)), cv2.IMREAD_COLOR)
            if vimg is not None:
                extra.append(vimg)
        ss = StateSpec(self._name() or "?", img, float(spec.get("threshold", 0.85)), roi, extra)
        ref = self.doc.ref_size()
        m = Matcher(ref, 0.5).find(frame, ss)
        self._last_match = m
        warn = self._roi_warning(img, roi)
        self.result.setText("Điểm khớp: %.3f  %s%s" % (
            m.score, "✔ đạt ngưỡng" if m.found else "✘ dưới ngưỡng %.2f" % ss.threshold,
            ("\n" + warn) if warn else ""))
        fh, fw = frame.shape[:2]
        overlays = []
        if roi:
            sx, sy = (fw / float(ref[0]), fh / float(ref[1])) if ref else (1.0, 1.0)
            overlays.append((int(roi[0] * sx), int(roi[1] * sy), int(roi[2] * sx), int(roi[3] * sy),
                             "#3b82f6", "ROI"))
        overlays.append((m.box[0], m.box[1], m.box[2], m.box[3],
                         "#22c55e" if m.found else "#ef4444", "%.2f" % m.score))
        self.overlays_changed.emit(overlays)

    # ---- tạo / xoá -------------------------------------------------------
    def create_from_selection(self) -> None:
        if self.doc is None:
            return
        frame = self.get_frame()
        sel = self.get_selection()
        if frame is None or sel is None:
            QMessageBox.information(self, "Tạo state",
                                    "Hãy bấm 'Chụp màn hình', rồi kéo chuột chọn vùng (nút, tiêu đề...) trên ảnh.")
            return
        name, ok = QInputDialog.getText(self, "State mới", "Tên state (chữ, số, gạch dưới):")
        name = (name or "").strip()
        if not ok or not name:
            return
        if not NAME_RE.match(name) or name in self.doc.states:
            QMessageBox.warning(self, "Tên không hợp lệ", "Tên chỉ gồm chữ/số/gạch dưới và chưa được dùng.")
            return
        fh, fw = frame.shape[:2]
        ref = self.doc.ref_size()
        if ref is None:
            self.doc.raw["ref_size"] = [fw, fh]
        elif tuple(ref) != (fw, fh):
            QMessageBox.warning(self, "Sai độ phân giải",
                                "Ảnh chụp %dx%d khác ref_size %dx%d của kịch bản, không thể tạo state." % (
                                    fw, fh, ref[0], ref[1]))
            return
        x, y, w, h = sel
        tdir = self.doc.templates_dir()
        os.makedirs(tdir, exist_ok=True)
        cv2.imwrite(os.path.join(tdir, name + ".png"), frame[y:y + h, x:x + w])
        mg = 80
        rx, ry = max(0, x - mg), max(0, y - mg)
        rx2, ry2 = min(fw, x + w + mg), min(fh, y + h + mg)
        self.doc.states[name] = {"template": name + ".png", "roi": [rx, ry, rx2 - rx, ry2 - ry],
                                 "threshold": 0.85}
        self.refresh_list(select=name)
        self.changed.emit()

    def add_variant(self) -> None:
        spec = self._spec()
        name = self._name()
        if self.doc is None or spec is None or not name:
            QMessageBox.information(self, "Thêm mẫu", "Hãy chọn một state trong danh sách trước.")
            return
        frame = self.get_frame()
        sel = self.get_selection()
        if frame is None or sel is None:
            QMessageBox.information(self, "Thêm mẫu", "Hãy chụp màn hình và kéo chọn vùng chứa mẫu mới.")
            return
        fh, fw = frame.shape[:2]
        ref = self.doc.ref_size()
        if ref is not None and tuple(ref) != (fw, fh):
            QMessageBox.warning(self, "Sai độ phân giải",
                                "Ảnh chụp %dx%d khác ref_size %dx%d của kịch bản." % (fw, fh, ref[0], ref[1]))
            return
        if ref is None:
            self.doc.raw["ref_size"] = [fw, fh]
        x, y, w, h = sel
        tdir = self.doc.templates_dir()
        os.makedirs(tdir, exist_ok=True)
        existing = list(spec.get("variants") or [])
        k = len(existing) + 2
        while os.path.exists(os.path.join(tdir, "%s_v%d.png" % (name, k))):
            k += 1
        fname = "%s_v%d.png" % (name, k)
        cv2.imwrite(os.path.join(tdir, fname), frame[y:y + h, x:x + w])
        spec["variants"] = existing + [fname]
        self._populate(name)
        self.changed.emit()

    def delete_state(self) -> None:
        name = self._name()
        if self.doc is None or not name:
            return
        refs = self.doc.references(name)
        if refs:
            QMessageBox.warning(self, "Không xoá được",
                                "State '%s' đang được dùng ở: %s" % (name, ", ".join(refs[:6])))
            return
        r = QMessageBox.question(self, "Xoá state", "Xoá state '%s'? (file ảnh template được giữ lại)" % name)
        if r != QMessageBox.StandardButton.Yes:
            return
        del self.doc.states[name]
        self.refresh_list()
        self.changed.emit()
