"""Kiểm tra luồng pipeline không cần Slack / model thật (fake Slack + fake agent chain).

Chạy: venv/bin/python -m tests.test_pipeline_offline
"""
import os
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import config as cfgmod  # noqa: E402
from core.agents import normalize_investigation  # noqa: E402
from core.config import ConfigError, load_global_config, load_project  # noqa: E402
from core.incident_store import (  # noqa: E402
    EV_DEV_REPLY, EV_INVESTIGATION, EV_SUGGESTED_REPLY, STATUS_OPEN, STATUS_RESOLVED, IncidentStore,
)
from core.notifier import Notifier, mask_pii  # noqa: E402
from core.pipeline import Pipeline  # noqa: E402

CUSTOMER = "UCUSTOMER1"
DEV = "U0BU64R6VFH"
CHANNEL = "C058U2VNY2F"


class FakeSlack:
    def __init__(self):
        self.history: List[Dict[str, Any]] = []
        self.threads: Dict[str, List[Dict[str, Any]]] = {}
        self.posted: List[Dict[str, Any]] = []
        self.updated: List[Dict[str, Any]] = []
        self.uploads: List[Dict[str, Any]] = []
        self.reactions: Dict[Any, List[Dict[str, Any]]] = {}
        self._n = 0

    def get_channel_history(self, channel_id, oldest=None, limit=15):
        return [m for m in self.history if oldest is None or float(m["ts"]) > float(oldest)]

    def get_user_name(self, uid):
        return {CUSTOMER: "Brian Halstead", DEV: "Light"}.get(uid, uid)

    def get_permalink(self, channel, ts):
        return f"https://x.slack.com/archives/{channel}/p{ts.replace('.', '')}"

    def get_replies(self, channel, ts, limit=200):
        return self.threads.get(ts, [])

    def get_reactions(self, channel, ts):
        return self.reactions.get((channel, ts), [])

    def open_dm(self, uid):
        return f"D_{uid}"

    def post_message(self, channel, text, blocks=None, thread_ts=None, max_attempts=3):
        self._n += 1
        ts = f"{2000000000 + self._n}.000001"
        self.posted.append({"channel": channel, "text": text, "blocks": blocks, "thread_ts": thread_ts, "ts": ts})
        return {"channel": channel, "ts": ts}

    def update_message(self, channel, ts, text):
        self.updated.append({"channel": channel, "ts": ts, "text": text})
        return True

    def upload_file(self, target_id, content, filename="", title="", initial_comment=None, thread_ts=None):
        self.uploads.append({"channel": target_id, "filename": filename, "thread_ts": thread_ts, "content": content})
        return True


class FakeReviewer:
    label = "fake-reviewer"


class FakeChain:
    def __init__(self):
        self.agents = [type("A", (), {"label": "fake-agent"})()]
        self.reviewer = None
        self.review_max_rounds = 1
        self.calls: List[str] = []
        self.followup_category = "more_info"

    def triage(self, sender, text):
        self.calls.append("triage")
        return {"is_issue": "help" in text.lower(), "summary": "Khách cần reset Financial Information", "project": "CRS",
                "llm_model": "fake", "elapsed": 0.1}

    def _res(self, extra=None):
        raw = {
            "is_issue": True, "summary": "Ứng viên không đổi được sang Yes", "project": "CRS",
            "final_root_cause": "Lựa chọn No chưa từng được Submit", "primary_file": "app/X.php",
            "verified_db_findings": ["DB: progress in_progress"], "action_plan": ["Reload và chọn Yes"],
            "detailed_explanation": "…", "need_user_input": False, "question_for_client": None,
            "full_markdown_report": "### 1. Tóm tắt\n" + "x" * 100, "client_reply": "Hi Brian, no reset is needed.",
        }
        raw.update(extra or {})
        return normalize_investigation(raw, "fake-agent", 1.0, "sess-1")

    def investigate(self, sender, text):
        self.calls.append("investigate")
        return self._res()

    def followup_triage(self, summary, rc, transcript, new_replies):
        self.calls.append("followup_triage")
        self.last_transcript = transcript
        return {"category": self.followup_category, "summary": "Khách gửi thêm ảnh", "llm_model": "fake", "elapsed": 0.1}

    def followup(self, sender, text, prev, transcript, new_replies, category):
        self.calls.append("followup")
        assert prev and prev.get("final_root_cause"), "follow-up phải nhận kết quả điều tra trước"
        return self._res({"what_changed": "Kết luận cũ vẫn đúng", "root_cause_changed": False,
                          "client_reply": "Thanks Brian, please try Submit again."})

    def review(self, sender, text, res, is_followup=False):
        return res


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)
    print(f"  ✅ {msg}")


