"""Điểm vào của giao diện."""
from __future__ import annotations

import sys
from typing import List, Optional


def main(argv: Optional[List[str]] = None) -> int:
    from PySide6.QtWidgets import QApplication

    from .mainwindow import MainWindow

    argv = list(sys.argv[1:] if argv is None else argv)
    app = QApplication(["tapflow"])
    app.setApplicationName("tapflow")
    app.setOrganizationName("tapflow")
    win = MainWindow(argv[0] if argv else None)
    win.resize(1280, 820)
    win.show()
    return app.exec()
