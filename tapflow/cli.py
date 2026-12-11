"""Dòng lệnh: bench | shot | pick | watch | run"""
from __future__ import annotations

import argparse
import datetime
import os
import queue
import sys
import time

import cv2

from .adb import AdbError, Device
from .draft import draft_to_script
from .recorder import (RecordSession, TouchStream, calibrate_from, find_touch_device,
                       load_calib, save_calib)
from .runner import Runner
from .script import ScriptError, load_script
from .vision import Matcher, StateSpec


def _device(args, script=None) -> Device:
    serial = args.serial or (script.serial if script else None)
    method = script.capture_method if script else "auto"
    return Device(serial, method)


# --------------------------------------------------------------------------
def cmd_bench(args) -> int:
    dev = Device(args.serial)
    print("Thiết bị:", dev.serial)
    for method in ("raw", "png"):
        times = []
        shape = None
        try:
            for i in range(args.n + 1):
                t = time.perf_counter()
                f = dev.capture(method)
                dt = time.perf_counter() - t
                shape = f.shape
                if i > 0:                      # bỏ lần đầu (khởi động)
                    times.append(dt)
        except AdbError as e:
            print("%4s: lỗi - %s" % (method, e))
            continue
        print("%4s: trung bình %.2fs | nhanh nhất %.2fs | chậm nhất %.2fs | ảnh %dx%d" % (
            method, sum(times) / len(times), min(times), max(times), shape[1], shape[0]))
    return 0


def cmd_shot(args) -> int:
    dev = Device(args.serial)
    frame = dev.capture()
    cv2.imwrite(args.out, frame)
    print("Đã lưu %s (%dx%d)" % (args.out, frame.shape[1], frame.shape[0]))
    return 0


def cmd_pick(args) -> int:
    if args.image:
        frame = cv2.imread(args.image, cv2.IMREAD_COLOR)
        if frame is None:
            print("Không đọc được ảnh:", args.image)
            return 2
    else:
        frame = Device(args.serial).capture()
    h, w = frame.shape[:2]
    scale = min(1.0, 900.0 / h)
    disp = cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else frame
    print("Kéo chuột để chọn vùng cần nhận diện, ENTER/SPACE để xác nhận, C để huỷ.")
    x, y, rw, rh = cv2.selectROI("tapflow pick", disp, showCrosshair=False, fromCenter=False)
    cv2.destroyAllWindows()
    cv2.waitKey(1)
    if rw == 0 or rh == 0:
        print("Đã huỷ.")
        return 1
    x, y, rw, rh = [int(round(v / scale)) for v in (x, y, rw, rh)]
    tmpl = frame[y:y + rh, x:x + rw]

    os.makedirs(args.templates, exist_ok=True)
    out = os.path.join(args.templates, args.name + ".png")
    cv2.imwrite(out, tmpl)

    m = args.margin
    rx, ry = max(0, x - m), max(0, y - m)
    rx2, ry2 = min(w, x + rw + m), min(h, y + rh + m)
    print("Đã lưu template: %s (%dx%d)" % (out, rw, rh))
    print("\nDán vào kịch bản YAML (nhớ có ref_size: [%d, %d] ở đầu file):\n" % (w, h))
    print("states:")
    print("  %s:" % args.name)
    print("    template: %s.png" % args.name)
    print("    roi: [%d, %d, %d, %d]" % (rx, ry, rx2 - rx, ry2 - ry))
    print("    threshold: 0.85")
    return 0


def cmd_locate(args) -> int:
    path = os.path.join(args.templates, args.name + ".png")
    tmpl = cv2.imread(path, cv2.IMREAD_COLOR)
    if tmpl is None:
        print("Không đọc được template:", path)
        return 2
    if args.image:
        frame = cv2.imread(args.image, cv2.IMREAD_COLOR)
        if frame is None:
            print("Không đọc được ảnh:", args.image)
            return 2
    else:
        frame = Device(args.serial).capture()
    h, w = frame.shape[:2]
    spec = StateSpec(args.name, tmpl, threshold=args.threshold)
    m = Matcher(None, 0.5).find(frame, spec)
    print("Điểm khớp: %.3f (ảnh %dx%d)" % (m.score, w, h))
    if not m.found:
        print("Cảnh báo: điểm dưới %.2f, có thể game chưa ở đúng màn của '%s'. "
              "Đưa game về màn đó rồi chạy lại." % (args.threshold, args.name))
        return 1
    x, y, bw, bh = m.box
    mg = args.margin
    rx, ry = max(0, x - mg), max(0, y - mg)
    rx2, ry2 = min(w, x + bw + mg), min(h, y + bh + mg)
    print("\nDán vào kịch bản YAML (ref_size: [%d, %d]):\n" % (w, h))
    print("  %s:" % args.name)
    print("    template: %s.png" % args.name)
    print("    roi: [%d, %d, %d, %d]" % (rx, ry, rx2 - rx, ry2 - ry))
    print("    threshold: 0.85")
    return 0


