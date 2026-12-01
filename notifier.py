import time
from typing import Dict, Any, List, Optional, Tuple

from slack_client import SlackClient
from slack_formatter import SlackMessageFormatter


def send_issue_report(
    slack: SlackClient,
    admin_id: str,
    sender_name: str,
    message_ts: float,
    raw_message: str,
    issue_info: Dict[str, Any],
    investigation: Dict[str, Any],
    attach_md: bool = True,
    filename_prefix: str = "incident",
) -> bool:
    """Gửi báo cáo sự cố qua Slack DM (Block Kit + file .md đính kèm)."""
    blocks = SlackMessageFormatter.format_issue_alert(
        sender_name=sender_name,
        message_ts=message_ts,
        raw_message=raw_message,
        issue_info=issue_info,
        investigation=investigation,
        is_hybrid=attach_md,
    )
    fallback_text = SlackMessageFormatter.format_fallback_text(
        sender_name=sender_name,
        message_ts=message_ts,
        raw_message=raw_message,
        issue_info=issue_info,
        investigation=investigation,
    )
    if not slack.send_dm(admin_id, text=fallback_text, blocks=blocks):
        print(" -> ❌ Gửi Slack DM thất bại.")
        return False

    print(f" -> ✅ Đã gửi báo cáo qua Slack DM cho admin ({admin_id})!")
    if attach_md:
        md_report = SlackMessageFormatter.format_markdown_report(
            sender_name=sender_name,
            message_ts=message_ts,
            raw_message=raw_message,
            issue_info=issue_info,
            investigation=investigation,
        )
        proj_clean = issue_info.get("project", "CRS").replace("/", "_").replace(" ", "_")
        slack.upload_file(
            target_id=admin_id,
            content=md_report,
            filename=f"{filename_prefix}_{proj_clean}_{int(message_ts)}.md",
            title=f"Báo cáo chi tiết: {issue_info.get('summary', 'Sự cố')[:50]}",
            initial_comment="📄 Toàn bộ tài liệu phân tích kỹ thuật chi tiết (.md):",
        )
    return True


def _quote(text: str, limit: int = 300) -> str:
    snippet = text[:limit] + ("…" if len(text) > limit else "")
    return "> " + snippet.replace("\n", "\n> ")


def _ack_text(sender_name: str, raw_message: str, triage: Dict[str, Any], status_line: str) -> str:
    return "\n".join([
        f"🆘 *Client cần trợ giúp* — từ *{sender_name}* (`{triage.get('project', 'CRS')}`)",
        f"*Tóm tắt:* {triage.get('summary') or '(chưa có)'}",
        _quote(raw_message),
        "",
        status_line,
    ])


def send_processing_ack(
    slack: SlackClient,
    admin_id: str,
    sender_name: str,
    raw_message: str,
    triage: Dict[str, Any],
) -> Optional[Dict[str, str]]:
    """Báo ngay qua Slack DM: bot đã nhận yêu cầu trợ giúp của client và đang phân tích.
    Trả về {"channel", "ts"} để cập nhật trạng thái sau khi xong."""
    status = f"⏳ _Đang phân tích & trace code/DB bằng {triage.get('llm_model', 'agent')}… (bắt đầu {time.strftime('%H:%M:%S')}). Báo cáo sẽ được gửi khi hoàn tất._"
    ref = slack.post_dm(admin_id, _ack_text(sender_name, raw_message, triage, status))
    print(f" -> {'✅ Đã gửi' if ref else '❌ Gửi thất bại'} thông báo 'đang xử lý' qua Slack.")
    if ref:
        ref["admin_id"] = admin_id
    return ref


def finish_processing_ack(
    slack: SlackClient,
    ack_ref: Optional[Dict[str, Any]],
    sender_name: str,
    raw_message: str,
    triage: Dict[str, Any],
    status_line: str,
) -> None:
    """Cập nhật tin 'đang xử lý' sang trạng thái cuối (xong / lỗi / không phải issue)."""
    if not ack_ref or not ack_ref.get("channel") or not ack_ref.get("ts"):
        return
    mention = f"<@{ack_ref['admin_id']}> " if ack_ref.get("admin_id") else ""
    slack.update_message(
        ack_ref["channel"], ack_ref["ts"],
        mention + _ack_text(sender_name, raw_message, triage, status_line),
    )


_STATUS_LABEL = {
    "rate_limited": "hết quota / rate limit",
    "timeout": "timeout",
    "unavailable": "CLI không chạy được",
    "error": "lỗi",
}


def send_no_model_alert(
    slack: SlackClient,
    admin_id: str,
    sender_name: str,
    raw_message: str,
    failures: List[Tuple[str, str, str]],
) -> bool:
    """Cảnh báo Slack: không còn model nào khả dụng để phân tích."""
    lines = [
        "🚫 *Không có model khả dụng để phân tích tin nhắn Slack*",
        f"Tin nhắn từ *{sender_name}* chưa được phân tích:",
        "> " + raw_message[:500].replace("\n", "\n> "),
        "",
        "*Trạng thái các model:*",
    ]
    for label, status, detail in failures:
        short = detail.replace("\n", " ")[:200]
        lines.append(f"• `{label}`: {_STATUS_LABEL.get(status, status)}" + (f" — {short}" if short else ""))
    lines.append("")
    lines.append(f"_Bot sẽ tự thử lại tin nhắn này ở chu kỳ poll kế tiếp. ({time.strftime('%Y-%m-%d %H:%M:%S')})_")

    ok = slack.send_dm(admin_id, text="\n".join(lines))
    print(f" -> {'✅ Đã gửi' if ok else '❌ Gửi thất bại'} cảnh báo 'không có model khả dụng' qua Slack.")
    return ok
