"""Luồng xử lý sự cố của một dự án.

Tin mới:   triage -> tạo incident -> tin "đang xử lý" -> điều tra -> review -> báo cáo + gợi ý trả lời khách
Follow-up: đọc reply trong thread khách -> (debounce) -> phân loại reply -> điều tra follow-up -> review -> gửi cập nhật
Đóng ca:   dev thả reaction (mặc định ✅) vào tin gốc của khách, hoặc hết hạn theo dõi.
"""
import datetime

import time
from typing import Any, Dict, List, Optional, Tuple

from core.agents import AgentChain, NoModelAvailableError
from core.config import ProjectConfig
from core.incident_store import (
    EV_CUSTOMER_MESSAGE, EV_DEV_REPLY, EV_FOLLOWUP_TRIAGE, EV_INVESTIGATION, EV_NOTE, EV_RESOLUTION,
    EV_SUGGESTED_REPLY, EV_TRIAGE, STATUS_INVESTIGATING, STATUS_NOT_ISSUE, STATUS_OPEN, STATUS_RESOLVED,
    Incident, IncidentStore,
)
from core.notifier import Notifier, no_model_alert_text
from core.slack_client import SlackClient
from core.state import channel_state, load_state, save_state

# Subtype của tin hệ thống / bot, không phải tin người dùng
_IGNORED_SUBTYPES = {
    "bot_message", "channel_join", "channel_leave", "channel_topic", "channel_purpose", "channel_name",
    "channel_archive", "channel_unarchive", "group_join", "group_leave", "group_topic", "group_purpose",
    "pinned_item", "unpinned_item", "tombstone", "message_deleted", "message_changed",
}


class StopCycle(Exception):
    """Dừng chu kỳ hiện tại (vd: hết model), thử lại ở chu kỳ sau."""


def _now() -> str:
    return time.strftime("%H:%M:%S")


def _fmt_ts(ts: str) -> str:
    try:
        return datetime.datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return str(ts)


def _is_human(msg: Dict[str, Any]) -> bool:
    return bool(msg.get("user")) and not msg.get("bot_id") and msg.get("subtype") not in _IGNORED_SUBTYPES


def _msg_text(msg: Dict[str, Any]) -> str:
    text = (msg.get("text") or "").strip()
    files = msg.get("files") or []
    if files:
        names = ", ".join(f.get("name") or f.get("title") or "file" for f in files[:5])
        text += f"\n[Đính kèm {len(files)} file: {names}]"
    return text.strip()


