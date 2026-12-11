# tapflow

Tự động hoá game Android chạy trong **BlueStacks Air (macOS)**: chụp màn hình và gửi thao tác qua **ADB**,
nhận diện trạng thái bằng **template matching theo vùng (ROI)**, kịch bản viết bằng YAML (chờ trạng thái,
rẽ nhánh, biến, vòng lặp, hàm con), có giao diện **PySide6**. Chạy nền, không chiếm chuột/bàn phím Mac.
Chỉ dựa vào hình ảnh trên màn hình (không đọc bộ nhớ, không hook mạng).

> **Phần "Bàn giao" ngay bên dưới là nơi bắt đầu khi mở session mới**: nó ghi mục tiêu, ràng buộc, trạng thái
> hiện tại, kiến thức về game đang làm và việc cần làm tiếp. Các phần sau là tài liệu sử dụng.

---

# Bàn giao cho session sau

## 1. Người dùng và ràng buộc làm việc

- Người dùng nói **tiếng Việt**, dùng cho **mục đích cá nhân**, máy **macOS Apple Silicon**, conda env `auto`
  (Python 3.10), quản lý mã bằng git (nhánh `gui`). Thư mục chạy: `~/Downloads/tapflow`,
  script nằm ở `~/Downloads/tapflow/recordings/<tên>/script.yaml`.
- **Người dùng tự chạy code; trợ lý KHÔNG được chạy mã dự án hay test** (chỉ được sửa file văn bản, dùng
  `grep`/`sed`, đọc code, parse YAML bằng PyYAML để kiểm tra cú pháp). Người dùng ưu tiên **Torch** cho phần học máy
  (nếu cần), và không muốn trợ lý nói tục.
- Trả lời bằng tiếng Việt, ngắn gọn. Giao file bằng zip hoặc từng file; khi người dùng đã chỉnh state (ROI, ngưỡng)
  trong GUI thì **đừng gửi đè cả file YAML**, chỉ gửi đoạn `subs:`/`flow:` cần sửa.
- Người dùng chạy game thật nên cần: tắt ADB trong BlueStacks sau khi dùng; tắt "Show pointer location" /
  "Show visual feedback for taps" của Android trước khi chạy thật (hiệu ứng chạm làm nhiễu nhận diện).

## 2. Môi trường

- Game: Unity, giao diện tiếng Việt, package `com.bxzyvn.gg`, màn hình dọc **1440x2560**
  (adb `emulator-5554` / `127.0.0.1:5555`). Mọi toạ độ trong tài liệu này theo hệ 1440x2560.
- Chạy: `tapflow gui ~/Downloads/tapflow/recordings` (cần `pip install -e .` và `pip install PySide6`).
- Phiên bản trong `pyproject.toml`: 0.2.0 (chưa tăng).

## 3. Kiến trúc nhanh

| File | Vai trò |
|---|---|
| `tapflow/adb.py` | chụp màn hình (raw, tự lùi về png), tap/swipe/key qua adb |
| `tapflow/vision.py` | `StateSpec(name, template, threshold, roi, extra)` và `Matcher.find`: `TM_CCOEFF_NORMED` trong ROI, lấy điểm cao nhất trong mẫu chính + `extra` (variants). Template lớn hơn ROI thì trả điểm 0 (lỗi thầm lặng đã gặp, nay có cảnh báo) |
| `tapflow/script.py` | đọc/kiểm tra YAML: `Step`, `Script`, `COND_KEYS`, `_validate` (kiểm tra state/hàm con tồn tại, bỏ qua tên có `$`) |
| `tapflow/runner.py` | `Runner`: chạy bước, biến (`_resolve`, `$tên`, `$tên[$i]`), `wait/wait_any/again/if/repeat/set/for/break/call/stop`, dừng bằng event, callback `log_cb/frame_cb/step_cb`, lưu ảnh lỗi vào `runs/` |
| `tapflow/model.py` | `ScriptDoc` cho GUI: đọc/ghi YAML (comment bị mất khi lưu), `references(state)` |
| `tapflow/recorder.py`, `draft.py` | ghi cú chạm qua `getevent`, đổi bản ghi thành script nháp |
| `tapflow/cli.py` | `bench / shot / pick / watch / run / calibrate / record / draft2script / gui` |
| `tapflow/gui/` | `mainwindow` (tab Chạy, Soạn flow, State, Biến, Ghi), `flowedit`, `statespanel`, `varspanel`, `recordpanel`, `imageview` (kéo chọn vùng, rê chuột hiện `(x, y)`, bấm sao chép `[x, y]`), `workers` |

