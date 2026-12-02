import os
import re
from typing import Dict, Any, List, Optional, Tuple

# Import psycopg2 and sshtunnel conditionally
try:
    import psycopg2
    from psycopg2.extras import RealDictCursor
    HAS_PSYCOPG2 = True
except ImportError:
    HAS_PSYCOPG2 = False

try:
    from sshtunnel import SSHTunnelForwarder
    HAS_SSHTUNNEL = True
except ImportError:
    HAS_SSHTUNNEL = False

class DBExecutor:
    # Danh sách từ khóa cấm tuyệt đối
    FORBIDDEN_KEYWORDS = [
        r"\bUPDATE\b", r"\bDELETE\b", r"\bDROP\b", r"\bALTER\b",
        r"\bTRUNCATE\b", r"\bINSERT\b", r"\bGRANT\b", r"\bREVOKE\b",
        r"\bCREATE\b", r"\bCOPY\b", r"\bVACUUM\b", r"\bEXECUTE\b",
        r"\bCALL\b", r"\bDO\b", r"\bINTO\b"
    ]

    # Danh sách bảng cấm truy cập
    FORBIDDEN_TABLES = [
        "oauth_access_tokens", "oauth_refresh_tokens", "personal_access_tokens",
        "sessions", "failed_jobs"
    ]

    def __init__(self, settings: Dict[str, Any]):
        """settings: kết quả của ProjectConfig.resolve_db_settings()."""
        self.settings = settings or {}
        self.is_enabled = bool(self.settings.get("enabled"))
        if self.is_enabled and self.settings.get("engine", "postgres") != "postgres":
            raise ValueError(f"DB engine `{self.settings.get('engine')}` chưa được hỗ trợ (hiện chỉ có postgres).")

    def validate_query(self, query: str) -> Tuple[bool, str, str]:
        """
        Kiểm tra an toàn câu query (Guardrail):
        1. Bắt buộc bắt đầu bằng SELECT hoặc WITH
        2. Không chứa từ khóa thay đổi dữ liệu/cấu trúc
        3. Không query bảng nhạy cảm
        4. Tự động thêm LIMIT 50 nếu thiếu
        """
        # Xóa comments
        clean_q = re.sub(r"--.*$", "", query, flags=re.MULTILINE)
        clean_q = re.sub(r"/\*.*?\*/", "", clean_q, flags=re.DOTALL).strip()

        if not clean_q:
            return False, "Query rỗng.", ""

        # Kiểm tra bắt đầu bằng SELECT hoặc WITH
        if not re.match(r"^(SELECT|WITH)\b", clean_q, flags=re.IGNORECASE):
            return False, "Chỉ cho phép câu lệnh bắt đầu bằng SELECT hoặc WITH.", ""

        # Kiểm tra từ khóa cấm
        for pattern in self.FORBIDDEN_KEYWORDS:
            if re.search(pattern, clean_q, flags=re.IGNORECASE):
                kw = pattern.replace(r"\b", "")
                return False, f"Phát hiện từ khóa nguy hiểm bị cấm: {kw}", ""

        # Kiểm tra bảng cấm
        for tbl in self.FORBIDDEN_TABLES:
            if re.search(r"\b" + tbl + r"\b", clean_q, flags=re.IGNORECASE):
                return False, f"Bảng nhạy cảm không được phép truy vấn: {tbl}", ""

        # Tự động thêm LIMIT 50 nếu câu query chưa có LIMIT
        if not re.search(r"\bLIMIT\s+\d+", clean_q, flags=re.IGNORECASE):
            # Xóa dấu chấm phẩy ở cuối nếu có
            clean_q = clean_q.rstrip(";").strip() + " LIMIT 50;"

        return True, "Hợp lệ", clean_q

    def _mask_record(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """Tự động mask các trường nhạy cảm trong bản ghi."""
        masked = {}
        for k, v in record.items():
            k_lower = k.lower()
            if v is None:
                masked[k] = None
                continue

            v_str = str(v)
            if any(term in k_lower for term in ["password", "remember_token", "secret", "token"]):
                masked[k] = "********"
            elif any(term in k_lower for term in ["account_number", "bank_account", "sort_code"]):
                # Giữ lại 4 số cuối
                masked[k] = "****" + v_str[-4:] if len(v_str) > 4 else "****"
            else:
                masked[k] = v
        return masked

    def execute_diagnostic_queries(self, queries: List[str]) -> List[Dict[str, Any]]:
        """Thực thi danh sách các câu query chẩn đoán và trả về dữ liệu an toàn."""
        if not self.is_enabled:
            return []

        if not HAS_PSYCOPG2:
            print("[DBExecutor] Warning: psycopg2-binary chưa được cài đặt trong môi trường này.")
            return []

        st = self.settings
        db_host = st.get("host", "127.0.0.1")
        db_port = int(st.get("port", 5432))
        db_name = st.get("name", "")
        db_user = st.get("user", "")
        db_password = st.get("password", "")
        timeout_ms = int(st.get("statement_timeout_ms", 3000))

        ssh = st.get("ssh") or {}
        ssh_enabled = bool(ssh.get("enabled"))
        ssh_host = ssh.get("host", "")
        ssh_port = int(ssh.get("port", 22))
        ssh_user = ssh.get("user", "")
        ssh_key_path = os.path.expanduser(ssh.get("key_path") or "~/.ssh/id_rsa")
        remote_host = ssh.get("remote_host", "127.0.0.1")
        remote_port = int(ssh.get("remote_port", 5432))

        tunnel = None
        conn = None
        results = []

        try:
            connect_host = db_host
            connect_port = db_port

            if ssh_enabled and HAS_SSHTUNNEL and ssh_host:
                print(f"[DBExecutor] Đang thiết lập SSH Tunnel qua {ssh_user}@{ssh_host}:{ssh_port}...")
                tunnel = SSHTunnelForwarder(
                    (ssh_host, ssh_port),
                    ssh_username=ssh_user,
                    ssh_pkey=ssh_key_path if os.path.exists(ssh_key_path) else None,
                    remote_bind_address=(remote_host, remote_port)
                )
                tunnel.start()
                connect_host = "127.0.0.1"
                connect_port = tunnel.local_bind_port
                print(f"[DBExecutor] SSH Tunnel đã mở tại port local: {connect_port}")

            conn_params = {
                "host": connect_host,
                "port": connect_port,
                "dbname": db_name,
                "user": db_user,
                "connect_timeout": 5
            }
            if db_password:
                conn_params["password"] = db_password

            conn = psycopg2.connect(**conn_params)
            conn.set_session(readonly=True, autocommit=True)

            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                # Hard limit statement timeout (mặc định 3000ms)
                cur.execute(f"SET statement_timeout = '{timeout_ms}ms';")

                for query in queries:
                    is_safe, reason, safe_q = self.validate_query(query)
                    if not is_safe:
                        results.append({
                            "query": query,
                            "status": "REJECTED_BY_VALIDATOR",
                            "reason": reason,
                            "rows": []
                        })
                        continue

                    try:
                        cur.execute(safe_q)
                        rows = cur.fetchall()
                        masked_rows = [self._mask_record(dict(r)) for r in rows]
                        results.append({
                            "query": safe_q,
                            "status": "SUCCESS",
                            "row_count": len(masked_rows),
                            "rows": masked_rows[:10]  # Giữ tối đa 10 dòng đầu để nạp cho LLM
                        })
                    except Exception as q_err:
                        results.append({
                            "query": safe_q,
                            "status": "ERROR",
                            "error": str(q_err),
                            "rows": []
                        })

        except Exception as e:
            print(f"[DBExecutor] Lỗi kết nối DB/SSH: {str(e)}")
            results.append({
                "status": "CONNECTION_FAILED",
                "error": str(e),
                "rows": []
            })
        finally:
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass
            if tunnel:
                try:
                    tunnel.stop()
                    print("[DBExecutor] Đã đóng SSH Tunnel.")
                except Exception:
                    pass

        return results
