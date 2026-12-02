"""
Cấu hình của bot.

- Cấu hình chung (agent, model, timeout, poll...) đọc từ biến môi trường / file `.env`, có giá trị mặc định.
  Thứ tự ưu tiên: biến môi trường của process > file .env ở thư mục gốc > mặc định trong code.
- Cấu hình riêng từng dự án nằm ở `projects/<name>/project.yaml` (xem `projects/_template/project.yaml`).
  Secret KHÔNG để trong yaml; yaml chỉ ghi tên biến môi trường chứa secret.
"""
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import yaml

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_PATH = os.path.join(ROOT_DIR, ".env")
PROJECTS_DIR = os.path.join(ROOT_DIR, "projects")
PROMPTS_DIR = os.path.join(ROOT_DIR, "prompts")
SCHEMAS_DIR = os.path.join(ROOT_DIR, "schemas")
STATE_DIR = os.path.join(ROOT_DIR, "state")
DATA_DIR = os.path.join(ROOT_DIR, "data")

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


# ---------------------------------------------------------------------------
# Cấu hình chung (không phụ thuộc dự án)
# ---------------------------------------------------------------------------

def load_global_config() -> Dict[str, Any]:
    return {
        "poll_interval_seconds": env_int("SLACK_POLL_INTERVAL_SECONDS", 300),
        "attach_markdown_file": env_bool("SLACK_ATTACH_MARKDOWN_FILE", True),
        "followup_debounce_seconds": env_int("FOLLOWUP_DEBOUNCE_SECONDS", 300),
        "agent": {
            # Thứ tự thử model, phân tách bằng dấu phẩy: claude,antigravity
            "order": env_list("AGENT_ORDER", ["claude", "antigravity"]),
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
    }


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


# ---------------------------------------------------------------------------
# Cấu hình dự án
# ---------------------------------------------------------------------------

LANGUAGE_NAMES = {
    "vi": "Tiếng Việt",
    "en": "Tiếng Anh (English)",
}

REPORT_MODES = ("dm", "channel", "both")


class ConfigError(ValueError):
    pass


@dataclass
class ReportConfig:
    mode: str = "dm"
    dm_user_ids: List[str] = field(default_factory=list)
    channel_id: str = ""
    mention_user_ids: List[str] = field(default_factory=list)
    mask_pii: Optional[bool] = None  # None -> tự bật khi đăng vào channel

    @property
    def use_dm(self) -> bool:
        return self.mode in ("dm", "both")

    @property
    def use_channel(self) -> bool:
        return self.mode in ("channel", "both")


@dataclass
class SlackConfig:
    channels: List[str]
    report: ReportConfig
    alert_user_ids: List[str]
    team_user_ids: List[str]
    followup_days: int = 7
    # Reaction dùng để đóng ca (tên Slack, không có dấu ':'). Dev thả 1 trong số này vào:
    # - tin báo cáo của bot (DM / channel nội bộ, khách không thấy), hoặc
    # - tin gốc của khách (nếu resolve_on_customer_message=true)
    resolve_reactions: List[str] = field(default_factory=lambda: ["white_check_mark"])
    resolve_on_customer_message: bool = True
    read_token_env: str = "SLACK_READ_TOKEN"
    send_token_env: str = "SLACK_SEND_TOKEN"

    @property
    def read_token(self) -> str:
        return env_str(self.read_token_env)

    @property
    def send_token(self) -> str:
        return env_str(self.send_token_env)


@dataclass
class ProjectConfig:
    name: str
    display_name: str
    dir: str
    enabled: bool
    slack: SlackConfig
    languages: Dict[str, str]
    workspaces: Dict[str, str]
    code_hints: List[str]
    database: Dict[str, Any]
    logs: List[Dict[str, Any]]
    fix_priority: List[str]
    knowledge_dir: str
    agent: Dict[str, Any]
    raw: Dict[str, Any]

    @property
    def report_language(self) -> str:
        return self.languages.get("report", "vi")

    @property
    def client_reply_language(self) -> str:
        return self.languages.get("client_reply", "en")

    @property
    def state_path(self) -> str:
        return os.path.join(STATE_DIR, f"{self.name}.json")

    def resolve_db_settings(self) -> Dict[str, Any]:
        """Đọc giá trị kết nối DB thật từ các biến môi trường được khai báo trong yaml."""
        db = self.database or {}

        def val(key: str, default: str = "") -> str:
            env_name = db.get(f"{key}_env")
            if env_name:
                return env_str(env_name, default)
            return str(db.get(key, default) or default)

        ssh = db.get("ssh") or {}

        def ssh_val(key: str, default: str = "") -> str:
            env_name = ssh.get(f"{key}_env")
            if env_name:
                return env_str(env_name, default)
            return str(ssh.get(key, default) or default)

        enabled = bool(db.get("enabled", False))
        if db.get("enabled_env"):
            enabled = env_bool(db["enabled_env"], enabled)
        ssh_enabled = bool(ssh.get("enabled", False))
        if ssh.get("enabled_env"):
            ssh_enabled = env_bool(ssh["enabled_env"], ssh_enabled)

        return {
            "enabled": enabled,
            "engine": db.get("engine", "postgres"),
            "host": val("host", "127.0.0.1"),
            "port": int(val("port", "5432")),
            "name": val("name"),
            "user": val("user"),
            "password": val("password"),
            "statement_timeout_ms": int(db.get("statement_timeout_ms", 3000)),
            "ssh": {
                "enabled": ssh_enabled,
                "host": ssh_val("host"),
                "port": int(ssh_val("port", "22")),
                "user": ssh_val("user"),
                "key_path": os.path.expanduser(ssh_val("key_path", "~/.ssh/id_rsa")),
                "remote_host": ssh_val("remote_host", "127.0.0.1"),
                "remote_port": int(ssh_val("remote_port", "5432")),
            },
        }


def _as_list(v: Any) -> List[str]:
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return [str(x) for x in v if str(x).strip()]
    return [str(v)] if str(v).strip() else []


def list_projects(include_disabled: bool = False) -> List[str]:
    if not os.path.isdir(PROJECTS_DIR):
        return []
    names = []
    for name in sorted(os.listdir(PROJECTS_DIR)):
        if name.startswith("_") or name.startswith("."):
            continue
        if not os.path.exists(os.path.join(PROJECTS_DIR, name, "project.yaml")):
            continue
        if not include_disabled:
            try:
                if not load_project(name).enabled:
                    continue
            except ConfigError:
                continue
        names.append(name)
    return names


def load_project(name: str) -> ProjectConfig:
    pdir = os.path.join(PROJECTS_DIR, name)
    path = os.path.join(pdir, "project.yaml")
    if not os.path.exists(path):
        raise ConfigError(f"Không tìm thấy {path}. Các dự án hiện có: {', '.join(list_projects(True)) or '(chưa có)'}")
    with open(path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}

    s = raw.get("slack") or {}
    r = s.get("report") or {}
    admin_default = _as_list(env_str("SLACK_ADMIN_USER_ID"))

    report = ReportConfig(
        mode=str(r.get("mode", "dm")).lower(),
        dm_user_ids=_as_list(r.get("dm_user_ids")) or admin_default,
        channel_id=str(r.get("channel_id") or "").strip(),
        mention_user_ids=_as_list(r.get("mention_user_ids")),
        mask_pii=r.get("mask_pii"),
    )
    slack = SlackConfig(
        channels=_as_list(s.get("channels")),
        report=report,
        alert_user_ids=_as_list((s.get("alerts") or {}).get("dm_user_ids")) or report.dm_user_ids or admin_default,
        team_user_ids=_as_list(s.get("team_user_ids")),
        followup_days=int(s.get("followup_days", 7)),
        resolve_reactions=[r.strip().strip(":") for r in (_as_list(s.get("resolve_reactions")) or _as_list(s.get("resolve_reaction")) or ["white_check_mark"])],
        resolve_on_customer_message=bool(s.get("resolve_on_customer_message", True)),
        read_token_env=s.get("read_token_env", "SLACK_READ_TOKEN"),
        send_token_env=s.get("send_token_env", "SLACK_SEND_TOKEN"),
    )

    knowledge_dir = os.path.join(pdir, raw.get("knowledge_dir", "knowledge"))
    project = ProjectConfig(
        name=raw.get("name", name),
        display_name=raw.get("display_name", name),
        dir=pdir,
        enabled=bool(raw.get("enabled", True)),
        slack=slack,
        languages={"report": "vi", "client_reply": "en", **(raw.get("languages") or {})},
        workspaces={k: os.path.expanduser(str(v)) for k, v in (raw.get("workspaces") or {}).items() if v},
        code_hints=_as_list(raw.get("code_hints")),
        database=raw.get("database") or {"enabled": False},
        logs=list(raw.get("logs") or []),
        fix_priority=_as_list(raw.get("fix_priority")) or ["ui", "command", "sql", "code"],
        knowledge_dir=knowledge_dir,
        agent=raw.get("agent") or {},
        raw=raw,
    )
    validate_project(project)
    return project


def validate_project(p: ProjectConfig) -> None:
    errors = []
    if p.name != os.path.basename(p.dir):
        errors.append(f"name `{p.name}` phải trùng tên thư mục `{os.path.basename(p.dir)}`")
    if not p.slack.channels:
        errors.append("slack.channels đang trống (cần ít nhất 1 channel khách để theo dõi)")
    rep = p.slack.report
    if rep.mode not in REPORT_MODES:
        errors.append(f"slack.report.mode phải là một trong {REPORT_MODES}, đang là `{rep.mode}`")
    if rep.use_dm and not rep.dm_user_ids:
        errors.append("slack.report.mode có dm nhưng dm_user_ids trống (và SLACK_ADMIN_USER_ID cũng trống)")
    if rep.use_channel:
        if not rep.channel_id:
            errors.append("slack.report.mode có channel nhưng slack.report.channel_id trống")
        elif rep.channel_id in p.slack.channels:
            # Guardrail: bot không bao giờ đăng báo cáo vào channel khách
            errors.append(
                f"slack.report.channel_id `{rep.channel_id}` trùng channel khách trong slack.channels. "
                "Báo cáo chỉ được gửi vào channel NỘI BỘ."
            )
    for lang_key in ("report", "client_reply"):
        if p.languages.get(lang_key) not in LANGUAGE_NAMES:
            errors.append(f"languages.{lang_key} phải là một trong {list(LANGUAGE_NAMES)}")
    for log in p.logs:
        if log.get("type") != "cloudwatch":
            errors.append(f"logs: chỉ hỗ trợ type=cloudwatch, đang là `{log.get('type')}`")
    if errors:
        raise ConfigError(f"Cấu hình dự án `{p.name}` không hợp lệ:\n- " + "\n- ".join(errors))


def agent_config_for(project: Optional[ProjectConfig], global_cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Cấu hình agent chung, cho phép project.yaml ghi đè bằng khối `agent:`."""
    base = global_cfg.get("agent", {})
    if project and project.agent:
        return _deep_merge(base, project.agent)
    return base
