# CRS – Role và khả năng xử lý có sẵn

Trước khi đề xuất SQL, luôn kiểm tra xem role nào đã làm được việc đó trên UI hoặc bằng command có sẵn.

## Role (controller nằm ở `app/Http/Controllers/Api/<Role>/`)
- **Candidate**: tự khai thông tin registration. Khi chưa bị khóa (`profile_locked` null, job chưa sang MatchMaker) có thể sửa lại các bước.
- **Consultant**: quản lý ứng viên theo chi nhánh, mở khóa pathway, yêu cầu ứng viên cập nhật bank (`requestBankUpdate`, chỉ khi ứng viên đã live trên MatchMaker và đã có bank row).
- **Compliance**: duyệt RTW, có thể nhập UK bank hộ ứng viên qua `PUT /compliance/candidates/{id}/bank-account` (luồng này không chạy GBG).
- **Admin**: quản trị hệ thống.

## Artisan command có sẵn (`app/Console/Commands/`)
Đọc code của command trước khi đề xuất để chắc chắn nó làm đúng việc cần:
`ResetCandidate`, `ResetCandidateDocuments`, `UpdateCandiateProgress`, `UpdateCandiatePassword`, `UpdateUserPassword`,
`SyncCandidatesMatchMakerStatus`, `SyncCandidatesOnPlan`, `SaveContactLogsToMatchMaker`, `PrepareMatchMakerToken`,
`GbgPassportCheckResult`, `GenerateApplicationPack`, `GenerateCandidateDocument`, `ExpireRtwFiles`,
`GatherAlternativeBankAccountInformationFromMails`, `GatherOnePayFromMailsForSpecificDays`, `ArchiveCandidates`, ...

Lưu ý: chạy command trên production là việc của dev, agent chỉ được đề xuất.
