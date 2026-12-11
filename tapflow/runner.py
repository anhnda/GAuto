"""Thực thi kịch bản: chờ trạng thái, rẽ nhánh, click theo hình, lặp."""
from __future__ import annotations

import datetime
import os
import random
import time
from typing import Dict, List, Optional, Tuple

import cv2

from .adb import AdbError, Device
from .script import Script, Step
from .vision import Match, Matcher


class StepFailed(RuntimeError):
    pass


class _Again(StepFailed):
    """Báo cho wait_any gần nhất quay lại chờ từ đầu (bước `again`)."""


class Runner:
    def __init__(self, script: Script, device: Device, dry_run: bool = False,
                 verbose: bool = False, runs_dir: str = "runs"):
        self.s = script
        self.dev = device
        self.dry = dry_run
        self.verbose = verbose
        self.d = script.defaults
        self.matcher = Matcher(script.ref_size, script.match_scale)
        self.runs_dir = runs_dir
        self._run_dir: Optional[str] = None
        self._logf = None
        self._last_frame = None
        self._t_cap = 0.0
        # state -> (thời điểm, Match) của lần khớp gần nhất; xoá sau mỗi thao tác
        self._seen: Dict[str, Tuple[float, Match]] = {}

    # ---- log -------------------------------------------------------------
    def log(self, msg: str) -> None:
        line = "[%s] %s" % (datetime.datetime.now().strftime("%H:%M:%S"), msg)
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

    # ---- quan sát --------------------------------------------------------
    def observe(self):
        gap = self.s.poll_interval - (time.monotonic() - self._t_cap)
        if gap > 0:
            time.sleep(gap)
        self._t_cap = time.monotonic()
        self._last_frame = self.dev.capture()
        return self._last_frame

    def _match(self, frame, name: str) -> Match:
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
            getattr(self, "_do_" + st.kind)(st)

    def _do_sleep(self, st: Step) -> None:
        sec = float(st.args.get("seconds", 1.0))
        jit = float(st.args.get("jitter", 0.0))
        t = max(0.0, sec + random.uniform(-jit, jit))
        if self.dry:
            t = min(t, 0.5)
        self.log("nghỉ %.1fs" % t)
        time.sleep(t)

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
        time.sleep(0.2 if self.dry else delay)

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
        time.sleep(0.2 if self.dry else float(a.get("delay_after", self.d["click_delay"])))

    def _do_key(self, st: Step) -> None:
        name = st.args["name"]
        if self.dry:
            self.log("  [dry-run] key %s" % name)
        else:
            self.log("  key %s" % name)
            self.dev.key(name)
        self._seen.clear()
        time.sleep(0.2 if self.dry else float(st.args.get("delay_after", self.d["click_delay"])))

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

    def _do_if(self, st: Step) -> None:
        a = st.args
        state = a["state"]
        within = float(a.get("within", 0.0))
        if self.dry:
            within = min(within, 2.0)
        if within > 0:
            m = self._wait_state(state, False, within)
        else:
            frame = self.observe()
            mm = self._match(frame, state)
            m = mm if mm.found else None
        self.log("nếu '%s': %s" % (state, "có" if m else "không"))
        self.run_steps(st.body if m else st.orelse)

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

        self._open_run_dir()
        self.log("Chạy '%s' trên %s%s. Nhấn Ctrl+C để dừng." % (
            self.s.name, self.dev.serial, " [DRY-RUN]" if self.dry else ""))
        t0 = time.monotonic()
        i = 0
        ok = True
        try:
            if self.s.setup:
                self.log("=== Chuẩn bị (chạy một lần) ===")
                self.run_steps(self.s.setup)
            while True:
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