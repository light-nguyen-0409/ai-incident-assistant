import datetime
from typing import Dict, Any, List, Optional

class SlackMessageFormatter:
    @staticmethod
    def _truncate(text: Optional[str], max_chars: int = 2950, suffix: str = "\n... (đã rút gọn do giới hạn Slack)") -> str:
        """
        Rút gọn text để đảm bảo không vi phạm giới hạn ký tự của Slack Block Kit
        (Section block tối đa 3000 chars, Header tối đa 150 chars, Context tối đa 2000 chars).
        """
        if not text:
            return ""
        text = str(text).strip()
        if len(text) <= max_chars:
            return text
        cut_len = max_chars - len(suffix)
        if cut_len <= 0:
            return text[:max_chars]
        return text[:cut_len] + suffix

    @staticmethod
    def format_issue_alert(
        sender_name: str,
        message_ts: float,
        raw_message: str,
        issue_info: Dict[str, Any],
        investigation: Dict[str, Any],
        is_hybrid: bool = True
    ) -> List[Dict[str, Any]]:
        dt_str = datetime.datetime.fromtimestamp(message_ts).strftime("%Y-%m-%d %H:%M:%S")
        summary = issue_info.get("summary", "Phát hiện sự cố kỹ thuật mới")
        error_text = issue_info.get("error_text")
        project = (issue_info.get("project") or "N/A")
        verified_by_db = investigation.get("verified_by_db", False)
        need_user_input = investigation.get("need_user_input", False)
        question_for_client = investigation.get("question_for_client")

        header_title = f"🚨 [{project}] Khách hàng báo sự cố"
        if verified_by_db:
            header_title = f"🎯 [{project}] Sự cố ĐÃ ĐIỀU TRA QUA DB & CODE"

        blocks: List[Dict[str, Any]] = [
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": SlackMessageFormatter._truncate(header_title, 150),
                    "emoji": True
                }
            },
            {
                "type": "section",
                "fields": [
                    {"type": "mrkdwn", "text": f"*Người báo:*\n{sender_name}"},
                    {"type": "mrkdwn", "text": f"*Thời gian:*\n{dt_str}"}
                ]
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": SlackMessageFormatter._truncate(f"*📌 Tóm tắt sự cố:*\n{summary}", 2950)
                }
            }
        ]

        # 0. Quoted Error (nếu có)
        if error_text:
            clean_err = SlackMessageFormatter._truncate(str(error_text).strip(), 2700)
            if clean_err:
                blocks.append({
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": f"*⚠️ Thông báo lỗi trích dẫn:*\n```{clean_err}```"
                    }
                })

        # 1. Phân tích cốt lõi & Nguyên nhân gốc rễ (Root Cause & Primary File)
        root_cause = investigation.get("root_cause", "")
        primary_file = investigation.get("primary_file", "")

        analysis_parts = []
        if verified_by_db:
            analysis_parts.append("🟢 *TRẠNG THÁI: Agent đã query DB Prod & đọc code logic thành công!*")
            if root_cause:
                analysis_parts.append(f"• *Nguyên nhân cốt lõi:* {root_cause}")
        else:
            if root_cause:
                analysis_parts.append(f"• *Nguyên nhân dự đoán:* {root_cause}")

        if primary_file and primary_file != "N/A":
            analysis_parts.append(f"• *File trọng tâm:* `{primary_file}`")

        if analysis_parts:
            blocks.append({
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": SlackMessageFormatter._truncate(
                        "*🔍 Phân tích Cốt lõi & Nguyên nhân:*\n" + "\n".join(analysis_parts),
                        2950
                    )
                }
            })

        # 2. Phương án khắc phục đề xuất (Action Plan)
        action_plan = investigation.get("action_plan", [])
        if action_plan:
            plan_lines = ["*🛠️ Phương án khắc phục đề xuất:*"]
            for idx, step in enumerate(action_plan, 1):
                plan_lines.append(f"{idx}. {step}")
            clean_plan = SlackMessageFormatter._truncate("\n".join(plan_lines), 2900)
            blocks.append({
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": clean_plan
                }
            })

        # 3. Nếu cần hỏi người dùng / client (Human-in-the-loop)
        if need_user_input and question_for_client:
            clean_question = SlackMessageFormatter._truncate(str(question_for_client).strip(), 2900)
            blocks.append({
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"*❓ CẦN HỎI LẠI PHÍA USER / CLIENT ĐỂ LÀM RÕ:*\n>{clean_question}"
                }
            })

        # Nếu không kích hoạt hybrid (không gửi kèm file .md), thêm các chi tiết dài vào blocks
        if not is_hybrid:
            detailed_exp = investigation.get("detailed_explanation", "")
            if detailed_exp and detailed_exp != "N/A":
                clean_exp = SlackMessageFormatter._truncate(str(detailed_exp).strip(), 2900)
                if clean_exp:
                    blocks.append({
                        "type": "section",
                        "text": {
                            "type": "mrkdwn",
                            "text": f"*💡 Chi tiết phân tích logic & luồng code:*\n{clean_exp}"
                        }
                    })

            if verified_by_db:
                verified_data = investigation.get("verified_db_data", {})
                findings = verified_data.get("key_findings", [])
                if findings:
                    findings_str = "\n".join([f"• {f}" for f in findings])
                    clean_findings = SlackMessageFormatter._truncate(findings_str, 2900)
                    blocks.append({
                        "type": "section",
                        "text": {
                            "type": "mrkdwn",
                            "text": f"*🗄️ Bằng chứng thực tế từ Database:*\n{clean_findings}"
                        }
                    })

            agent_steps = investigation.get("agent_steps", [])
            if agent_steps:
                steps_text = "\n".join([f"• {s}" for s in agent_steps[:5]])
                clean_steps = SlackMessageFormatter._truncate(steps_text, 2900)
                blocks.append({
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": f"*🤖 Tiến trình Agent đã tự động thực hiện:*\n{clean_steps}"
                    }
                })

        # 4. Context tin nhắn gốc, AI Engine & Chỉ dẫn file đính kèm
        preview_raw = SlackMessageFormatter._truncate(raw_message.replace("\n", " ").strip(), 160)
        llm_model = investigation.get("llm_model", "agent")
        context_elements = [
            {
                "type": "mrkdwn",
                "text": SlackMessageFormatter._truncate(f"💬 *Tin nhắn gốc:* _{preview_raw}_ | ⚡ *Engine:* `{llm_model}`", 1950)
            }
        ]
        if is_hybrid:
            context_elements.append({
                "type": "mrkdwn",
                "text": "📄 *Báo cáo đầy đủ (.md) và tin gợi ý trả lời khách ở các tin bên dưới* 👇"
            })

        blocks.append({
            "type": "context",
            "elements": context_elements
        })

        return blocks[:50]

    @staticmethod
    def format_fallback_text(
        sender_name: str,
        message_ts: float,
        raw_message: str,
        issue_info: Dict[str, Any],
        investigation: Dict[str, Any]
    ) -> str:
        """
        Tạo báo cáo chi tiết dạng Slack Markdown Text (hỗ trợ tối đa 40,000 ký tự)
        Dùng làm thông điệp thông báo và làm Fallback tự động khi Block Kit bị từ chối.
        """
        dt_str = datetime.datetime.fromtimestamp(message_ts).strftime("%Y-%m-%d %H:%M:%S")
        summary = issue_info.get("summary", "Phát hiện sự cố kỹ thuật mới")
        error_text = issue_info.get("error_text")
        project = (issue_info.get("project") or "N/A")
        verified_by_db = investigation.get("verified_by_db", False)
        root_cause = investigation.get("root_cause", "")
        primary_file = investigation.get("primary_file", "")
        detailed_exp = investigation.get("detailed_explanation", "")
        action_plan = investigation.get("action_plan", [])
        verified_data = investigation.get("verified_db_data", {})
        findings = verified_data.get("key_findings", [])
        question_for_client = investigation.get("question_for_client")
        llm_model = investigation.get("llm_model", "agent")

        badge = "🎯 *[SỰ CỐ ĐÃ ĐIỀU TRA QUA DB & CODE]*" if verified_by_db else "🚨 *[KHÁCH HÀNG BÁO SỰ CỐ]*"
        sections = [
            f"{badge} *[{project}]*\n*Người báo:* {sender_name} | *Thời gian:* {dt_str}",
            f"*📌 Tóm tắt sự cố:*\n{summary}"
        ]

        if error_text:
            sections.append(f"*⚠️ Lỗi trích dẫn:*\n```{error_text[:2000]}```")

        if root_cause:
            label = "Nguyên nhân xác thực (DB & Code)" if verified_by_db else "Nguyên nhân dự đoán"
            sections.append(f"*🔍 {label}:*\n{root_cause}")

        if primary_file and primary_file != "N/A":
            sections.append(f"*📁 File trọng tâm:* `{primary_file}`")

        if detailed_exp and detailed_exp != "N/A":
            sections.append(f"*💡 Chi tiết phân tích logic:*\n{detailed_exp}")

        if findings:
            finding_text = "\n".join([f"• {f}" for f in findings])
            sections.append(f"*🗄️ Bằng chứng từ Database:*\n{finding_text}")

        if question_for_client:
            sections.append(f"*❓ Cần hỏi lại client để làm rõ:*\n>{question_for_client}")

        if action_plan:
            plan_text = "\n".join([f"{idx}. {s}" for idx, s in enumerate(action_plan, 1)])
            sections.append(f"*🛠️ Phương án khắc phục đề xuất:*\n{plan_text}")

        preview_raw = raw_message.replace("\n", " ").strip()[:200]
        sections.append(f"_Tin nhắn gốc: \"{preview_raw}...\"_ | ⚡ *AI Engine:* `{llm_model}`")

        return "\n\n".join(sections)

    @staticmethod
    def format_markdown_report(
        sender_name: str,
        message_ts: float,
        raw_message: str,
        issue_info: Dict[str, Any],
        investigation: Dict[str, Any]
    ) -> str:
        """
        Tạo báo cáo toàn diện định dạng Markdown (.md) chuẩn tương tự như kết quả câu trả lời trên agy CLI:
        - Mở đầu bằng lời dẫn đối chiếu Database Production & Codebase
        - ### 1. Tóm tắt tình trạng của sự cố
        - ### 2. Nguyên nhân gốc rễ (Root Cause Analysis) với các bước phân tích, trích dẫn code & log
        - ### 3. Tác động diện rộng & Bằng chứng thực tế từ Database (Wider Issue & DB Evidence)
        - ### 4. Kế hoạch khắc phục (Action Plan gồm Hotfix SQL và Code fix)
        - ### 5. Nội dung tin nhắn gốc từ khách hàng
        """
        dt_str = datetime.datetime.fromtimestamp(message_ts).strftime("%Y-%m-%d %H:%M:%S")
        summary = issue_info.get("summary", "Phát hiện sự cố kỹ thuật mới")
        error_text = issue_info.get("error_text")
        project = (issue_info.get("project") or "N/A")
        verified_by_db = investigation.get("verified_by_db", False)
        root_cause = investigation.get("root_cause", "")
        primary_file = investigation.get("primary_file", "N/A")
        detailed_exp = investigation.get("detailed_explanation", "")
        action_plan = investigation.get("action_plan", [])
        verified_data = investigation.get("verified_db_data", {})
        findings = verified_data.get("key_findings", [])
        question_for_client = investigation.get("question_for_client")
        llm_model = investigation.get("llm_model", "agent")
        full_report = investigation.get("full_markdown_report")

        # 1. Nếu AI Engine đã sinh sẵn full_markdown_report theo prompt chuyên sâu trên CLI:
        if full_report and isinstance(full_report, str) and len(full_report.strip()) > 80:
            cleaned_report = full_report.strip()
            # Nếu chưa có Header H1 ở đầu, thêm Header trang trọng
            if not cleaned_report.startswith("#"):
                cleaned_report = f"# 🚨 BÁO CÁO ĐIỀU TRA SỰ CỐ KỸ THUẬT: {project}\n\n" + cleaned_report
            # Thêm tin nhắn gốc và footer nếu chưa có
            if raw_message not in cleaned_report:
                cleaned_report += f"\n\n---\n\n### 💬 Nội dung tin nhắn gốc từ khách hàng\n```\n{raw_message.strip()}\n```"
            cleaned_report += f"\n\n---\n*Báo cáo được tự động khởi tạo bởi AI Incident Assistant ({llm_model}) vào lúc {dt_str}.*"
            return cleaned_report

        # 2. Ngược lại, cấu trúc hóa dữ liệu thành văn phong Senior SRE chuẩn chỉnh:
        status_badge = "🟢 Đã đối soát trực tiếp qua Database Production & Code logic" if verified_by_db else "🟡 Phân tích theo Codebase logic"

        md = [
            f"# 🚨 BÁO CÁO ĐIỀU TRA SỰ CỐ KỸ THUẬT: {project}",
            f"",
            f"Dưới đây là kết quả điều tra chi tiết và chính xác 100% cho trường hợp sự cố [{project}] do khách hàng **{sender_name}** báo cáo, đối chiếu trực tiếp từ Database Production và mã nguồn hệ thống:",
            f"",
            f"---",
            f"",
            f"### 1. Tóm tắt tình trạng của sự cố ({project})",
            f"- **Dự án:** `{project}`",
            f"- **Người báo cáo:** {sender_name}",
            f"- **Thời gian ghi nhận:** {dt_str}",
            f"- **Trạng thái:** {status_badge}",
            f"- **Tóm tắt nội dung:** {summary}"
        ]

        if error_text:
            md.extend([
                f"",
                f"• **Thông báo lỗi trích dẫn:**",
                f"```",
                f"{error_text.strip()}",
                f"```"
            ])

        md.extend([
            f"",
            f"---",
            f"",
            f"### 2. Nguyên nhân gốc rễ (Root Cause Analysis)",
            f"",
            f"{detailed_exp if detailed_exp and detailed_exp != 'N/A' else root_cause}",
            f"",
            f"• **Tóm lược nguyên nhân cốt lõi:** {root_cause}",
            f"• **File mã nguồn trọng tâm:** `{primary_file}`"
        ])

        if findings:
            md.extend([
                f"",
                f"---",
                f"",
                f"### 3. Tác động diện rộng & Bằng chứng thực tế từ Database (Wider Issue & DB Evidence)",
                f""
            ])
            for f in findings:
                md.append(f"• {f}")

        if question_for_client:
            md.extend([
                f"",
                f"---",
                f"",
                f"### ❓ Cần hỏi lại phía User / Client để làm rõ",
                f"> {question_for_client}"
            ])

        if action_plan:
            md.extend([
                f"",
                f"---",
                f"",
                f"### 4. Kế hoạch khắc phục (Action Plan)",
                f""
            ])
            for idx, step in enumerate(action_plan, 1):
                md.append(f"{idx}. {step}")

        md.extend([
            f"",
            f"---",
            f"",
            f"### 5. Nội dung tin nhắn gốc từ khách hàng",
            f"```",
            f"{raw_message.strip()}",
            f"```",
            f"",
            f"---",
            f"*Báo cáo được tự động khởi tạo bởi AI Incident Assistant ({llm_model}) vào lúc {dt_str}.*"
        ])

        return "\n".join(md)

    @staticmethod
    def format_client_reply(reply: str, permalink: Optional[str] = None, is_question: bool = False) -> str:
        """Tin gợi ý trả lời khách: để trong code block để dev copy nguyên văn."""
        where = f" (copy rồi trả lời trong <{permalink}|thread của khách>)" if permalink else " (copy rồi trả lời trong thread của khách)"
        label = "❓ *Gợi ý hỏi lại khách*" if is_question else "💬 *Gợi ý trả lời khách*"
        body = reply.strip().replace("```", "'''")
        return f"{label}{where}:\n```\n{body}\n```"

    @staticmethod
    def format_followup_summary(
        category: str,
        new_replies_text: str,
        investigation: Dict[str, Any],
    ) -> str:
        """Tóm tắt follow-up: khách nói gì thêm, điều gì thay đổi."""
        changed = investigation.get("root_cause_changed")
        badge = "🔄 *Kết luận đã thay đổi*" if changed else "✅ *Kết luận cũ vẫn đúng*" if changed is False else ""
        parts = [
            f"🧵 *Follow-up: khách trả lời thêm* (`{category}`)",
            "> " + SlackMessageFormatter._truncate(new_replies_text, 800).replace("\n", "\n> "),
        ]
        if badge:
            parts.append(badge)
        if investigation.get("what_changed"):
            parts.append(f"*Điều gì thay đổi:* {SlackMessageFormatter._truncate(investigation['what_changed'], 1500)}")
        if investigation.get("root_cause"):
            parts.append(f"*Nguyên nhân (cập nhật):* {SlackMessageFormatter._truncate(investigation['root_cause'], 1200)}")
        plan = investigation.get("action_plan") or []
        if plan:
            parts.append("*Việc cần làm:*\n" + "\n".join(f"{i}. {x}" for i, x in enumerate(plan, 1)))
        parts.append(f"_⚡ {investigation.get('llm_model', 'agent')}_")
        return SlackMessageFormatter._truncate("\n".join(parts), 3900)
