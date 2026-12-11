# tapflow

Tự động hoá game Android chạy trong BlueStacks: chụp màn hình và gửi thao tác qua **ADB**, nhận diện
trạng thái bằng **template matching theo vùng (ROI)**, kịch bản viết bằng YAML (có chờ trạng thái, rẽ nhánh,
lặp). Chạy được ở chế độ nền, không chiếm chuột/bàn phím Mac.

Đây là Bước 1 (lõi + CLI). GUI (PySide6) và nhận diện bằng embedding Torch là các bước sau.

## Cài đặt

Cần BlueStacks bật ADB (Settings → Advanced → Android Debug Bridge, lưu rồi mở lại BlueStacks) và adb:

```
brew install android-platform-tools
adb connect 127.0.0.1:5555
adb devices
```

Cài tool (Python ≥ 3.9). Dùng `opencv-python` (có GUI), **không** dùng `opencv-python-headless`,
vì lệnh `pick` cần mở cửa sổ:

```
cd tapflow
pip install -e .
```

Nếu `adb devices` hiện hai dòng (`127.0.0.1:5555` và `emulator-5554`) thì đó là cùng một máy.
Tool tự chọn `emulator-*`; muốn chỉ định thì dùng `tapflow --serial emulator-5554 ...` hoặc `device.serial` trong YAML.

## Quy trình làm một kịch bản

Chạy tất cả lệnh ở thư mục gốc dự án.

1. **Đo tốc độ chụp** để chọn `capture.method`:
   ```
   tapflow bench
   ```
   So sánh `raw` và `png`; `auto` sẽ dùng raw và tự lùi về png nếu raw lỗi.

2. **Tạo template** cho từng màn/nút. Để game ở đúng màn, chạy `pick`, kéo chuột quanh phần UI **tĩnh**
   (nút, tiêu đề hộp thoại, cụm nút tốc độ), tránh nhân vật và hiệu ứng động:
   ```
   tapflow pick --name khai_chien
   ```
   Lệnh lưu `templates/khai_chien.png` và in đoạn YAML (`template`, `roi`) để dán vào mục `states`.
   `ref_size` trong YAML phải khớp độ phân giải lúc tạo template (lệnh in ra giá trị này).

3. **Chỉnh ngưỡng bằng `watch`** (không thao tác gì, chỉ hiện điểm khớp live; bạn tự chơi để xem điểm):
   ```
   tapflow watch examples/luan_hoi.yaml
   ```
   Dấu `*` nghĩa là đạt ngưỡng. Khi state đang hiện mà điểm thấp (<0.85) thì cắt lại template hoặc hạ `threshold`;
   khi state không hiện mà điểm vẫn cao thì nâng `threshold` hoặc thu nhỏ `roi`.

4. **Chạy thử không gửi thao tác**:
   ```
   tapflow run examples/luan_hoi.yaml --dry-run -v
   ```

5. **Chạy thật**:
   ```
   tapflow run examples/luan_hoi.yaml --loops 5
   tapflow run examples/luan_hoi.yaml --forever
   tapflow run examples/luan_hoi.yaml --minutes 60
   ```
   **Ctrl+C là công tắc dừng.** Khi một bước hết thời gian với `on_timeout: abort`, tool dừng và lưu ảnh lúc lỗi
   vào `runs/<tên>-<giờ>/` cùng file `run.log`.

Xong việc nhớ **tắt ADB** trong BlueStacks.

## Các bước trong kịch bản

| Bước | Ý nghĩa |
|---|---|
| `sleep: 1.5` hoặc `sleep: {seconds: 1.5, jitter: 0.5}` | nghỉ, có thể lệch ngẫu nhiên |
| `wait: lineup` hoặc `wait: {state, timeout, on_timeout, confirm}` | chờ state xuất hiện |
| `wait_gone: battle` | chờ state biến mất (cần `confirm_gone` frame liên tiếp, mặc định 2) |
| `click: lineup` | chờ (tối đa `timeout`, mặc định 3s) rồi bấm vào **tâm vùng khớp** |
| `click: [720, 900]` hoặc `tap: [720, 900]` | bấm toạ độ cố định (pixel Android) |
| `click: {state, offset: [dx, dy], jitter_px, delay_after}` | tinh chỉnh vị trí bấm |
| `swipe: {from: [x,y], to: [x,y], ms: 300}` | vuốt |
| `key: BACK` | phím Android (BACK, HOME, ENTER, ...) |
| `wait_any: {timeout, cases: {state: [bước...]}}` | chờ **một trong nhiều** state, rồi chạy nhánh tương ứng. Thứ tự trong YAML là thứ tự ưu tiên |
| `again: true` (chỉ dùng trong một case của `wait_any`) | quay lại chờ `wait_any` từ đầu, tối đa `max_again` lần (mặc định 5), vượt quá thì xử lý theo `on_timeout`. Dùng để đánh lại khi thua |
| `if: {state, within: 0, then: [...], else: [...]}` | rẽ nhánh theo state có đang hiện không (`within` = số giây chờ thêm) |
| `repeat: {count: N, steps: [...]}` | lặp nhóm bước |
| `log: "ghi chú"` | in dòng ra log |

