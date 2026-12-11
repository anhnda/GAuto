"""Tab Biến: sửa `vars` (hằng số dùng trong kịch bản, vd toạ độ các tab) dạng YAML."""
from __future__ import annotations

from typing import Optional

import yaml
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QLabel, QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget)

from ..model import ScriptDoc


class VarsPanel(QWidget):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.doc: Optional[ScriptDoc] = None
        v = QVBoxLayout(self)
        lab = QLabel(
            "Hằng số dùng trong kịch bản, viết dạng YAML. Dùng bằng $tên, hoặc $tên[$i] cho phần tử thứ i "
            "(danh sách đánh số từ 1; mapping theo khoá). Ví dụ:\n\n"
            "tabs: [[476, 1650], [605, 1650], [733, 1650], [862, 1650], [991, 1650]]\n"
            "filters: {star: [190, 2410], heart: [280, 2410], spade: [700, 2410]}\n\n"
            "Lấy toạ độ: rê chuột trên ảnh bên phải để xem, bấm vào điểm để sao chép '[x, y]'.")
        lab.setWordWrap(True)
        v.addWidget(lab)
        self.ed = QPlainTextEdit()
        v.addWidget(self.ed, 1)
        b = QPushButton("Áp dụng")
        b.clicked.connect(self.apply)
        v.addWidget(b)

    def set_doc(self, doc: Optional[ScriptDoc]) -> None:
        self.doc = doc
        text = ""
        if doc is not None and doc.vars:
            text = yaml.safe_dump(doc.vars, allow_unicode=True, sort_keys=False,
                                  default_flow_style=None, width=100)
        self.ed.setPlainText(text.rstrip())

    def apply(self) -> None:
        if self.doc is None:
            return
        try:
            d = yaml.safe_load(self.ed.toPlainText()) or {}
        except yaml.YAMLError as e:
            QMessageBox.warning(self, "YAML lỗi", str(e))
            return
        if not isinstance(d, dict):
            QMessageBox.warning(self, "Sai định dạng", "Cần là mapping 'tên: giá trị'.")
            return
        self.doc.vars = d
        self.changed.emit()
