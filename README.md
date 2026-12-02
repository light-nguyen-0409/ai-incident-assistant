# AI Incident Assistant

Bot theo dõi các channel Slack nơi khách báo lỗi. Khi khách cần trợ giúp, bot tự trace code, đối chiếu DB production (read-only) và CloudWatch Logs để tìm root cause, rồi gửi cho dev:
- một **báo cáo nội bộ** (Block Kit + file `.md`),
- một **tin gợi ý trả lời khách** để dev copy và tự trả lời.

**Bot không bao giờ đăng vào channel khách.** Mọi thông báo chỉ gửi tới nơi nhận của team (DM và/hoặc channel nội bộ).

Một bot phục vụ được nhiều dự án. Mỗi dự án là một thư mục trong `projects/` gồm cấu hình và tài liệu nghiệp vụ. Kế hoạch phát triển xem [PLAN.md](PLAN.md).

---

## 1. Luồng xử lý

**Tin mới trong channel khách**
1. **Phân loại nhanh** (`schemas/triage.json`, effort thấp): tin này có phải khách cần trợ giúp không? Không thì bỏ qua. Tin top-level của người trong `team_user_ids` cũng bỏ qua.
2. Tạo **incident** trong `data/incidents.db` và đăng tin gốc "⏳ đang xử lý" ở nơi nhận báo cáo. Mọi thứ về ca này sau đó đều nằm **trong thread của tin này**.
3. **Điều tra** (`prompts/investigate.md`, `schemas/investigation.json`): đọc knowledge của dự án, grep/đọc code, query DB qua `tools/db_query.py`, tra CloudWatch.
4. **Review** bằng Claude (`prompts/review.md`), tối đa `REVIEW_MAX_ROUNDS` vòng.
5. Gửi vào thread: báo cáo, file `.md`, và **tin gợi ý trả lời khách** trong code block kèm link tới tin gốc của khách. Tin gốc được sửa sang trạng thái cuối.

**Reply trong thread của khách (follow-up)**
- Mỗi chu kỳ, bot đọc thread của các ca còn mở (trong `followup_days`).
  - Reply của dev (`team_user_ids`) được lưu là `dev_reply`, tức bản trả lời thật.
  - Reply của khách được lưu và chờ thread im lặng `FOLLOWUP_DEBOUNCE_SECONDS` giây.
- Bot phân loại reply (`prompts/followup_triage.md`):
  - *cảm ơn / đã ổn*: chỉ báo ngắn vào thread báo cáo;
  - *thêm thông tin / vẫn lỗi / câu hỏi mới*: **điều tra follow-up** với toàn bộ thread + kết quả lần trước, rồi gửi phần thay đổi, báo cáo `.md` mới và tin gợi ý trả lời mới vào thread báo cáo.
- Nếu reply cuối cùng là của dev, bot coi như dev đã xử lý và không điều tra lại.

**Đóng ca**: dev thả một trong các reaction `resolve_reactions` vào **tin báo cáo của bot** (DM / channel nội bộ, khách không thấy) hoặc vào tin gốc của khách (nếu `resolve_on_customer_message: true`, chỉ tính người trong `team_user_ids`). Ca cũng tự đóng khi hết `followup_days`.

| Trạng thái tin gốc | Ý nghĩa |
|---|---|
| ⏳ Đang phân tích | Bot đã nhận yêu cầu |
| 🔍 Đang review | Điều tra xong, đang review |
| ✅ Đã phân tích xong | Báo cáo + gợi ý trả lời nằm trong thread |
| ❌ Gửi báo cáo thất bại | Xem log |
| ℹ️ Không phải sự cố | Điều tra sâu kết luận không cần xử lý |
| ⚠️ Tạm dừng | Hết model khả dụng, bot tự thử lại ở chu kỳ sau |

---

## 2. Cài đặt

```bash
python3 -m venv venv
venv/bin/pip install -r requirements.txt
cp .env.example .env    # điền token / secret
venv/bin/python main.py --project crs --check-config
```

Cần có sẵn trên máy:
- CLI `agy` và/hoặc `claude` (mặc định tìm ở `~/.local/bin` hoặc trong `PATH`).
- AWS CLI đã cấu hình, để agent đọc CloudWatch Logs.
- Source code các repo khai báo ở `workspaces` của từng dự án.

### Slack
- `SLACK_READ_TOKEN` (user token `xoxp-...`) đọc channel khách, thread, reaction. Scope: `groups:history`, `channels:history`, `reactions:read`, `users:read`.
- `SLACK_SEND_TOKEN` (bot token `xoxb-...`) gửi DM, gửi tin vào channel nội bộ, sửa tin, upload file. Scope: `chat:write`, `im:write`, `files:write`. Cần thêm `im:history` / `groups:history` nếu muốn đọc feedback trong thread báo cáo (giai đoạn 2).
- Báo cáo vào channel nội bộ (`report.mode: channel|both`): mời bot vào channel đó (`/invite @<bot>`). **Không** mời bot vào channel khách.

---

## 3. Cấu hình

### Chung (`.env`, xem `.env.example`)
Gồm token, model/agent (`AGENT_ORDER`, `CLAUDE_MODEL`, `AGY_MODEL`, effort, timeout), review, `SLACK_POLL_INTERVAL_SECONDS`, `FOLLOWUP_DEBOUNCE_SECONDS`, và secret của từng dự án (ví dụ `CRS_DB_*`).

### Theo dự án (`projects/<name>/project.yaml`)
Xem đầy đủ ở [projects/crs/project.yaml](projects/crs/project.yaml) và mẫu [projects/_template/project.yaml](projects/_template/project.yaml).

