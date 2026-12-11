"""Đọc và kiểm tra kịch bản YAML."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Tuple

import cv2
import yaml

from .vision import StateSpec


class ScriptError(ValueError):
    pass


DEFAULTS: Dict[str, Any] = {
    "threshold": 0.85,     # ngưỡng khớp mặc định cho state
    "timeout": 30.0,       # giây, cho wait / wait_any
    "on_timeout": "abort", # abort | continue
    "click_delay": 0.6,    # nghỉ sau mỗi cú click
    "jitter_px": 6,        # lệch ngẫu nhiên toạ độ click (±px)
    "confirm_gone": 2,     # số frame liên tiếp không thấy mới coi là đã biến mất
}


@dataclass
class Step:
    kind: str
    args: Dict[str, Any]
    cases: Dict[str, List["Step"]] = field(default_factory=dict)   # wait_any
    body: List["Step"] = field(default_factory=list)               # repeat, if-then
    orelse: List["Step"] = field(default_factory=list)             # if-else
    loc: str = ""                                                  # vị trí trong file, vd flow[2].cases.s02[0]


@dataclass
class Script:
    name: str
    path: str
    serial: Optional[str]
    ref_size: Optional[Tuple[int, int]]
    capture_method: str
    poll_interval: float
    match_scale: float
    defaults: Dict[str, Any]
    states: Dict[str, StateSpec]
    flow: List[Step]
    loop: Dict[str, Any]
    setup: List[Step] = field(default_factory=list)   # chạy đúng một lần trước vòng lặp
    subs: Dict[str, List[Step]] = field(default_factory=dict)   # hàm con, gọi bằng `call`
    vars: Dict[str, Any] = field(default_factory=dict)          # hằng/biến khởi tạo


# --------------------------------------------------------------------------
# Phân tích các bước
# --------------------------------------------------------------------------
def parse_steps(raw: Any, where: str = "flow") -> List[Step]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ScriptError("%s: cần là danh sách bước" % where)
    out: List[Step] = []
    for i, item in enumerate(raw):
        loc = "%s[%d]" % (where, i)
        if not isinstance(item, dict) or len(item) != 1:
            raise ScriptError("%s: mỗi bước là một mapping đúng 1 khoá (vd: `- click: lineup`)" % loc)
        (kind, val), = item.items()
        step = _parse_step(str(kind), val, loc)
        step.loc = loc
        out.append(step)
    return out


def _parse_step(kind: str, val: Any, loc: str) -> Step:
    if kind == "sleep":
        if isinstance(val, (int, float)):
            return Step("sleep", {"seconds": float(val)})
        if isinstance(val, dict):
            return Step("sleep", dict(val))
        raise ScriptError("%s: sleep cần số giây hoặc mapping" % loc)

    if kind in ("wait", "wait_gone"):
        if isinstance(val, str):
            args = {"state": val}
        elif isinstance(val, dict) and "state" in val:
            args = dict(val)
        else:
            raise ScriptError("%s: %s cần tên state (vd `%s: lineup`)" % (loc, kind, kind))
        return Step(kind, args)

    if kind in ("click", "tap"):
        if isinstance(val, str):
            args = {"state": val}
        elif isinstance(val, (list, tuple)) and len(val) == 2:
            args = {"xy": list(val)}
        elif isinstance(val, dict):
            args = dict(val)
        else:
            raise ScriptError("%s: click cần tên state, [x, y] hoặc mapping" % loc)
        if "state" not in args and "xy" not in args:
            raise ScriptError("%s: click cần 'state' hoặc 'xy'" % loc)
        return Step("click", args)

    if kind == "swipe":
        if not isinstance(val, dict) or "from" not in val or "to" not in val:
            raise ScriptError("%s: swipe cần {from: [x,y], to: [x,y], ms: 300}" % loc)
        return Step("swipe", dict(val))

    if kind == "key":
        if isinstance(val, (str, int)):
            return Step("key", {"name": str(val)})
        raise ScriptError("%s: key cần tên phím (vd `key: BACK`)" % loc)

    if kind == "log":
        return Step("log", {"message": str(val)})

    if kind == "wait_any":
        if not isinstance(val, dict) or not isinstance(val.get("cases"), dict) or not val["cases"]:
            raise ScriptError("%s: wait_any cần 'cases' (mapping state -> danh sách bước)" % loc)
        args = {k: v for k, v in val.items() if k != "cases"}
        cases = {
            str(n): parse_steps(s, "%s.cases.%s" % (loc, n)) for n, s in val["cases"].items()
        }
        return Step("wait_any", args, cases=cases)

    if kind == "if":
        if not isinstance(val, dict) or not any(k in val for k in COND_KEYS):
            raise ScriptError("%s: if cần điều kiện (state / var / not / all / any) và then: [...], else: [...]" % loc)
        args = {k: v for k, v in val.items() if k not in ("then", "else")}
        return Step(
            "if", args,
            body=parse_steps(val.get("then"), loc + ".then"),
            orelse=parse_steps(val.get("else"), loc + ".else"),
        )

    if kind == "repeat":
        if not isinstance(val, dict) or "count" not in val:
            raise ScriptError("%s: repeat cần {count: N, steps: [...]}" % loc)
        args = {"count": int(val["count"])}
        return Step("repeat", args, body=parse_steps(val.get("steps"), loc + ".steps"))

    if kind == "again":
        return Step("again", {})

    if kind == "set":
        if not isinstance(val, dict) or not val:
            raise ScriptError("%s: set cần mapping, vd `set: {n: 1}`" % loc)
        return Step("set", dict(val))

    if kind == "for":
        if not isinstance(val, dict) or "var" not in val or "in" not in val or "do" not in val:
            raise ScriptError("%s: for cần {var: n, in: [1,2,3], do: [...]}" % loc)
        if not isinstance(val["in"], (list, str)):
            raise ScriptError("%s: for.in phải là danh sách hoặc $biến" % loc)
        return Step("for", {"var": str(val["var"]), "in": val["in"]},
                    body=parse_steps(val.get("do"), loc + ".do"))

    if kind == "break":
        return Step("break", {})

    if kind == "call":
        if isinstance(val, str):
            return Step("call", {"sub": val})
        if isinstance(val, dict) and "sub" in val:
            return Step("call", dict(val))
        raise ScriptError("%s: call cần tên hàm (vd `call: ten_ham`) hoặc {sub: ..., args: {...}}" % loc)

    if kind == "stop":
        return Step("stop", {"message": str(val) if val is not None else ""})

    raise ScriptError(
        "%s: bước không hỗ trợ '%s' (có: sleep, wait, wait_gone, click, swipe, key, log, "
        "wait_any, if, repeat, again, set, for, break, call, stop)" % (loc, kind)
    )


COND_KEYS = ("state", "var", "not", "all", "any")


def _cond_states(cond: Any) -> List[str]:
    """Các tên state nằm trong một điều kiện (kể cả lồng not/all/any)."""
    out: List[str] = []
    if isinstance(cond, dict):
        s = cond.get("state")
        if isinstance(s, str):
            out.append(s)
        if "not" in cond:
            out += _cond_states(cond["not"])
        for k in ("all", "any"):
            if isinstance(cond.get(k), list):
                for c in cond[k]:
                    out += _cond_states(c)
    return out


def _walk(steps: List[Step]) -> Iterator[Step]:
    for st in steps:
        yield st
        for c in st.cases.values():
            for x in _walk(c):
                yield x
        for x in _walk(st.body):
            yield x
        for x in _walk(st.orelse):
            yield x


def _validate(flow: List[Step], states: Dict[str, StateSpec],
              subs: Optional[Dict[str, List[Step]]] = None) -> None:
    subs = subs or {}
    unknown = set()
    for st in _walk(flow):
        if st.kind == "set":
            names = []
        elif st.kind == "if":
            names = _cond_states(st.args)
        else:
            names = [st.args["state"]] if isinstance(st.args.get("state"), str) else []
        for s in names:
            if "$" not in s and s not in states:     # tên có $ là động, kiểm tra lúc chạy
                unknown.add(str(s))
        for n in st.cases:
            if "$" not in n and n not in states:
                unknown.add(n)
        if st.kind == "call":
            sn = st.args.get("sub")
            if isinstance(sn, str) and "$" not in sn and sn not in subs:
                raise ScriptError("call: hàm con '%s' chưa được định nghĩa trong `subs`" % sn)
        ot = st.args.get("on_timeout")
        if ot is not None and ot not in ("abort", "continue"):
            raise ScriptError("on_timeout chỉ nhận 'abort' hoặc 'continue', gặp '%s'" % ot)
    if unknown:
        raise ScriptError(
            "Kịch bản dùng state chưa khai báo: %s. Đã khai báo: %s"
            % (", ".join(sorted(unknown)), ", ".join(states) or "(không có)")
        )


# --------------------------------------------------------------------------
# Nạp file
# --------------------------------------------------------------------------
def load_script(path: str) -> Script:
    with open(path, "r", encoding="utf-8") as f:
        doc = yaml.safe_load(f) or {}
    if not isinstance(doc, dict):
        raise ScriptError("File kịch bản phải là một mapping YAML")

    base = os.path.dirname(os.path.abspath(path))
    tdir = os.path.join(base, str(doc.get("templates_dir", "templates")))

    defaults = dict(DEFAULTS)
    defaults.update(doc.get("defaults") or {})

    ref = doc.get("ref_size")
    ref_size = None
    if ref is not None:
        if not (isinstance(ref, (list, tuple)) and len(ref) == 2):
            raise ScriptError("ref_size phải là [rộng, cao], vd [1440, 2560]")
        ref_size = (int(ref[0]), int(ref[1]))

    states: Dict[str, StateSpec] = {}
    for name, spec in (doc.get("states") or {}).items():
        if isinstance(spec, str):
            spec = {"template": spec}
        if not isinstance(spec, dict) or "template" not in spec:
            raise ScriptError("state '%s' cần 'template: file.png'" % name)
        img_path = os.path.join(tdir, str(spec["template"]))
        img = cv2.imread(img_path, cv2.IMREAD_COLOR)
        if img is None:
            raise ScriptError("Không đọc được template '%s' (state '%s')" % (img_path, name))
        roi = spec.get("roi")
        if roi is not None:
            if not (isinstance(roi, (list, tuple)) and len(roi) == 4):
                raise ScriptError("roi của '%s' phải là [x, y, w, h]" % name)
            roi = tuple(int(v) for v in roi)
        extra = []
        for vf in spec.get("variants") or []:
            vp = os.path.join(tdir, str(vf))
            vimg = cv2.imread(vp, cv2.IMREAD_COLOR)
            if vimg is None:
                raise ScriptError("Không đọc được mẫu bổ sung '%s' (state '%s')" % (vp, name))
            extra.append(vimg)
        states[str(name)] = StateSpec(
            name=str(name),
            template=img,
            threshold=float(spec.get("threshold", defaults["threshold"])),
            roi=roi,
            extra=extra,
        )

    flow = parse_steps(doc.get("flow"), "flow")
    if not flow:
        raise ScriptError("Kịch bản chưa có bước nào trong 'flow'")
    setup = parse_steps(doc.get("setup"), "setup")
    raw_subs = doc.get("subs") or {}
    if not isinstance(raw_subs, dict):
        raise ScriptError("`subs` phải là mapping tên_hàm -> danh sách bước")
    subs = {str(n): parse_steps(s, "subs.%s" % n) for n, s in raw_subs.items()}
    all_steps = list(setup) + list(flow)
    for body in subs.values():
        all_steps += body
    _validate(all_steps, states, subs)
    vars_ = doc.get("vars") or {}
    if not isinstance(vars_, dict):
        raise ScriptError("`vars` phải là mapping")

    dev = doc.get("device") or {}
    cap = doc.get("capture") or {}
    method = str(cap.get("method", "auto"))
    if method not in ("auto", "raw", "png"):
        raise ScriptError("capture.method chỉ nhận auto | raw | png")

    return Script(
        name=str(doc.get("name") or os.path.splitext(os.path.basename(path))[0]),
        path=os.path.abspath(path),
        serial=dev.get("serial"),
        ref_size=ref_size,
        capture_method=method,
        poll_interval=float(cap.get("poll_interval", 0.4)),
        match_scale=float(cap.get("scale", 0.5)),
        defaults=defaults,
        states=states,
        flow=flow,
        loop=dict(doc.get("loop") or {"count": 1}),
        setup=setup,
        subs=subs,
        vars=dict(vars_),
    )