def cmd_calibrate(args) -> int:
    dev = Device(args.serial)
    frame = dev.capture()
    h, w = frame.shape[:2]
    td = find_touch_device(dev.serial)
    print("Thiết bị cảm ứng: %s (%s), màn hình game %dx%d" % (td.name, td.path, w, h))
    print("Khoảng toạ độ thô: X %d..%d, Y %d..%d" % (td.xmin, td.xmax, td.ymin, td.ymax))
    q = queue.Queue()
    ts = TouchStream(dev.serial, td, q.put, tty=args.tty)
    ts.start()
    got = []
    try:
        for label in ("TRÊN-TRÁI", "TRÊN-PHẢI", "DƯỚI-TRÁI"):
            print("\nClick sát góc %s của màn hình game trong BlueStacks..." % label)
            g = q.get(timeout=90)
            got.append(g)
            print("   nhận được toạ độ thô (%d, %d)" % g.raw_down)
    except queue.Empty:
        print("Không nhận được cú chạm nào trong 90 giây. Thử thêm --tty, hoặc kiểm tra bằng "
              "`adb shell getevent -lt`. Nhớ click vào vùng game, không phải thanh tiêu đề BlueStacks.")
        return 1
    finally:
        ts.stop()
    try:
        calib = calibrate_from(td, got, (w, h))
    except ValueError as e:
        print("Hiệu chuẩn thất bại:", e)
        return 1
    save_calib(dev.serial, calib)
    print("\nĐã lưu hiệu chuẩn cho %s %dx%d: swap=%s flip_x=%s flip_y=%s" % (
        dev.serial, w, h, calib.swap, calib.flip_x, calib.flip_y))
    print("Nếu sau này game đổi hướng màn hình (dọc/ngang) thì cần hiệu chuẩn lại.")
    return 0


