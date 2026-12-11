"""Nhận diện trạng thái bằng template matching trong một vùng ROI.

Template và ROI được lưu theo độ phân giải tham chiếu (ref_size). Nếu màn hình hiện tại khác
ref_size thì ROI và template được co giãn theo tỉ lệ.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np


@dataclass
class StateSpec:
    name: str
    template: np.ndarray                      # BGR, ở độ phân giải tham chiếu
    threshold: float = 0.85
    roi: Optional[Tuple[int, int, int, int]] = None   # x, y, w, h ở độ phân giải tham chiếu
    extra: List[np.ndarray] = field(default_factory=list)   # mẫu bổ sung (biến thể): khớp mẫu nào cũng được


@dataclass
class Match:
    state: str
    score: float
    found: bool
    center: Tuple[int, int]                   # toạ độ tâm vùng khớp, theo pixel của frame
    box: Tuple[int, int, int, int]            # x, y, w, h theo pixel của frame


class Matcher:
    def __init__(self, ref_size: Optional[Tuple[int, int]] = None, scale: float = 0.5):
        """scale: thu nhỏ ảnh trước khi match cho nhanh (0.5 là hợp lý với màn 1440x2560)."""
        self.ref_size = ref_size
        self.scale = float(scale)
        self._cache: Dict[tuple, np.ndarray] = {}

    def find(self, frame: np.ndarray, spec: StateSpec) -> Match:
        best = self._find_one(frame, spec, spec.template, 0)
        for i, t in enumerate(spec.extra, 1):
            m = self._find_one(frame, spec, t, i)
            if m.score > best.score:
                best = m
        return best

    def _find_one(self, frame: np.ndarray, spec: StateSpec, tpl: np.ndarray, idx: int) -> Match:
        fh, fw = frame.shape[:2]
        if self.ref_size:
            rw, rh = self.ref_size
            sx, sy = fw / float(rw), fh / float(rh)
        else:
            sx = sy = 1.0

        th, tw = tpl.shape[:2]
        dw, dh = tw * sx, th * sy             # kích thước template theo pixel của frame

        if spec.roi:
            rx, ry, rwid, rhei = spec.roi
            x0 = int(round(rx * sx))
            y0 = int(round(ry * sy))
            x1 = int(round((rx + rwid) * sx))
            y1 = int(round((ry + rhei) * sy))
        else:
            x0, y0, x1, y1 = 0, 0, fw, fh
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(fw, x1), min(fh, y1)

        miss = Match(spec.name, 0.0, False, ((x0 + x1) // 2, (y0 + y1) // 2),
                     (x0, y0, max(0, x1 - x0), max(0, y1 - y0)))
        if x1 - x0 < 2 or y1 - y0 < 2:
            return miss

        k = self.scale
        region = np.ascontiguousarray(frame[y0:y1, x0:x1])
        if k != 1.0:
            region = cv2.resize(region, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)

        key = (spec.name, idx, fw, fh)
        tm = self._cache.get(key)
        if tm is None:
            tw2 = max(2, int(round(dw * k)))
            th2 = max(2, int(round(dh * k)))
            tm = cv2.resize(tpl, (tw2, th2), interpolation=cv2.INTER_AREA)
            self._cache[key] = tm

        if tm.shape[0] > region.shape[0] or tm.shape[1] > region.shape[1]:
            return miss

        res = cv2.matchTemplate(region, tm, cv2.TM_CCOEFF_NORMED)
        _, maxv, _, maxloc = cv2.minMaxLoc(res)
        if not np.isfinite(maxv):             # template một màu phẳng cho kết quả NaN
            maxv = 0.0

        bx = x0 + maxloc[0] / k
        by = y0 + maxloc[1] / k
        box = (int(bx), int(by), int(dw), int(dh))
        center = (int(bx + dw / 2), int(by + dh / 2))
        return Match(spec.name, float(maxv), bool(maxv >= spec.threshold), center, box)
