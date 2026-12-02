import os
import time
import json
import argparse
from typing import Dict, Any

from config import env_str, load_config
from slack_client import SlackClient
from cli_agents import AgentChain, NoModelAvailableError, build_agent_chain
from notifier import send_issue_report, send_no_model_alert, send_processing_ack, finish_processing_ack

def load_state(state_path: str) -> Dict[str, Any]:
    if os.path.exists(state_path):
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {
        "last_seen_ts": 0.0,
        "processed_ids": []
    }

def save_state(state_path: str, state: Dict[str, Any]) -> None:
    # Giữ tối đa 200 ID gần nhất để tránh file phình to
    if len(state["processed_ids"]) > 200:
        state["processed_ids"] = state["processed_ids"][-200:]
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)

def run_triage_cycle(
    slack: SlackClient,
    chain: AgentChain,
    config: Dict[str, Any],
    state: Dict[str, Any],
    state_path: str,
) -> int:
    channel_id = config["slack"]["channel_id"]
    admin_id = config["slack"]["admin_user_id"]
    attach_md = config.get("slack", {}).get("attach_markdown_file", True)
    alert_cooldown = config.get("agent", {}).get("no_model_alert_cooldown_seconds", 3600)
    last_seen_ts = state.get("last_seen_ts", 0.0)

    # Lấy tin nhắn mới từ channel (đã sắp xếp cũ -> mới)
    messages = slack.get_channel_history(
        channel_id=channel_id,
        oldest=last_seen_ts if last_seen_ts > 0 else None,
        limit=20
    )

    if not messages:
        return 0

    issues_found = 0
    newest_ts = last_seen_ts

    for msg in messages:
        ts_str = msg.get("ts", "0")
        try:
            ts = float(ts_str)
        except ValueError:
            continue

        if ts <= last_seen_ts or ts_str in state["processed_ids"]:
            continue

        text = msg.get("text", "").strip()
        user_id = msg.get("user", "")

        # Bỏ qua tin nhắn trống
        if not text:
            state["processed_ids"].append(ts_str)
            newest_ts = max(newest_ts, ts)
            continue

        sender_name = slack.get_user_name(user_id)
        print(f"\n[Incoming Message] [{sender_name}]: {text[:80]}...")

        # Tin nhắn đã triage + gửi "đang xử lý" ở chu kỳ trước nhưng điều tra chưa xong (vd: hết model)
        pending = state.setdefault("pending", {}).get(ts_str)

        try:
            # Bước 1: Phân loại nhanh — client có cần trợ giúp không?
            if pending:
                triage = pending["triage"]
                ack_ref = pending.get("ack")
                print(" -> (Tiếp tục điều tra tin nhắn đã báo 'đang xử lý' ở chu kỳ trước)")
                finish_processing_ack(
                    slack, ack_ref, sender_name, text, triage,
                    f"⏳ _Đang thử lại phân tích… ({time.strftime('%H:%M:%S')})_",
                )
            else:
                triage = chain.triage(sender_name, text)
                print(f" -> Triage ({triage.get('llm_model')}, {triage.get('elapsed', 0):.1f}s): is_issue={triage['is_issue']}, Project={triage.get('project')}, Summary={triage.get('summary')}")
                if not triage["is_issue"]:
                    state.pop("last_no_model_alert_ts", None)
                    state["processed_ids"].append(ts_str)
                    newest_ts = max(newest_ts, ts)
                    continue

                # Bước 2: Báo ngay "đang xử lý" để biết bot đã nhận yêu cầu
                ack_ref = send_processing_ack(slack, admin_id, sender_name, text, triage)
                state["pending"][ts_str] = {"triage": triage, "ack": ack_ref}
                save_state(state_path, state)

            # Bước 3: Điều tra sâu (trace code, DB, CloudWatch)
            t0 = time.time()
            res = chain.triage_and_investigate(sender_name, text)
        except NoModelAvailableError as e:
            print(f" -> 🚫 Không có model khả dụng: {e}")
            now = time.time()
            if now - state.get("last_no_model_alert_ts", 0) >= alert_cooldown:
                if send_no_model_alert(slack, admin_id, sender_name, text, e.failures):
                    state["last_no_model_alert_ts"] = now
            else:
                print(" -> (Đã cảnh báo gần đây, bỏ qua gửi lại để tránh spam)")
            if ts_str in state.get("pending", {}):
                p = state["pending"][ts_str]
                finish_processing_ack(
                    slack, p.get("ack"), sender_name, text, p["triage"],
                    f"⚠️ _Tạm dừng: không có model khả dụng ({time.strftime('%H:%M:%S')}). Bot sẽ tự thử lại ở chu kỳ poll kế tiếp._",
                )
            # Dừng chu kỳ, KHÔNG đánh dấu tin nhắn này đã xử lý để thử lại ở chu kỳ sau
            break

        state.pop("last_no_model_alert_ts", None)
        if res.get("is_issue") and chain.reviewer:
            finish_processing_ack(
                slack, ack_ref, sender_name, text, triage,
                f"🔍 _Đã điều tra xong bằng {res['investigation'].get('llm_model')}, đang nhờ {chain.reviewer.label} review lại kết quả… ({time.strftime('%H:%M:%S')})_",
            )
            res = chain.review_investigation(sender_name, text, res)

        is_issue = res["is_issue"]
        issue_info = res["issue_info"]
        investigation = res["investigation"]
        elapsed = time.time() - t0
        print(f" -> Investigation ({investigation.get('llm_model')}): is_issue={is_issue}, Project={issue_info.get('project')}, Summary={issue_info.get('summary')}")

        if is_issue:
            issues_found += 1
            print(f" -> 🚨 ISSUE PHÁT HIỆN! Root cause: {(investigation.get('root_cause') or '')[:100]}...")
            sent = send_issue_report(
                slack, admin_id, sender_name, ts, text, issue_info, investigation, attach_md=attach_md
            )
            status_line = (
                f"✅ _Đã phân tích xong sau {elapsed / 60:.1f} phút bằng {investigation.get('llm_model')}. Báo cáo chi tiết ở tin nhắn bên dưới._"
                if sent else
                f"❌ _Phân tích xong nhưng gửi báo cáo thất bại — xem log của bot._"
            )
        else:
            status_line = f"ℹ️ _Sau khi điều tra sâu, {investigation.get('llm_model')} kết luận đây không phải sự cố cần xử lý._"

        finish_processing_ack(slack, ack_ref, sender_name, text, triage, status_line)
        state["pending"].pop(ts_str, None)
        state["processed_ids"].append(ts_str)
        newest_ts = max(newest_ts, ts)

    state["last_seen_ts"] = newest_ts
    save_state(state_path, state)
    return issues_found