Điểm cần nhớ về engine:
- Biến là **toàn cục**; hàm con trả giá trị bằng cách `set` biến. `call: {sub, args}` gán `args` vào biến.
- Giá trị `$ten` nguyên chuỗi giữ kiểu (số, danh sách); `$ten` trong chuỗi dài thì được thay thế văn bản.
  `click: {xy: "$tabs[$n]"}` hợp lệ. Tên state động (`click: $bo`, `if: {state: $hero}`) kiểm tra lúc chạy.
- `if` nhận `state` (+`within` giây chờ thêm), `var` (+`eq/ne/gt/lt/set`, **tên biến không có `$`**), `not`, `all`, `any`.
- `stop: "..."` ghi cảnh báo, lưu ảnh màn hình rồi dừng (dùng để dừng và bàn bạc khi có điều bất thường).
- `again: true` chỉ dùng trong một case của `wait_any` (đặt `max_again` đủ lớn khi lặp nhiều đội).
- `wait_any` lồng trong một case của `wait_any` khác chạy được; `again` luôn tác động vào `wait_any` bao ngoài gần nhất.

## 4. Game đang làm: "Hành trình 45-15"

### Màn đội hình
- Hàng **tab team 1..5** (nút lục giác). Tab có ✓ khi đủ người, chấm khi thiếu.
- Danh sách thẻ tướng 2 hàng x 6, **sắp theo số team**. Thẻ trong team đang chọn: nền xanh + dấu ✓;
  thẻ ở team khác: mờ, tím, có số team ở góc trái trên; thẻ chưa vào team nào: sáng, có huy hiệu phái ở góc.
- Hàng **nút lọc phái**: sao tím (`star`), tim/cơ (`heart`), chuồn (`club`), rô (`diamond`), bích (`spade`), tất cả.
  **Bộ lọc giữ nguyên khi đổi tab, và bấm lại không tắt bộ lọc.**
- Nút **Khai chiến** và **Tự động khiêu chiến** ở thanh dưới cùng. Nút **Đề cử** ở góc dưới phải; **Nhận nhanh** xếp nhanh theo gợi ý.
- Số thứ tự team của từng nhân vật **xáo trộn theo từng ải**, nên mọi thứ phải dò rồi mới bấm.

### Nhân vật cố định
Nyx (phái sao tím), Cua (tim; ban đầu chưa vào team nào), Thần Tài (tim), Monus (bích).

### Thuật toán xếp team (đã chạy đúng trên máy người dùng, `examples/copy_map_xep_team.yaml`)
1. Dò team chứa Nyx (lọc sao), Thần Tài (lọc tim), Monus (lọc bích) bằng cách bấm lần lượt tab 1..5 và kiểm tra thẻ "trong team" (state `*_in`).
2. Ở team của Nyx: bỏ Nyx, đặt Cua (lọc tim, thẻ `cua_free`).
3. Ở team của Thần Tài ("team đề xuất"): bỏ Thần Tài, đặt Nyx (lọc sao, thẻ `nyx_out`).
4. Ở team của Monus: bỏ Monus, đặt Thần Tài (lọc tim, thẻ `thantai_out`).
5. Có gì bất thường (không thấy hero, hai hero cùng một team) thì `stop` và bàn bạc, không tự xử lý.

