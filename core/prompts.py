"""Render prompt từ template trong `prompts/*.md` với context của từng dự án.

Placeholder dạng `{{ten_bien}}`. Thiếu biến -> báo lỗi ngay để không gửi prompt hỏng cho agent.
"""
import json
import os
import re
import sys
from typing import Any, Dict, List, Optional

from core.config import LANGUAGE_NAMES, PROMPTS_DIR, ROOT_DIR, ProjectConfig

_PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")

FIX_PRIORITY_LABELS = {
    "ui": "Thao tác qua UI / quy trình vận hành có sẵn (kể cả qua role khác như Compliance/Admin)",
    "command": "Chạy command vận hành có sẵn (Artisan/CLI...)",
    "sql": "Hotfix SQL trực tiếp trên DB (chỉ khi các cách trên không làm được, nêu rõ lý do)",
    "code": "Sửa code triệt để",
}

DEFAULT_CLIENT_REPLY_EXAMPLE = (
    "Hi Brian, we've checked, and no reset is needed. The \"No\" was only saved as progress and never submitted, "
    "so the section isn't locked. Could you ask the candidate to log out and back in (or refresh the page), go to "
    "Financial Information, select \"Yes\", enter their bank details and NI number, then click Submit? If they still "
    "can't enter it, send us a screenshot and we'll take a look."
)


class PromptError(ValueError):
    pass


def _venv_python() -> str:
    venv_py = os.path.join(ROOT_DIR, "venv", "bin", "python")
    return venv_py if os.path.exists(venv_py) else (sys.executable or "python3")


def render(template_name: str, ctx: Dict[str, Any]) -> str:
    path = os.path.join(PROMPTS_DIR, template_name)
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()

    missing: List[str] = []

    def repl(m: "re.Match[str]") -> str:
        key = m.group(1)
        if key not in ctx:
            missing.append(key)
            return m.group(0)
        return str(ctx[key])

    out = _PLACEHOLDER_RE.sub(repl, text)
    if missing:
        raise PromptError(f"Template {template_name} thiếu biến: {', '.join(sorted(set(missing)))}")
    return out


