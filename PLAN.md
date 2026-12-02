# PLAN – AI Incident Assistant (đa dự án)

> Tài liệu này dành cho session implement. Đọc hết trước khi code.

## 0. Bối cảnh

- Project này được copy từ `~/projects/slack-issue-investigator`, là bot đang chạy production cho CRS (gap-web-backend / gap-web-frontend). Code gốc lấy từ commit `147c3b1` (PR #1 của repo cũ).
- **Không được ảnh hưởng bot cũ.** `.env` ở đây vẫn dùng chung Slack token, channel, người nhận DM và DB với bot đang chạy. Trong lúc dev:
  - chỉ chạy `--test "..." --no-slack`, hoặc
  - đổi `SLACK_CHANNEL_ID` / `SLACK_ADMIN_USER_ID` sang channel và user test.
  - **Không** chạy `--daemon` / `--once` với channel thật: state đang trống nên bot sẽ xử lý lại tin cũ và gửi DM trùng.
- Repo này chưa có remote (đã gỡ `origin` để không push nhầm lên repo cũ).
- Không thêm dòng `Co-Authored-By` hay attribution Claude vào commit/PR.

### Luồng hiện tại

`bot_daemon.py` poll Slack → `triage` (`schema_triage.json`) → DM "đang xử lý" → `triage_and_investigate` (`schema_investigation.json`) → `review_investigation` (`schema_review.json`, Claude, tối đa N vòng) → gửi báo cáo (Block Kit + file `.md`) → sửa tin "đang xử lý" sang trạng thái cuối.

Agent là CLI headless (`agy`, fallback `claude`) gọi bằng `subprocess`. Xem `cli_agents.py`: `CLIAgent`, `AgentChain`, `build_agent_chain`.

### Vấn đề cần giải quyết

Mọi thứ đang gắn cứng vào CRS:
- Prompt (`build_prompt`, `build_review_prompt`) viết thẳng tên hệ thống, bảng, file PHP và log group `/ecs/gap-production-ecs`.
- `config.py`: chỉ có một channel, một bộ `workspaces.backend/frontend`, một DB.
- `db_query.py` / `db_executor.py` đọc thẳng `DB_*` từ `.env`.
- Báo cáo và tin trả lời khách dính chung trong `full_markdown_report` (mục C).

## 1. Mục tiêu

Tách **lõi xử lý sự cố** (pipeline, agent, Slack, guardrail) khỏi **kiến thức riêng từng dự án**. Khi đó CRS và Abiliti CRM, cùng các dự án sau này, chỉ khác nhau ở cấu hình và tài liệu nghiệp vụ.

Nguyên tắc:
1. AI chỉ đọc. Mọi hành động ghi đều phải có người duyệt, và **AI không bao giờ tự chạy SQL ghi dữ liệu**.
2. Thứ tự ưu tiên cách xử lý: UI/role có sẵn → command có sẵn → SQL hotfix (chỉ khi bất khả kháng) → sửa code triệt để.
3. Báo cáo nội bộ (tiếng Việt, chi tiết) và tin trả lời khách (tiếng Anh, ngắn, gửi được ngay trên Slack) là hai output riêng.
   **Bot chỉ gợi ý tin trả lời cho dev (qua DM hoặc channel nội bộ, xem 1.5), không bao giờ đăng vào channel/thread của khách.** Dev tự copy và trả lời khách.
4. Chỉ đổi prompt hoặc model khi có bộ test đánh giá để so sánh (giai đoạn 2).

---

## 2. Giai đoạn 1 – Cấu hình theo dự án, tin trả lời khách, kho sự cố và follow-up thread

### 1.1 Cấu trúc thư mục mới

```
ai-incident-assistant/
├── main.py                      # entrypoint (thay bot_daemon.py): --project, --test, --once, --daemon
├── core/
│   ├── config.py                # env helpers + load_project(name) -> ProjectConfig (dataclass)
│   ├── pipeline.py              # triage -> ack -> investigate -> review -> report (tách từ bot_daemon.run_triage_cycle)
│   ├── agents.py                # CLIAgent, ClaudeAgent, AntigravityAgent, AgentChain (từ cli_agents.py)
│   ├── prompts.py               # render template + chèn project context
│   ├── state.py                 # load/save state theo project: state/<project>.json
│   ├── slack_client.py
│   ├── slack_formatter.py
│   └── notifier.py
├── tools/
│   ├── db_query.py              # CLI read-only, nhận --project
│   └── db_executor.py           # guardrail giữ nguyên, nhận config DB từ project
├── prompts/
│   ├── triage.md
│   ├── investigate.md
│   └── review.md
├── schemas/
│   ├── triage.json
│   ├── investigation.json
│   └── review.json
├── projects/
│   ├── crs/
│   │   ├── project.yaml
│   │   └── knowledge/           # tài liệu nghiệp vụ, agent đọc khi điều tra
│   │       ├── overview.md      # hệ thống, module, thuật ngữ (MM, RTW, OnePay, GBG...)
│   │       ├── data-model.md    # bảng/cột quan trọng (candidates, progresses, candidate_bank_accounts...)
│   │       ├── roles-and-ui.md  # role nào làm được gì trên UI (Consultant, Compliance, Admin)
│   │       └── runbook.md       # các ca hay gặp + cách xử lý đã xác nhận
│   └── _template/               # mẫu để onboard dự án mới
└── state/                       # runtime, gitignore
```

Xóa `classifier.py`, `investigator.py` (legacy Gemini API, không còn dùng) và `requirements` cho Gemini nếu có.

### 1.2 `project.yaml`

Chỉ chứa cấu hình. **Secret để trong `.env`**, yaml chỉ ghi tên biến môi trường.

```yaml
name: crs
display_name: "CRS (GAP Personnel)"
slack:
  channels: ["C058U2VNY2F"]
  report:                        # nơi nhận báo cáo, xem 1.5
    mode: dm                     # dm | channel | both
    dm_user_ids: ["U0BU64R6VFH"]
    channel_id: ""               # channel NỘI BỘ của team, bắt buộc khi mode=channel/both
    mention_user_ids: []         # tag ai khi đăng vào channel (để trống = không tag)
  alerts:                        # cảnh báo vận hành (hết model, lỗi bot), tách khỏi báo cáo
    dm_user_ids: ["U0BU64R6VFH"]
  team_user_ids: ["U0BU64R6VFH"]   # dev/nội bộ: reply của họ trong thread khách là dev_reply, không phải tin khách
  followup_days: 7
  resolve_reactions: [white_check_mark, heavy_check_mark, ballot_box_with_check, ok_hand]
  resolve_on_customer_message: true   # false: chỉ đóng ca bằng reaction trên tin báo cáo của bot
  read_token_env: SLACK_READ_TOKEN
  send_token_env: SLACK_SEND_TOKEN
languages:
  report: vi
  client_reply: en
workspaces:                      # repo agent được đọc (--add-dir)
  backend: ~/projects/gap-web-backend
  frontend: ~/projects/gap-web-frontend
code_hints:                      # gợi ý nơi tìm code, đưa vào prompt
  - "Backend Laravel: app/Services/, app/Http/Controllers/Api/<Role>/, app/Console/Commands/"
  - "Frontend: gap-frontend/.../Body/, components theo từng bước registration"
database:
  enabled: true
  engine: postgres
  host_env: CRS_DB_HOST
  port_env: CRS_DB_PORT
  name_env: CRS_DB_NAME
  user_env: CRS_DB_USER
  password_env: CRS_DB_PASSWORD
  ssh:                           # tùy chọn
    enabled_env: CRS_DB_SSH_ENABLED
    host_env: CRS_DB_SSH_HOST
    # ...
logs:
  - type: cloudwatch
    log_group: /ecs/gap-production-ecs
    region: eu-west-2
fix_priority: [ui, command, sql, code]
knowledge_dir: knowledge
```

Ghi chú:
- Đổi tên biến DB trong `.env` sang có prefix dự án (`CRS_DB_*`). Cập nhật `.env.example`.
- Cấu hình agent (model, effort, timeout, order, review) vẫn là cấu hình chung trong `.env`. Cho phép `project.yaml` ghi đè bằng khối `agent:` (tùy chọn).
- Cần thêm `pyyaml` vào `requirements.txt`.

### 1.3 Prompt template

- Chuyển `build_prompt`, `build_triage_prompt`, `build_review_prompt` thành `prompts/*.md` với placeholder kiểu `{{project.display_name}}`, `{{code_hints}}`, `{{db_tool_cmd}}`, `{{log_sources}}`, `{{fix_priority}}`, `{{knowledge_index}}`, `{{sender}}`, `{{message}}`. Dùng `string.Template` hoặc thay thế đơn giản, không cần Jinja.
- **Không nhét toàn bộ knowledge vào prompt.** Chỉ đưa danh sách file kèm mô tả một dòng, và dặn agent đọc file liên quan (thêm `projects/<name>/knowledge` vào `--add-dir`). Riêng `overview.md` ngắn thì có thể chèn thẳng.
- Phần CRS-specific trong prompt hiện tại (MatchMaker sync, `api_result_logs`, `job_logs`, các file Service) chuyển sang `projects/crs/knowledge/`.
- Lệnh DB trong prompt đổi thành `<venv python> tools/db_query.py --project crs "SELECT ..."`.
- Lệnh log: render từ `logs` trong yaml. Giai đoạn 1 chỉ hỗ trợ `cloudwatch`, giữ ví dụ Logs Insights như prompt hiện tại.

### 1.4 Tách tin trả lời khách

- `schemas/investigation.json`: thêm trường `client_reply` (string). Đây là tin ngắn cho Slack, khoảng 3–6 câu, bằng `languages.client_reply`, **không** chứa tên file, bảng hay code nội bộ, và không lặp lại PII (email, tên đầy đủ) nếu không cần. Khi `need_user_input=true`, tin này chính là câu hỏi cho khách.
- Bỏ mục C khỏi `full_markdown_report` (mục 4 chỉ còn A và B).
- `schemas/review.json`: `updated_investigation` cũng có `client_reply`. Reviewer phải kiểm tra tin trả lời khớp với kết luận và đủ ngắn.
- `notifier`: sau báo cáo, gửi **một tin riêng** (reply trong thread của báo cáo, ở nơi nhận báo cáo theo 1.5), chỉ chứa `client_reply` trong code block để copy nhanh, kèm link tới tin gốc của khách (`chat.getPermalink`) để dev mở thread và tự trả lời. Bot không đăng gì vào channel khách.

Ví dụ chuẩn, lấy từ ca thật ngày 2026-12-02:
> Hi Brian, we've checked, and no reset is needed. The "No" was only saved as progress and never submitted, so the section isn't locked. Could you ask the candidate to log out and back in (or refresh the page), go to **Financial Information**, select **"Yes"**, enter their bank details and NI number, then click **Submit**? If they still can't enter it, send us a screenshot and we'll take a look. 🙏

Đưa ví dụ này vào `prompts/investigate.md` làm mẫu giọng văn.

### 1.5 Chạy nhiều dự án

- `main.py --project crs` chạy một dự án. `main.py --all` loop qua mọi thư mục `projects/*/` (bỏ `_template`) có `enabled: true`.
- State tách theo dự án: `state/<project>.json`. State chỉ giữ cursor poll và `last_no_model_alert_ts`; tin đang xử lý dở (`pending` cũ) chuyển sang `incidents.status` (1.6). Mỗi channel có cursor riêng nếu dự án có nhiều channel.
- Mỗi tin và báo cáo phải ghi rõ tên dự án.

**Nơi nhận báo cáo (cấu hình `slack.report` trong `project.yaml`):**
- `mode: dm`: như hiện tại, gửi DM cho từng user trong `dm_user_ids`.
- `mode: channel`: đăng vào `channel_id` (channel nội bộ của team) để cả team cùng thấy. Có thể tag `mention_user_ids` ở tin đầu.
- `mode: both`: gửi cả hai.
- Tạo interface chung `ReportDestination` trong `core/notifier.py`, gồm `post`, `update`, `reply_in_thread`, `upload_file`, với hai cài đặt là DM và channel. Pipeline không biết mình đang gửi vào đâu.
- Mọi tin của một ca nằm trong **cùng một thread** ở nơi nhận: tin "đang xử lý" là tin gốc (được sửa thành trạng thái cuối), báo cáo, tin gợi ý trả lời, follow-up (1.7) và feedback (2.1) đều là reply trong thread đó. Lưu `(destination, channel, ts)` của tin gốc vào incident. Nếu `mode=both` thì lưu cả hai.
- **Guardrail:** khi load config, báo lỗi và không chạy nếu `report.channel_id` trùng với một channel khách trong `slack.channels`. Bot không bao giờ đăng báo cáo vào channel khách.
- Bot phải là thành viên của channel nội bộ (`/invite @meow`). Nếu channel là private thì bot cần `groups:history` để đọc feedback trong thread, scope này đã có.
- Cảnh báo vận hành (hết model, lỗi bot) đi theo `slack.alerts`, mặc định DM admin, để không làm loãng channel báo cáo.
- Báo cáo đăng vào channel thì nhiều người xem được, nên áp dụng che PII (mục 6) cho cả nội dung báo cáo, không chỉ ở tầng tool.
- `.env` giữ biến tương thích cũ (`SLACK_ADMIN_USER_ID`) làm mặc định cho `dm_user_ids` nếu yaml không khai báo.

### 1.6 Kho lưu sự cố (nền cho bộ nhớ và follow-up)

Không phụ thuộc UI. Mọi ca đều được lưu từ giai đoạn 1, kể cả khi chưa dùng để tìm ca tương tự.

SQLite `data/incidents.db` (gitignore), truy cập qua `core/incident_store.py`:

- `incidents`: `id`, `project`, `channel_id`, `thread_ts` (ts tin gốc của khách), `permalink`, `sender`, `status` (`open` / `resolved` / `not_issue`), `summary`, `created_at`, `updated_at`, `last_seen_reply_ts`, `followup_until` (hạn theo dõi thread), `agent_session_id` (tùy chọn, xem 1.7).
- `incident_events`: dòng thời gian của ca, gồm `incident_id`, `type`, `author`, `ts`, `content` (text/JSON), `model`, `elapsed`. Các `type`:
  - `customer_message`: tin gốc và các reply của khách trong thread
  - `dev_reply`: reply của dev trong thread khách (chính là bản dev thực sự gửi)
  - `investigation`: kết quả điều tra/review (JSON đầy đủ + markdown report)
  - `suggested_reply`: tin gợi ý đã gửi cho dev
  - `feedback`: xác nhận/sửa/sai từ dev (xem 2.1)
  - `resolution`: kết luận cuối và cách xử lý thật
- Thêm bảng FTS5 trên `summary` + nội dung tin khách + root cause để tìm kiếm (dùng ở 2.2).
- Lưu thêm `audit`: các query DB/log agent đã chạy trong mỗi lần điều tra (nếu lấy được từ output agent).

Pipeline hiện tại ghi vào store ở mỗi bước: tạo incident khi triage `is_issue=true`, thêm event khi có kết quả điều tra/review và khi gửi tin tới nơi nhận báo cáo. `state/<project>.json` chỉ còn giữ cursor poll; `pending` chuyển sang `incidents.status`.

### 1.7 Theo dõi reply trong thread (follow-up)

Vấn đề hiện tại: khách thường trả lời thêm trong thread (bổ sung thông tin, báo vẫn lỗi, hỏi tiếp). Bot chỉ đọc tin top-level nên dev phải copy tay thread và báo cáo `.md` cũ sang một phiên khác.

**Tự động theo dõi:**
- Mỗi chu kỳ poll, với các incident `open` còn trong `followup_until` (mặc định 7 ngày, cấu hình được), gọi `conversations.replies` với `oldest=last_seen_reply_ts` để lấy reply mới. Dùng thêm `reply_count` / `latest_reply` trong `conversations.history` để bỏ qua thread không có gì mới.
- Phân loại reply mới:
  - reply của dev (user ID nằm trong `slack.team_user_ids` của `project.yaml`) → lưu `dev_reply`, **không** điều tra lại;
  - reply của khách → lưu `customer_message`, rồi chạy bước triage nhỏ: *thêm thông tin / vẫn lỗi / câu hỏi mới / xác nhận đã ổn / chỉ cảm ơn*.
- Gom reply (debounce): chỉ xử lý khi thread im lặng ≥ N phút (mặc định 5), tránh điều tra từng tin khi khách gõ nhiều tin liền.
- *Xác nhận đã ổn* hoặc *chỉ cảm ơn* → không điều tra. Chỉ gửi tin ngắn "khách xác nhận đã ổn" vào thread báo cáo và gợi ý đóng ca.
- Các loại còn lại → chạy **follow-up investigation**.

**Follow-up investigation:**
- Prompt mới `prompts/followup.md`, context gồm: tin gốc, kết quả điều tra trước (JSON + markdown), toàn bộ transcript thread (đánh dấu khách/dev, theo thứ tự thời gian), và các reply mới cần xử lý.
- Output (schema `schemas/followup.json`): `what_changed` (thông tin mới làm thay đổi gì so với kết luận trước), `updated_root_cause` (null nếu không đổi), `additional_findings`, `updated_action_plan`, `client_reply`, `need_user_input`, `full_markdown_report` (bản đầy đủ mới, để thay file `.md` cũ).
- Review áp dụng như điều tra lần đầu.
- Gửi cho dev: reply **trong thread của báo cáo cũ** ở nơi nhận báo cáo (dùng `ts` đã lưu), gồm tóm tắt thay đổi + `client_reply` mới trong code block + link thread khách + file `.md` cập nhật.
- Tối ưu (tùy chọn): Claude CLI trả về `session_id`. Lưu vào `incidents.agent_session_id` và follow-up bằng `--resume` để agent nhớ những gì đã đọc. Luôn có đường dự phòng là dựng lại context từ store, vì session có thể hết hạn hoặc agent khác (agy) không hỗ trợ.

**Kích hoạt thủ công** (cho thread cũ hoặc ca bot chưa từng xử lý):
- `main.py --project crs --thread <permalink>`: đọc toàn bộ thread, tạo incident nếu chưa có, chạy điều tra (lần đầu) hoặc follow-up (nếu đã có incident).
- Thêm `--force` để chạy follow-up ngay cả khi reply cuối là của dev.

**Đóng ca:**
- Dev thả reaction ✅ (cấu hình được) vào tin gốc của khách → `status=resolved`. Bot đọc reaction qua polling (`reactions.get`), không cần Socket Mode.
- Hết `followup_until` mà không có reply mới → tự `resolved`, đánh dấu `auto_closed`.

Scope Slack: đã đủ (user token có `groups:history`, `reactions:read`, `im:history`; bot token đã thêm `im:history`, `groups:history`, có sẵn `reactions:read`, `chat:write.public`). Bot **không** được mời vào channel khách; đọc channel khách vẫn bằng user token.

### 1.8 Tiêu chí hoàn thành giai đoạn 1

- [ ] `main.py --project crs --test "<tin mẫu>" --no-slack` cho kết quả tương đương bot cũ trên các tin mẫu trong `manual_test.py`, và có thêm `client_reply` riêng.
- [ ] Mỗi ca được ghi vào `incidents.db` với đủ event.
- [ ] `main.py --project crs --thread <permalink> --no-slack` trên một thread thật có reply của khách cho ra follow-up đúng context (nêu được điều gì đã thay đổi so với báo cáo trước).
- [ ] Không còn chuỗi CRS-specific nào trong `core/`, `prompts/`, `tools/` (kiểm tra bằng grep `gap-|CRS|MatchMaker|/ecs/`).
- [ ] `tools/db_query.py --project crs "SELECT 1"` chạy được, guardrail cũ giữ nguyên (chỉ SELECT/WITH, read-only session, timeout, LIMIT, mask).
- [ ] Tạo dự án mới chỉ cần copy `projects/_template/`, điền yaml và knowledge, thêm secret vào `.env`. Không phải sửa code.
- [ ] README viết lại cho cấu trúc mới.

---

## 3. Giai đoạn 2 – Bộ nhớ sự cố, feedback và đánh giá

### 2.1 Feedback qua Slack, không cần Socket Mode hay UI

Bot **không** đăng vào channel khách. Feedback lấy từ những tín hiệu dev vẫn tạo ra khi làm việc bình thường, đọc bằng polling:

- **Bản dev thực sự gửi khách**: đã có sẵn từ `dev_reply` trong thread (1.7). So với `suggested_reply` để biết dev dùng nguyên, sửa ít hay viết lại.
- **Đúng/sai của kết luận**: dev reply trong thread báo cáo (DM hoặc channel nội bộ), ví dụ:
  - `ok` hoặc reaction 👍 trên tin báo cáo → kết luận đúng;
  - `sai: <kết luận và cách xử lý đúng>` → lưu `feedback` + `resolution`;
  - `note: <ghi chú>` → lưu thêm thông tin cho ca.
  Bot đọc thread bằng `conversations.replies` (`im:history` cho DM, `groups:history`/`channels:history` cho channel). Ở channel, chỉ tính feedback của user trong `team_user_ids`.
- **Đóng ca**: reaction ✅ trên tin gốc của khách (1.7).
- Ca chỉ được coi là **đã xác nhận** (dùng cho 2.2 và eval) khi có feedback `ok`/`sai` hoặc có `resolution`.

### 2.2 Dùng bộ nhớ sự cố khi điều tra

- Khi có ca mới: tìm top-k ca tương tự cùng dự án bằng FTS5 trong `incidents.db`, chỉ lấy ca **đã xác nhận**, rồi chèn tóm tắt (tin gốc, root cause đúng, cách xử lý, tin đã trả lời khách) vào prompt. Embedding để sau nếu FTS không đủ tốt.
- `main.py --project crs --suggest-runbook`: agent đề xuất bổ sung `knowledge/runbook.md` từ các ca đã xác nhận. Người duyệt rồi mới commit.
- Import ca cũ: script đọc lịch sử DM báo cáo của bot cũ (hoặc các file `.md` đã lưu) để nạp vào store, đánh dấu chưa xác nhận cho tới khi dev duyệt.

### 2.3 Bộ test đánh giá

- `evals/<project>/cases/*.yaml`: tin gốc, root cause đúng, cách xử lý đúng, những điều agent không được đề xuất (ví dụ "không đề xuất SQL reset").
- `evals/run.py --project crs [--model ...]`: chạy toàn bộ, dùng LLM-judge chấm theo rubric, xuất bảng điểm độ chính xác, thời gian và chi phí ước tính.
- Lấy 20–30 ca cũ từ lịch sử DM hoặc báo cáo của bot cũ. Ca Financial Information ngày 2026-12-02 là ca đầu tiên.

### 2.4 Chuyển sang Claude Agent SDK và MCP tools

- Thay `subprocess` CLI bằng Claude Agent SDK (Python). Dùng structured output theo schema, giới hạn quyền tool (chỉ đọc file, chỉ chạy các tool cho phép), và hook chặn lệnh ghi (`aws ... create/update/delete`, `psql`, `artisan`...).
- Đóng gói các tool thành MCP server nội bộ: `db_query` (theo dự án), `logs_query` (CloudWatch, sau này Sentry...), `incident_search` (bộ nhớ sự cố). Guardrail và che PII nằm ở tầng tool.
- Giữ `agy` làm fallback qua interface chung nếu vẫn cần.
- *Cần quyết định:* cách xác thực khi chạy tự động trên server (API key hay token hiện tại). Kiểm tra điều khoản sử dụng trước khi chọn.

---

## 4. Giai đoạn 3 – Onboard Abiliti CRM

Đây là dự án thứ hai, dùng để kiểm chứng kiến trúc có tách đúng không. Có thể làm ngay sau giai đoạn 1 nếu đã có đủ thông tin.

Cần thu thập:
- [ ] Stack: ngôn ngữ/framework, repo backend/frontend nằm ở đâu.
- [ ] DB: engine (Postgres/MySQL?), có read replica hay user read-only không, có cần SSH tunnel không. Nếu không phải Postgres, `db_executor` cần thêm driver tương ứng.
- [ ] Log: CloudWatch, Sentry hay nơi khác.
- [ ] Khách báo lỗi qua kênh nào (Slack channel nào, hay email/ticket).
- [ ] Ngôn ngữ trả lời khách.
- [ ] Các role và màn hình admin, và các command vận hành có sẵn.

Tiêu chí: onboard Abiliti **không cần sửa `core/`**. Nếu phải sửa, đó là dấu hiệu abstraction chưa đúng, cần sửa lại cho tổng quát.

## 5. Giai đoạn 4 – Web UI, hành động có kiểm soát và thống kê

Slack vẫn là kênh thông báo chính. Web UI chỉ bổ trợ cho những việc Slack làm kém, và đọc từ `incidents.db` có sẵn. Làm khi team dùng đông hơn hoặc khi feedback qua Slack thấy không đủ.

- Stack: FastAPI + Jinja/HTMX (render ở server), cùng repo Python.
- Trang mỗi ca: báo cáo đầy đủ, dòng thời gian thread (khách/dev/AI), các query DB/log agent đã chạy, form feedback, các ca tương tự.
- Danh sách và tìm kiếm ca, sửa knowledge/runbook, kết quả eval, dashboard.
- Tin báo cáo trên Slack thêm link "Xem chi tiết" tới trang của ca.
- Bắt buộc có đăng nhập (Sign in with Slack hoặc chỉ truy cập qua VPN/mạng nội bộ) vì hiển thị dữ liệu production. Chạy trên server cố định.

Hành động và thống kê:
- Tạo ticket Jira/Linear từ báo cáo, kèm đề xuất sửa code. Tùy chọn mở PR nháp.
- Gọi API admin có sẵn của hệ thống sau khi người duyệt, với whitelist hành động theo từng dự án trong `project.yaml`.
- Dashboard: số ca theo dự án/loại, thời gian phản hồi đầu tiên, tỷ lệ AI đúng, những loại lỗi lặp lại nhiều để ưu tiên sửa tận gốc.

---

## 6. Bảo mật và vận hành

- Che PII (email, số điện thoại, số tài khoản, NI number...) ở tầng tool trước khi đưa vào model. Báo cáo nội bộ có thể giữ ID, hạn chế lộ email và họ tên đầy đủ.
- Audit log: ghi mọi query DB và log mà agent đã chạy, theo từng ca.
- Không đọc `.env` hay credentials từ phía agent. Giữ quy tắc hiện có trong prompt và thêm hook chặn ở giai đoạn 2.
- Khi chuyển lên chạy thật: chạy trên server hoặc container thay vì máy cá nhân, quản lý secret tập trung, có health check và cảnh báo khi bot chết.

## 7. Thứ tự làm cho session tiếp theo

1. Tạo cấu trúc thư mục (1.1) và di chuyển file, giữ code chạy được sau mỗi bước, commit nhỏ.
2. `core/config.py` + `projects/crs/project.yaml` + `_template/` (1.2).
3. `tools/db_query.py --project` (đổi biến DB sang prefix `CRS_`).
4. Prompt template và knowledge CRS (1.3). Chuyển nội dung CRS-specific từ `cli_agents.py` sang knowledge.
5. Thêm `client_reply` vào schema, notifier và review (1.4).
6. `main.py` đa dự án + state theo dự án (1.5).
7. `core/incident_store.py` + ghi event trong pipeline (1.6).
8. Follow-up thread: `--thread <permalink>` thủ công trước, sau đó mới tới tự động theo dõi, debounce và đóng ca bằng reaction (1.7).
9. Chạy kiểm tra theo 1.8, cập nhật README.
