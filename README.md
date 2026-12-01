# Slack Issue Triage & Codebase Investigator Bot

Bot giám sát kênh Slack khách hàng (`gappersonnel-nexus`). Khi client nhắn cần trợ giúp, bot báo ngay cho developer qua **Slack DM** rằng đã nhận yêu cầu và đang xử lý, sau đó tự trace code `gap-web-backend` / `gap-web-frontend`, đối chiếu DB Production và CloudWatch Logs để tìm root cause, rồi gửi báo cáo chi tiết.

Bot chạy bằng các CLI agent headless: **Antigravity CLI `agy`**, fallback sang **Claude CLI** khi agy hết quota/lỗi. Nếu không còn model nào dùng được, bot gửi cảnh báo Slack "không có model khả dụng" và tự thử lại ở chu kỳ sau.

---

## 1. Luồng xử lý

Mỗi chu kỳ poll, với từng tin nhắn mới trong channel:

1. **Phân loại nhanh** (`schema_triage.json`, effort thấp, không trace code): tin nhắn có phải client cần trợ giúp không?
   - Không (chào hỏi, release note, thông báo…) → bỏ qua.
2. **DM "đang xử lý"**: gồm người gửi, dự án, tóm tắt, trích tin nhắn và `⏳ Đang phân tích…`. Nhờ đó biết bot vẫn chạy và đã nhận yêu cầu.
3. **Điều tra sâu** (`schema_investigation.json`): grep/đọc code, truy vấn DB Production qua `db_query.py` (read-only), tra CloudWatch Logs `/ecs/gap-production-ecs`.
4. **Gửi báo cáo** (Slack Block Kit + file `.md` đính kèm) và **sửa tin "đang xử lý"** sang trạng thái cuối:

| Trạng thái | Ý nghĩa |
|---|---|
| ✅ Đã phân tích xong | Báo cáo nằm ở tin nhắn bên dưới |
| ❌ Gửi báo cáo thất bại | Phân tích xong nhưng Slack lỗi, xem log |
| ℹ️ Không phải sự cố | Điều tra sâu kết luận không cần xử lý |
| ⚠️ Tạm dừng | Hết model khả dụng, bot tự thử lại ở chu kỳ sau |

Tin nhắn đang điều tra dở được lưu trong `state.json` (key `pending`). Lần thử lại sẽ điều tra tiếp luôn, không phân loại lại và không gửi DM "đang xử lý" lần nữa.

---

## 2. Cài đặt

```bash
python3 -m venv venv
venv/bin/pip install -r requirements.txt
cp .env.example .env    # rồi điền token / mật khẩu
```

Cần có sẵn trên máy:
- CLI `agy` và/hoặc `claude` (mặc định tìm ở `~/.local/bin` hoặc trong `PATH`).
- AWS CLI đã cấu hình, để agent đọc CloudWatch Logs.
- Source code `gap-web-backend` / `gap-web-frontend` (mặc định `~/projects/...`).

### Slack token
- `SLACK_READ_TOKEN`: User token (`xoxp-...`) để **đọc** channel private. Nếu để trống, bot tự đọc `SLACK_BOT_TOKEN` trong `~/.gemini/config/mcp_config.json`.
- `SLACK_SEND_TOKEN`: Bot token (`xoxb-...`) để **gửi** DM. Để trống thì dùng read token.

Quyền cần có: `groups:read`, `groups:history`, `users:read`, `im:write`, `chat:write`, `files:write`.

### DB Production (tùy chọn)
Đặt `DB_ENABLED=true` và điền `DB_*`. Nếu DB nằm sau bastion thì thêm `DB_SSH_*`. Agent chỉ truy vấn qua `db_query.py`, có guardrail: chỉ cho `SELECT`/`WITH`, session read-only, timeout, tự thêm `LIMIT`, che các trường nhạy cảm.

---

## 3. Cấu hình

Toàn bộ cấu hình nằm trong biến môi trường, đọc ở `config.py`. Thứ tự ưu tiên: **biến môi trường của process → file `.env` → giá trị mặc định trong code**. Biến để trống hoặc không khai báo thì dùng mặc định, nên `.env` chỉ cần ghi những gì muốn đổi.

