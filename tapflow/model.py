"""Mô hình dữ liệu chỉnh sửa được cho GUI: đọc kịch bản YAML thành đối tượng và ghi ngược lại."""
from __future__ import annotations

import os
from typing import Any, Dict, Iterator, List, Optional, Tuple

import yaml

from .script import Step, parse_steps


# --------------------------------------------------------------------------
# Step -> dict (ngược của script._parse_step)
# --------------------------------------------------------------------------
def step_to_dict(st: Step) -> Dict[str, Any]:
    k, a = st.kind, st.args
    if k == "sleep":
        if set(a) <= {"seconds"} and isinstance(a.get("seconds", 1.0), (int, float)):
            return {"sleep": float(a.get("seconds", 1.0))}
        return {"sleep": dict(a)}
    if k in ("wait", "wait_gone"):
        if set(a) == {"state"}:
            return {k: a["state"]}
        return {k: dict(a)}
    if k == "click":
        if set(a) == {"state"}:
            return {"click": a["state"]}
        xy = a.get("xy")
        if set(a) == {"xy"} and isinstance(xy, (list, tuple)) and len(xy) == 2 \
                and all(isinstance(v, (int, float)) for v in xy):
            return {"click": [int(xy[0]), int(xy[1])]}
        return {"click": dict(a)}
    if k == "key":
        return {"key": a.get("name", "")}
    if k == "log":
        return {"log": a.get("message", "")}
    if k == "wait_any":
        d = dict(a)
        d["cases"] = {n: steps_to_list(s) for n, s in st.cases.items()}
        return {"wait_any": d}
    if k == "if":
        d = dict(a)
        d["then"] = steps_to_list(st.body)
        if st.orelse:
            d["else"] = steps_to_list(st.orelse)
        return {"if": d}
    if k == "repeat":
        cnt = a.get("count", 1)
        return {"repeat": {"count": int(cnt) if isinstance(cnt, (int, float)) else cnt,
                           "steps": steps_to_list(st.body)}}
    if k == "again":
        return {"again": True}
    if k == "set":
        return {"set": dict(a)}
    if k == "for":
        return {"for": {"var": a.get("var", "n"), "in": a.get("in", []), "do": steps_to_list(st.body)}}
    if k == "break":
        return {"break": True}
    if k == "call":
        if set(a) == {"sub"}:
            return {"call": a["sub"]}
        return {"call": dict(a)}
    if k == "stop":
        return {"stop": a.get("message", "")}
    return {k: dict(a)}          # swipe và các loại khác


def steps_to_list(steps: List[Step]) -> List[Dict[str, Any]]:
    return [step_to_dict(s) for s in steps]


def iter_steps(steps: List[Step]) -> Iterator[Step]:
    for st in steps:
        yield st
        for c in st.cases.values():
            for x in iter_steps(c):
                yield x
        for x in iter_steps(st.body):
            yield x
        for x in iter_steps(st.orelse):
            yield x


# --------------------------------------------------------------------------
# Kịch bản
# --------------------------------------------------------------------------
class ScriptDoc:
    TOP_KEYS = ("name", "templates_dir", "ref_size", "device", "capture", "defaults")

    def __init__(self, path: str, raw: Optional[Dict[str, Any]] = None):
        self.path = path
        raw = dict(raw or {})
        self.setup: List[Step] = parse_steps(raw.pop("setup", None), "setup")
        self.vars: Dict[str, Any] = dict(raw.pop("vars", None) or {})
        self.subs: Dict[str, List[Step]] = {
            str(n): parse_steps(s, "subs.%s" % n) for n, s in (raw.pop("subs", None) or {}).items()}
        self.flow: List[Step] = parse_steps(raw.pop("flow", None), "flow")
        states = raw.pop("states", None) or {}
        self.states: Dict[str, Dict[str, Any]] = {}
        for name, spec in states.items():
            if isinstance(spec, str):
                spec = {"template": spec}
            self.states[str(name)] = dict(spec)
        self.loop: Dict[str, Any] = dict(raw.pop("loop", None) or {"count": 1})
        self.raw: Dict[str, Any] = raw      # các khoá còn lại: name, templates_dir, ref_size, ...

    # ---- tạo / nạp / ghi -------------------------------------------------
    @classmethod
    def load(cls, path: str) -> "ScriptDoc":
        with open(path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
        if not isinstance(raw, dict):
            raise ValueError("File không phải một kịch bản YAML (cần là mapping): %s" % path)
        return cls(path, raw)

    @classmethod
    def new(cls, path: str, name: str) -> "ScriptDoc":
        return cls(path, {
            "name": name,
            "templates_dir": "templates",
            "capture": {"method": "auto", "poll_interval": 0.4, "scale": 0.5},
            "defaults": {"threshold": 0.85, "timeout": 30, "on_timeout": "abort",
                         "click_delay": 0.6, "jitter_px": 6},
        })

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {}
        for k in self.TOP_KEYS:
            if k in self.raw:
                d[k] = self.raw[k]
        if self.vars:
            d["vars"] = self.vars
        d["states"] = self.states
        if self.subs:
            d["subs"] = {n: steps_to_list(s) for n, s in self.subs.items()}
        if self.setup:
            d["setup"] = steps_to_list(self.setup)
        d["flow"] = steps_to_list(self.flow)
        d["loop"] = self.loop
        for k, v in self.raw.items():
            if k not in d:
                d[k] = v
        return d

    def save(self, path: Optional[str] = None) -> None:
        path = path or self.path
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            yaml.safe_dump(self.to_dict(), f, allow_unicode=True, sort_keys=False,
                           default_flow_style=None, width=110)
        self.path = path

    # ---- tiện ích --------------------------------------------------------
    def templates_dir(self) -> str:
        base = os.path.dirname(os.path.abspath(self.path))
        return os.path.join(base, str(self.raw.get("templates_dir", "templates")))

    def ref_size(self) -> Optional[Tuple[int, int]]:
        r = self.raw.get("ref_size")
        if isinstance(r, (list, tuple)) and len(r) == 2:
            return int(r[0]), int(r[1])
        return None

    def all_steps(self) -> List[Step]:
        out = list(self.setup) + list(self.flow)
        for body in self.subs.values():
            out += body
        return out

    def references(self, state: str) -> List[str]:
        """Vị trí (loc) các bước đang dùng state này; tính cả khi tên state nằm trong tham số
        (vd call args, if.any) hoặc trong `vars`."""
        def has(v: Any) -> bool:
            if isinstance(v, str):
                return v == state
            if isinstance(v, (list, tuple)):
                return any(has(x) for x in v)
            if isinstance(v, dict):
                return any(has(x) for x in v.values())
            return False

        out = []
        for st in iter_steps(self.all_steps()):
            if has(st.args) or state in st.cases:
                out.append(st.loc or st.kind)
        if has(self.vars):
            out.append("vars")
        return out