| Khóa | Ý nghĩa |
|---|---|
| `slack.channels` | Channel khách cần theo dõi |
| `slack.report.mode` | `dm` \| `channel` \| `both`: nơi nhận báo cáo |
| `slack.report.dm_user_ids` / `channel_id` / `mention_user_ids` | Người nhận DM / channel **nội bộ** / người được tag |
| `slack.report.mask_pii` | Che email/SĐT trong báo cáo. Mặc định bật cho channel, tắt cho DM |
| `slack.alerts.dm_user_ids` | Nhận cảnh báo vận hành (hết model...) |
| `slack.team_user_ids` | Dev/nội bộ: reply của họ là `dev_reply`, tin top-level của họ không được triage |
| `slack.followup_days` | Theo dõi thread khách bao lâu |
| `slack.resolve_reactions`, `slack.resolve_on_customer_message` | Danh sách reaction đóng ca; có tính reaction trên tin gốc của khách hay không |
| `languages.report` / `languages.client_reply` | `vi` / `en`: ngôn ngữ báo cáo và tin trả lời khách |
| `workspaces` | Repo agent được đọc |
| `code_hints` | Gợi ý nơi tìm code, đưa vào prompt |
| `database` | Kết nối DB read-only (chỉ ghi **tên biến env**, không ghi secret) |
| `logs` | Nguồn log (hiện hỗ trợ `cloudwatch`) |
| `fix_priority` | Thứ tự ưu tiên cách xử lý: `ui`, `command`, `sql`, `code` |
| `agent` | (tùy chọn) ghi đè cấu hình agent chung |

**Guardrail:** bot báo lỗi và không chạy nếu `report.channel_id` trùng một channel trong `slack.channels`.

### Knowledge (`projects/<name>/knowledge/*.md`)
`overview.md` được chèn thẳng vào prompt. Các file khác chỉ đưa danh sách để agent tự đọc khi cần: `data-model.md`, `roles-and-ui.md`, `runbook.md`. Mỗi khi xử lý xong một ca đáng nhớ, bổ sung vào `runbook.md`.

### Onboard dự án mới
```bash
cp -r projects/_template projects/<ten>
# sửa project.yaml (name = tên thư mục, enabled: true), điền knowledge/*.md, thêm secret vào .env
venv/bin/python main.py --project <ten> --check-config
venv/bin/python main.py --project <ten> --test "..." --no-slack
```

---

## 4. Cách chạy

```bash
venv/bin/python main.py --list-projects
venv/bin/python main.py --project crs --check-config

# Test 1 tin nhắn tự nhập (--no-slack: chỉ in ra terminal)
venv/bin/python main.py --project crs --test "Candidate x@y.com bị lỗi khi move sang Matchmaker" --sender "Simone Blackburn" --no-slack
venv/bin/python manual_test.py --project crs [--no-slack]     # menu tin nhắn mẫu (projects/crs/test_messages.yaml)

# Điều tra / follow-up thủ công theo permalink một thread Slack
venv/bin/python main.py --project crs --thread "https://<workspace>.slack.com/archives/C.../p..." [--force] [--no-slack]

# Quét 1 lần / chạy liên tục
venv/bin/python main.py --project crs --once
venv/bin/python main.py --all --daemon
nohup venv/bin/python main.py --all --daemon > bot.log 2>&1 &
```

- Lần đầu theo dõi một channel (chưa có `state/<project>.json`), bot **chỉ xử lý tin mới từ thời điểm chạy**. Muốn xử lý cả tin cũ thì thêm `--since-hours N`. `--reset-state` xóa state để lần chạy sau coi như lần đầu.
- `--thread`: thread chưa có incident thì điều tra lần đầu (tin gốc + toàn bộ reply). Đã có incident thì xử lý reply mới của khách, bỏ qua debounce. `--force` chạy follow-up cả khi không có reply mới.

### Kiểm tra không cần Slack/model
```bash
venv/bin/python -m tests.test_pipeline_offline
```

---

## 5. Cấu trúc thư mục

```
ai-incident-assistant/
├── main.py                    # Entrypoint: --project/--all, --test, --thread, --once, --daemon
├── manual_test.py             # Menu test với tin nhắn mẫu của dự án
├── core/
│   ├── config.py              # Cấu hình chung (.env) + load_project() đọc project.yaml, guardrail cấu hình
│   ├── pipeline.py            # Luồng: tin mới, follow-up thread, đóng ca, --thread thủ công
│   ├── agents.py              # Agent CLI (agy/claude), fallback, review
│   ├── prompts.py             # Render prompts/*.md với context dự án
│   ├── incident_store.py      # SQLite: incidents + incident_events + FTS
│   ├── notifier.py            # Gửi tới nơi nhận báo cáo (DM/channel nội bộ), che PII
│   ├── slack_client.py        # Slack Web API
│   ├── slack_formatter.py     # Block Kit / text / Markdown
│   └── state.py               # Cursor poll theo dự án
├── prompts/                   # Template prompt (_context, triage, investigate, review, followup_triage, followup)
├── schemas/                   # JSON schema output của agent
├── tools/
│   ├── db_query.py            # CLI tra cứu DB read-only cho agent: --project <name> "SELECT ..."
│   └── db_executor.py         # Guardrail: chỉ SELECT/WITH, read-only, timeout, LIMIT, mask
├── projects/
│   ├── crs/                   # project.yaml, knowledge/, test_messages.yaml
│   └── _template/
├── tests/                     # Kiểm tra offline
├── state/                     # (runtime) cursor poll từng dự án
└── data/incidents.db          # (runtime) kho sự cố
```
