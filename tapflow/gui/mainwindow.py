"""Cửa sổ chính: danh sách kịch bản, tab Chạy / Soạn flow / State, khung xem màn hình."""
from __future__ import annotations

import os
from typing import List, Optional

import yaml
from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QHBoxLayout,
                               QInputDialog, QLabel, QListWidget, QMainWindow, QMessageBox,
                               QPlainTextEdit, QPushButton, QSpinBox, QSplitter, QTabWidget,
                               QVBoxLayout, QWidget)

from ..adb import list_serials
from ..model import ScriptDoc
from .flowedit import FlowEditor
from .imageview import ImageView
from .recordpanel import RecordPanel
from .statespanel import StatesPanel
from .varspanel import VarsPanel
from .workers import CaptureWorker, RunWorker

SKIP_DIRS = {"runs", "templates", ".git", "__pycache__", "node_modules"}


def scan_scripts(root: str, max_depth: int = 4) -> List[str]:
    """Tìm các file yaml có khoá `flow:` ở cấp ngoài cùng."""
    out: List[str] = []
    root = os.path.abspath(root)
    base_depth = root.rstrip(os.sep).count(os.sep)
    for dirpath, dirnames, filenames in os.walk(root):
        depth = dirpath.rstrip(os.sep).count(os.sep) - base_depth
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        if depth >= max_depth:
            dirnames[:] = []
        for fn in filenames:
            if not fn.lower().endswith((".yaml", ".yml")):
                continue
            p = os.path.join(dirpath, fn)
            try:
                with open(p, "r", encoding="utf-8") as f:
                    d = yaml.safe_load(f)
            except Exception:
                continue
            if isinstance(d, dict) and "flow" in d:
                out.append(p)
    out.sort()
    return out


