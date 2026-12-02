"""Gửi thông báo về sự cố tới nơi nhận báo cáo của dự án (DM và/hoặc channel NỘI BỘ).

Mỗi ca là một thread ở nơi nhận: tin gốc là trạng thái "đang xử lý" (được sửa thành trạng thái cuối),
báo cáo, file .md, tin gợi ý trả lời khách, follow-up... đều là reply trong thread đó.
Bot KHÔNG bao giờ đăng vào channel khách.
"""
import datetime

import re
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from core.config import ProjectConfig
from core.slack_client import SlackClient
from core.slack_formatter import SlackMessageFormatter as F

_EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
_PHONE_RE = re.compile(r"(?<![\d.])(?:\+44\s?7\d{3}|07\d{3}|\+44\s?\d{2,4}|0\d{2,4})[\s-]?\d{3}[\s-]?\d{3,4}(?![\d.])")


def mask_pii(text: str) -> str:
    """Che email / số điện thoại UK trong text (giữ ký tự đầu của email và tên miền)."""
    if not text:
        return text
    text = _EMAIL_RE.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", text)
    text = _PHONE_RE.sub(lambda m: "***" + re.sub(r"\D", "", m.group(0))[-3:], text)
    return text


def _mask_obj(obj: Any) -> Any:
    if isinstance(obj, str):
        return mask_pii(obj)
    if isinstance(obj, list):
        return [_mask_obj(x) for x in obj]
    if isinstance(obj, dict):
        return {k: (_mask_obj(v) if k == "text" or isinstance(v, (dict, list)) else v) for k, v in obj.items()}
    return obj


def _quote(text: str, limit: int = 300) -> str:
    snippet = text[:limit] + ("…" if len(text) > limit else "")
    return "> " + snippet.replace("\n", "\n> ")


@dataclass
class Destination:
    kind: str            # dm | channel
    channel: str         # ID channel (DM channel hoặc channel nội bộ)
    mention_ids: List[str]
    mask: bool

    @property
    def mention_prefix(self) -> str:
        return "".join(f"<@{u}> " for u in self.mention_ids)


