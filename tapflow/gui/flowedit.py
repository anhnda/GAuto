"""Trình soạn flow: cây các bước (có nhánh wait_any / if / repeat) và bảng thuộc tính."""
from __future__ import annotations

import copy
from typing import Dict, List, Optional

import yaml

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDoubleSpinBox, QFormLayout,
                               QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMenu,
                               QMessageBox, QPlainTextEdit, QPushButton, QSpinBox, QSplitter, QToolButton,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from ..model import ScriptDoc
from ..script import Step

ADD_KINDS = [
    ("wait", "Chờ thấy state"),
    ("click", "Click"),
    ("wait_any", "Chờ một trong nhiều (rẽ nhánh)"),
    ("if", "Nếu thấy state (rẽ nhánh)"),
    ("wait_gone", "Chờ state biến mất"),
    ("sleep", "Nghỉ"),
    ("swipe", "Vuốt"),
    ("key", "Phím Android"),
    ("repeat", "Lặp nhóm bước"),
    ("again", "Thử lại (quay lại chờ)"),
    ("log", "Ghi chú vào log"),
    ("set", "Đặt biến"),
    ("for", "Vòng lặp for (với mỗi giá trị)"),
    ("break", "Thoát vòng for"),
    ("call", "Gọi hàm con"),
    ("stop", "Dừng và cảnh báo"),
]


def _cond_text(a: dict) -> str:
    parts = []
    if "state" in a:
        parts.append("thấy '%s'" % a["state"])
    if "var" in a:
        for op, sym in (("eq", "=="), ("ne", "!="), ("gt", ">"), ("lt", "<")):
            if op in a:
                parts.append("%s %s %s" % (a["var"], sym, a[op]))
        if "set" in a:
            parts.append("%s %s" % (a["var"], "có giá trị" if a["set"] else "rỗng"))
        if not any(k in a for k in ("eq", "ne", "gt", "lt", "set")):
            parts.append("%s đúng" % a["var"])
    if "not" in a:
        parts.append("không (%s)" % _cond_text(a["not"]))
    for k, w in (("all", " và "), ("any", " hoặc ")):
        if isinstance(a.get(k), list):
            parts.append("(" + w.join(_cond_text(x) for x in a[k]) + ")")
    return " và ".join(parts) or "?"


def _num(v) -> str:
    try:
        return "%g" % float(v)
    except (TypeError, ValueError):
        return str(v)


def describe(st: Step) -> str:
    a, k = st.args, st.kind
    t = a.get("timeout")
    tail = " (≤%ss)" % _num(t) if t is not None else ""
    if k == "sleep":
        return "Nghỉ %ss" % _num(a.get("seconds", 1))
    if k == "wait":
        return "Chờ thấy '%s'%s" % (a.get("state", "?"), tail)
    if k == "wait_gone":
        return "Chờ '%s' biến mất%s" % (a.get("state", "?"), tail)
    if k == "click":
        if "xy" in a:
            xy = a["xy"]
            if isinstance(xy, (list, tuple)) and len(xy) == 2:
                return "Click toạ độ (%s, %s)" % (xy[0], xy[1])
            return "Click toạ độ %s" % xy
        return "Click '%s'" % a.get("state", "?")
    if k == "swipe":
        f, to = a.get("from", [0, 0]), a.get("to", [0, 0])
        return "Vuốt (%s,%s) → (%s,%s)" % (f[0], f[1], to[0], to[1])
    if k == "key":
        return "Phím %s" % a.get("name", "")
    if k == "log":
        return "Ghi: %s" % a.get("message", "")
    if k == "wait_any":
        return "Chờ một trong %d trường hợp%s" % (len(st.cases), tail)
    if k == "if":
        return "Nếu %s" % _cond_text(a)
    if k == "repeat":
        return "Lặp %s lần" % a.get("count", 1)
    if k == "again":
        return "Thử lại (quay lại chờ)"
    if k == "set":
        return "Đặt " + ", ".join("%s = %s" % (n, v) for n, v in a.items())
    if k == "for":
        return "Với mỗi %s trong %s" % (a.get("var", "?"), a.get("in", "?"))
    if k == "break":
        return "Thoát vòng for"
    if k == "call":
        args = a.get("args") or {}
        return "Gọi %s(%s)" % (a.get("sub", "?"), ", ".join("%s=%s" % (n, v) for n, v in args.items()))
    if k == "stop":
        return "DỪNG và cảnh báo: %s" % a.get("message", "")
    return k