### Các loại ải và màn hình kết quả
- **Ải 5 đội**: đánh lần lượt team 1 đến 5 (bấm tab 1 rồi **Khai chiến**). Sau mỗi trận hiện "Chiến Thắng Ván n" cùng nút
  **Tiếp tục khiêu chiến** (state `tieptuc_khieuchien`, dùng cho cả thắng và thua). Bấm nó rồi lại bấm **Khai chiến**
  (state `khai_chien_in`): thắng thì sang đội kế, thua thì đánh lại đội đó. Xong 5 đội hiện màn MVP với nút **Ải tiếp theo** (`ai_tiep_theo`).
- **Ải đơn** (1 đội): sau mỗi ải 5 đội có **2 ải đơn**. Khai chiến; thắng thì hiện Ải tiếp theo, thua thì Tiếp tục khiêu chiến rồi đánh lại.
- Đầu mỗi ải 5 đội người dùng từng dùng **Đề cử → Nhận nhanh** để game xếp sẵn team đề xuất; hiện **chưa có state** `de_cu`, `nhan_nhanh` nên người dùng làm tay trước khi chạy script.

## 5. Script hiện có

| File | Trạng thái |
|---|---|
| `examples/copy_map_xep_team.yaml` | **Chạy tốt** (log 22:22: xếp team xong, ~129 giây). Trên máy người dùng nằm ở `recordings/copy_map/script.yaml` |
| `examples/danh_5_doi.yaml` | **Chưa chạy thử thật.** Đánh 5 đội rồi 2 ải đơn; dùng chung ảnh mẫu của `copy_map` (`templates_dir: ../copy_map/templates`). Trên máy người dùng nằm ở `recordings/danh_5_doi/script.yaml` |
| `examples/xep_team.yaml` | bản mẫu gốc, state chưa khai báo (dùng để tham khảo cú pháp) |
| `examples/luan_hoi.yaml` | mẫu CLI đời đầu (thắng/thua với `wait_any`) |

Các state người dùng đã tạo (ảnh mẫu nằm ở `recordings/copy_map/templates/`, KHÔNG có trong repo):
`nyx_in, nyx_out, thantai_in, thantai_out, monus_in, monus_out, cua_free, khai_chien, khai_chien_in, tieptuc_khieuchien, ai_tiep_theo`.
Quy ước: `*_in` = thẻ trong team đang chọn (có ✓, **không cắt huy hiệu số team**), `*_out`/`*_free` = thẻ chưa thuộc team nào.
Ngưỡng đã dùng: `*_in` 0.90, `nyx_out` 0.85, `thantai_out/monus_out` 0.90, `cua_free` 0.89. Giá trị ROI nằm trong `examples/copy_map_xep_team.yaml`.

Toạ độ đã đo: tab team 1..5 = `[484,1588] [615,1592] [736,1595] [839,1590] [964,1588]`;
nút lọc: sao `[316,2305]`, tim `[455,2304]`, bích `[943,2293]`.

## 6. Bài học và lỗi đã gặp (đừng lặp lại)

- **ROI nhỏ hơn template** thì điểm khớp luôn 0 mà không báo lỗi. Đã thêm cảnh báo và tự nới ROI; vẫn nên để ROI rộng hơn template.
- **Dò team phải bắt đầu từ cùng một trạng thái.** Nếu lần chạy trước dừng ở team 2, lần sau dò Thần Tài lúc đúng lúc sai.
  Đã sửa bằng hàm con `ve_ban_dau` (về team 1 ở đầu flow). Bấm lọc xong cần chờ khoảng 1.2 đến 1.5 giây trước khi kiểm tra.
