# CRS – Tổng quan hệ thống

> Agent: đọc file này trước. Các file khác trong thư mục `knowledge/` đọc khi liên quan.

CRS là hệ thống tuyển dụng / đăng ký ứng viên của GAP Personnel.
- **gap-web-backend**: Laravel (PHP), kiến trúc `Controller -> FormRequest -> Service -> Repository` (xem `AGENTS.md` trong repo).
- **gap-web-frontend**: React/TypeScript, giao diện cho Candidate, Consultant, Compliance, Admin.
- Khách hàng báo lỗi trên Slack là nhân sự của GAP (consultant, compliance, quản lý chi nhánh như Blackburn...), không phải ứng viên.

## Thuật ngữ
- **Candidate Registration Journey**: các bước ứng viên tự khai thông tin (personal details, RTW, financial information, declaration...). Tiến độ từng bước lưu trong cột JSON `candidates.progresses` (trạng thái `in_progress` / `completed`).
- **RTW (Right To Work)**: kiểm tra quyền làm việc tại UK (share code, passport...). Compliance duyệt.
- **MatchMaker (MM)**: hệ thống bên ngoài nhận ứng viên sau khi đủ điều kiện. Đồng bộ qua `MatchMakerService`.
- **GBG**: dịch vụ kiểm tra danh tính và tài khoản ngân hàng (`GBGIdentificationCheckService`, `GBGBankCheckService`).
- **OnePay**: tài khoản thay thế cho ứng viên **không có UK bank account** (`OnepayService`).
- **Share code**: mã kiểm tra RTW trên gov.uk (`ShareCodeService`).
- **Application pack**: bộ tài liệu PDF sinh cho ứng viên (`ApplicationPackService`).

## Nơi tra cứu thường dùng
- Đồng bộ MatchMaker: bảng `candidates` (`id`, `match_maker_people_number`, `match_maker_status`) đối chiếu `match_maker_candidates` (`peo_no`, `email`, `status`, `db_source`).
- Log gọi API / job: bảng `api_result_logs` (`api_name`, `url`, `type`, `message`, `http_code`, `created_at`), `job_logs` (nếu có).
- Code backend chính: `app/Services/MatchMakerService.php`, `app/Services/CandidateService.php`, `app/Services/RegistrationProgressService.php`, `app/Jobs/...`.
