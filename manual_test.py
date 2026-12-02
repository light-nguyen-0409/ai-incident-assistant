import os
import sys
import time
import json
import argparse
from typing import Optional, Dict, Any, List

from config import load_config
from slack_client import SlackClient
from cli_agents import NoModelAvailableError, build_agent_chain
from notifier import send_issue_report, send_no_model_alert, send_processing_ack, finish_processing_ack

SAMPLE_MESSAGES = [
    {
        "sender": "Simone Blackburn",
        "text": "Hi @phuong.nguyen - Would it be possible for someone to look into this one for me, when we try and move the following leventmusa66@yahoo.com to Matchmaker it comes back with an error saying unexpected error there is no Gender info. It also looks like the declaration page is marked as complete however there is no information saved in it."
    },
    {
        "sender": "Simone Blackburn",
        "text": "Hi @phuong.nguyen - Apologies we have just had this pop up, so was wondering if we can get someone to look at it. On Page 29 of the application pack we have the document that is proof that the KID has been viewed by the worker. Unfortunately the link on this document doesn't seem to be working as it has an extra space at the end of the first line. This is how it looks when its copied and pasted - https://issuu.com/gappersonnel/docs/01._kid_gphl_-_paye_cfs_13.04.26?fr=xKAE9_zMzMw"
    },
    {
        "sender": "Simone Blackburn",
        "text": "Hi @phuong.nguyen, Would it be possible for someone to look at the below error, this pops up when completing a sharecode check for fatimafaisal385@gmail.com . We have checked on the gov.uk website and it is coming through as expected. Cheers"
    },
    {
        "sender": "Brian Halstead",
        "text": "Hi Everyone, Apologies the update on the 1.6.9 release is so late in the day. I'm afraid we're going to have to push the release back to 7am UK time Wednesday 21st October. The marketing team are doing their best, but the notes aren't going to be ready in time for tomorrow morning."
    }
]

def run_manual_test(
    sender: str,
    text: str,
    send_slack: bool = True,
):
    base_dir = os.path.dirname(os.path.abspath(__file__))
    config = load_config()

    admin_id = config["slack"]["admin_user_id"]
    slack = SlackClient()
    chain = build_agent_chain(config, base_dir)

    print("\n" + "=" * 65)
    print(f"📩 TIN NHẮN ĐẦU VÀO TỪ: {sender}")
    print(f"⚡ MODEL CHAIN: {' -> '.join(a.label for a in chain.agents)} -> Slack alert")
    print("-" * 65)
    print(text)
    print("=" * 65)

    ack_ref = None
    try:
        print("\n[Bước 1] Đang phân loại tin nhắn...")
        triage = chain.triage(sender, text)
        print(f" -> is_issue={triage['is_issue']} ({triage.get('llm_model')}, {triage.get('elapsed', 0):.1f}s): {triage.get('summary')}")
        if not triage["is_issue"]:
            print("\n🟢 KẾT LUẬN: Tin nhắn này không phải yêu cầu trợ giúp. Bot bỏ qua không gửi cảnh báo.")
            return
        if send_slack:
            print("\n[Bước 2] Gửi thông báo 'đang xử lý' vào Slack DM...")
            ack_ref = send_processing_ack(slack, admin_id, sender, text, triage)

        print("\n[Bước 3] Đang điều tra codebase / DB tự động...")
        t0 = time.time()
        res = chain.triage_and_investigate(sender, text)
        if res.get("is_issue") and chain.reviewer:
            if ack_ref:
                finish_processing_ack(
                    slack, ack_ref, sender, text, triage,
                    f"🔍 _Đã điều tra xong bằng {res['investigation'].get('llm_model')}, đang nhờ {chain.reviewer.label} review lại kết quả… ({time.strftime('%H:%M:%S')})_",
                )
            print(f"\n[Bước 4] Đang nhờ {chain.reviewer.label} review kết quả điều tra...")
            res = chain.review_investigation(sender, text, res)
    except NoModelAvailableError as e:
        print(f"\n🚫 KHÔNG CÓ MODEL KHẢ DỤNG: {e}")
        if send_slack:
            send_no_model_alert(slack, admin_id, sender, text, e.failures)
            if ack_ref:
                finish_processing_ack(slack, ack_ref, sender, text, triage, "⚠️ _Dừng: không có model khả dụng._")
        return
    t1 = time.time()

    is_issue = res["is_issue"]
    issue_info = res["issue_info"]
    investigation = res["investigation"]

    print(f" -> Hoàn tất sau {t1 - t0:.1f}s bằng {investigation.get('llm_model')}.")
    print(f" -> Có phải lỗi/yêu cầu hỗ trợ (is_issue): {is_issue}")
    print(f" -> Tóm tắt sự cố: {issue_info.get('summary')}")

    if not is_issue:
        if ack_ref:
            finish_processing_ack(slack, ack_ref, sender, text, triage, "ℹ️ _Sau khi điều tra sâu, kết luận đây không phải sự cố cần xử lý._")
        print("\n🟢 KẾT LUẬN: Tin nhắn này không phải lỗi của client (cuộc họp / chit-chat / thông báo). Bot bỏ qua không gửi cảnh báo.")
        return

    print("\n" + "=" * 65)
    print(f"📊 KẾT QUẢ ĐIỀU TRA ({investigation.get('llm_model')}):")
    print("-" * 65)
    if investigation.get("verified_by_db"):
        print("🟢 TRẠNG THÁI: ĐÃ ĐỐI CHIẾU DỮ LIỆU DB & LOG HỆ THỐNG")
        for finding in investigation.get("verified_db_data", {}).get("key_findings", []):
            print(f"  • {finding}")
    else:
        print("🟡 TRẠNG THÁI: Phân tích theo Codebase logic")

    print(f"\n🔍 Nguyên nhân gốc rễ (Root Cause):\n{investigation.get('root_cause')}")
    print(f"\n📁 File trọng tâm: {investigation.get('primary_file')}")
    if investigation.get("detailed_explanation"):
        print(f"\n💡 Giải thích chi tiết:\n{investigation.get('detailed_explanation')}")

    if investigation.get("need_user_input") and investigation.get("question_for_client"):
        print(f"\n❓ CẦN HỎI LẠI PHÍA USER / CLIENT ĐỂ LÀM RÕ:\n  👉 {investigation.get('question_for_client')}")

    if investigation.get("action_plan"):
        print("\n🛠️ Action Plan đề xuất:")
        for idx, step in enumerate(investigation.get("action_plan", []), 1):
            print(f"  {idx}. {step}")

    if send_slack:
        print("\n[Bước 4] Đang gửi báo cáo vào Slack DM của bạn...")
        sent = send_issue_report(
            slack, admin_id, sender, time.time(), text, issue_info, investigation,
            attach_md=True, filename_prefix="manual_test"
        )
        finish_processing_ack(
            slack, ack_ref, sender, text, triage,
            f"✅ _Đã phân tích xong sau {(t1 - t0) / 60:.1f} phút. Báo cáo chi tiết ở tin nhắn bên dưới._" if sent
            else "❌ _Phân tích xong nhưng gửi báo cáo thất bại._",
        )