class Notifier:
    def __init__(self, slack: SlackClient, project: ProjectConfig, attach_md: bool = True):
        self.slack = slack
        self.project = project
        self.attach_md = attach_md
        self._destinations: Optional[List[Destination]] = None

    # ----- nơi nhận -----
    def destinations(self) -> List[Destination]:
        if self._destinations is not None:
            return self._destinations
        rep = self.project.slack.report
        dests: List[Destination] = []
        if rep.use_dm:
            for uid in rep.dm_user_ids:
                ch = self.slack.open_dm(uid)
                if ch:
                    dests.append(Destination("dm", ch, [uid], mask=bool(rep.mask_pii) if rep.mask_pii is not None else False))
        if rep.use_channel and rep.channel_id:
            if rep.channel_id in self.project.slack.channels:  # guardrail kép (config đã chặn)
                raise ValueError("report.channel_id trùng channel khách")
            dests.append(Destination("channel", rep.channel_id, rep.mention_user_ids,
                                     mask=bool(rep.mask_pii) if rep.mask_pii is not None else True))
        self._destinations = dests
        return dests

    def _dest_for(self, ref: Dict[str, str]) -> Destination:
        for d in self.destinations():
            if d.channel == ref.get("channel"):
                return d
        kind = ref.get("kind", "dm")
        return Destination(kind, ref["channel"], [], mask=(kind == "channel"))

    @staticmethod
    def _m(dest: Destination, text: str) -> str:
        return mask_pii(text) if dest.mask else text

    # ----- tin gốc của ca: trạng thái -----
    def _ack_text(self, sender_name: str, raw_message: str, summary: str, status_line: str, permalink: Optional[str]) -> str:
        link = f" · <{permalink}|tin gốc>" if permalink else ""
        return "\n".join([
            f"🆘 *[{self.project.name}] Client cần trợ giúp* — từ *{sender_name}*{link}",
            f"*Tóm tắt:* {summary or '(chưa có)'}",
            _quote(raw_message),
            "",
            status_line,
        ])

    def start_incident(self, sender_name: str, raw_message: str, summary: str, status_line: str, permalink: Optional[str]) -> List[Dict[str, str]]:
        """Đăng tin gốc của ca ở mỗi nơi nhận. Trả về refs để reply/sửa về sau."""
        refs = []
        for d in self.destinations():
            text = d.mention_prefix + self._m(d, self._ack_text(sender_name, raw_message, summary, status_line, permalink))
            ref = self.slack.post_message(d.channel, text)
            if ref:
                refs.append({"kind": d.kind, "channel": ref["channel"], "ts": ref["ts"]})
        print(f" -> {'✅ Đã gửi' if refs else '❌ Gửi thất bại'} thông báo 'đang xử lý' ({len(refs)} nơi nhận).")
        return refs

    def update_status(self, refs: List[Dict[str, str]], sender_name: str, raw_message: str, summary: str, status_line: str, permalink: Optional[str]) -> None:
        for ref in refs:
            d = self._dest_for(ref)
            text = d.mention_prefix + self._m(d, self._ack_text(sender_name, raw_message, summary, status_line, permalink))
            self.slack.update_message(ref["channel"], ref["ts"], text)

    def reply(self, refs: List[Dict[str, str]], text: str, blocks: Optional[List[Dict[str, Any]]] = None) -> bool:
        ok = bool(refs)
        for ref in refs:
            d = self._dest_for(ref)
            res = self.slack.post_message(
                ref["channel"], self._m(d, text), blocks=_mask_obj(blocks) if (blocks and d.mask) else blocks, thread_ts=ref["ts"],
            )
            ok = ok and bool(res)
        return ok

    # ----- báo cáo -----
    def send_report(
        self,
        refs: List[Dict[str, str]],
        sender_name: str,
        message_ts: float,
        raw_message: str,
        issue_info: Dict[str, Any],
        investigation: Dict[str, Any],
        permalink: Optional[str],
        filename_prefix: str = "incident",
    ) -> bool:
        blocks = F.format_issue_alert(
            sender_name=sender_name, message_ts=message_ts, raw_message=raw_message,
            issue_info=issue_info, investigation=investigation, is_hybrid=self.attach_md,
        )
        fallback = F.format_fallback_text(
            sender_name=sender_name, message_ts=message_ts, raw_message=raw_message,
            issue_info=issue_info, investigation=investigation,
        )
        ok = self.reply(refs, fallback, blocks)
        if not ok:
            print(" -> ❌ Gửi báo cáo thất bại.")
            return False

        if self.attach_md:
            md = F.format_markdown_report(
                sender_name=sender_name, message_ts=message_ts, raw_message=raw_message,
                issue_info=issue_info, investigation=investigation,
            )
            self.upload_report(refs, md, f"{filename_prefix}_{self.project.name}_{int(message_ts)}.md",
                               f"Báo cáo chi tiết: {issue_info.get('summary', 'Sự cố')[:50]}")

        self.send_client_reply(refs, investigation, permalink)
        print(f" -> ✅ Đã gửi báo cáo tới {len(refs)} nơi nhận.")
        return True

    def upload_report(self, refs: List[Dict[str, str]], md: str, filename: str, title: str) -> None:
        for ref in refs:
            d = self._dest_for(ref)
            self.slack.upload_file(
                target_id=ref["channel"], content=self._m(d, md), filename=filename, title=title,
                initial_comment="📄 Báo cáo phân tích kỹ thuật đầy đủ (.md):", thread_ts=ref["ts"],
            )

    def send_client_reply(self, refs: List[Dict[str, str]], investigation: Dict[str, Any], permalink: Optional[str]) -> bool:
        reply = (investigation.get("client_reply") or "").strip()
        if not reply:
            return False
        return self.reply(refs, F.format_client_reply(reply, permalink, is_question=bool(investigation.get("need_user_input"))))

    def send_followup(
        self,
        refs: List[Dict[str, str]],
        category: str,
        new_replies_text: str,
        message_ts: float,
        sender_name: str,
        raw_message: str,
        issue_info: Dict[str, Any],
        investigation: Dict[str, Any],
        permalink: Optional[str],
    ) -> bool:
        ok = self.reply(refs, F.format_followup_summary(category, new_replies_text, investigation))
        if self.attach_md:
            md = F.format_markdown_report(
                sender_name=sender_name, message_ts=message_ts, raw_message=raw_message,
                issue_info=issue_info, investigation=investigation,
            )
            stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M")
            self.upload_report(refs, md, f"followup_{self.project.name}_{int(message_ts)}_{stamp}.md",
                               f"Báo cáo cập nhật: {issue_info.get('summary', 'Sự cố')[:50]}")
        self.send_client_reply(refs, investigation, permalink)
        return ok

    # ----- cảnh báo vận hành (luôn DM, không vào channel báo cáo) -----
    def send_alert(self, text: str) -> bool:
        ok = False
        for uid in self.project.slack.alert_user_ids:
            ch = self.slack.open_dm(uid)
            if ch and self.slack.post_message(ch, f"<@{uid}> {text}"):
                ok = True
        return ok


_STATUS_LABEL = {
    "rate_limited": "hết quota / rate limit",
    "timeout": "timeout",
    "unavailable": "CLI không chạy được",
    "error": "lỗi",
}


def no_model_alert_text(project_name: str, sender_name: str, raw_message: str, failures: List[Tuple[str, str, str]]) -> str:
    lines = [
        f"🚫 *[{project_name}] Không có model khả dụng để phân tích tin nhắn Slack*",
        f"Tin nhắn từ *{sender_name}* chưa được phân tích:",
        "> " + raw_message[:500].replace("\n", "\n> "),
        "",
        "*Trạng thái các model:*",
    ]
    for label, status, detail in failures:
        short = detail.replace("\n", " ")[:200]
        lines.append(f"• `{label}`: {_STATUS_LABEL.get(status, status)}" + (f" — {short}" if short else ""))
    lines.append("")
    lines.append(f"_Bot sẽ tự thử lại ở chu kỳ poll kế tiếp. ({time.strftime('%Y-%m-%d %H:%M:%S')})_")
    return "\n".join(lines)