def _first_line_description(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    return line.lstrip("#").strip()
    except OSError:
        pass
    return ""


class ProjectPrompts:
    """Dựng context cố định của dự án một lần, rồi render các loại prompt."""

    def __init__(self, project: ProjectConfig):
        self.project = project
        self.db_tool_cmd = f"{_venv_python()} {os.path.join(ROOT_DIR, 'tools', 'db_query.py')} --project {project.name}"
        self._base = self._build_base_context()

    # ----- context chung -----
    def _knowledge(self) -> Dict[str, str]:
        kdir = self.project.knowledge_dir
        overview = "(chưa có overview.md)"
        index_lines: List[str] = []
        if os.path.isdir(kdir):
            for name in sorted(os.listdir(kdir)):
                fpath = os.path.join(kdir, name)
                if not name.endswith(".md") or not os.path.isfile(fpath):
                    continue
                if name == "overview.md":
                    with open(fpath, "r", encoding="utf-8") as f:
                        overview = f.read().strip()
                    continue
                index_lines.append(f"- `{fpath}`: {_first_line_description(fpath)}")
        return {
            "knowledge_overview": overview,
            "knowledge_index": "\n".join(index_lines) or "- (không có)",
        }

    def _log_section(self) -> str:
        if not self.project.logs:
            return "- (Dự án chưa cấu hình nguồn log.)"
        lines = []
        for log in self.project.logs:
            group = log.get("log_group")
            region = log.get("region")
            region_flag = f" --region {region}" if region else ""
            desc = log.get("description") or "Log production"
            lines.append(
                f"- CloudWatch Logs – {desc}: log group `{group}`{f' (region {region})' if region else ''}, AWS CLI đã cấu hình sẵn (chỉ đọc).\n"
                f"  Ví dụ Logs Insights:\n"
                f"    QUERY_ID=$(aws logs start-query{region_flag} --log-group-name \"{group}\" --start-time $(date -v-3d +%s) --end-time $(date +%s) "
                f"--query-string \"fields @timestamp, @message | filter @message like /<email hoặc từ khóa>/ | sort @timestamp desc | limit 50\" --output text); "
                f"sleep 5; aws logs get-query-results{region_flag} --query-id \"$QUERY_ID\"\n"
                f"  Dùng log để tìm: lỗi/exception, HTTP status từ API bên thứ ba, ID đối tượng, thời điểm xảy ra, số lượng lỗi diện rộng."
            )
        return "\n".join(lines)

    def _db_section(self) -> str:
        db = self.project.resolve_db_settings()
        if not db.get("enabled"):
            return "- Database production: dự án chưa bật truy vấn DB."
        return (
            f"- Database production ({db.get('engine', 'postgres')}, user read-only). CHỈ truy vấn qua công cụ:\n"
            f"    {self.db_tool_cmd} \"SELECT ...\" [\"SELECT ...\" ...]\n"
            f"  Truyền nhiều query trong 1 lần gọi để dùng chung 1 kết nối. Kết quả JSON (status, row_count, tối đa 10 rows/query). "
            f"Chỉ chấp nhận SELECT/WITH, tự thêm LIMIT 50, timeout {db.get('statement_timeout_ms', 3000)}ms/query nên hãy lọc theo khóa cụ thể (email, id, khoảng thời gian).\n"
            f"  Nếu chưa rõ cấu trúc bảng: SELECT column_name, data_type FROM information_schema.columns WHERE table_name = '<bảng>'.\n"
            f"  Dùng DB để đối chiếu trạng thái thực tế của đúng đối tượng trong tin nhắn."
        )

    def _build_base_context(self) -> Dict[str, Any]:
        p = self.project
        priority = [FIX_PRIORITY_LABELS.get(x, x) for x in p.fix_priority]
        ctx: Dict[str, Any] = {
            "project_name": p.name,
            "display_name": p.display_name,
            "knowledge_dir": p.knowledge_dir,
            "code_hints": "\n".join(f"- {h}" for h in p.code_hints) or "- (không có)",
            "log_section": self._log_section(),
            "db_section": self._db_section(),
            "fix_priority": " -> ".join(f"({i}) {label}" for i, label in enumerate(priority, 1)),
            "report_language": LANGUAGE_NAMES[p.report_language],
            "client_reply_language": LANGUAGE_NAMES[p.client_reply_language],
            "client_reply_example": p.raw.get("client_reply_example") or DEFAULT_CLIENT_REPLY_EXAMPLE,
            "review_extra_fields": "",
        }
        ctx.update(self._knowledge())
        ctx["context"] = render("_context.md", ctx)
        return ctx

    def _ctx(self, **extra: Any) -> Dict[str, Any]:
        ctx = dict(self._base)
        ctx.update(extra)
        return ctx

    # ----- các loại prompt -----
    def triage(self, sender: str, message: str) -> str:
        return render("triage.md", self._ctx(sender=sender, message=message))

    def investigate(self, sender: str, message: str) -> str:
        return render("investigate.md", self._ctx(sender=sender, message=message))

    def review(self, sender: str, message: str, investigation: Dict[str, Any], is_followup: bool = False) -> str:
        return render("review.md", self._ctx(
            sender=sender,
            message=message,
            investigation_json=json.dumps(investigation, ensure_ascii=False, indent=2),
            review_extra_fields=", `what_changed`, `root_cause_changed`" if is_followup else "",
        ))

    def followup_triage(self, incident_summary: str, previous_root_cause: str, thread_transcript: str, new_replies: str) -> str:
        return render("followup_triage.md", self._ctx(
            incident_summary=incident_summary or "(không có)",
            previous_root_cause=previous_root_cause or "(không có)",
            thread_transcript=thread_transcript,
            new_replies=new_replies,
        ))

    def followup(
        self,
        sender: str,
        message: str,
        previous_investigation: Optional[Dict[str, Any]],
        thread_transcript: str,
        new_replies: str,
        category: str,
    ) -> str:
        return render("followup.md", self._ctx(
            sender=sender,
            message=message,
            previous_investigation_json=json.dumps(previous_investigation or {}, ensure_ascii=False, indent=2),
            thread_transcript=thread_transcript,
            new_replies=new_replies,
            followup_category=category,
        ))