class MainWindow(QMainWindow):
    def __init__(self, folder: Optional[str] = None):
        super().__init__()
        self.setWindowTitle("tapflow")
        self.settings = QSettings("tapflow", "tapflow")
        self.root: Optional[str] = None
        self.paths: List[str] = []
        self.doc: Optional[ScriptDoc] = None
        self.dirty = False
        self.frame = None                    # ảnh chụp đầy đủ (BGR)
        self.cap_worker: Optional[CaptureWorker] = None
        self.run_worker: Optional[RunWorker] = None
        self.recording = False
        self._build_ui()

        start = folder or self.settings.value("folder", "") or os.getcwd()
        self.set_root(str(start))
        self.refresh_devices()

    # ---- giao diện -------------------------------------------------------
    def _build_ui(self) -> None:
        split = QSplitter(Qt.Orientation.Horizontal)
        self.split = split
        self.setCentralWidget(split)

        # trái: danh sách kịch bản
        left = QWidget()
        lv = QVBoxLayout(left)
        self.lbl_root = QLabel("")
        self.lbl_root.setWordWrap(True)
        lv.addWidget(self.lbl_root)
        row = QHBoxLayout()
        b = QPushButton("Mở thư mục…")
        b.clicked.connect(self.choose_folder)
        row.addWidget(b)
        b = QPushButton("Script mới…")
        b.clicked.connect(self.new_script)
        row.addWidget(b)
        lv.addLayout(row)
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._on_list_row)
        lv.addWidget(self.list, 1)
        self.btn_save = QPushButton("Lưu")
        self.btn_save.clicked.connect(self.save)
        lv.addWidget(self.btn_save)
        lv.addWidget(QLabel("Thiết bị:"))
        drow = QHBoxLayout()
        self.cb_dev = QComboBox()
        drow.addWidget(self.cb_dev, 1)
        b = QPushButton("↻")
        b.setFixedWidth(32)
        b.clicked.connect(self.refresh_devices)
        drow.addWidget(b)
        lv.addLayout(drow)
        split.addWidget(left)

        # giữa: các tab
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_run_tab(), "Chạy")
        self.flow = FlowEditor()
        self.flow.changed.connect(self._mark_dirty)
        self.tabs.addTab(self.flow, "Soạn flow")
        self.states = StatesPanel(lambda: self.frame, lambda: self.view.selection())
        self.states.changed.connect(self._on_states_changed)
        self.states.capture_requested.connect(self.capture)
        self.states.overlays_changed.connect(lambda ov: self.view.set_overlays(ov))
        self.tabs.addTab(self.states, "State")
        self.vars_panel = VarsPanel()
        self.vars_panel.changed.connect(self._mark_dirty)
        self.tabs.addTab(self.vars_panel, "Biến")
        self.rec = RecordPanel(lambda: self.root, lambda: self._serial())
        self.rec.image.connect(lambda img: self.view.set_image(img))
        self.rec.overlays_changed.connect(lambda ov: self.view.set_overlays(ov))
        self.rec.busy_changed.connect(self._on_rec_busy)
        self.rec.script_ready.connect(self._on_script_ready)
        self.tabs.addTab(self.rec, "Ghi")
        self.tabs.currentChanged.connect(self._on_tab)
        split.addWidget(self.tabs)

        # phải: ảnh màn hình
        right = QWidget()
        self.right = right
        rv = QVBoxLayout(right)
        top = QHBoxLayout()
        self.btn_cap = QPushButton("Chụp màn hình")
        self.btn_cap.clicked.connect(self.capture)
        top.addWidget(self.btn_cap)
        self.lbl_cap = QLabel("")
        top.addWidget(self.lbl_cap, 1)
        rv.addLayout(top)
        self.view = ImageView()
        self.view.moved.connect(self._on_view_moved)
        self.view.clicked.connect(self._on_view_clicked)
        rv.addWidget(self.view, 1)
        split.addWidget(right)

        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setStretchFactor(2, 1)
        split.setSizes([220, 520, 420])
        self._update_enabled()
        self._apply_preview_visibility()

    def _build_run_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        row = QHBoxLayout()
        self.cb_mode = QComboBox()
        self.cb_mode.addItems(["Số lượt", "Số phút", "Chạy mãi"])
        self.cb_mode.currentIndexChanged.connect(self._on_mode)
        row.addWidget(self.cb_mode)
        self.sp_loops = QSpinBox()
        self.sp_loops.setRange(1, 100000)
        self.sp_loops.setValue(1)
        row.addWidget(self.sp_loops)
        self.sp_minutes = QDoubleSpinBox()
        self.sp_minutes.setRange(0.5, 100000)
        self.sp_minutes.setValue(30)
        self.sp_minutes.setSuffix(" phút")
        row.addWidget(self.sp_minutes)
        row.addStretch(1)
        v.addLayout(row)

        row = QHBoxLayout()
        self.chk_dry = QCheckBox("Chạy thử (không bấm thật)")
        self.chk_verbose = QCheckBox("Hiện điểm khớp")
        self.chk_preview = QCheckBox("Hiện ảnh màn hình")
        self.chk_preview.setToolTip("Tắt để ẩn khung ảnh bên phải khi chạy (đỡ tốn CPU)")
        self.chk_preview.setChecked(self.settings.value("show_preview", "1") != "0")
        self.chk_preview.toggled.connect(self._on_preview_toggled)
        row.addWidget(self.chk_dry)
        row.addWidget(self.chk_verbose)
        row.addWidget(self.chk_preview)
        row.addStretch(1)
        v.addLayout(row)

        row = QHBoxLayout()
        self.btn_run = QPushButton("▶ Chạy")
        self.btn_run.clicked.connect(self.start_run)
        self.btn_stop = QPushButton("■ Dừng")
        self.btn_stop.clicked.connect(self.stop_run)
        self.btn_stop.setEnabled(False)
        row.addWidget(self.btn_run)
        row.addWidget(self.btn_stop)
        row.addStretch(1)
        v.addLayout(row)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(5000)
        v.addWidget(self.log, 1)
        self._on_mode()
        return w

    def _on_preview_toggled(self, on: bool) -> None:
        self.settings.setValue("show_preview", "1" if on else "0")
        if self.run_worker is not None:
            self.run_worker.emit_frames = on
        self._apply_preview_visibility()

    def _apply_preview_visibility(self) -> None:
        """Tab Chạy: theo ô tick. Tab State/Ghi/Soạn flow luôn hiện vì cần ảnh để làm việc."""
        on_run_tab = self.tabs.currentIndex() == 0
        self.right.setVisible(self.chk_preview.isChecked() or not on_run_tab)

    def _on_mode(self) -> None:
        m = self.cb_mode.currentIndex()
        self.sp_loops.setVisible(m == 0)
        self.sp_minutes.setVisible(m == 1)

    def _update_enabled(self) -> None:
        running = self.run_worker is not None
        has = self.doc is not None
        self.btn_run.setEnabled(has and not running and not self.recording)
        self.btn_cap.setEnabled(not running and not self.recording and self.cap_worker is None)
        self.btn_stop.setEnabled(running)
        self.btn_save.setEnabled(has and not running)
        self.list.setEnabled(not running)
        self.flow.set_editable(has and not running)
        self.states.setEnabled(has and not running)
        self.vars_panel.setEnabled(has and not running)
        self.view.select_enabled = not running

    # ---- thư mục / danh sách --------------------------------------------
    def set_root(self, folder: str, select: Optional[str] = None) -> None:
        folder = os.path.abspath(folder)
        if not os.path.isdir(folder):
            folder = os.getcwd()
        self.root = folder
        self.settings.setValue("folder", folder)
        self.lbl_root.setText("Thư mục: %s" % folder)
        self.paths = scan_scripts(folder)
        self.list.blockSignals(True)
        self.list.clear()
        for p in self.paths:
            self.list.addItem(os.path.relpath(p, folder))
        self.list.blockSignals(False)
        if select in self.paths:
            self.list.setCurrentRow(self.paths.index(select))
            self._open(select)
        elif self.paths:
            self.list.setCurrentRow(0)
            self._open(self.paths[0])
        else:
            self._close_doc()

    def choose_folder(self) -> None:
        if not self._confirm_discard():
            return
        d = QFileDialog.getExistingDirectory(self, "Chọn thư mục chứa kịch bản", self.root or "")
        if d:
            self.set_root(d)

    def new_script(self) -> None:
        if not self._confirm_discard() or self.root is None:
            return
        name, ok = QInputDialog.getText(self, "Script mới", "Tên (chữ, số, gạch dưới):")
        name = (name or "").strip()
        if not ok or not name:
            return
        if not all(c.isalnum() or c in "_-" for c in name):
            QMessageBox.warning(self, "Tên không hợp lệ", "Chỉ dùng chữ, số, '_' hoặc '-'.")
            return
        path = os.path.join(self.root, name, "script.yaml")
        if os.path.exists(path):
            QMessageBox.warning(self, "Đã tồn tại", "Đã có kịch bản này.")
            return
        doc = ScriptDoc.new(path, name)
        doc.save()
        self.set_root(self.root, select=os.path.abspath(path))

    def _on_list_row(self, row: int) -> None:
        if row < 0 or row >= len(self.paths):
            return
        path = self.paths[row]
        if self.doc is not None and os.path.abspath(self.doc.path) == path:
            return
        if not self._confirm_discard():
            self.list.blockSignals(True)
            cur = self._current_index()
            if cur >= 0:
                self.list.setCurrentRow(cur)
            self.list.blockSignals(False)
            return
        self._open(path)

    def _current_index(self) -> int:
        if self.doc is None:
            return -1
        p = os.path.abspath(self.doc.path)
        return self.paths.index(p) if p in self.paths else -1

    # ---- mở / lưu --------------------------------------------------------
    def _open(self, path: str) -> None:
        try:
            doc = ScriptDoc.load(path)
        except Exception as e:
            QMessageBox.critical(self, "Không mở được", str(e))
            self._close_doc()
            return
        self.doc = doc
        self.dirty = False
        self.flow.set_doc(doc)
        self.states.set_doc(doc)
        self.vars_panel.set_doc(doc)
        self._sync_loop_ui()
        self._update_title()
        self._update_enabled()

    def _close_doc(self) -> None:
        self.doc = None
        self.dirty = False
        self.flow.set_doc(None)
        self.states.set_doc(None)
        self.vars_panel.set_doc(None)
        self._update_title()
        self._update_enabled()

    def _sync_loop_ui(self) -> None:
        loop = self.doc.loop if self.doc else {}
        if loop.get("forever"):
            self.cb_mode.setCurrentIndex(2)
        elif loop.get("minutes") is not None:
            self.cb_mode.setCurrentIndex(1)
            self.sp_minutes.setValue(float(loop["minutes"]))
        else:
            self.cb_mode.setCurrentIndex(0)
            self.sp_loops.setValue(int(loop.get("count", 1)))

    def _store_loop_ui(self) -> None:
        if self.doc is None:
            return
        m = self.cb_mode.currentIndex()
        if m == 0:
            self.doc.loop = {"count": self.sp_loops.value()}
        elif m == 1:
            self.doc.loop = {"minutes": self.sp_minutes.value()}
        else:
            self.doc.loop = {"forever": True}

    def save(self) -> bool:
        if self.doc is None:
            return True
        self.vars_panel.apply()
        self._store_loop_ui()
        try:
            self.doc.save()
            path = self.doc.path
            self.doc = ScriptDoc.load(path)      # nạp lại để vị trí (loc) khớp file
        except Exception as e:
            QMessageBox.critical(self, "Không lưu được", str(e))
            return False
        self.dirty = False
        self.flow.set_doc(self.doc)
        self.states.set_doc(self.doc)
        self.vars_panel.set_doc(self.doc)
        self._update_title()
        return True

    def _mark_dirty(self) -> None:
        self.dirty = True
        self._update_title()

    def _on_states_changed(self) -> None:
        self._mark_dirty()
        self.flow.refresh_states()

    def _update_title(self) -> None:
        name = os.path.basename(os.path.dirname(self.doc.path)) if self.doc else ""
        self.setWindowTitle("tapflow — %s%s" % (name, " *" if self.dirty else ""))

    def _confirm_discard(self) -> bool:
        if not self.dirty or self.doc is None:
            return True
        r = QMessageBox.question(self, "Chưa lưu", "Kịch bản có thay đổi chưa lưu. Lưu lại?",
                                 QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard
                                 | QMessageBox.StandardButton.Cancel)
        if r == QMessageBox.StandardButton.Save:
            return self.save()
        return r == QMessageBox.StandardButton.Discard

    # ---- thiết bị / chụp -------------------------------------------------
    def refresh_devices(self) -> None:
        self.cb_dev.clear()
        self.cb_dev.addItem("(tự chọn)", None)
        try:
            for s in list_serials():
                self.cb_dev.addItem(s, s)
        except Exception:
            pass

    def _serial(self) -> Optional[str]:
        return self.cb_dev.currentData()

    def _on_view_moved(self, x: int, y: int) -> None:
        sz = self.view.image_size()
        self.lbl_cap.setText("%dx%d   (%d, %d)" % (sz[0], sz[1], x, y) if sz else "")

    def _on_view_clicked(self, x: int, y: int) -> None:
        QApplication.clipboard().setText("[%d, %d]" % (x, y))
        self.lbl_cap.setText("Đã sao chép [%d, %d]" % (x, y))

    def _on_rec_busy(self, busy: bool) -> None:
        self.recording = busy
        self._update_enabled()

    def _on_script_ready(self, path: str) -> None:
        if not self._confirm_discard():
            return
        self.set_root(self.root, select=path)
        self.tabs.setCurrentWidget(self.flow)

    def capture(self) -> None:
        if self.run_worker is not None or self.cap_worker is not None or self.recording:
            return
        self.btn_cap.setEnabled(False)
        self.lbl_cap.setText("Đang chụp…")
        w = CaptureWorker(self._serial(), self)
        w.done.connect(self._on_captured)
        w.failed.connect(self._on_capture_failed)
        w.finished.connect(self._on_capture_finished)
        self.cap_worker = w
        w.start()

    def _on_captured(self, img) -> None:
        self.frame = img
        self.view.clear_selection()
        self.view.set_overlays([])
        self.view.set_image(img)
        h, w = img.shape[:2]
        self.lbl_cap.setText("%dx%d" % (w, h))

    def _on_capture_failed(self, msg: str) -> None:
        self.lbl_cap.setText("")
        QMessageBox.warning(self, "Không chụp được", msg)

    def _on_capture_finished(self) -> None:
        self.btn_cap.setEnabled(True)
        self.cap_worker = None

    def _on_tab(self, idx: int) -> None:
        self._apply_preview_visibility()
        if self.tabs.widget(idx) not in (self.states, self.rec):
            self.view.set_overlays([])

    # ---- chạy ------------------------------------------------------------
    def start_run(self) -> None:
        if self.doc is None or self.run_worker is not None or self.recording:
            return
        if self.cap_worker is not None:
            QMessageBox.information(self, "Đang chụp", "Đợi chụp xong rồi chạy.")
            return
        if not self.flow_has_steps():
            QMessageBox.information(self, "Flow trống", "Chu kỳ chính chưa có bước nào.")
            return
        if not self.save():                       # luôn lưu trước khi chạy
            return
        m = self.cb_mode.currentIndex()
        loops = self.sp_loops.value() if m == 0 else None
        minutes = self.sp_minutes.value() if m == 1 else None
        forever = m == 2
        runs_dir = os.path.join(os.path.dirname(os.path.abspath(self.doc.path)), "runs")
        w = RunWorker(self.doc.path, self._serial(), loops, minutes, forever,
                      self.chk_dry.isChecked(), self.chk_verbose.isChecked(), runs_dir, self)
        w.emit_frames = self.chk_preview.isChecked()
        w.log.connect(self._on_log)
        w.frame.connect(self._on_run_frame)
        w.step.connect(self._on_run_step)
        w.finished_run.connect(self._on_run_done)
        self.run_worker = w
        self.log.clear()
        self.view.set_overlays([])
        self.view.clear_selection()
        self._update_enabled()
        self.tabs.setCurrentIndex(0)
        w.start()

    def flow_has_steps(self) -> bool:
        return bool(self.doc and self.doc.flow)

    def stop_run(self) -> None:
        if self.run_worker is not None:
            self.btn_stop.setEnabled(False)
            self.run_worker.stop()

    def _on_log(self, line: str) -> None:
        self.log.appendPlainText(line)

    def _on_run_frame(self, img) -> None:
        self.view.set_image(img)

    def _on_run_step(self, loc: str) -> None:
        self.flow.highlight(loc)

    def _on_run_done(self, ok: bool) -> None:
        w = self.run_worker
        self.run_worker = None
        if w is not None:
            w.wait()
            w.deleteLater()
        self.view.set_image(self.frame)           # trả lại ảnh chụp thủ công (nếu có)
        self._update_enabled()
        self.log.appendPlainText("— Kết thúc (%s) —" % ("xong" if ok else "dừng/lỗi"))

    def closeEvent(self, event) -> None:
        if self.run_worker is not None:
            r = QMessageBox.question(self, "Đang chạy", "Đang chạy kịch bản. Dừng và thoát?")
            if r != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.run_worker.stop()
            self.run_worker.wait(15000)
        if self.recording:
            self.rec.stop_and_wait()
        if self.cap_worker is not None:
            self.cap_worker.wait(5000)
        if not self._confirm_discard():
            event.ignore()
            return
        event.accept()
