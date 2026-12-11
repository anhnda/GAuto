"""Biến bản ghi (draft.json) thành kịch bản YAML nháp.

Với mỗi cú chạm, cắt một ô ảnh quanh điểm chạm làm template. Đây chỉ là bản nháp thô để chạy thử
và kiểm tra hiệu chuẩn; sau đó hãy tinh chỉnh template/ROI (GUI sẽ làm việc này).
"""
from __future__ import annotations

import json
import os
from typing import List, Optional

import cv2


def draft_to_script(draft_dir: str, out_dir: Optional[str] = None, name: Optional[str] = None,
                    crop_w: int = 400, crop_h: int = 200, margin: int = 80,
                    optional: Optional[set] = None) -> str:
    """optional: tập số bước (st['n'], trùng số #N trong log lúc ghi) là bước tuỳ chọn:
    chỉ bấm nếu pattern xuất hiện trong ~5 giây, không có thì bỏ qua."""
    optional = optional or set()
    with open(os.path.join(draft_dir, "draft.json"), "r", encoding="utf-8") as f:
        d = json.load(f)

    out_dir = out_dir or os.path.join(draft_dir, "script")
    tdir = os.path.join(out_dir, "templates")
    os.makedirs(tdir, exist_ok=True)
    name = name or os.path.basename(os.path.abspath(draft_dir))

    ref_w, ref_h = d["screen"]
    states: List[str] = []
    flow: List[str] = []
    k = 0

    for st in d["steps"]:
        kind = st["kind"]
        if kind == "snapshot":
            continue

        if kind == "swipe":
            ms = max(150, int(st.get("duration_ms", 300)))
            flow.append("  - swipe: { from: [%d, %d], to: [%d, %d], ms: %d }" % (
                st["x"], st["y"], st["x2"], st["y2"], ms))
            continue

        if not st.get("frame"):
            continue
        img = cv2.imread(os.path.join(draft_dir, st["frame"]), cv2.IMREAD_COLOR)
        if img is None:
            continue
        ih, iw = img.shape[:2]
        x, y = int(st["x"]), int(st["y"])
        bw, bh = min(crop_w, iw), min(crop_h, ih)
        bx = min(max(0, x - bw // 2), iw - bw)
        by = min(max(0, y - bh // 2), ih - bh)

        k += 1
        sname = "s%02d" % k
        cv2.imwrite(os.path.join(tdir, sname + ".png"), img[by:by + bh, bx:bx + bw])

        rx, ry = max(0, bx - margin), max(0, by - margin)
        rx2, ry2 = min(iw, bx + bw + margin), min(ih, by + bh + margin)
        states.append("  %s:\n    template: %s.png\n    roi: [%d, %d, %d, %d]\n    threshold: 0.85" % (
            sname, sname, rx, ry, rx2 - rx, ry2 - ry))

        offx = x - (bx + bw // 2)
        offy = y - (by + bh // 2)
        if abs(offx) > 2 or abs(offy) > 2:
            click = "{ state: %s, offset: [%d, %d] }" % (sname, offx, offy)
        else:
            click = sname
        # thời gian chờ pattern: dựa trên khoảng nghỉ lúc ghi (vd trận đánh 25s thì chờ ~85s)
        gap = float(st.get("gap_s") or 0)
        timeout = max(30, int(gap * 3) + 10)
        if int(st.get("n", -1)) in optional:
            flow.append("  - if:                       # bước #%s tuỳ chọn" % st.get("n"))
            flow.append("      state: %s" % sname)
            flow.append("      within: 5")
            flow.append("      then:")
            flow.append("        - click: %s" % click)
        else:
            flow.append("  - wait: { state: %s, timeout: %d }" % (sname, timeout))
            flow.append("  - click: %s" % click)
        if kind == "long_press":
            flow.append("    # (bước trên được ghi là nhấn giữ, hiện chỉ bấm thường)")

    lines = [
        "# Bản nháp sinh tự động từ bản ghi %s." % os.path.basename(os.path.abspath(draft_dir)),
        "# Template là ô ảnh cắt cố định quanh điểm chạm, hãy mở thư mục templates/ kiểm tra và",
        "# tinh chỉnh (tapflow pick / locate) trước khi chạy dài. Chưa có bước chờ/rẽ nhánh nào.",
        "name: %s" % name,
        "templates_dir: templates",
        "ref_size: [%d, %d]" % (ref_w, ref_h),
        "",
        "capture:",
        "  method: auto",
        "  poll_interval: 0.4",
        "  scale: 0.5",
        "",
        "defaults:",
        "  threshold: 0.85",
        "  timeout: 30",
        "  on_timeout: abort",
        "  click_delay: 0.6",
        "  jitter_px: 6",
        "",
        "states:",
    ]
    lines += states or ["  {}"]
    lines += ["", "flow:"] + flow + ["", "loop:", "  count: 1", ""]

    path = os.path.join(out_dir, "script.yaml")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return path
