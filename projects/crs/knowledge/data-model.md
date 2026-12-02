# CRS – Bảng và cột quan trọng

> Chưa chắc cấu trúc bảng thì query `information_schema.columns` trước khi viết câu SELECT.

| Bảng | Ghi chú |
|---|---|
| `candidates` | Ứng viên. `id`, `email`, `nationality_code`, `profile_locked`, `match_maker_people_number`, `match_maker_status`... Cột JSON `progresses` lưu tiến độ từng bước registration (ví dụ `progresses->>'financial_information'`: `in_progress` / `completed`). |
| `candidate_jobs` | Ứng viên ứng tuyển job. Có `status` (ví dụ `interview`, `screening_call`, `matchmaker`...). |
| `candidate_bank_accounts` | Thông tin ngân hàng. Có `is_uk_bank_account`; với ứng viên chọn OnePay có thể có dòng alternative bank. |
| `answers` / `questions` | Câu trả lời theo nhóm câu hỏi (ví dụ nhóm `financial_information_agreement` cho OnePay). |
| `match_maker_candidates` | Bản ghi phía MatchMaker để đối chiếu đồng bộ. |
| `api_result_logs` | Log kết quả gọi API bên thứ ba (GBG, OnePay, MatchMaker...). Cột: `api_name`, `url`, `type`, `message`, `http_code`, `created_at` (không có `endpoint`/`status_code`). |
| `job_logs` | Log job nền (kiểm tra bảng có tồn tại trước khi query). |

Bảng bị chặn bởi guardrail: `oauth_access_tokens`, `oauth_refresh_tokens`, `personal_access_tokens`, `sessions`, `failed_jobs`.