def cmd_record(args) -> int:
    dev = Device(args.serial)
    frame = dev.capture()
    h, w = frame.shape[:2]
    calib = load_calib(dev.serial, (w, h))
    if calib is None:
        print("Chưa có hiệu chuẩn cho %s %dx%d. Chạy trước: tapflow calibrate" % (dev.serial, w, h))
        return 2
    out = args.out or os.path.join("recordings", datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
    sess = RecordSession(dev, calib, out, tty=args.tty)
    sess.run(max_minutes=args.minutes)
    print("\nBước tiếp theo: tapflow draft2script %s" % out)
    return 0


def cmd_draft2script(args) -> int:
    opt = set()
    if args.optional:
        opt = {int(x) for x in args.optional.split(",") if x.strip()}
    path = draft_to_script(args.draft, out_dir=args.out, name=args.name,
                           crop_w=args.crop_w, crop_h=args.crop_h, optional=opt)
    print("Đã tạo kịch bản nháp:", path)
    print("Mở thư mục templates/ bên cạnh để kiểm tra ô ảnh cắt có chứa đúng nút bạn đã bấm không.")
    print("Thử: tapflow watch %s   rồi   tapflow run %s --dry-run -v" % (path, path))
    return 0


def cmd_gui(args) -> int:
    try:
        from .gui.app import main as gui_main
    except ImportError as e:
        print("Thiếu PySide6 (%s). Cài: pip install PySide6" % e)
        return 1
    return gui_main([args.folder] if args.folder else [])


def cmd_watch(args) -> int:
    script = load_script(args.script)
    dev = _device(args, script)
    matcher = Matcher(script.ref_size, script.match_scale)
    print("Theo dõi điểm khớp các state trên %s. '*' = đạt ngưỡng. Ctrl+C để thoát.\n" % dev.serial)
    try:
        while True:
            t = time.perf_counter()
            frame = dev.capture()
            parts = []
            for name, spec in script.states.items():
                m = matcher.find(frame, spec)
                parts.append("%s %.2f%s" % (name, m.score, "*" if m.found else " "))
            dt = time.perf_counter() - t
            line = " | ".join(parts) + "   (%.2fs)" % dt
            print("\r" + line.ljust(110), end="", flush=True)
            time.sleep(max(0.0, script.poll_interval - dt))
    except KeyboardInterrupt:
        print()
    return 0


def cmd_run(args) -> int:
    script = load_script(args.script)
    dev = _device(args, script)
    runner = Runner(script, dev, dry_run=args.dry_run, verbose=args.verbose)
    ok = runner.run(loops=args.loops, minutes=args.minutes, forever=args.forever)
    return 0 if ok else 1


# --------------------------------------------------------------------------
def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="tapflow", description="Tự động hoá game Android qua ADB + nhận diện hình ảnh")
    p.add_argument("--serial", help="serial adb, vd emulator-5554 (mặc định: tự chọn)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("bench", help="đo tốc độ chụp màn hình raw và png")
    s.add_argument("-n", type=int, default=5, help="số lần đo (mặc định 5)")
    s.set_defaults(fn=cmd_bench)

    s = sub.add_parser("shot", help="chụp màn hình ra file")
    s.add_argument("out", nargs="?", default="shot.png")
    s.set_defaults(fn=cmd_shot)

    s = sub.add_parser("pick", help="kéo chuột chọn vùng để tạo template + ROI")
    s.add_argument("--name", required=True, help="tên state, vd khai_chien")
    s.add_argument("--image", help="dùng ảnh có sẵn thay vì chụp live")
    s.add_argument("--templates", default="templates", help="thư mục lưu template")
    s.add_argument("--margin", type=int, default=80, help="viền thêm quanh vùng chọn để làm ROI (px)")
    s.set_defaults(fn=cmd_pick)

    s = sub.add_parser("locate", help="tìm template có sẵn trên màn hình hiện tại và in lại roi")
    s.add_argument("name", help="tên template (không kèm .png), vd khai_chien")
    s.add_argument("--image", help="dùng ảnh có sẵn thay vì chụp live")
    s.add_argument("--templates", default="templates", help="thư mục chứa template")
    s.add_argument("--margin", type=int, default=80, help="viền thêm quanh template để làm ROI (px)")
    s.add_argument("--threshold", type=float, default=0.8, help="điểm tối thiểu để coi là tìm thấy")
    s.set_defaults(fn=cmd_locate)

    s = sub.add_parser("calibrate", help="hiệu chuẩn cảm ứng: click 3 góc màn hình game trong BlueStacks")
    s.add_argument("--tty", action="store_true", help="dùng `adb shell -tt` (chỉ khi mặc định không nhận được sự kiện)")
    s.set_defaults(fn=cmd_calibrate)

    s = sub.add_parser("record", help="ghi thao tác bạn chơi trong BlueStacks (Enter = chụp ngay, Ctrl+C = dừng)")
    s.add_argument("--out", help="thư mục lưu bản ghi (mặc định recordings/<giờ>)")
    s.add_argument("--minutes", type=float, help="tự dừng sau N phút")
    s.add_argument("--tty", action="store_true", help="dùng `adb shell -tt` (chỉ khi mặc định không nhận được sự kiện)")
    s.set_defaults(fn=cmd_record)

    s = sub.add_parser("draft2script", help="biến bản ghi thành kịch bản YAML nháp")
    s.add_argument("draft", help="thư mục bản ghi (có draft.json)")
    s.add_argument("--name", help="tên kịch bản")
    s.add_argument("--out", help="thư mục xuất (mặc định <draft>/script)")
    s.add_argument("--crop-w", type=int, default=400, help="bề rộng ô ảnh cắt quanh điểm chạm")
    s.add_argument("--crop-h", type=int, default=200, help="chiều cao ô ảnh cắt quanh điểm chạm")
    s.add_argument("--optional", help="số các bước tuỳ chọn theo log #N, vd 2,3 "
                                      "(chỉ bấm nếu pattern hiện trong 5s, không thì bỏ qua)")
    s.set_defaults(fn=cmd_draft2script)

    s = sub.add_parser("gui", help="mở giao diện: chạy, soạn flow, quản lý state")
    s.add_argument("folder", nargs="?", help="thư mục chứa các kịch bản (mặc định: nhớ lần trước)")
    s.set_defaults(fn=cmd_gui)

    s = sub.add_parser("watch", help="xem điểm khớp live của các state (không thao tác gì)")
    s.add_argument("script")
    s.set_defaults(fn=cmd_watch)

    s = sub.add_parser("run", help="chạy kịch bản")
    s.add_argument("script")
    s.add_argument("--loops", type=int, help="ghi đè số lượt lặp")
    s.add_argument("--minutes", type=float, help="giới hạn thời gian chạy (phút)")
    s.add_argument("--forever", action="store_true", help="lặp mãi đến khi Ctrl+C")
    s.add_argument("--dry-run", action="store_true", help="không gửi thao tác, chỉ in ra sẽ làm gì")
    s.add_argument("-v", "--verbose", action="store_true", help="in điểm khớp mỗi lần chụp")
    s.set_defaults(fn=cmd_run)

    args = p.parse_args(argv)
    try:
        return int(args.fn(args))
    except (AdbError, ScriptError) as e:
        print("Lỗi:", e)
        return 2


if __name__ == "__main__":
    sys.exit(main())
