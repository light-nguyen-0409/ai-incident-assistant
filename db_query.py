#!/usr/bin/env python3
"""
Công cụ tra cứu DB Production (read replica, read-only) cho agent CLI (agy / claude).

Cách dùng:
  db_query.py "SELECT id, email FROM candidates WHERE email = 'x@y.com'"
  db_query.py "SELECT ..." "SELECT ..."        # nhiều query trong 1 lần (dùng chung 1 SSH tunnel)
  echo "SELECT ..." | db_query.py -            # đọc query từ stdin

Guardrail (db_executor.DBExecutor): chỉ SELECT/WITH, chặn từ khóa ghi & bảng nhạy cảm,
session readonly, statement_timeout, tự thêm LIMIT 50, trả tối đa 10 dòng/query, mask trường nhạy cảm.
Kết quả in ra stdout dạng JSON.
"""
import os
import sys
import json
import contextlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from db_executor import DBExecutor


def main() -> int:
    args = sys.argv[1:]
    if not args or args in (["-h"], ["--help"]):
        print(__doc__)
        return 0
    queries = [sys.stdin.read()] if args == ["-"] else args

    db = DBExecutor()
    if not db.is_enabled:
        print(json.dumps({"status": "DISABLED", "error": "DB_ENABLED=false trong .env"}, ensure_ascii=False))
        return 1

    # Log kết nối/tunnel của DBExecutor đẩy sang stderr để stdout chỉ còn JSON
    with contextlib.redirect_stdout(sys.stderr):
        results = db.execute_diagnostic_queries(queries)

    print(json.dumps(results, ensure_ascii=False, indent=1, default=str))
    return 0 if all(r.get("status") == "SUCCESS" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