def main():
    parser = argparse.ArgumentParser(description="Slack Client Issue Triage & Codebase Investigator Bot")
    parser.add_argument("--once", action="store_true", help="Chạy kiểm tra 1 lần rồi thoát (thích hợp cron/test)")
    parser.add_argument("--daemon", action="store_true", help="Chạy daemon liên tục theo chu kỳ poll_interval")
    parser.add_argument("--reset-state", action="store_true", help="Reset state.json để quét lại từ đầu")
    parser.add_argument("--test", type=str, help="Nhập trực tiếp 1 tin nhắn để test ngay lập tức mà không cần chờ Slack")
    parser.add_argument("--sender", type=str, default="Simone Blackburn", help="Tên người gửi khi dùng --test")
    parser.add_argument("--no-slack", action="store_true", help="Không gửi DM khi test")
    parser.add_argument("--state-file", type=str, default=None, help="File lưu state (mặc định: env STATE_FILE hoặc state.json)")
    args = parser.parse_args()

    base_dir = os.path.dirname(os.path.abspath(__file__))
    state_arg = args.state_file or env_str("STATE_FILE", "state.json")
    state_path = state_arg if os.path.isabs(state_arg) else os.path.join(base_dir, state_arg)

    config = load_config()

    if args.reset_state and os.path.exists(state_path):
        os.remove(state_path)
        print("[Bot] Đã reset state.json.")

    state = load_state(state_path)

    slack = SlackClient()
    chain = build_agent_chain(config, base_dir)

    channel_name = config["slack"]["channel_id"]
    poll_interval = config["slack"]["poll_interval_seconds"]

    print(f"=== Slack Issue Triage & Codebase Investigator ===")
    print(f"Channel giám sát: {channel_name} (gappersonnel-nexus)")
    print(f"Admin nhận DM: {config['slack']['admin_user_id']} ({slack.get_user_name(config['slack']['admin_user_id'])})")
    print(f"Workspaces: {list(config.get('workspaces', {}).keys())}")
    print(f"Model chain: {' -> '.join(a.label for a in chain.agents)} -> Slack alert")
    if chain.reviewer:
        print(f"Reviewer: {chain.reviewer.label} (tối đa {chain.review_max_rounds} vòng)")
    print(f"==================================================")

    if args.test:
        from manual_test import run_manual_test
        run_manual_test(args.sender, args.test, send_slack=not args.no_slack)
        return

    if args.once or not args.daemon:
        print("\n[Mode: Single Run] Đang quét tin nhắn...")
        found = run_triage_cycle(slack, chain, config, state, state_path)
        print(f"\n[Xong] Tìm thấy và xử lý {found} sự cố.")
    else:
        print(f"\n[Mode: Daemon] Bắt đầu chạy ngầm mỗi {poll_interval}s. Bấm Ctrl+C để dừng.\n")
        try:
            while True:
                run_triage_cycle(slack, chain, config, state, state_path)
                time.sleep(poll_interval)
        except KeyboardInterrupt:
            print("\n[Bot] Đã dừng daemon.")

if __name__ == "__main__":
    main()
