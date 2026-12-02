#!/usr/bin/env python3
"""Test thủ công với tin nhắn mẫu của dự án (projects/<name>/test_messages.yaml).

  venv/bin/python manual_test.py --project crs [--no-slack]
"""
import argparse
import os
import sys

import yaml

from core.config import ConfigError, load_global_config, load_project
from core.incident_store import IncidentStore
from main import build_pipeline, describe


def read_multiline() -> str:
    print("Nhập/Paste nội dung tin nhắn (Enter 2 lần hoặc Ctrl+D để kết thúc):")
    lines = []
    while True:
        try:
            line = input()
        except EOFError:
            break
        if not line and lines and not lines[-1]:
            break
        lines.append(line)
    return "\n".join(lines).strip()


def main() -> int:
    parser = argparse.ArgumentParser(description="Test thủ công tin nhắn client")
    parser.add_argument("--project", required=True)
    parser.add_argument("--no-slack", action="store_true", help="Chỉ in ra terminal, không gửi Slack")
    args = parser.parse_args()

    try:
        project = load_project(args.project)
    except ConfigError as e:
        print(f"❌ {e}")
        return 2
    samples_path = os.path.join(project.dir, "test_messages.yaml")
    samples = []
    if os.path.exists(samples_path):
        with open(samples_path, "r", encoding="utf-8") as f:
            samples = yaml.safe_load(f) or []

    print(f"🛠️  TEST THỦ CÔNG – {project.display_name}")
    for i, s in enumerate(samples, 1):
        print(f" [{i}] {s.get('sender')}: {s.get('label') or s.get('text', '')[:60]}")
    print(f" [{len(samples) + 1}] Tự nhập tin nhắn")
    print(" [0] Thoát")
    choice = input("Lựa chọn: ").strip()
    if not choice.isdigit() or int(choice) == 0:
        return 0
    idx = int(choice)
    if 1 <= idx <= len(samples):
        sender, text = samples[idx - 1]["sender"], samples[idx - 1]["text"]
    elif idx == len(samples) + 1:
        sender = input("Tên người gửi (mặc định: Client): ").strip() or "Client"
        text = read_multiline()
        if not text:
            print("Tin nhắn rỗng.")
            return 0
    else:
        return 0

    pipe = build_pipeline(args.project, load_global_config(), IncidentStore(), use_slack=not args.no_slack, send_slack=not args.no_slack)
    describe(pipe)
    pipe.run_test(sender, text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