- `Test match` ngay trên ảnh vừa cắt template luôn cho điểm cao (~0.97). Điểm thật phải kiểm tra trên màn khác (thẻ cùng tướng ở team khác chỉ ~0.79).
- **Chạy thử (dry-run) không gửi thao tác**, nên các script phụ thuộc đổi tab/lọc sẽ cho kết quả sai. Test phần dò thì bỏ tick "Chạy thử".
- Toạ độ là biến (`xy: "$tabs[$n]"`) từng làm lưu script lỗi (`invalid literal for int()`); đã sửa trong `model.py`.
- GUI giữ script trong bộ nhớ: **sửa file bằng VS Code thì phải chọn lại script trong danh sách** trước khi chạy, và đừng bấm Lưu/Chạy khi bản trong GUI còn cũ (sẽ ghi đè).
- Lưu từ GUI làm mất comment YAML.
- Mỗi lần kiểm tra state không thấy tốn cỡ `within` giây; dò 5 tab x 3 hero mất ~2 phút. Có thể giảm `within: 3` xuống 1.5 nếu thấy ổn định.

## 7. Việc cần làm tiếp

1. **Chạy thử `danh_5_doi`** trên màn đội hình ải 5 đội đã xếp xong, xem log; chú ý sau trận thứ 5, nhánh thua, và nút Khai chiến ở ải đơn (`khai_chien` hay `khai_chien_in`).
2. **Ráp vòng lặp lớn** trong một script: [Đề cử, Nhận nhanh] → xếp team → đánh 5 đội → Ải tiếp theo → 2 ải đơn → lặp lại.
   Cần tạo state `de_cu`, `nhan_nhanh` và xử lý các màn trung gian (phần thưởng, popup).
3. Tách các hàm con dùng chung (`danh_den_khi_xong`, `chon_team`...) để hai script không phải lặp code; cân nhắc thêm biến `bo_qua_xep_team` để test phần đánh mà không phải xếp lại.
4. Khi chạy dài: thêm watchdog (một màn hình lạ quá lâu thì `stop` và lưu ảnh), giới hạn số lượt, nhận diện popup bất ngờ.
5. Nếu template matching không đủ phân biệt thẻ tướng: phân loại bằng embedding **Torch** (backbone pretrained + kNN), người dùng tự chạy.
6. Các ý tưởng cũ: thư mục làm việc theo từng game, danh sách chạy tuần tự nhiều script, bước hiệu chuẩn trong GUI.

---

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

## Giao diện (GUI)

```bash
pip install PySide6          # hoặc: pip install -e ".[gui]"
tapflow gui                  # mở, nhớ thư mục lần trước
tapflow gui ~/Downloads/tapflow/recordings   # mở thẳng một thư mục
```

- **Danh sách trái**: mọi file yaml có `flow:` trong thư mục (quét tối đa 4 cấp). `Script mới…` tạo `<tên>/script.yaml`.
- **Tab Chạy**: chọn Số lượt / Số phút / Chạy mãi, `▶ Chạy`, `■ Dừng`. Ảnh màn hình bên phải cập nhật trực tiếp, log chạy ở dưới, bước đang chạy được tô sáng trong tab Soạn flow. Tự lưu trước khi chạy; ảnh lúc lỗi và log nằm trong `runs/` cạnh script.
- **Tab Soạn flow**: cây các bước (Chuẩn bị / Chu kỳ chính). `+ Thêm bước`, `Nhân đôi`, `↑ ↓`, `Xoá`. Với `Chờ một trong nhiều`, bấm `+ Nhánh` để thêm trường hợp (thắng/thua...), thứ tự nhánh là thứ tự ưu tiên; chọn nhánh rồi `+ Thêm bước` để thêm việc cần làm trong nhánh đó. Sửa thuộc tính ở bảng dưới cây.
- **Tab State**: `Chụp màn hình`, kéo chuột trên ảnh để chọn vùng, `Tạo state từ vùng chọn…`. Chỉnh ngưỡng, ROI, bấm `Test match` để xem điểm khớp (khung xanh = đạt, đỏ = chưa).
- **Tab Ghi**: đặt tên, `● Bắt đầu ghi`, chơi trong BlueStacks, `■ Dừng và lưu`. Chọn từng bước trong danh sách để xem ảnh trước lúc chạm (ô đỏ = điểm chạm). `Tuỳ chọn` = chỉ bấm nếu mẫu xuất hiện (vd hộp Xác nhận), `Bỏ bước` = loại khỏi script. `Tạo script nháp` rồi tự mở sang tab Soạn flow. Cần hiệu chuẩn một lần trước (`tapflow calibrate`). Bản ghi nằm ở `<thư mục đang mở>/<tên>/`.
- Lưu file sẽ ghi lại YAML nên **comment trong file bị mất**; thứ tự và nội dung giữ nguyên.