class Pipeline:
    def __init__(
        self,
        project: ProjectConfig,
        global_cfg: Dict[str, Any],
        chain: AgentChain,
        store: IncidentStore,
        slack: Optional[SlackClient] = None,
        notifier: Optional[Notifier] = None,
    ):
        self.project = project
        self.cfg = global_cfg
        self.chain = chain
        self.store = store
        self.slack = slack
        self.notifier = notifier
        self.state = load_state(project.state_path)
        self.debounce = int(global_cfg.get("followup_debounce_seconds", 300))
        self.alert_cooldown = int(global_cfg.get("agent", {}).get("no_model_alert_cooldown_seconds", 3600))
        self.since_hours = 0.0

    # ------------------------------------------------------------------
    # Tiện ích
    # ------------------------------------------------------------------
    def _save_state(self) -> None:
        save_state(self.project.state_path, self.state)

    def _user_name(self, user_id: Optional[str]) -> str:
        if not user_id:
            return "Unknown"
        return self.slack.get_user_name(user_id) if self.slack else user_id

    def _is_team(self, user_id: Optional[str]) -> bool:
        return bool(user_id) and user_id in self.project.slack.team_user_ids

    def _handle_no_model(self, e: NoModelAvailableError, sender_name: str, text: str, inc: Optional[Incident]) -> None:
        print(f" -> 🚫 Không có model khả dụng: {e}")
        now = time.time()
        if self.notifier and now - self.state.get("last_no_model_alert_ts", 0) >= self.alert_cooldown:
            if self.notifier.send_alert(no_model_alert_text(self.project.name, sender_name, text, e.failures)):
                self.state["last_no_model_alert_ts"] = now
        if inc and self.notifier and inc.report_refs:
            self.notifier.update_status(
                inc.report_refs, sender_name, text, inc.summary or "",
                f"⚠️ _Tạm dừng: không có model khả dụng ({_now()}). Bot sẽ tự thử lại ở chu kỳ poll kế tiếp._",
                inc.permalink,
            )

    def _status(self, inc: Incident, text: str, line: str) -> None:
        if self.notifier and inc.report_refs:
            self.notifier.update_status(inc.report_refs, inc.sender_name or "", text, inc.summary or "", line, inc.permalink)

    # ------------------------------------------------------------------
    # Chu kỳ poll
    # ------------------------------------------------------------------
    def run_cycle(self) -> int:
        """Quét tin mới ở mọi channel khách, rồi kiểm tra thread các ca đang mở. Trả về số sự cố mới."""
        assert self.slack, "run_cycle cần Slack client"
        found = 0
        try:
            for channel_id in self.project.slack.channels:
                found += self._poll_channel(channel_id)
            self.check_threads()
        except StopCycle:
            print(" -> ⏸️ Dừng chu kỳ, thử lại ở lần poll sau.")
        finally:
            self._save_state()
        return found

    def _poll_channel(self, channel_id: str) -> int:
        is_new = channel_id not in self.state.get("channels", {})
        ch_state = channel_state(self.state, channel_id)
        if is_new:
            # Lần đầu theo dõi channel: không xử lý lại tin cũ (trừ khi chỉ định --since-hours)
            ch_state["last_seen_ts"] = time.time() - self.since_hours * 3600
            print(f"[{self.project.name}] Lần đầu theo dõi {channel_id}: chỉ xử lý tin từ "
                  f"{_fmt_ts(str(ch_state['last_seen_ts']))} trở đi.")
        last_seen = float(ch_state.get("last_seen_ts") or 0)
        messages = self.slack.get_channel_history(channel_id, oldest=last_seen if last_seen > 0 else None, limit=50)
        found = 0
        for msg in messages:
            ts_str = msg.get("ts", "0")
            try:
                ts = float(ts_str)
            except ValueError:
                continue
            if ts <= last_seen or ts_str in ch_state["processed_ids"]:
                continue
            try:
                if self.handle_message(channel_id, msg):
                    found += 1
            except StopCycle:
                ch_state["last_seen_ts"] = last_seen
                raise
            ch_state["processed_ids"].append(ts_str)
            last_seen = max(last_seen, ts)
            ch_state["last_seen_ts"] = last_seen
            self._save_state()
        return found

    # ------------------------------------------------------------------
    # Tin mới trong channel khách
    # ------------------------------------------------------------------
    def handle_message(self, channel_id: str, msg: Dict[str, Any]) -> bool:
        """Xử lý 1 tin top-level của khách. Trả về True nếu là sự cố và đã gửi báo cáo."""
        text = _msg_text(msg)
        user_id = msg.get("user", "")
        ts_str = msg.get("ts", "")
        if not text or not _is_human(msg):
            return False
        if self._is_team(user_id):
            # Tin top-level của dev/nội bộ trong channel khách: không phải yêu cầu hỗ trợ
            return False

        existing = self.store.find(self.project.name, channel_id, ts_str)
        if existing and existing.status != STATUS_INVESTIGATING:
            return False

        sender_name = self._user_name(user_id)
        print(f"\n[{self.project.name}] [Incoming] [{sender_name}]: {text[:80]}...")

        if existing:
            inc = existing
            print(" -> (Tiếp tục điều tra ca đã báo 'đang xử lý' ở chu kỳ trước)")
            self._status(inc, text, f"⏳ _Đang thử lại phân tích… ({_now()})_")
        else:
            try:
                triage = self.chain.triage(sender_name, text)
            except NoModelAvailableError as e:
                self._handle_no_model(e, sender_name, text, None)
                raise StopCycle()
            print(f" -> Triage ({triage['llm_model']}, {triage['elapsed']:.1f}s): is_issue={triage['is_issue']} | {triage['summary']}")
            if not triage["is_issue"]:
                return False
            permalink = self.slack.get_permalink(channel_id, ts_str) if self.slack else None
            inc = self.store.create(
                self.project.name, channel_id, ts_str, user_id, sender_name, text,
                permalink=permalink, summary=triage["summary"],
            )
            self.store.add_event(inc.id, EV_TRIAGE, content=triage, model=triage["llm_model"], elapsed=triage["elapsed"])
            self._start_report_thread(inc, text, f"⏳ _Đang phân tích & trace code/DB… (bắt đầu {_now()}). Báo cáo sẽ được gửi trong thread này._")
            inc = self.store.get(inc.id)

        return self._investigate(inc, text)

    def _start_report_thread(self, inc: Incident, text: str, status_line: str) -> None:
        if not self.notifier:
            return
        refs = self.notifier.start_incident(inc.sender_name or "", text, inc.summary or "", status_line, inc.permalink)
        if refs:
            self.store.update(inc.id, report_refs=refs)

    def _investigate(self, inc: Incident, text: str) -> bool:
        sender_name = inc.sender_name or "Client"
        t0 = time.time()
        try:
            res = self.chain.investigate(sender_name, text)
            if res.get("is_issue") and self.chain.reviewer:
                self._status(inc, text, f"🔍 _Đã điều tra xong bằng {res['investigation']['llm_model']}, đang nhờ {self.chain.reviewer.label} review… ({_now()})_")
                res = self.chain.review(sender_name, text, res)
        except NoModelAvailableError as e:
            self._handle_no_model(e, sender_name, text, inc)
            raise StopCycle()

        inv = res["investigation"]
        elapsed = time.time() - t0
        self.store.add_event(inc.id, EV_INVESTIGATION, content=res["raw_structured"], model=inv["llm_model"], elapsed=elapsed)
        print(f" -> Investigation ({inv['llm_model']}): is_issue={res['is_issue']} | {res['issue_info'].get('summary')}")

        if not res["is_issue"] and not inv.get("client_reply"):
            self.store.update(inc.id, status=STATUS_NOT_ISSUE)
            self._status(inc, text, f"ℹ️ _Sau khi điều tra sâu, {inv['llm_model']} kết luận đây không phải sự cố cần xử lý._")
            if not self.notifier:
                print_result(res)
            return False
        # Không phải lỗi hệ thống nhưng khách vẫn cần câu trả lời -> vẫn gửi báo cáo + gợi ý trả lời

        updates: Dict[str, Any] = {
            "status": STATUS_OPEN,
            "summary": res["issue_info"].get("summary") or inc.summary,
            "followup_until": time.time() + self.project.slack.followup_days * 86400,
        }
        if inv.get("session_id"):
            updates["agent_session_id"] = inv["session_id"]
        self.store.update(inc.id, **updates)
        inc = self.store.get(inc.id)
        if inv.get("client_reply"):
            self.store.add_event(inc.id, EV_SUGGESTED_REPLY, content=inv["client_reply"], model=inv["llm_model"])

        if self.notifier:
            if not inc.report_refs:
                self._start_report_thread(inc, text, "⏳ _Đang gửi báo cáo…_")
                inc = self.store.get(inc.id)
            sent = self.notifier.send_report(
                inc.report_refs, sender_name, float(inc.thread_ts) if inc.source != "test" else time.time(), text,
                res["issue_info"], inv, inc.permalink, filename_prefix="incident" if inc.source != "test" else "test",
            )
            self._status(inc, text, (
                f"✅ _Đã phân tích xong sau {elapsed / 60:.1f} phút bằng {inv['llm_model']}. Báo cáo và gợi ý trả lời khách ở trong thread này._"
                if sent else "❌ _Phân tích xong nhưng gửi báo cáo thất bại — xem log của bot._"
            ))
        else:
            print_result(res)
        return True

    # ------------------------------------------------------------------
    # Test thủ công (không cần tin Slack thật)
    # ------------------------------------------------------------------
    def run_test(self, sender_name: str, text: str) -> None:
        print("\n" + "=" * 65)
        print(f"📩 [{self.project.name}] TIN NHẮN TEST TỪ: {sender_name}")
        print(f"⚡ MODEL CHAIN: {' -> '.join(a.label for a in self.chain.agents)}")
        print("-" * 65)
        print(text)
        print("=" * 65)
        try:
            triage = self.chain.triage(sender_name, text)
        except NoModelAvailableError as e:
            print(f"\n🚫 KHÔNG CÓ MODEL KHẢ DỤNG: {e}")
            return
        print(f"\n[Triage] is_issue={triage['is_issue']} ({triage['llm_model']}, {triage['elapsed']:.1f}s): {triage['summary']}")
        if not triage["is_issue"]:
            print("\n🟢 KẾT LUẬN: Không phải yêu cầu trợ giúp, bot bỏ qua.")
            return
        inc = self.store.create(
            self.project.name, "test", f"{time.time():.6f}", None, sender_name, text,
            source="test", summary=triage["summary"],
        )
        self.store.add_event(inc.id, EV_TRIAGE, content=triage, model=triage["llm_model"], elapsed=triage["elapsed"])
        self._start_report_thread(inc, text, f"🧪 _Test: đang phân tích… ({_now()})_")
        try:
            self._investigate(self.store.get(inc.id), text)
        except StopCycle:
            print("\n🚫 Dừng: không có model khả dụng.")
        print(f"\n(Đã lưu incident #{inc.id} vào {self.store.path})")

    # ------------------------------------------------------------------
    # Thread của khách: reply mới, reaction đóng ca, follow-up
    # ------------------------------------------------------------------
    def check_threads(self) -> None:
        assert self.slack
        for inc in self.store.list_by_status(self.project.name, [STATUS_OPEN]):
            if inc.source not in ("slack", "thread"):
                continue
            if inc.followup_until and time.time() > inc.followup_until:
                self.store.update(inc.id, status=STATUS_RESOLVED, resolved_reason="auto_closed")
                self.store.add_event(inc.id, EV_RESOLUTION, content="Tự đóng do hết hạn theo dõi thread.")
                print(f" -> [#{inc.id}] Hết hạn theo dõi, tự đóng ca.")
                continue
            msgs = self.slack.get_replies(inc.channel_id, inc.thread_ts)
            if not msgs:
                continue
            if self._check_resolved(inc, msgs[0]):
                continue
            self._record_replies(inc, msgs, handled=False)
            self.maybe_followup(self.store.get(inc.id), msgs)

    def _resolve_hit(self, reactions: List[Dict[str, Any]], team_only: bool) -> Optional[Tuple[str, str]]:
        """Tìm reaction đóng ca. Trả về (tên reaction, user_id) hoặc None."""
        wanted = set(self.project.slack.resolve_reactions)
        for r in reactions or []:
            name = (r.get("name") or "").split("::")[0]  # bỏ hậu tố skin-tone
            if name not in wanted:
                continue
            users = [u for u in r.get("users") or [] if (self._is_team(u) if team_only else True)]
            if users:
                return name, users[0]
        return None

    def _check_resolved(self, inc: Incident, root: Dict[str, Any]) -> bool:
        hit, where = None, ""
        # 1. Reaction trên tin báo cáo của bot (DM / channel nội bộ): khách không thấy
        for ref in inc.report_refs:
            hit = self._resolve_hit(self.slack.get_reactions(ref["channel"], ref["ts"]), team_only=(ref.get("kind") == "channel"))
            if hit:
                where = "tin báo cáo"
                break
        # 2. Reaction trên tin gốc của khách (chỉ tính người trong team)
        if not hit and self.project.slack.resolve_on_customer_message:
            hit = self._resolve_hit(root.get("reactions") or [], team_only=True)
            where = "tin gốc của khách" if hit else ""
        if not hit:
            return False
        reaction, uid = hit
        who = self._user_name(uid)
        self.store.update(inc.id, status=STATUS_RESOLVED, resolved_reason="reaction")
        self.store.add_event(inc.id, EV_RESOLUTION, content=f"Đóng ca bằng reaction :{reaction}: của {who} trên {where}.", author_id=uid, author_name=who)
        if self.notifier and inc.report_refs:
            self.notifier.reply(inc.report_refs, f"✅ Ca đã được đóng (reaction :{reaction}: của {who} trên {where}).")
        print(f" -> [#{inc.id}] Đóng ca bằng reaction :{reaction}: của {who} trên {where}.")
        return True

    def _record_replies(self, inc: Incident, msgs: List[Dict[str, Any]], handled: bool) -> None:
        """Lưu các reply mới (sau last_seen_reply_ts) vào store: dev -> dev_reply, khách -> customer_message."""
        last_seen = float(inc.last_seen_reply_ts or inc.thread_ts)
        newest = last_seen
        for m in msgs[1:]:
            try:
                ts = float(m.get("ts", "0"))
            except ValueError:
                continue
            newest = max(newest, ts)
            if ts <= last_seen or not _is_human(m):
                continue
            uid = m.get("user")
            text = _msg_text(m)
            if not text:
                continue
            if self._is_team(uid):
                self.store.add_event(inc.id, EV_DEV_REPLY, content=text, author_id=uid, author_name=self._user_name(uid), ts=m["ts"])
            else:
                self.store.add_event(inc.id, EV_CUSTOMER_MESSAGE, content=text, author_id=uid, author_name=self._user_name(uid), ts=m["ts"], handled=handled)
                print(f" -> [#{inc.id}] Reply mới của khách: {text[:80]}")
        if newest > last_seen:
            self.store.update(inc.id, last_seen_reply_ts=f"{newest:.6f}")

    def _transcript(self, msgs: List[Dict[str, Any]], limit: int = 40) -> str:
        lines = []
        human = [m for m in msgs if _is_human(m)]
        if len(human) > limit:
            lines.append(f"(… bỏ bớt {len(human) - limit} tin cũ …)")
            human = [human[0]] + human[-(limit - 1):]
        for m in human:
            uid = m.get("user")
            role = "DEV" if self._is_team(uid) else "KHÁCH"
            text = _msg_text(m)
            if len(text) > 1500:
                text = text[:1500] + "…"
            lines.append(f"[{role}] {self._user_name(uid)} ({_fmt_ts(m.get('ts'))}):\n{text}")
        return "\n\n".join(lines)

    def maybe_followup(self, inc: Incident, msgs: List[Dict[str, Any]], force: bool = False) -> bool:
        """Chạy follow-up nếu có reply mới của khách chưa xử lý. Trả về True nếu đã chạy điều tra follow-up."""
        pending = self.store.unhandled_customer_messages(inc.id)
        human = [m for m in msgs if _is_human(m)]
        if not pending and not force:
            return False

        if not force:
            # Dev đã trả lời sau tin của khách -> coi như đã xử lý, không điều tra lại
            if human and self._is_team(human[-1].get("user")):
                self.store.mark_handled([r["id"] for r in pending])
                self.store.add_event(inc.id, EV_NOTE, content="Bỏ qua follow-up: dev đã trả lời sau reply của khách.")
                return False
            latest = max(float(r["ts"]) for r in pending)
            if time.time() - latest < self.debounce:
                print(f" -> [#{inc.id}] Chờ khách gõ xong (debounce {self.debounce}s)...")
                return False

        if pending:
            new_replies = "\n".join(f"- {r['author_name']} ({_fmt_ts(r['ts'])}): {r['content']}" for r in pending)
        else:
            customer = [m for m in human if not self._is_team(m.get("user"))]
            last = customer[-1] if customer else (human[-1] if human else msgs[0])
            new_replies = f"- {self._user_name(last.get('user'))} ({_fmt_ts(last.get('ts'))}): {_msg_text(last)}"

        root_text = _msg_text(msgs[0]) if msgs else ""
        sender_name = inc.sender_name or "Client"
        transcript = self._transcript(msgs)
        prev = self.store.latest_investigation(inc.id)

        try:
            ft = self.chain.followup_triage(inc.summary or "", (prev or {}).get("final_root_cause", ""), transcript, new_replies)
        except NoModelAvailableError as e:
            self._handle_no_model(e, sender_name, new_replies, inc)
            raise StopCycle()
        self.store.add_event(inc.id, EV_FOLLOWUP_TRIAGE, content=ft, model=ft["llm_model"], elapsed=ft["elapsed"])
        print(f" -> [#{inc.id}] Follow-up triage: {ft['category']} | {ft['summary']}")

        if not inc.report_refs and self.notifier:
            self._start_report_thread(inc, root_text, "🧵 _Ca được mở lại để xử lý reply trong thread._")
            inc = self.store.get(inc.id)

        if ft["category"] in ("resolved", "thanks"):
            note = (
                f"🙌 Khách vừa trả lời: _{ft['summary']}_\n"
                f"Không cần điều tra thêm. Thả :{self.project.slack.resolve_reactions[0]}: vào tin báo cáo đầu thread này để đóng ca."
            )
            if self.notifier and inc.report_refs:
                self.notifier.reply(inc.report_refs, note)
            else:
                print(note)
            self.store.mark_handled([r["id"] for r in pending])
            return False

        if self.notifier and inc.report_refs:
            self.notifier.reply(inc.report_refs, f"🧵 Khách trả lời thêm (`{ft['category']}`): _{ft['summary']}_\n⏳ _Đang điều tra follow-up… ({_now()})_")

        t0 = time.time()
        try:
            res = self.chain.followup(sender_name, root_text, prev, transcript, new_replies, ft["category"])
            if res.get("is_issue", True) and self.chain.reviewer:
                res = self.chain.review(sender_name, root_text, res, is_followup=True)
        except NoModelAvailableError as e:
            self._handle_no_model(e, sender_name, new_replies, inc)
            raise StopCycle()

        inv = res["investigation"]
        self.store.add_event(inc.id, EV_INVESTIGATION, content=res["raw_structured"], model=inv["llm_model"], elapsed=time.time() - t0)
        if inv.get("client_reply"):
            self.store.add_event(inc.id, EV_SUGGESTED_REPLY, content=inv["client_reply"], model=inv["llm_model"])
        updates: Dict[str, Any] = {"followup_until": time.time() + self.project.slack.followup_days * 86400}
        if inv.get("session_id"):
            updates["agent_session_id"] = inv["session_id"]
        self.store.update(inc.id, **updates)
        self.store.mark_handled([r["id"] for r in pending])

        if self.notifier and inc.report_refs:
            self.notifier.send_followup(
                inc.report_refs, ft["category"], new_replies, float(inc.thread_ts), sender_name, root_text,
                res["issue_info"], inv, inc.permalink,
            )
        else:
            print(f"\n🧵 FOLLOW-UP ({ft['category']}): {new_replies}")
            print_result(res)
        return True

    # ------------------------------------------------------------------
    # Kích hoạt thủ công theo permalink
    # ------------------------------------------------------------------
    def run_thread(self, permalink: str, force: bool = False) -> None:
        assert self.slack, "--thread cần Slack client để đọc thread"
        parsed = SlackClient.parse_permalink(permalink)
        if not parsed:
            print(f"❌ Permalink không hợp lệ: {permalink}")
            return
        channel_id, root_ts = parsed["channel"], parsed["thread_ts"]
        if channel_id not in self.project.slack.channels:
            print(f"⚠️ Channel {channel_id} không nằm trong slack.channels của dự án {self.project.name}, vẫn tiếp tục.")
        msgs = self.slack.get_replies(channel_id, root_ts)
        if not msgs:
            print("❌ Không đọc được thread (kiểm tra quyền của read token).")
            return
        root = msgs[0]
        try:
            inc = self.store.find(self.project.name, channel_id, root["ts"])
            if inc and inc.status != STATUS_INVESTIGATING:
                print(f"[#{inc.id}] Ca đã có (trạng thái {inc.status}), xử lý reply trong thread...")
                if inc.status != STATUS_OPEN:
                    self.store.update(inc.id, status=STATUS_OPEN, resolved_reason=None,
                                      followup_until=time.time() + self.project.slack.followup_days * 86400)
                self._record_replies(inc, msgs, handled=False)
                if not self.store.unhandled_customer_messages(inc.id) and not force:
                    print("Không có reply mới của khách cần xử lý. Dùng --force để chạy follow-up với thread hiện tại.")
                    return
                # Kích hoạt thủ công: bỏ qua debounce và kiểm tra "dev đã trả lời"
                self.maybe_followup(self.store.get(inc.id), msgs, force=True)
                return

            # Ca mới: điều tra lần đầu với tin gốc + toàn bộ reply
            if not inc:
                user_id = root.get("user")
                sender_name = self._user_name(user_id)
                inc = self.store.create(
                    self.project.name, channel_id, root["ts"], user_id, sender_name, _msg_text(root),
                    source="thread", permalink=self.slack.get_permalink(channel_id, root["ts"]),
                )
            self._record_replies(inc, msgs, handled=True)
            text = _msg_text(root)
            if len(msgs) > 1:
                text += "\n\n--- Các reply trong thread (theo thứ tự thời gian) ---\n" + self._transcript(msgs[1:])
            inc = self.store.get(inc.id)
            if not inc.report_refs:
                self._start_report_thread(inc, _msg_text(root), f"⏳ _Đang phân tích thread (kích hoạt thủ công, {_now()})…_")
                inc = self.store.get(inc.id)
            self._investigate(inc, text)
        except StopCycle:
            print("🚫 Dừng: không có model khả dụng.")
        finally:
            self._save_state()