def main():
    parser = argparse.ArgumentParser(description="Test thủ công tin nhắn client với bot")
    parser.add_argument("--msg", type=str, help="Nội dung tin nhắn cần test")
    parser.add_argument("--sender", type=str, default="Simone Blackburn", help="Tên người gửi (mặc định: Simone Blackburn)")
    parser.add_argument("--no-slack", action="store_true", help="Chỉ in ra terminal, không gửi vào Slack DM")
    args = parser.parse_args()

    if args.msg:
        run_manual_test(args.sender, args.msg, send_slack=not args.no_slack)
        return

    print("=========================================================")
    print("🛠️  CÔNG CỤ TEST THỦ CÔNG - SLACK ISSUE INVESTIGATOR BOT")
    print("=========================================================")
    print("Chọn một trong các tin nhắn mẫu thực tế của client:")
    print(" [1] Simone Blackburn: Lỗi Gender Matchmaker (leventmusa66@yahoo.com)")
    print(" [2] Simone Blackburn: Lỗi Link KID trên Page 29 bị hỏng khoảng trắng")
    print(" [3] Simone Blackburn: Lỗi Sharecode check (fatimafaisal385@gmail.com)")
    print(" [4] Brian Halstead: Hoãn lịch release 1.6.9 (Test: Bot sẽ bỏ qua vì không phải lỗi)")
    print(" [5] Tự nhập nội dung tin nhắn mới bất kỳ")
    print(" [0] Thoát")
    print("---------------------------------------------------------")

    choice = input("Nhập lựa chọn của bạn (1-5): ").strip()

    if choice in ("1", "2", "3", "4"):
        sample = SAMPLE_MESSAGES[int(choice) - 1]
        run_manual_test(sample["sender"], sample["text"], send_slack=not args.no_slack)
    elif choice == "5":
        sender = input("Nhập tên người gửi (mặc định: Client): ").strip() or "Client"
        print("Nhập/Paste nội dung tin nhắn (Bấm Enter 2 lần hoặc Ctrl+D để kết thúc):")
        lines = []
        while True:
            try:
                line = input()
                if not line and lines and not lines[-1]:
                    break
                lines.append(line)
            except EOFError:
                break
        msg = "\n".join(lines).strip()
        if msg:
            run_manual_test(sender, msg, send_slack=not args.no_slack)
        else:
            print("Tin nhắn rỗng.")
    else:
        print("Đã thoát.")

if __name__ == "__main__":
    main()