class FlowItem(QTreeWidgetItem):
    """kind: section | step | case | then | else.  lst: danh sách chứa các bước con."""

    def __init__(self, parent, kind: str, step: Optional[Step] = None, lst=None, name: str = ""):
        super().__init__(parent)
        self.kind = kind
        self.step = step
        self.lst = lst
        self.name = name


def _index_of(lst: List[Step], st: Step) -> int:
    for i, s in enumerate(lst):
        if s is st:
            return i
    return -1


class FlowEditor(QWidget):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.doc: Optional[ScriptDoc] = None
        self._items: List[FlowItem] = []                 # giữ tham chiếu Python tới các item
        self._step_item: Dict[int, FlowItem] = {}
        self._loc_item: Dict[str, FlowItem] = {}
        self._sec_flow: Optional[FlowItem] = None
        self._build_ui()

    # ---- giao diện -------------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(4, 4, 4, 4)

        self.toolbar = QWidget()
        tb = QHBoxLayout(self.toolbar)
        tb.setContentsMargins(0, 0, 0, 0)
        add_btn = QToolButton()
        add_btn.setText("+ Thêm bước")
        add_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(add_btn)
        for kind, label in ADD_KINDS:
            act = menu.addAction(label)
            act.triggered.connect(lambda checked=False, k=kind: self.add_step(k))
        add_btn.setMenu(menu)
        tb.addWidget(add_btn)
        for text, fn in (("+ Nhánh", self.add_case), ("Nhân đôi", self.duplicate_selected),
                         ("↑", lambda: self.move(-1)), ("↓", lambda: self.move(1)),
                         ("Xoá", self.delete_selected)):
            b = QPushButton(text)
            b.clicked.connect(lambda checked=False, f=fn: f())
            tb.addWidget(b)
        b = QPushButton("+ Hàm con")
        b.clicked.connect(lambda checked=False: self.add_sub())
        tb.addWidget(b)
        tb.addStretch(1)
        root.addWidget(self.toolbar)

        split = QSplitter(Qt.Orientation.Vertical)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.currentItemChanged.connect(self._on_current_changed)
        split.addWidget(self.tree)

        self.props_widget = QWidget()
        pv = QVBoxLayout(self.props_widget)
        pv.setContentsMargins(4, 4, 4, 4)
        self.form = QFormLayout()
        pv.addLayout(self.form)
        pv.addStretch(1)
        split.addWidget(self.props_widget)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        root.addWidget(split, 1)

    def set_editable(self, flag: bool) -> None:
        self.toolbar.setEnabled(flag)
        self.props_widget.setEnabled(flag)

    # ---- nạp / dựng cây --------------------------------------------------
    def set_doc(self, doc: Optional[ScriptDoc]) -> None:
        self.doc = doc
        self.rebuild()

    def refresh_states(self) -> None:
        """Gọi khi danh sách state đổi: dựng lại bảng thuộc tính (các ô chọn state)."""
        self._show_props(self.tree.currentItem())

    def rebuild(self, select: Optional[Step] = None) -> None:
        self.tree.blockSignals(True)
        self.tree.clear()
        self._items = []
        self._step_item = {}
        self._loc_item = {}
        self._sec_flow = None
        if self.doc is not None:
            self._make_section("Chuẩn bị (chạy 1 lần)", self.doc.setup)
            self._sec_flow = self._make_section("Chu kỳ chính (lặp lại)", self.doc.flow)
            for sname, body in self.doc.subs.items():
                self._make_section("Hàm con: %s" % sname, body, sub=sname)
        self.tree.expandAll()
        self.tree.blockSignals(False)
        target = self._step_item.get(id(select)) if select is not None else None
        if target is None:
            target = self._sec_flow
        if target is not None:
            self.tree.setCurrentItem(target)
        else:
            self._show_props(None)

    def _make_section(self, title: str, lst: List[Step], sub: str = "") -> FlowItem:
        it = FlowItem(self.tree, "section", lst=lst, name=sub)
        it.setText(0, title)
        f = it.font(0)
        f.setBold(True)
        it.setFont(0, f)
        self._items.append(it)
        self._add_steps(it, lst)
        return it

    def _add_steps(self, parent: FlowItem, steps: List[Step]) -> None:
        for st in steps:
            it = FlowItem(parent, "step", step=st)
            it.setText(0, describe(st))
            self._items.append(it)
            self._step_item[id(st)] = it
            if st.loc:
                self._loc_item[st.loc] = it
            if st.kind == "wait_any":
                for name, sub in st.cases.items():
                    c = FlowItem(it, "case", step=st, lst=sub, name=name)
                    c.setText(0, "▸ nếu thấy '%s'" % name)
                    self._items.append(c)
                    self._add_steps(c, sub)
            elif st.kind == "if":
                th = FlowItem(it, "then", step=st, lst=st.body)
                th.setText(0, "▸ thì")
                self._items.append(th)
                self._add_steps(th, st.body)
                el = FlowItem(it, "else", step=st, lst=st.orelse)
                el.setText(0, "▸ không thì")
                self._items.append(el)
                self._add_steps(el, st.orelse)
            elif st.kind in ("repeat", "for"):
                it.lst = st.body
                self._add_steps(it, st.body)

    def highlight(self, loc: str) -> None:
        it = self._loc_item.get(loc)
        if it is not None:
            self.tree.setCurrentItem(it)
            self.tree.scrollToItem(it)

    def _refresh_text(self, st: Step) -> None:
        it = self._step_item.get(id(st))
        if it is not None:
            it.setText(0, describe(st))

    def _set(self, st: Step, key: str, value) -> None:
        st.args[key] = value
        self._refresh_text(st)
        self.changed.emit()

    # ---- thao tác trên cây -----------------------------------------------
    def _on_current_changed(self, cur, prev) -> None:
        self._show_props(cur)

    def _insert_point(self, item):
        """(danh sách, vị trí) để chèn bước mới theo item đang chọn."""
        if item is None:
            return self.doc.flow, len(self.doc.flow)
        if item.kind in ("section", "case", "then", "else"):
            return item.lst, len(item.lst)
        st = item.step
        if st.kind in ("repeat", "for"):
            return st.body, len(st.body)
        parent = item.parent()
        lst = parent.lst
        return lst, _index_of(lst, st) + 1

    def _new_step(self, kind: str) -> Optional[Step]:
        names = list(self.doc.states.keys())
        first = names[0] if names else ""
        needs_state = kind in ("wait", "wait_gone", "wait_any", "if")
        if needs_state and not names:
            QMessageBox.information(self, "Chưa có state",
                                    "Hãy tạo state trước (tab State: chụp màn hình, kéo chọn vùng).")
            return None
        if kind == "sleep":
            return Step("sleep", {"seconds": 1.0})
        if kind in ("wait", "wait_gone"):
            return Step(kind, {"state": first})
        if kind == "click":
            return Step("click", {"state": first} if names else {"xy": [720, 1280]})
        if kind == "swipe":
            return Step("swipe", {"from": [720, 1800], "to": [720, 800], "ms": 300})
        if kind == "key":
            return Step("key", {"name": "BACK"})
        if kind == "log":
            return Step("log", {"message": ""})
        if kind == "wait_any":
            return Step("wait_any", {"timeout": 60}, cases={first: []})
        if kind == "if":
            return Step("if", {"state": first, "within": 0})
        if kind == "repeat":
            return Step("repeat", {"count": 2})
        if kind == "again":
            return Step("again", {})
        if kind == "set":
            return Step("set", {"x": 0})
        if kind == "for":
            return Step("for", {"var": "n", "in": [1, 2, 3, 4, 5]})
        if kind == "break":
            return Step("break", {})
        if kind == "stop":
            return Step("stop", {"message": "Có điều bất thường, dừng để kiểm tra"})
        if kind == "call":
            if not self.doc.subs:
                QMessageBox.information(self, "Chưa có hàm con", "Bấm '+ Hàm con' để tạo hàm trước.")
                return None
            return Step("call", {"sub": next(iter(self.doc.subs))})
        return None

    def add_sub(self) -> None:
        if self.doc is None:
            return
        name, ok = QInputDialog.getText(self, "Hàm con mới", "Tên hàm (chữ, số, gạch dưới):")
        name = (name or "").strip()
        if not ok or not name:
            return
        if not all(c.isalnum() or c == "_" for c in name) or name in self.doc.subs:
            QMessageBox.warning(self, "Tên không hợp lệ", "Chỉ dùng chữ/số/gạch dưới và chưa trùng tên.")
            return
        self.doc.subs[name] = []
        self.rebuild()
        self.changed.emit()

    def add_step(self, kind: str) -> None:
        if self.doc is None:
            return
        st = self._new_step(kind)
        if st is None:
            return
        lst, idx = self._insert_point(self.tree.currentItem())
        lst.insert(idx, st)
        self.rebuild(select=st)
        self.changed.emit()

    def delete_selected(self) -> None:
        it = self.tree.currentItem()
        if self.doc is None or it is None:
            return
        if it.kind == "step":
            lst = it.parent().lst
            i = _index_of(lst, it.step)
            if i >= 0:
                del lst[i]
        elif it.kind == "section" and it.name:
            refs = [st.loc for st in self._all_calls(it.name)]
            msg = "Xoá hàm con '%s'?" % it.name
            if refs:
                msg += "\nĐang được gọi ở: %s" % ", ".join(refs[:5])
            if QMessageBox.question(self, "Xoá hàm", msg) != QMessageBox.StandardButton.Yes:
                return
            self.doc.subs.pop(it.name, None)
        elif it.kind == "case":
            if len(it.step.cases) <= 1:
                QMessageBox.information(self, "Xoá nhánh", "Cần giữ ít nhất một nhánh. Hãy xoá cả bước nếu không cần.")
                return
            it.step.cases.pop(it.name, None)
        else:
            return
        self.rebuild()
        self.changed.emit()

    def _all_calls(self, sub: str) -> List[Step]:
        from ..model import iter_steps
        return [s for s in iter_steps(self.doc.all_steps())
                if s.kind == "call" and s.args.get("sub") == sub]

    def duplicate_selected(self) -> None:
        it = self.tree.currentItem()
        if self.doc is None or it is None or it.kind != "step":
            return
        lst = it.parent().lst
        i = _index_of(lst, it.step)
        if i < 0:
            return
        dup = copy.deepcopy(it.step)
        lst.insert(i + 1, dup)
        self.rebuild(select=dup)
        self.changed.emit()

    def move(self, delta: int) -> None:
        it = self.tree.currentItem()
        if self.doc is None or it is None:
            return
        if it.kind == "step":
            lst = it.parent().lst
            i = _index_of(lst, it.step)
            j = i + delta
            if i < 0 or not (0 <= j < len(lst)):
                return
            lst[i], lst[j] = lst[j], lst[i]
            self.rebuild(select=it.step)
            self.changed.emit()
        elif it.kind == "case":
            st = it.step
            names = list(st.cases.keys())
            i = names.index(it.name)
            j = i + delta
            if not (0 <= j < len(names)):
                return
            names[i], names[j] = names[j], names[i]
            st.cases = {n: st.cases[n] for n in names}
            self.rebuild(select=st)
            self.changed.emit()

    def add_case(self) -> None:
        it = self.tree.currentItem()
        if self.doc is None or it is None or it.kind not in ("step", "case"):
            return
        st = it.step
        if st.kind != "wait_any":
            QMessageBox.information(self, "Thêm nhánh", "Hãy chọn một bước 'Chờ một trong nhiều' trước.")
            return
        names = [n for n in self.doc.states if n not in st.cases]
        if not names:
            QMessageBox.information(self, "Thêm nhánh", "Mọi state đã có nhánh, hoặc chưa có state nào.")
            return
        name, ok = QInputDialog.getItem(self, "Thêm nhánh", "Nhánh khi thấy state:", names, 0, False)
        if not ok or not name:
            return
        st.cases[name] = []
        self.rebuild(select=st)
        self.changed.emit()

    # ---- bảng thuộc tính -------------------------------------------------
    def _clear_form(self) -> None:
        while self.form.rowCount() > 0:
            self.form.removeRow(0)

    def _hint(self, text: str) -> None:
        lab = QLabel(text)
        lab.setWordWrap(True)
        self.form.addRow(lab)

    def _show_props(self, item) -> None:
        self._clear_form()
        if self.doc is None or item is None:
            self._hint("Chọn một bước trong cây để chỉnh thuộc tính.")
            return
        if item.kind == "section":
            self._hint("Dùng '+ Thêm bước' để thêm bước vào đây. 'Chuẩn bị' chạy một lần trước vòng lặp; "
                       "'Chu kỳ chính' được lặp lại theo cấu hình ở tab Chạy.")
        elif item.kind == "case":
            self._props_case(item)
        elif item.kind in ("then", "else"):
            self._hint("Chọn '+ Thêm bước' khi đang chọn nhánh này để thêm bước vào đó.")
        else:
            self._props_step(item.step)

    def _props_case(self, item: FlowItem) -> None:
        st = item.step
        names = list(self.doc.states.keys())
        cb = QComboBox()
        cb.addItems(names)
        if item.name not in names:
            cb.addItem(item.name)
        cb.setCurrentText(item.name)

        def on(text: str) -> None:
            if not text or text == item.name or text in st.cases:
                return
            st.cases = {(text if n == item.name else n): v for n, v in st.cases.items()}
            item.name = text
            item.setText(0, "▸ nếu thấy '%s'" % text)
            self.changed.emit()

        cb.currentTextChanged.connect(on)
        self.form.addRow("Nhánh khi thấy state", cb)
        self._hint("Thứ tự các nhánh là thứ tự ưu tiên (dùng ↑ ↓). Chọn nhánh rồi '+ Thêm bước' để thêm bước vào nhánh.")

    # -- ô nhập chung
    def _f_state(self, st: Step, key: str = "state", label: str = "State") -> None:
        cb = QComboBox()
        names = list(self.doc.states.keys())
        cur = str(st.args.get(key, ""))
        cb.addItems(names)
        if cur and cur not in names:
            cb.addItem(cur)
        cb.setCurrentText(cur)
        cb.currentTextChanged.connect(lambda t, k=key: self._set(st, k, t))
        self.form.addRow(label, cb)

    def _f_text_raw(self, st: Step, key: str, label: str) -> None:
        """Giá trị là chuỗi (vd $biến): sửa bằng ô văn bản thay vì ô số."""
        le = QLineEdit(str(st.args.get(key, "")))
        le.textChanged.connect(lambda t, k=key: self._set(st, k, t))
        self.form.addRow(label, le)

    def _f_num(self, st: Step, key: str, label: str, lo: float, hi: float,
               decimals: int = 1, unset: bool = False, step: float = 0.5, default: float = 0) -> None:
        if isinstance(st.args.get(key), str):
            self._f_text_raw(st, key, label + " (biến)")
            return
        minv = lo - 1 if unset else lo
        if decimals == 0:
            sp = QSpinBox()
            sp.setRange(int(minv), int(hi))
        else:
            sp = QDoubleSpinBox()
            sp.setDecimals(decimals)
            sp.setSingleStep(step)
            sp.setRange(minv, hi)
        if unset:
            sp.setSpecialValueText("mặc định")
        cur = st.args.get(key)
        if cur is None:
            cur = sp.minimum() if unset else default
        sp.setValue(int(cur) if decimals == 0 else float(cur))

        def on_change(v, k=key) -> None:
            if unset and v <= sp.minimum():
                st.args.pop(k, None)
            else:
                st.args[k] = int(v) if decimals == 0 else round(float(v), decimals)
            self._refresh_text(st)
            self.changed.emit()

        sp.valueChanged.connect(on_change)
        self.form.addRow(label, sp)

    def _f_pair(self, st: Step, key: str, label: str, zero_unset: bool = False) -> None:
        cur = st.args.get(key) or [0, 0]
        if not (isinstance(cur, (list, tuple)) and len(cur) == 2
                and all(isinstance(v, (int, float)) for v in cur)):
            self._f_text_raw(st, key, label + " (biến)")
            return
        sx, sy = QSpinBox(), QSpinBox()
        for sp in (sx, sy):
            sp.setRange(-20000, 20000)
        sx.setValue(int(cur[0]))
        sy.setValue(int(cur[1]))

        def on(_v=None, k=key) -> None:
            pair = [sx.value(), sy.value()]
            if zero_unset and pair == [0, 0]:
                st.args.pop(k, None)
            else:
                st.args[k] = pair
            self._refresh_text(st)
            self.changed.emit()

        sx.valueChanged.connect(on)
        sy.valueChanged.connect(on)
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(QLabel("x"))
        h.addWidget(sx)
        h.addWidget(QLabel("y"))
        h.addWidget(sy)
        self.form.addRow(label, row)

    def _f_choice(self, st: Step, key: str, label: str, options) -> None:
        cb = QComboBox()
        for v, text in options:
            cb.addItem(text, v)
        cur = st.args.get(key)
        idx = 0
        for i, (v, _t) in enumerate(options):
            if v == cur:
                idx = i
        cb.setCurrentIndex(idx)

        def on(i: int, k=key) -> None:
            v = options[i][0]
            if v is None:
                st.args.pop(k, None)
            else:
                st.args[k] = v
            self.changed.emit()

        cb.currentIndexChanged.connect(on)
        self.form.addRow(label, cb)

    def _f_text(self, st: Step, key: str, label: str) -> None:
        le = QLineEdit(str(st.args.get(key, "")))
        le.textChanged.connect(lambda t, k=key: self._set(st, k, t))
        self.form.addRow(label, le)

    def _props_step(self, st: Step) -> None:
        k = st.kind
        on_to = [(None, "(mặc định)"), ("abort", "Dừng chạy"), ("continue", "Bỏ qua, chạy tiếp")]
        self._hint("<b>%s</b>" % describe(st))
        if k == "sleep":
            self._f_num(st, "seconds", "Giây", 0, 3600, default=1.0)
            self._f_num(st, "jitter", "Lệch ngẫu nhiên ± giây", 0, 60, unset=True)
        elif k in ("wait", "wait_gone"):
            self._f_state(st)
            self._f_num(st, "timeout", "Chờ tối đa (giây)", 1, 3600, decimals=0, unset=True)
            self._f_choice(st, "on_timeout", "Khi hết giờ", on_to)
            self._f_num(st, "confirm", "Số khung xác nhận", 1, 20, decimals=0, unset=True)
        elif k == "click":
            self._props_click(st, on_to)
        elif k == "swipe":
            self._f_pair(st, "from", "Từ")
            self._f_pair(st, "to", "Đến")
            self._f_num(st, "ms", "Thời gian vuốt (ms)", 50, 5000, decimals=0, default=300)
            self._f_num(st, "delay_after", "Nghỉ sau (giây)", 0, 60, unset=True)
        elif k == "key":
            self._f_text(st, "name", "Tên phím (BACK, HOME, ENTER...)")
        elif k == "log":
            self._f_text(st, "message", "Nội dung")
        elif k == "wait_any":
            self._f_num(st, "timeout", "Chờ tối đa (giây)", 1, 3600, decimals=0, unset=True)
            self._f_choice(st, "on_timeout", "Khi hết giờ", on_to)
            self._f_num(st, "max_again", "Số lần 'thử lại' tối đa", 0, 100, decimals=0, unset=True)
            self._hint("Các nhánh nằm trong cây. Dùng '+ Nhánh' để thêm, ↑ ↓ để đổi thứ tự ưu tiên.")
        elif k == "if":
            if set(st.args) <= {"state", "within"}:
                self._f_state(st)
                self._f_num(st, "within", "Chờ thêm tối đa (giây, 0 = kiểm tra một lần)", 0, 600, default=0)
            else:
                self._props_yaml(st, "Điều kiện",
                                 "Điều kiện nâng cao: state/within, var (eq, ne, gt, lt, set), not, all, any. "
                                 "Ví dụ: var: ten_bien, eq: 0  (tên biến KHÔNG có $).")
        elif k in ("set", "for", "call"):
            hints = {
                "set": "Mỗi dòng 'tên: giá trị'. Giá trị có thể là $biến khác. Biến dùng chung toàn kịch bản.",
                "for": "var: tên biến chạy; in: danh sách giá trị (hoặc $biến). Thêm bước vào vòng for: chọn nó rồi '+ Thêm bước'.",
                "call": "sub: tên hàm con; args: {tên: giá trị} (gán biến trước khi gọi).",
            }
            self._props_yaml(st, "Tham số", hints[k])
        elif k == "stop":
            self._f_text(st, "message", "Lời cảnh báo")
            self._hint("Ghi cảnh báo vào log, lưu ảnh màn hình lúc đó rồi dừng toàn bộ.")
        elif k == "break":
            self._hint("Thoát khỏi vòng for gần nhất.")
        elif k == "repeat":
            self._f_num(st, "count", "Số lần lặp", 1, 1000, decimals=0, default=2)
        elif k == "again":
            self._hint("Dùng bên trong một nhánh của 'Chờ một trong nhiều': quay lại chờ từ đầu.")

    def _props_yaml(self, st: Step, title: str, hint: str = "") -> None:
        if hint:
            self._hint(hint)
        ed = QPlainTextEdit()
        ed.setMinimumHeight(130)
        ed.setPlainText(yaml.safe_dump(st.args, allow_unicode=True, sort_keys=False,
                                       default_flow_style=None, width=100).rstrip())
        self.form.addRow(title, ed)
        btn = QPushButton("Áp dụng")

        def apply() -> None:
            try:
                d = yaml.safe_load(ed.toPlainText())
            except yaml.YAMLError as e:
                QMessageBox.warning(self, "YAML lỗi", str(e))
                return
            if not isinstance(d, dict) or not d:
                QMessageBox.warning(self, "Sai định dạng", "Cần là mapping 'khoá: giá trị'.")
                return
            if st.kind == "call" and "sub" not in d:
                QMessageBox.warning(self, "Thiếu 'sub'", "call cần khoá 'sub: tên_hàm'.")
                return
            if st.kind == "for" and ("var" not in d or "in" not in d):
                QMessageBox.warning(self, "Thiếu khoá", "for cần 'var' và 'in'.")
                return
            st.args.clear()
            st.args.update(d)
            self._refresh_text(st)
            self.changed.emit()

        btn.clicked.connect(lambda checked=False: apply())
        self.form.addRow(btn)

    def _props_click(self, st: Step, on_to) -> None:
        if "xy" in st.args and not isinstance(st.args["xy"], list):
            self._props_yaml(st, "Tham số",
                             "Toạ độ lấy từ biến, vd xy: \"$tabs[$n]\" (danh sách đánh số từ 1) hoặc \"$filters[$f]\".")
            return
        by_xy = "xy" in st.args
        mode = QComboBox()
        mode.addItems(["Theo state (tìm hình)", "Toạ độ cố định"])
        mode.setCurrentIndex(1 if by_xy else 0)

        def on_mode(i: int) -> None:
            if i == 1:
                st.args.pop("state", None)
                st.args.pop("offset", None)
                st.args.setdefault("xy", [720, 1280])
            else:
                st.args.pop("xy", None)
                st.args["state"] = next(iter(self.doc.states), "")
            self._refresh_text(st)
            self.changed.emit()
            QTimer.singleShot(0, lambda: self._show_props(self.tree.currentItem()))

        mode.currentIndexChanged.connect(on_mode)
        self.form.addRow("Kiểu", mode)
        if by_xy:
            self._f_pair(st, "xy", "Toạ độ (pixel Android)")
        else:
            self._f_state(st)
            self._f_pair(st, "offset", "Lệch so với tâm", zero_unset=True)
            self._f_num(st, "timeout", "Chờ thấy tối đa (giây)", 1, 600, decimals=0, unset=True)
            self._f_choice(st, "on_timeout", "Khi không thấy", on_to)
        self._f_num(st, "jitter_px", "Lệch ngẫu nhiên ± px", 0, 100, decimals=0, unset=True)
        self._f_num(st, "delay_after", "Nghỉ sau click (giây)", 0, 60, unset=True)