def print_result(res: Dict[str, Any]) -> None:
    inv = res["investigation"]
    info = res["issue_info"]
    print("\n" + "=" * 65)
    print(f"📊 KẾT QUẢ ({inv.get('llm_model')}): is_issue={res['is_issue']} | {info.get('summary')}")
    print("-" * 65)
    if inv.get("what_changed"):
        print(f"🔄 Điều gì thay đổi: {inv['what_changed']}")
    findings = inv.get("verified_db_data", {}).get("key_findings", [])
    print("🟢 ĐÃ ĐỐI CHIẾU DB/LOG" if findings else "🟡 Phân tích theo code")
    for f in findings:
        print(f"  • {f}")
    print(f"\n🔍 Root cause:\n{inv.get('root_cause')}")
    print(f"\n📁 File trọng tâm: {inv.get('primary_file')}")
    if inv.get("action_plan"):
        print("\n🛠️ Action plan:")
        for i, step in enumerate(inv["action_plan"], 1):
            print(f"  {i}. {step}")
    if inv.get("need_user_input") and inv.get("question_for_client"):
        print(f"\n❓ Cần hỏi lại khách: {inv['question_for_client']}")
    if inv.get("client_reply"):
        print("\n💬 Gợi ý trả lời khách:\n" + "-" * 30 + f"\n{inv['client_reply']}\n" + "-" * 30)
    if inv.get("full_markdown_report"):
        print("\n📄 (Có full_markdown_report, " + str(len(inv["full_markdown_report"])) + " ký tự)")
