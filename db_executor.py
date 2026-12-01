import os
import re
import json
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

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config = config or {}
        self.env = self._load_env()
        self.is_enabled = self._resolve_bool("DB_ENABLED", default=False)
        self.ssh_tunnel = None

    def _load_env(self) -> Dict[str, str]:
        env_dict = {}
        env_path = os.path.join(os.path.dirname(__file__), ".env")
        if os.path.exists(env_path):
            with open(env_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if "=" in line and not line.startswith("#"):
                        k, v = line.split("=", 1)
                        # Loại bỏ comment inline ở cuối dòng
                        if "#" in v:
                            v = v.split("#", 1)[0]
                        env_dict[k.strip()] = v.strip().strip('"').strip("'")
        return env_dict

    def _get_val(self, key: str, default: str = "") -> str:
        return os.environ.get(key) or self.env.get(key) or self.config.get(key.lower(), default)

    def _resolve_bool(self, key: str, default: bool = False) -> bool:
        v = self._get_val(key, str(default)).lower()
        return v in ("true", "1", "yes", "on")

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

        db_host = self._get_val("DB_HOST", "127.0.0.1")
        db_port = int(self._get_val("DB_PORT", "5432"))
        db_name = self._get_val("DB_NAME", "")
        db_user = self._get_val("DB_USER", "")
        db_password = self._get_val("DB_PASSWORD", "")

        ssh_enabled = self._resolve_bool("DB_SSH_ENABLED", default=False)
        ssh_host = self._get_val("DB_SSH_HOST", "")
        ssh_port = int(self._get_val("DB_SSH_PORT", "22"))
        ssh_user = self._get_val("DB_SSH_USER", "")
        ssh_key_path = os.path.expanduser(self._get_val("DB_SSH_KEY_PATH", "~/.ssh/id_rsa"))
        remote_host = self._get_val("DB_REMOTE_HOST", "127.0.0.1")
        remote_port = int(self._get_val("DB_REMOTE_PORT", "5432"))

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
                # Hard limit statement timeout: 3000ms (3 giây)
                cur.execute("SET statement_timeout = '3000ms';")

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
