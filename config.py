"""
Cấu hình bot đọc từ biến môi trường, có giá trị mặc định.

Thứ tự ưu tiên: biến môi trường của process > file .env trong thư mục dự án > giá trị mặc định dưới đây.
Muốn đổi cấu hình: sửa .env (xem .env.example), không cần sửa code.
"""
import os
from typing import Any, Dict, List, Optional

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(BASE_DIR, ".env")

_env_file_cache: Optional[Dict[str, str]] = None


def _env_file() -> Dict[str, str]:
    global _env_file_cache
    if _env_file_cache is None:
        vals: Dict[str, str] = {}
        if os.path.exists(ENV_PATH):
            with open(ENV_PATH, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    v = v.strip()
                    if v[:1] in ('"', "'") and v[-1:] == v[:1]:
                        v = v[1:-1]
                    elif " #" in v:
                        v = v.split(" #", 1)[0].strip()
                    vals[k.strip()] = v
        _env_file_cache = vals
    return _env_file_cache


def env_str(key: str, default: str = "") -> str:
    """Giá trị rỗng được coi như chưa set -> dùng default."""
    val = os.environ.get(key)
    if val is None or val.strip() == "":
        val = _env_file().get(key, "")
    val = val.strip()
    return val if val else default


def env_int(key: str, default: int) -> int:
    raw = env_str(key)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ValueError(f"Biến môi trường {key}={raw!r} phải là số nguyên")


def env_bool(key: str, default: bool) -> bool:
    raw = env_str(key)
    if not raw:
        return default
    return raw.lower() in ("1", "true", "yes", "on")


def env_list(key: str, default: List[str]) -> List[str]:
    raw = env_str(key)
    if not raw:
        return list(default)
    return [x.strip() for x in raw.split(",") if x.strip()]


def env_path(key: str, default: str) -> str:
    return os.path.expanduser(env_str(key, default))


def load_config() -> Dict[str, Any]:
    return {
        "slack": {
            "channel_id": env_str("SLACK_CHANNEL_ID", "C058U2VNY2F"),
            "admin_user_id": env_str("SLACK_ADMIN_USER_ID", "U0BU64R6VFH"),
            "poll_interval_seconds": env_int("SLACK_POLL_INTERVAL_SECONDS", 300),
            "attach_markdown_file": env_bool("SLACK_ATTACH_MARKDOWN_FILE", True),
        },
        "agent": {
            # Thứ tự thử model, phân tách bằng dấu phẩy: antigravity,claude
            "order": env_list("AGENT_ORDER", ["antigravity", "claude"]),
            "timeout_seconds": env_int("AGENT_TIMEOUT_SECONDS", 1800),
            "no_model_alert_cooldown_seconds": env_int("AGENT_NO_MODEL_ALERT_COOLDOWN_SECONDS", 3600),
            "triage": {
                "timeout_seconds": env_int("TRIAGE_TIMEOUT_SECONDS", 300),
                "effort": env_str("TRIAGE_EFFORT", "low"),
            },
            "review": {
                "enabled": env_bool("REVIEW_ENABLED", True),
                "timeout_seconds": env_int("REVIEW_TIMEOUT_SECONDS", 900),
                "effort": env_str("REVIEW_EFFORT", ""),
                "max_rounds": env_int("REVIEW_MAX_ROUNDS", 2),
            },
            "claude": {
                "enabled": env_bool("CLAUDE_ENABLED", True),
                # Để trống -> tự tìm ~/.local/bin/claude hoặc trong PATH
                "bin_path": env_path("CLAUDE_BIN_PATH", "") or None,
                "model": env_str("CLAUDE_MODEL", "sonnet"),
                "effort": env_str("CLAUDE_EFFORT", "medium"),
            },
            "antigravity": {
                "enabled": env_bool("AGY_ENABLED", True),
                "bin_path": env_path("AGY_BIN_PATH", "") or None,
                "model": env_str("AGY_MODEL", "gemini-4-hydrogen-medium"),
                "effort": env_str("AGY_EFFORT", "medium"),
            },
        },
        "workspaces": {
            "backend": env_path("BACKEND_WORKSPACE", "~/projects/gap-web-backend"),
            "frontend": env_path("FRONTEND_WORKSPACE", "~/projects/gap-web-frontend"),
        },
        "investigation": {
            "max_steps": env_int("INVESTIGATION_MAX_STEPS", 15),
        },
    }
