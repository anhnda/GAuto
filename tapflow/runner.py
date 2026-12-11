"""Thực thi kịch bản: chờ trạng thái, rẽ nhánh, click theo hình, lặp."""
from __future__ import annotations

import dataclasses
import datetime
import os
import random
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import cv2

from .adb import AdbError, Device
from .script import Script, Step
from .vision import Match, Matcher


class StepFailed(RuntimeError):
    pass


class _Again(StepFailed):
    """Báo cho wait_any gần nhất quay lại chờ từ đầu (bước `again`)."""


class _Break(Exception):
    """Bước `break`: thoát vòng `for` gần nhất."""


_FULL_VAR = re.compile(r"^\$(\w+)(?:\[([^\]]+)\])?$")     # $x hoặc $x[$i]
_ANY_VAR = re.compile(r"\$(\w+)|\$\{(\w+)\}")              # $x hoặc ${x} nằm trong chuỗi
MAX_CALL_DEPTH = 20


class RunStopped(Exception):
    """Người dùng yêu cầu dừng (nút Dừng trong GUI)."""


class Runner:
    def __init__(self, script: Script, device: Device, dry_run: bool = False,
                 verbose: bool = False, runs_dir: str = "runs",
                 log_cb: Optional[Callable[[str], None]] = None,
                 frame_cb: Optional[Callable[[object], None]] = None,
                 step_cb: Optional[Callable[[str], None]] = None):
        self.s = script
        self.dev = device
        self.dry = dry_run
        self.verbose = verbose
        self.d = script.defaults
        self.matcher = Matcher(script.ref_size, script.match_scale)
        self.runs_dir = runs_dir
        self._log_cb = log_cb
        self._frame_cb = frame_cb
        self._step_cb = step_cb
        self._stop_evt = threading.Event()
        self._run_dir: Optional[str] = None
        self._logf = None
        self._last_frame = None
        self._t_cap = 0.0
        self.vars: Dict[str, Any] = dict(getattr(script, "vars", {}) or {})
        self._depth = 0
        # state -> (thời điểm, Match) của lần khớp gần nhất; xoá sau mỗi thao tác
        self._seen: Dict[str, Tuple[float, Match]] = {}

    # ---- dừng ------------------------------------------------------------
    def stop(self) -> None:
        """Yêu cầu dừng; gọi được từ luồng khác."""
        self._stop_evt.set()

    def _check_stop(self) -> None:
        if self._stop_evt.is_set():
            raise RunStopped()

    def _sleep(self, t: float) -> None:
        end = time.monotonic() + max(0.0, t)
        while True:
            self._check_stop()
            rem = end - time.monotonic()
            if rem <= 0:
                return
            time.sleep(min(0.1, rem))

    # ---- log -------------------------------------------------------------
    def log(self, msg: str) -> None:
        line = "[%s] %s" % (datetime.datetime.now().strftime("%H:%M:%S"), msg)
        if self._log_cb:
            self._log_cb(line)
        else:
            print(line, flush=True)
        if self._logf:
            self._logf.write(line + "\n")
            self._logf.flush()

    def _open_run_dir(self) -> None:
        ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        self._run_dir = os.path.join(self.runs_dir, "%s-%s" % (self.s.name, ts))
        os.makedirs(self._run_dir, exist_ok=True)
        self._logf = open(os.path.join(self._run_dir, "run.log"), "a", encoding="utf-8")

    def _save_fail(self, what: str) -> None:
        if self._run_dir and self._last_frame is not None:
            p = os.path.join(self._run_dir, "fail-%s.png" % datetime.datetime.now().strftime("%H%M%S"))
            cv2.imwrite(p, self._last_frame)
            self.log("  đã lưu ảnh lúc lỗi: %s" % p)

    # ---- biến ------------------------------------------------------------
    def _lookup(self, name: str) -> Any:
        if name not in self.vars:
            raise StepFailed("Biến chưa có giá trị: $%s" % name)
        return self.vars[name]

    def _index(self, container: Any, idx: Any) -> Any:
        if isinstance(container, (list, tuple)):
            try:
                i = int(idx)
            except (TypeError, ValueError):
                raise StepFailed("Chỉ số '%s' không phải số (danh sách đánh số từ 1)" % idx)
            if not 1 <= i <= len(container):
                raise StepFailed("Chỉ số %d ngoài phạm vi 1..%d" % (i, len(container)))
            return container[i - 1]
        if isinstance(container, dict):
            for k in (idx, str(idx)):
                if k in container:
                    return container[k]
            try:
                if int(idx) in container:
                    return container[int(idx)]
            except (TypeError, ValueError):
                pass
            raise StepFailed("Không có khoá '%s' (có: %s)" % (idx, ", ".join(map(str, container))))
        raise StepFailed("Không thể lấy phần tử [%s] từ giá trị %r" % (idx, container))

    def _resolve(self, v: Any) -> Any:
        """Thay $biến trong giá trị: '$x' -> giá trị gốc (giữ kiểu), '$x[$i]' -> phần tử thứ i (từ 1)."""
        if isinstance(v, str):
            m = _FULL_VAR.match(v)
            if m:
                val = self._lookup(m.group(1))
                if m.group(2) is not None:
                    raw = m.group(2).strip()
                    idx: Any = self._resolve(raw) if raw.startswith("$") else raw
                    val = self._index(val, idx)
                return val
            if "$" in v:
                return _ANY_VAR.sub(lambda mm: str(self._lookup(mm.group(1) or mm.group(2))), v)
            return v
        if isinstance(v, list):
            return [self._resolve(x) for x in v]
        if isinstance(v, dict):
            return {k: self._resolve(x) for k, x in v.items()}
        return v

    # ---- quan sát --------------------------------------------------------
    def observe(self):
        self._check_stop()
        gap = self.s.poll_interval - (time.monotonic() - self._t_cap)
        if gap > 0:
            self._sleep(gap)
        self._t_cap = time.monotonic()
        self._last_frame = self.dev.capture()
        if self._frame_cb:
            self._frame_cb(self._last_frame)
        return self._last_frame

    def _match(self, frame, name: str) -> Match:
        if name not in self.s.states:
            raise StepFailed("State không tồn tại: '%s'" % name)
        m = self.matcher.find(frame, self.s.states[name])
        if m.found:
            self._seen[name] = (time.monotonic(), m)
        return m

    def _timeout(self, args: dict) -> float:
        t = float(args.get("timeout", self.d["timeout"]))
        return min(t, 2.0) if self.dry else t

    def _on_timeout(self, args: dict, what: str) -> bool:
        policy = args.get("on_timeout", self.d["on_timeout"])
        if self.dry:
            policy = "continue"
        if policy == "abort":
            self._save_fail(what)
            raise StepFailed("Hết thời gian: %s" % what)
        self.log("  hết thời gian: %s → bỏ qua, chạy tiếp" % what)
        return False

    def _wait_state(self, state: str, gone: bool, timeout: float, confirm: int = 1) -> Optional[Match]:
        deadline = time.monotonic() + timeout
        streak = 0
        while True:
            frame = self.observe()
            m = self._match(frame, state)
            if self.verbose:
                self.log("    %s: %.3f%s" % (state, m.score, " ✔" if m.found else ""))
            ok = (not m.found) if gone else m.found
            streak = streak + 1 if ok else 0
            if streak >= confirm:
                return m
            if time.monotonic() >= deadline:
                return None

    # ---- thao tác --------------------------------------------------------
    def _clamp(self, x: int, y: int) -> Tuple[int, int]:
        if self._last_frame is not None:
            h, w = self._last_frame.shape[:2]
            x = min(max(int(x), 0), w - 1)
            y = min(max(int(y), 0), h - 1)
        return int(x), int(y)

    def _tap(self, x: int, y: int, label: str) -> None:
        x, y = self._clamp(x, y)
        if self.dry:
            self.log("  [dry-run] tap (%d,%d) %s" % (x, y, label))
        else:
            self.log("  tap (%d,%d) %s" % (x, y, label))
            self.dev.tap(x, y)
        self._seen.clear()

    # ---- các bước --------------------------------------------------------
    def run_steps(self, steps: List[Step]) -> None:
        for st in steps:
            self._check_stop()
            if self._step_cb:
                self._step_cb(st.loc)
            if "$" in str(st.args):
                st = dataclasses.replace(st, args=self._resolve(st.args))
            getattr(self, "_do_" + st.kind)(st)

    def _do_sleep(self, st: Step) -> None:
        sec = float(st.args.get("seconds", 1.0))
        jit = float(st.args.get("jitter", 0.0))
        t = max(0.0, sec + random.uniform(-jit, jit))
        if self.dry:
            t = min(t, 0.5)
        self.log("nghỉ %.1fs" % t)
        self._sleep(t)

    def _do_log(self, st: Step) -> None:
        self.log(st.args["message"])

    def _do_wait(self, st: Step) -> None:
        a = st.args
        state = a["state"]
        to = self._timeout(a)
        self.log("chờ '%s' (≤%.0fs)" % (state, to))
        m = self._wait_state(state, False, to, int(a.get("confirm", 1)))
        if m:
            self.log("  thấy '%s' (điểm %.2f)" % (state, m.score))
        else:
            self._on_timeout(a, "chờ '%s'" % state)

    def _do_wait_gone(self, st: Step) -> None:
        a = st.args
        state = a["state"]
        to = self._timeout(a)
        confirm = int(a.get("confirm", self.d["confirm_gone"]))
        self.log("chờ '%s' biến mất (≤%.0fs)" % (state, to))
        m = self._wait_state(state, True, to, confirm)
        if m:
            self.log("  '%s' đã biến mất" % state)
        else:
            self._on_timeout(a, "chờ '%s' biến mất" % state)

    def _do_click(self, st: Step) -> None:
        a = st.args
        jit = int(a.get("jitter_px", self.d["jitter_px"]))
        delay = float(a.get("delay_after", self.d["click_delay"]))
        box = None
        if "xy" in a:
            x, y = int(a["xy"][0]), int(a["xy"][1])
            label = "(toạ độ cố định)"
        else:
            state = a["state"]
            cached = self._seen.get(state)
            m: Optional[Match]
            if cached and time.monotonic() - cached[0] <= 1.0:
                m = cached[1]
            else:
                to = float(a.get("timeout", 3.0))
                if self.dry:
                    to = min(to, 2.0)
                m = self._wait_state(state, False, to)
            if m is None:
                self._on_timeout(a, "click '%s': không thấy" % state)
                return
            x, y = m.center
            box = m.box
            off = a.get("offset", [0, 0])
            x += int(off[0])
            y += int(off[1])
            label = "'%s' (điểm %.2f)" % (state, m.score)
        if box:
            jx = min(jit, int(box[2] * 0.3))
            jy = min(jit, int(box[3] * 0.3))
        else:
            jx = jy = jit
        x += random.randint(-jx, jx)
        y += random.randint(-jy, jy)
        self._tap(x, y, label)
        self._sleep(0.2 if self.dry else delay)

    def _do_swipe(self, st: Step) -> None:
        a = st.args
        (x1, y1), (x2, y2) = a["from"], a["to"]
        ms = int(a.get("ms", 300))
        if self.dry:
            self.log("  [dry-run] swipe (%s,%s)->(%s,%s)" % (x1, y1, x2, y2))
        else:
            self.log("  swipe (%s,%s)->(%s,%s) %dms" % (x1, y1, x2, y2, ms))
            self.dev.swipe(x1, y1, x2, y2, ms)
        self._seen.clear()
        self._sleep(0.2 if self.dry else float(a.get("delay_after", self.d["click_delay"])))

    def _do_key(self, st: Step) -> None:
        name = st.args["name"]
        if self.dry:
            self.log("  [dry-run] key %s" % name)
        else:
            self.log("  key %s" % name)
            self.dev.key(name)
        self._seen.clear()
        self._sleep(0.2 if self.dry else float(st.args.get("delay_after", self.d["click_delay"])))

    def _do_wait_any(self, st: Step) -> None:
        a = st.args
        max_again = int(a.get("max_again", 5))
        tries = 0
        while True:
            try:
                self._wait_any_once(st)
                return
            except _Again:
                tries += 1
                if tries > max_again:
                    self._on_timeout(a, "đã thử lại quá %d lần" % max_again)
                    return
                self.log("  thử lại lần %d/%d" % (tries, max_again))

    def _wait_any_once(self, st: Step) -> None:
        a = st.args
        names = list(st.cases.keys())
        to = self._timeout(a)
        self.log("chờ một trong [%s] (≤%.0fs)" % (", ".join(names), to))
        deadline = time.monotonic() + to
        while True:
            frame = self.observe()
            hit: Optional[Tuple[str, Match]] = None
            for n in names:          # thứ tự trong YAML = thứ tự ưu tiên
                m = self._match(frame, n)
                if self.verbose:
                    self.log("    %s: %.3f%s" % (n, m.score, " ✔" if m.found else ""))
                if m.found:
                    hit = (n, m)
                    break
            if hit:
                self.log("  → '%s' (điểm %.2f)" % (hit[0], hit[1].score))
                self.run_steps(st.cases[hit[0]])
                return
            if time.monotonic() >= deadline:
                self._on_timeout(a, "chờ một trong [%s]" % ", ".join(names))
                return

    def _state_present(self, state: str, within: float) -> bool:
        if state not in self.s.states:
            raise StepFailed("State không tồn tại: '%s'" % state)
        within = min(within, 2.0) if self.dry else within
        if within > 0:
            return self._wait_state(state, False, within) is not None
        frame = self.observe()
        return self._match(frame, state).found

    def _eval_cond(self, c: Any) -> bool:
        """Điều kiện: state(+within) / var(+eq,ne,gt,lt,set) / not / all / any; nhiều khoá = VÀ."""
        if not isinstance(c, dict):
            raise StepFailed("Điều kiện không hợp lệ: %r" % (c,))
        res: List[bool] = []
        if "state" in c:
            res.append(self._state_present(str(c["state"]), float(c.get("within", 0.0))))
        if "var" in c:
            name = c["var"]
            if not isinstance(name, str) or name not in self.vars:
                raise StepFailed("Điều kiện dùng biến chưa có giá trị: %r (viết tên không có $)" % (name,))
            val = self.vars[name]
            if "eq" in c:
                res.append(val == c["eq"])
            if "ne" in c:
                res.append(val != c["ne"])
            if "gt" in c:
                res.append(val > c["gt"])
            if "lt" in c:
                res.append(val < c["lt"])
            if "set" in c:
                res.append(bool(val) == bool(c["set"]))
            if not any(k in c for k in ("eq", "ne", "gt", "lt", "set")):
                res.append(bool(val))
        if "not" in c:
            res.append(not self._eval_cond(c["not"]))
        if "all" in c:
            res.append(all(self._eval_cond(x) for x in c["all"]))
        if "any" in c:
            res.append(any(self._eval_cond(x) for x in c["any"]))
        if not res:
            raise StepFailed("Điều kiện trống: %r" % (c,))
        return all(res)

    def _do_if(self, st: Step) -> None:
        ok = self._eval_cond(st.args)
        text = ", ".join("%s=%s" % (k, v) for k, v in st.args.items() if k != "within")
        self.log("nếu %s → %s" % (text, "đúng" if ok else "sai"))
        self.run_steps(st.body if ok else st.orelse)

    def _do_set(self, st: Step) -> None:
        for k, v in st.args.items():
            self.vars[str(k)] = v
            if self.verbose:
                self.log("  $%s = %r" % (k, v))

    def _do_for(self, st: Step) -> None:
        var, items = st.args["var"], st.args["in"]
        if not isinstance(items, (list, tuple)):
            raise StepFailed("for.in phải là danh sách, nhận được %r" % (items,))
        for it in list(items):
            self.vars[var] = it
            if self.verbose:
                self.log("  for $%s = %r" % (var, it))
            try:
                self.run_steps(st.body)
            except _Break:
                break

    def _do_break(self, st: Step) -> None:
        raise _Break()

    def _do_call(self, st: Step) -> None:
        name = st.args["sub"]
        body = self.s.subs.get(str(name))
        if body is None:
            raise StepFailed("Không có hàm con '%s'" % name)
        if self._depth >= MAX_CALL_DEPTH:
            raise StepFailed("Gọi hàm lồng quá %d tầng (đệ quy vô hạn?)" % MAX_CALL_DEPTH)
        args = st.args.get("args") or {}
        if not isinstance(args, dict):
            raise StepFailed("call.args phải là mapping")
        self.vars.update(args)
        self.log("gọi %s(%s)" % (name, ", ".join("%s=%s" % (k, v) for k, v in args.items())))
        self._depth += 1
        try:
            self.run_steps(body)
        except _Break:
            raise StepFailed("`break` nằm trong hàm '%s' nhưng ngoài vòng for" % name)
        finally:
            self._depth -= 1

    def _do_stop(self, st: Step) -> None:
        msg = st.args.get("message") or "(không có lời nhắn)"
        self.log("CẢNH BÁO: %s" % msg)
        try:
            self._last_frame = self.dev.capture()
        except Exception:
            pass
        self._save_fail(msg)
        raise StepFailed("Dừng theo kịch bản: %s" % msg)

    def _do_repeat(self, st: Step) -> None:
        n = int(st.args["count"])
        for i in range(n):
            self.log("lặp con %d/%d" % (i + 1, n))
            self.run_steps(st.body)

    def _do_again(self, st: Step) -> None:
        raise _Again("'again' chỉ dùng được bên trong cases của wait_any")

    # ---- vòng lặp chính --------------------------------------------------
    def run(self, loops: Optional[int] = None, minutes: Optional[float] = None,
            forever: bool = False) -> bool:
        loop = dict(self.s.loop)
        if loops is not None:
            loop["count"] = loops
        if minutes is not None:
            loop["minutes"] = minutes
        if forever:
            loop["forever"] = True
            loop.pop("count", None)
        count = loop.get("count")
        mins = loop.get("minutes")
        if loop.get("forever"):
            count = None
        elif count is None and mins is None:
            count = 1

        self.vars = dict(getattr(self.s, "vars", {}) or {})
        self._depth = 0
        self._open_run_dir()
        self.log("Chạy '%s' trên %s%s. Nhấn Dừng (hoặc Ctrl+C) để dừng." % (
            self.s.name, self.dev.serial, " [DRY-RUN]" if self.dry else ""))
        for n, sp in self.s.states.items():
            if sp.roi:
                th, tw = sp.template.shape[:2]
                if sp.roi[2] < tw or sp.roi[3] < th:
                    self.log("CẢNH BÁO: state '%s' có ROI %dx%d nhỏ hơn template %dx%d → sẽ không bao giờ khớp. "
                             "Hãy mở rộng ROI." % (n, sp.roi[2], sp.roi[3], tw, th))
        t0 = time.monotonic()
        i = 0
        ok = True
        try:
            if self.s.setup:
                self.log("=== Chuẩn bị (chạy một lần) ===")
                self.run_steps(self.s.setup)
            while True:
                self._check_stop()
                if count is not None and i >= count:
                    break
                if mins is not None and time.monotonic() - t0 >= float(mins) * 60:
                    self.log("Đã hết %.1f phút." % float(mins))
                    break
                i += 1
                self.log("=== Lượt %s ===" % ("%d/%d" % (i, count) if count is not None else i))
                t1 = time.monotonic()
                self.run_steps(self.s.flow)
                self.log("Xong lượt %d sau %.1fs" % (i, time.monotonic() - t1))
        except RunStopped:
            self.log("Đã dừng theo yêu cầu.")
            ok = False
        except _Break:
            self.log("DỪNG: `break` nằm ngoài vòng for")
            ok = False
        except StepFailed as e:
            self.log("DỪNG: %s" % e)
            ok = False
        except AdbError as e:
            self.log("DỪNG vì lỗi adb: %s" % e)
            ok = False
        except KeyboardInterrupt:
            self.log("Đã dừng bằng Ctrl+C.")
            ok = False
        finally:
            self.log("Tổng: %d lượt, %.1f phút." % (i, (time.monotonic() - t0) / 60.0))
            if self._logf:
                self._logf.close()
                self._logf = None
        return ok
