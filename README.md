# Slack Issue Triage & Codebase Investigator Bot

Bot tự động giám sát kênh Slack khách hàng (`gappersonnel-nexus`), phân loại các tin nhắn báo lỗi/issue của client bằng **Antigravity CLI `agy`** (fallback **Claude CLI** khi agy hết limit, thứ tự cấu hình qua `AGENT_ORDER` trong `.env`; nếu cả hai đều không dùng được thì gửi cảnh báo Slack "không có model khả dụng"), tự động trace code trong `gap-web-backend` & `gap-web-frontend` để tìm Root Cause và đề xuất phương án xử lý, sau đó gửi báo cáo trực tiếp qua **Slack DM** cho developer (`light.nguyen`).

---

## 1. Cấu hình ban đầu

1. **Token Slack**:
   - Bot tự động đọc `SLACK_BOT_TOKEN` từ file `~/.gemini/config/mcp_config.json` (User Token đã cấp các quyền `groups:read`, `groups:history`, `im:write`, `chat:write`).
   - Bạn cũng có thể tạo file `.env` nếu muốn ghi đè.

2. **Google Gemini API Key**:
   - Tạo file `.env` trong thư mục này:
   ```bash
   cp .env.example .env
   ```
   - Điền API Key lấy miễn phí từ [Google AI Studio](https://aistudio.google.com/app/apikey):
   ```env
   GEMINI_API_KEY=AIzaSy...
   ```

---

## 2. Cách chạy

### Chạy thử nghiệm 1 lần (Single Run / Test mode):
```bash
python3 bot_daemon.py --once
```

### Chạy lại từ đầu (bỏ qua lịch sử đã đọc trước đó):
```bash
python3 bot_daemon.py --reset-state --once
```

### Chạy nền liên tục (Daemon mode - poll mỗi 60s):
```bash
python3 bot_daemon.py --daemon
```

Hoặc chạy ngầm qua nohup:
```bash
nohup python3 bot_daemon.py --daemon > bot.log 2>&1 &
```

---

## 3. Cấu trúc thư mục

```
~/projects/slack-issue-investigator/
├── config.py           # Đọc cấu hình từ env / .env (có giá trị mặc định, xem .env.example)
├── state.json          # Lưu timestamp cursor tin nhắn đã xử lý (tránh duplicate)
├── bot_daemon.py       # Main entrypoint
├── cli_agents.py       # Chuỗi model: agy -> Claude CLI (phát hiện rate limit, fallback)
├── notifier.py         # Gửi báo cáo sự cố / cảnh báo hết model qua Slack DM
├── slack_client.py     # Wrapper gọi Slack REST API
├── classifier.py       # Phân loại tin nhắn & trích xuất metadata lỗi qua Gemini
├── investigator.py     # Quét code backend/frontend & phân tích root cause
└── formatter.py        # Tạo giao diện thông báo Slack Block Kit
```