Vòng lặp ngoài cùng: `loop: {count: 50}`, `loop: {minutes: 120}` hoặc `loop: {forever: true}`; có thể ghi đè bằng
`--loops`, `--minutes`, `--forever`.

`on_timeout`: `abort` (mặc định, dừng và lưu ảnh) hoặc `continue` (bỏ qua bước, chạy tiếp). Đặt ở `defaults` hoặc từng bước.

## Ghi thao tác bằng cách chơi trong BlueStacks

Tool đọc các cú chạm qua `adb shell getevent` (không cần quyền macOS) và chụp màn hình liên tục, nên
mỗi cú chạm đi kèm ảnh màn hình ngay trước lúc chạm.

1. **Hiệu chuẩn một lần** (và làm lại nếu game đổi hướng dọc/ngang). Click lần lượt sát góc
   trên-trái, trên-phải, dưới-trái của màn hình game trong BlueStacks:
   ```
   tapflow calibrate
   ```
2. **Ghi:** chơi bình thường trong BlueStacks. Nhấn Enter ở terminal để chụp ngay một màn (hữu ích cho
   màn kết quả, popup...). Ctrl+C để dừng và lưu:
   ```
   tapflow record --out recordings/thu_thach
   ```
   Kết quả: `draft.json` + ảnh `step_NNN_before.png` (màn ngay trước mỗi cú chạm). Ảnh "sau" của bước i
   chính là ảnh "trước" của bước i+1.
3. **Sinh kịch bản nháp** (mỗi cú chạm cắt một ô ảnh quanh điểm chạm làm template):
   ```
   tapflow draft2script recordings/thu_thach
   ```
   Mở `recordings/thu_thach/script/templates/` xem ô ảnh cắt có chứa đúng nút bạn bấm không (cũng là
   cách kiểm tra hiệu chuẩn), rồi `tapflow watch` / `run --dry-run` trên `script/script.yaml`.

Nếu `calibrate`/`record` không nhận được cú chạm nào, thử thêm `--tty`.

## Mẹo

- Template nên nhỏ và đặc trưng (nút, biểu tượng, một dòng chữ có nền ổn định). Template một màu phẳng cho điểm vô nghĩa.
- Khai báo `roi` cho mọi state có vị trí cố định: nhanh hơn và ít khớp nhầm hơn.
- Đổi độ phân giải BlueStacks thì phải tạo lại template (hoặc để `ref_size` đúng, tool sẽ co giãn theo tỉ lệ khi tỉ lệ khung hình giữ nguyên).
- Nếu `bench` cho thấy chụp chậm, hạ độ phân giải BlueStacks trước khi tạo template.

## Cấu trúc

```
tapflow/
  adb.py       chụp (raw/png) và gửi tap/swipe/key qua adb
  vision.py    template matching theo ROI, co giãn theo ref_size
  script.py    đọc + kiểm tra YAML
  runner.py    wait / wait_any / click / if / repeat / vòng lặp
  cli.py       bench | shot | pick | watch | run
examples/      kịch bản mẫu
templates/     ảnh template (do `pick` tạo)
```

## Lộ trình tiếp

- Bước 2: GUI PySide6 (danh sách bước, vẽ ROI trên ảnh live, Test match, tray icon, hotkey).
- Bước 3: phân loại màn hình bằng embedding Torch (backbone pretrained + kNN) cho các màn template không đủ.
- Bước 4: plugin VLM API làm phương án cuối khi các tầng trên không nhận ra màn hình.