| Biến | Mặc định | Mô tả |
|---|---|---|
| `SLACK_CHANNEL_ID` | `C058U2VNY2F` | Channel giám sát |
| `SLACK_ADMIN_USER_ID` | `U0BU64R6VFH` | Người nhận DM |
| `SLACK_POLL_INTERVAL_SECONDS` | `300` | Chu kỳ poll ở daemon mode |
| `SLACK_ATTACH_MARKDOWN_FILE` | `true` | Đính kèm báo cáo `.md` |
| `AGENT_ORDER` | `antigravity,claude` | Thứ tự thử model |
| `AGENT_TIMEOUT_SECONDS` | `1800` | Timeout bước điều tra sâu |
| `AGENT_NO_MODEL_ALERT_COOLDOWN_SECONDS` | `3600` | Chống spam cảnh báo "hết model" |
| `TRIAGE_TIMEOUT_SECONDS` | `300` | Timeout bước phân loại |
| `TRIAGE_EFFORT` | `low` | Effort bước phân loại |
| `AGY_ENABLED` / `CLAUDE_ENABLED` | `true` | Bật/tắt từng agent |
| `AGY_BIN_PATH` / `CLAUDE_BIN_PATH` | *(tự tìm)* | Đường dẫn CLI |
| `AGY_MODEL` | `gemini-4-hydrogen-medium` | Model agy |
| `CLAUDE_MODEL` | `sonnet` | Model Claude |
| `AGY_EFFORT` / `CLAUDE_EFFORT` | `medium` | Effort bước điều tra sâu |
| `BACKEND_WORKSPACE` | `~/projects/gap-web-backend` | Code backend |
| `FRONTEND_WORKSPACE` | `~/projects/gap-web-frontend` | Code frontend |

Lưu ý: model agy có hậu tố `-low` / `-medium` / `-high` thì effort đi theo tên model, `AGY_EFFORT` và `TRIAGE_EFFORT` bị bỏ qua. Danh sách model agy hiện có xem bằng `agy --print hi --model x`. Tên dạng `gemini-4-neon-high` hay `"Gemini 4 Neon (High)"` đều được nhận.

---

## 4. Cách chạy

```bash
# Quét 1 lần rồi thoát (hợp với cron / kiểm tra nhanh)
venv/bin/python bot_daemon.py --once

# Quét lại từ đầu (xóa state.json)
venv/bin/python bot_daemon.py --reset-state --once

# Chạy liên tục theo SLACK_POLL_INTERVAL_SECONDS
venv/bin/python bot_daemon.py --daemon
nohup venv/bin/python bot_daemon.py --daemon > bot.log 2>&1 &

# Test 1 tin nhắn tự nhập, không cần chờ Slack (--no-slack để chỉ in ra terminal)
venv/bin/python bot_daemon.py --test "Candidate x@y.com bị lỗi khi move sang Matchmaker" --sender "Simone Blackburn"

# Menu test với các tin nhắn mẫu thực tế
venv/bin/python manual_test.py [--no-slack]
```

---

## 5. Cấu trúc thư mục

```
slack-issue-investigator/
├── bot_daemon.py              # Entrypoint: vòng poll, triage -> ack -> điều tra -> báo cáo
├── config.py                  # Đọc cấu hình từ env / .env, có giá trị mặc định
├── cli_agents.py              # Chuỗi agent agy -> Claude CLI: prompt, phát hiện rate limit, fallback
├── schema_triage.json         # Output schema bước phân loại nhanh
├── schema_investigation.json  # Output schema bước điều tra sâu
├── notifier.py                # DM "đang xử lý", báo cáo sự cố, cảnh báo hết model
├── slack_client.py            # Wrapper Slack Web API (đọc channel, DM, chat.update, upload file)
├── slack_formatter.py         # Block Kit / plain text / Markdown cho báo cáo
├── db_query.py                # CLI tra cứu DB Production read-only cho agent
├── db_executor.py             # Kết nối Postgres (+ SSH tunnel) và guardrail query
├── manual_test.py             # Test thủ công với tin nhắn mẫu
├── classifier.py              # (legacy) Phân loại qua Gemini API, không nằm trong luồng chính
├── investigator.py            # (legacy) Điều tra qua Gemini API, không nằm trong luồng chính
├── .env.example               # Mẫu biến môi trường
└── state.json                 # (runtime, không commit) cursor tin đã xử lý + tin đang dở
```