## Kịch bản nâng cao: biến, vòng lặp, hàm con

Dùng khi thứ tự màn hình/nhân vật thay đổi, cần tìm rồi mới bấm. Xem ví dụ đầy đủ `examples/xep_team.yaml`.

- **State nhiều mẫu**: thêm `variants: [a_v2.png, ...]` vào state (trong GUI: tab State, nút *Thêm mẫu cho state đang chọn*). Khớp mẫu nào cũng tính là thấy state, dùng cho cùng một thứ ở nhiều trạng thái.
- **`vars:`** hằng số khai báo đầu file (tab *Biến*), vd toạ độ. Dùng bằng `$tên`; `$tên[$i]` lấy phần tử thứ i (danh sách đánh số từ 1; mapping theo khoá).
- **`set: {x: 3}`** gán biến. Mọi biến là toàn cục.
- **`for: {var: n, in: [1,2,3], do: [...]}`** lặp; **`break: true`** thoát vòng for gần nhất.
- **`subs:`** hàm con `ten: [bước...]`, gọi bằng `call: ten` hoặc `call: {sub: ten, args: {n: 2}}` (args gán vào biến). Hàm trả kết quả bằng cách `set` một biến.
- **`if`** nhận điều kiện: `state` (+`within`), `var` (+`eq/ne/gt/lt/set`, tên biến KHÔNG có `$`), `not`, `all: [...]`, `any: [...]`; kèm `then:` / `else:`.
- **`stop: "lời cảnh báo"`** ghi cảnh báo, lưu ảnh màn hình lúc đó rồi dừng.
- Tên state/hàm có `$` (vd `click: $bo`) được thay lúc chạy, nên không bị kiểm tra trước khi chạy.
- Lấy toạ độ: rê chuột trên ảnh bên phải để xem `(x, y)`, bấm một điểm để sao chép `[x, y]`.

## Mẹo

- Template nên nhỏ và đặc trưng (nút, biểu tượng, một dòng chữ có nền ổn định). Template một màu phẳng cho điểm vô nghĩa.
- Khai báo `roi` cho mọi state có vị trí cố định: nhanh hơn và ít khớp nhầm hơn.
- Đổi độ phân giải BlueStacks thì phải tạo lại template (hoặc để `ref_size` đúng, tool sẽ co giãn theo tỉ lệ khi tỉ lệ khung hình giữ nguyên).
- Nếu `bench` cho thấy chụp chậm, hạ độ phân giải BlueStacks trước khi tạo template.

## Cấu trúc

```
tapflow/
  adb.py        chụp (raw/png), tap/swipe/key qua adb
  vision.py     template matching theo ROI, variants, co giãn theo ref_size
  script.py     đọc + kiểm tra YAML
  runner.py     chạy bước: wait/wait_any/click/if/repeat/set/for/call/stop
  model.py      ScriptDoc cho GUI (đọc/ghi YAML)
  recorder.py   ghi cú chạm bằng getevent
  draft.py      bản ghi -> script nháp
  cli.py        bench | shot | pick | watch | run | calibrate | record | draft2script | gui
  gui/          giao diện PySide6 (5 tab)
examples/       kịch bản mẫu và kịch bản thật đang dùng
```