def main() -> int:
    tmp = tempfile.mkdtemp()
    cfgmod.STATE_DIR = tmp  # không đụng state thật
    project = load_project("crs")
    project.slack.team_user_ids = [DEV]
    store = IncidentStore(os.path.join(tmp, "incidents.db"))
    slack = FakeSlack()
    chain = FakeChain()
    gcfg = load_global_config()
    gcfg["followup_debounce_seconds"] = 0
    pipe = Pipeline(project, gcfg, chain, store, slack=slack, notifier=Notifier(slack, project, attach_md=True))
    pipe.state = {"channels": {CHANNEL: {"last_seen_ts": 1000.0, "processed_ids": []}}}

    print("1. Tin mới của khách -> điều tra -> báo cáo trong thread")
    root_ts = f"{time.time() - 600:.6f}"
    root = {"ts": root_ts, "user": CUSTOMER, "text": "Hi, need help: candidate a.b@gmail.com chose No"}
    slack.history = [
        root,
        {"ts": f"{time.time() - 590:.6f}", "user": CUSTOMER, "text": "Release notes tomorrow"},  # không phải issue
        {"ts": f"{time.time() - 580:.6f}", "user": DEV, "text": "help? dev top-level"},          # tin của dev: bỏ qua
    ]
    slack.threads[root_ts] = [root]
    found = pipe.run_cycle()
    check(found == 1, "1 sự cố mới")
    inc = store.find("crs", CHANNEL, root_ts)
    check(inc is not None and inc.status == STATUS_OPEN, "incident ở trạng thái open")
    check(len(inc.report_refs) == 1 and inc.report_refs[0]["kind"] == "dm", "có 1 tin gốc ở DM")
    thread_posts = [p for p in slack.posted if p["thread_ts"] == inc.report_refs[0]["ts"]]
    check(any(p["blocks"] for p in thread_posts), "báo cáo Block Kit nằm trong thread")
    check(any("Gợi ý trả lời khách" in p["text"] for p in thread_posts), "tin gợi ý trả lời khách nằm trong thread")
    check(slack.uploads and slack.uploads[0]["thread_ts"] == inc.report_refs[0]["ts"], "file .md upload vào thread")
    check(all(p["channel"].startswith("D_") for p in slack.posted), "không đăng gì vào channel khách")
    check(store.latest_event(inc.id, EV_SUGGESTED_REPLY) is not None, "lưu suggested_reply")
    check(chain.calls.count("investigate") == 1, "chỉ điều tra tin là issue")

    print("2. Chạy lại chu kỳ: không xử lý lại")
    chain.calls.clear()
    pipe.run_cycle()
    check("investigate" not in chain.calls, "không điều tra lại tin đã xử lý")

    print("3. Khách reply trong thread -> follow-up")
    slack.threads[root_ts] = [
        root,
        {"ts": f"{time.time() - 100:.6f}", "user": CUSTOMER, "text": "Still can't, screenshot attached",
         "files": [{"name": "shot.png"}]},
    ]
    chain.calls.clear()
    pipe.run_cycle()
    check(chain.calls == ["followup_triage", "followup"], "chạy phân loại reply rồi điều tra follow-up")
    check("[KHÁCH]" in chain.last_transcript and "shot.png" in chain.last_transcript, "transcript có vai trò và file đính kèm")
    check(len(store.unhandled_customer_messages(inc.id)) == 0, "reply đã đánh dấu xử lý")
    check(len(store.events(inc.id, [EV_INVESTIGATION])) == 2, "lưu 2 lần điều tra")
    check(any("Follow-up" in p["text"] for p in slack.posted), "gửi tóm tắt follow-up vào thread")

    print("4. Dev trả lời sau khách -> không điều tra lại")
    slack.threads[root_ts] += [
        {"ts": f"{time.time() - 50:.6f}", "user": CUSTOMER, "text": "Any update?"},
        {"ts": f"{time.time() - 40:.6f}", "user": DEV, "text": "Hi Brian, looking into it now."},
    ]
    chain.calls.clear()
    pipe.run_cycle()
    check("followup" not in chain.calls, "không follow-up khi dev đã trả lời")
    check(len(store.events(inc.id, [EV_DEV_REPLY])) == 1, "lưu dev_reply")

    print("5. Khách cảm ơn -> không điều tra")
    slack.threads[root_ts] += [{"ts": f"{time.time() - 30:.6f}", "user": CUSTOMER, "text": "Thanks, all working now"}]
    chain.followup_category = "thanks"
    chain.calls.clear()
    pipe.run_cycle()
    check(chain.calls == ["followup_triage"], "chỉ phân loại, không điều tra")

    print("6. Reaction đóng ca")
    project.slack.resolve_reactions = ["white_check_mark", "ok_hand"]
    root["reactions"] = [{"name": "ok_hand", "users": [CUSTOMER], "count": 1}]
    pipe.run_cycle()
    check(store.get(inc.id).status == STATUS_OPEN, "reaction của khách trên tin gốc không đóng ca")
    root["reactions"] = [{"name": "eyes", "users": [DEV], "count": 1}]
    pipe.run_cycle()
    check(store.get(inc.id).status == STATUS_OPEN, "reaction không nằm trong danh sách không đóng ca")
    root["reactions"] = [{"name": "ok_hand::skin-tone-3", "users": [DEV], "count": 1}]
    pipe.run_cycle()
    check(store.get(inc.id).status == STATUS_RESOLVED, "reaction khác ✅ trong danh sách (kể cả skin-tone) đóng ca")

    print("6b. Reaction trên tin báo cáo của bot (khách không thấy) -> đóng ca")
    root_b_ts = f"{time.time() - 200:.6f}"
    root_b = {"ts": root_b_ts, "user": CUSTOMER, "text": "Need help again"}
    slack.history.append(root_b)
    slack.threads[root_b_ts] = [root_b]
    pipe.run_cycle()
    inc_b = store.find("crs", CHANNEL, root_b_ts)
    check(inc_b.status == STATUS_OPEN, "ca mới đang mở")
    ref = inc_b.report_refs[0]
    slack.reactions[(ref["channel"], ref["ts"])] = [{"name": "white_check_mark", "users": [DEV], "count": 1}]
    pipe.run_cycle()
    check(store.get(inc_b.id).status == STATUS_RESOLVED, "đóng ca bằng reaction trên tin báo cáo trong DM")
    check(not root_b.get("reactions"), "không cần đụng vào tin của khách")

    print("7. Guardrail cấu hình + che PII")
    project.slack.report.mode = "channel"
    project.slack.report.channel_id = CHANNEL
    try:
        cfgmod.validate_project(project)
        check(False, "phải chặn report.channel_id trùng channel khách")
    except ConfigError:
        check(True, "chặn report.channel_id trùng channel khách")
    check(mask_pii("email a.b@gmail.com, tel 07700 900123") == "email a***@gmail.com, tel ***123", "che email và SĐT")
    check(mask_pii("ts 1796220844.123456 id #202069") == "ts 1796220844.123456 id #202069", "không che ts / ID")

    print("8. Báo cáo vào channel nội bộ (mode=both) có che PII")
    project.slack.report.mode = "both"
    project.slack.report.channel_id = "CINTERNAL"
    project.slack.report.mention_user_ids = [DEV]
    cfgmod.validate_project(project)
    slack2 = FakeSlack()
    pipe2 = Pipeline(project, gcfg, FakeChain(), store, slack=slack2, notifier=Notifier(slack2, project, attach_md=True))
    pipe2.state = {"channels": {CHANNEL: {"last_seen_ts": 1000.0, "processed_ids": []}}}
    root2_ts = f"{time.time() - 300:.6f}"
    slack2.history = [{"ts": root2_ts, "user": CUSTOMER, "text": "Need help with a.b@gmail.com"}]
    pipe2.run_cycle()
    inc2 = store.find("crs", CHANNEL, root2_ts)
    check(sorted(r["kind"] for r in inc2.report_refs) == ["channel", "dm"], "tin gốc ở cả DM và channel nội bộ")
    ch_posts = [p for p in slack2.posted if p["channel"] == "CINTERNAL"]
    dm_posts = [p for p in slack2.posted if p["channel"].startswith("D_")]
    check(ch_posts[0]["text"].startswith(f"<@{DEV}>"), "tag người cần tag ở channel")
    check(all("a.b@gmail.com" not in p["text"] for p in ch_posts), "channel: email bị che")
    check(any("a.b@gmail.com" in p["text"] for p in dm_posts), "DM: giữ nguyên email")
    check(all(p["channel"] != CHANNEL for p in slack2.posted), "không đăng gì vào channel khách")

    print("\nTất cả kiểm tra đều qua.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
