"""Khung xem ảnh màn hình: co giãn giữ tỉ lệ, vẽ chồng hình chữ nhật, kéo chuột chọn vùng."""
from __future__ import annotations

from typing import List, Optional, Tuple

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import QWidget

# x, y, w, h (toạ độ ảnh), màu "#rrggbb", nhãn
Overlay = Tuple[int, int, int, int, str, str]


def bgr_to_qimage(img: np.ndarray) -> QImage:
    img = np.ascontiguousarray(img)
    h, w = img.shape[:2]
    qi = QImage(img.data, w, h, 3 * w, QImage.Format.Format_BGR888)
    return qi.copy()          # copy để QImage sở hữu dữ liệu riêng


class ImageView(QWidget):
    selected = Signal(int, int, int, int)     # vùng chọn (toạ độ ảnh): x, y, w, h
    clicked = Signal(int, int)                # bấm một điểm (không kéo): toạ độ ảnh
    moved = Signal(int, int)                  # rê chuột: toạ độ ảnh

    def __init__(self, parent=None):
        super().__init__(parent)
        self._qimg: Optional[QImage] = None
        self.overlays: List[Overlay] = []
        self._sel: Optional[Tuple[int, int, int, int]] = None
        self._drag_start: Optional[Tuple[float, float]] = None
        self.select_enabled = True
        self.placeholder = "Chưa có ảnh.\nBấm 'Chụp màn hình'."
        self.setMinimumSize(260, 360)
        self.setMouseTracking(True)

    # ---- dữ liệu ---------------------------------------------------------
    def set_image(self, bgr: Optional[np.ndarray]) -> None:
        self._qimg = bgr_to_qimage(bgr) if bgr is not None else None
        self.update()

    def set_overlays(self, overlays: List[Overlay]) -> None:
        self.overlays = list(overlays)
        self.update()

    def selection(self) -> Optional[Tuple[int, int, int, int]]:
        return self._sel

    def clear_selection(self) -> None:
        self._sel = None
        self._drag_start = None
        self.update()

    def image_size(self) -> Optional[Tuple[int, int]]:
        if self._qimg is None:
            return None
        return self._qimg.width(), self._qimg.height()

    # ---- hình học --------------------------------------------------------
    def _target(self) -> Optional[Tuple[QRectF, float]]:
        if self._qimg is None:
            return None
        iw, ih = self._qimg.width(), self._qimg.height()
        if iw <= 0 or ih <= 0 or self.width() <= 0 or self.height() <= 0:
            return None
        s = min(self.width() / float(iw), self.height() / float(ih))
        w, h = iw * s, ih * s
        return QRectF((self.width() - w) / 2.0, (self.height() - h) / 2.0, w, h), s

    def _to_image(self, pos: QPointF) -> Optional[Tuple[float, float]]:
        t = self._target()
        if t is None:
            return None
        rect, s = t
        x = (pos.x() - rect.x()) / s
        y = (pos.y() - rect.y()) / s
        iw, ih = self._qimg.width(), self._qimg.height()
        return min(max(x, 0.0), float(iw)), min(max(y, 0.0), float(ih))

    @staticmethod
    def _norm(a: Tuple[float, float], b: Tuple[float, float]) -> Tuple[int, int, int, int]:
        x0, x1 = sorted((a[0], b[0]))
        y0, y1 = sorted((a[1], b[1]))
        return int(round(x0)), int(round(y0)), int(round(x1 - x0)), int(round(y1 - y0))

    # ---- vẽ --------------------------------------------------------------
    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(32, 32, 36))
        t = self._target()
        if t is None:
            p.setPen(QColor(150, 150, 160))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.placeholder)
            return
        rect, s = t
        p.drawImage(rect, self._qimg)
        for (x, y, w, h, color, label) in self.overlays:
            pen = QPen(QColor(color))
            pen.setWidth(2)
            p.setPen(pen)
            p.drawRect(QRectF(rect.x() + x * s, rect.y() + y * s, w * s, h * s))
            if label:
                p.drawText(QPointF(rect.x() + x * s + 2, rect.y() + y * s - 3), label)
        if self._sel is not None:
            x, y, w, h = self._sel
            pen = QPen(QColor("#fde047"))
            pen.setWidth(2)
            pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.drawRect(QRectF(rect.x() + x * s, rect.y() + y * s, w * s, h * s))

    # ---- chuột -----------------------------------------------------------
    def mousePressEvent(self, e) -> None:
        if not self.select_enabled or self._qimg is None or e.button() != Qt.MouseButton.LeftButton:
            return
        self._drag_start = self._to_image(e.position())
        self._sel = None
        self.update()

    def mouseMoveEvent(self, e) -> None:
        cur = self._to_image(e.position())
        if cur is not None:
            self.moved.emit(int(round(cur[0])), int(round(cur[1])))
        if self._drag_start is None:
            return
        if cur is not None:
            self._sel = self._norm(self._drag_start, cur)
            self.update()

    def mouseReleaseEvent(self, e) -> None:
        if self._drag_start is None:
            return
        cur = self._to_image(e.position())
        start = self._drag_start
        self._drag_start = None
        if cur is not None:
            r = self._norm(start, cur)
            if r[2] >= 4 and r[3] >= 4:
                self._sel = r
                self.selected.emit(*r)
            else:
                self._sel = None
                self.clicked.emit(int(round(cur[0])), int(round(cur[1])))
        self.update()
