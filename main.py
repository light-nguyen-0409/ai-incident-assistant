#!/usr/bin/env python3
"""AI Incident Assistant – entrypoint.

Ví dụ:
  main.py --list-projects
  main.py --project crs --check-config
  main.py --project crs --test "Candidate x@y.com bị lỗi khi move sang Matchmaker" --sender "Simone Blackburn" --no-slack
  main.py --project crs --thread "https://<workspace>.slack.com/archives/C.../p..." [--force] [--no-slack]
  main.py --project crs --once
  main.py --all --daemon
"""
import argparse
import os
import sys
import time
from typing import List

from core.agents import build_agent_chain
from core.config import ConfigError, agent_config_for, list_projects, load_global_config, load_project
from core.incident_store import IncidentStore
from core.notifier import Notifier
from core.pipeline import Pipeline
from core.slack_client import SlackClient


def build_pipeline(name: str, global_cfg, store: IncidentStore, use_slack: bool, send_slack: bool) -> Pipeline:
    project = load_project(name)
    chain = build_agent_chain(project, agent_config_for(project, global_cfg))
    slack = SlackClient(project.slack.read_token, project.slack.send_token) if use_slack else None
    notifier = Notifier(slack, project, attach_md=global_cfg["attach_markdown_file"]) if (slack and send_slack) else None
    return Pipeline(project, global_cfg, chain, store, slack=slack, notifier=notifier)


def describe(p: Pipeline) -> None:
    proj = p.project
    rep = proj.slack.report
    print(f"=== [{proj.name}] {proj.display_name} ===")
    print(f"Channel khách: {', '.join(proj.slack.channels)}")
    targets = []
    if rep.use_dm:
        targets.append(f"DM {', '.join(rep.dm_user_ids)}")
    if rep.use_channel:
        targets.append(f"channel {rep.channel_id}")
    print(f"Nơi nhận báo cáo: {' + '.join(targets)}" + ("" if p.notifier else " (KHÔNG gửi Slack ở lần chạy này)"))
    print(f"Repo: {', '.join(proj.workspaces.values()) or '(không có)'}")
    print(f"DB: {'bật' if proj.resolve_db_settings()['enabled'] else 'tắt'} | Log: {', '.join(l.get('log_group', '') for l in proj.logs) or '(không có)'}")
    print(f"Model chain: {' -> '.join(a.label for a in p.chain.agents)}" + (f" | Reviewer: {p.chain.reviewer.label} (tối đa {p.chain.review_max_rounds} vòng)" if p.chain.reviewer else ""))


def main() -> int:
    parser = argparse.ArgumentParser(description="AI Incident Assistant – triage & điều tra sự cố từ Slack")
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--project", help="Tên dự án (thư mục trong projects/)")
    target.add_argument("--all", action="store_true", help="Chạy mọi dự án đang bật")
    parser.add_argument("--list-projects", action="store_true", help="Liệt kê dự án")
    parser.add_argument("--check-config", action="store_true", help="Kiểm tra cấu hình dự án rồi thoát")
    parser.add_argument("--once", action="store_true", help="Quét 1 lần rồi thoát")
    parser.add_argument("--daemon", action="store_true", help="Chạy liên tục theo SLACK_POLL_INTERVAL_SECONDS")
    parser.add_argument("--reset-state", action="store_true", help="Xóa state poll của dự án (lần chạy tới coi như lần đầu)")
    parser.add_argument("--since-hours", type=float, default=0, help="Lần đầu theo dõi channel: xử lý cả tin trong N giờ gần nhất (mặc định 0 = chỉ tin mới)")
    parser.add_argument("--test", type=str, help="Test 1 tin nhắn tự nhập, không cần chờ Slack")
    parser.add_argument("--sender", type=str, default="Simone Blackburn", help="Tên người gửi khi dùng --test")
    parser.add_argument("--thread", type=str, help="Permalink thread Slack cần điều tra / follow-up thủ công")
    parser.add_argument("--force", action="store_true", help="Với --thread: chạy follow-up kể cả khi không có reply mới của khách")
    parser.add_argument("--no-slack", action="store_true", help="Không gửi gì lên Slack (chỉ in ra terminal)")
    args = parser.parse_args()

    if args.list_projects:
        for name in list_projects(include_disabled=True):
            try:
                p = load_project(name)
                print(f"- {name}: {p.display_name} ({'bật' if p.enabled else 'tắt'})")
            except ConfigError as e:
                print(f"- {name}: ❌ {e}")
        return 0

    if not args.project and not args.all:
        parser.error("cần --project <tên> hoặc --all")

    global_cfg = load_global_config()
    try:
        names: List[str] = list_projects() if args.all else [args.project]
        if args.all and not names:
            print("Không có dự án nào đang bật.")
            return 1
        if args.check_config:
            for name in names:
                p = load_project(name)
                db = p.resolve_db_settings()
                print(f"✅ {name}: cấu hình hợp lệ | read token: {'có' if p.slack.read_token else 'THIẾU'} | "
                      f"send token: {'có' if p.slack.send_token else 'dùng read token'} | "
                      f"DB: {'bật' if db['enabled'] else 'tắt'}{' (thiếu host/name/user)' if db['enabled'] and not (db['host'] and db['name'] and db['user']) else ''}")
                for k, path in p.workspaces.items():
                    print(f"   repo {k}: {path} {'✅' if os.path.isdir(path) else '❌ không tồn tại'}")
            return 0
    except ConfigError as e:
        print(f"❌ {e}")
        return 2

    store = IncidentStore()

    if args.test or args.thread:
        if args.all:
            parser.error("--test / --thread chỉ dùng với --project")
        pipe = build_pipeline(args.project, global_cfg, store, use_slack=bool(args.thread) or not args.no_slack, send_slack=not args.no_slack)
        describe(pipe)
        if args.test:
            pipe.run_test(args.sender, args.test)
        else:
            pipe.run_thread(args.thread, force=args.force)
        return 0

    if args.no_slack:
        parser.error("--no-slack chỉ dùng với --test / --thread")

    pipes = [build_pipeline(n, global_cfg, store, use_slack=True, send_slack=True) for n in names]
    for p in pipes:
        if args.reset_state and os.path.exists(p.project.state_path):
            os.remove(p.project.state_path)
            p.state = {"channels": {}}
            print(f"[{p.project.name}] Đã reset state.")
        p.since_hours = args.since_hours
        describe(p)

    def cycle() -> int:
        total = 0
        for p in pipes:
            total += p.run_cycle()
        return total

    if args.daemon:
        interval = global_cfg["poll_interval_seconds"]
        print(f"\n[Daemon] Quét mỗi {interval}s. Ctrl+C để dừng.\n")
        try:
            while True:
                cycle()
                time.sleep(interval)
        except KeyboardInterrupt:
            print("\n[Daemon] Đã dừng.")
    else:
        found = cycle()
        print(f"\n[Xong] Xử lý {found} sự cố mới.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
