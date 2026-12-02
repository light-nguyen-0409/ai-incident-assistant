#!/usr/bin/env python3
"""
Công cụ tra cứu DB Production (read replica, read-only) cho agent CLI (agy / claude).

Cách dùng:
  db_query.py --project crs "SELECT id, email FROM candidates WHERE email = 'x@y.com'"
  db_query.py --project crs "SELECT ..." "SELECT ..."   # nhiều query trong 1 lần (dùng chung 1 SSH tunnel)
  echo "SELECT ..." | db_query.py --project crs -       # đọc query từ stdin

Cấu hình kết nối lấy từ khối `database` trong projects/<project>/project.yaml
(giá trị thật nằm trong .env theo tên biến khai báo ở yaml).

Guardrail (db_executor.DBExecutor): chỉ SELECT/WITH, chặn từ khóa ghi & bảng nhạy cảm,
session readonly, statement_timeout, tự thêm LIMIT 50, trả tối đa 10 dòng/query, mask trường nhạy cảm.
Kết quả in ra stdout dạng JSON.
"""
import os
import sys
import json
import contextlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core.config import ConfigError, load_project  # noqa: E402
from tools.db_executor import DBExecutor  # noqa: E402


def main() -> int:
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        return 0

    project_name = None
    if args[0] == "--project" and len(args) >= 2:
        project_name, args = args[1], args[2:]
    elif args[0].startswith("--project="):
        project_name, args = args[0].split("=", 1)[1], args[1:]
    if not project_name:
        print(json.dumps({"status": "ERROR", "error": "Thiếu --project <tên dự án>"}, ensure_ascii=False))
        return 2
    if not args:
        print(json.dumps({"status": "ERROR", "error": "Thiếu câu query"}, ensure_ascii=False))
        return 2

    queries = [sys.stdin.read()] if args == ["-"] else args

    try:
        project = load_project(project_name)
    except ConfigError as e:
        print(json.dumps({"status": "ERROR", "error": str(e)}, ensure_ascii=False))
        return 2

    db = DBExecutor(project.resolve_db_settings())
    if not db.is_enabled:
        print(json.dumps({"status": "DISABLED", "error": f"DB của dự án {project_name} chưa bật (database.enabled)"}, ensure_ascii=False))
        return 1

    # Log kết nối/tunnel của DBExecutor đẩy sang stderr để stdout chỉ còn JSON
    with contextlib.redirect_stdout(sys.stderr):
        results = db.execute_diagnostic_queries(queries)

    print(json.dumps(results, ensure_ascii=False, indent=1, default=str))
    return 0 if all(r.get("status") == "SUCCESS" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
