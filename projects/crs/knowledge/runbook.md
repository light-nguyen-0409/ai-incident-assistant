# CRS – Runbook các ca đã xác nhận

Mỗi ca: dấu hiệu nhận biết → cách kiểm tra → cách xử lý đã được dev xác nhận.

## Ứng viên "đã chọn No" ở Financial Information và không đổi được sang Yes (2026-12-02)
- **Dấu hiệu**: khách báo ứng viên lỡ chọn không có UK bank account, giờ không nhập được thông tin ngân hàng, nhờ reset về "Yes".
- **Kiểm tra**:
  - `candidates.progresses->>'financial_information'` còn `in_progress`? Có dòng `candidate_bank_accounts` không? Có answers nhóm `financial_information_agreement` không?
  - Lựa chọn "No" chỉ được lưu khi **Submit** (`MeBankAccountController::submitFinancialInformation` → `requestOnePayAccount`). "Save progress" không lưu lựa chọn.
  - Frontend chỉ khóa form khi `can_edit_profile=false` hoặc job ở trạng thái MatchMaker / screening call + RRR.
- **Xử lý** (khi chưa Submit): không cần reset dữ liệu. Hướng dẫn ứng viên đăng xuất/đăng nhập lại (hoặc tải lại trang), chọn "Yes", nhập bank details + NI number, bấm **Submit**. Dự phòng: Compliance nhập UK bank hộ.
- **Kiểm tra thêm**: ứng viên có thể đã tự chọn "Yes" và Submit sau khi khách báo (xem `candidate_bank_accounts.created_at` và log `POST /api/candidate/me/bank_account/submit_financial_info`). Khi đó chỉ cần xác nhận với khách. Nếu ứng viên đã Live trên MatchMaker và muốn đổi bank: Consultant bấm "Change Detail" → "Send request" (ứng viên có 24h để nhập lại, chạy lại GBG).
- **Bẫy**: `nationality_code` null làm Submit nhánh OnePay sau khi RTW duyệt lỗi `The nationality code is not valid`.
- **Tin trả lời khách đã dùng**: "Hi Brian, we've checked, and no reset is needed. The "No" was only saved as progress and never submitted, so the section isn't locked. Could you ask the candidate to log out and back in (or refresh the page), go to Financial Information, select "Yes", enter their bank details and NI number, then click Submit? If they still can't enter it, send us a screenshot and we'll take a look."
