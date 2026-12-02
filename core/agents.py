"""Chạy agent CLI headless (agy / claude) với structured output, có fallback giữa các model."""
import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from core.config import SCHEMAS_DIR, ProjectConfig, env_str
from core.prompts import ProjectPrompts

# Các dấu hiệu nhận biết CLI bị hết quota / rate limit
RATE_LIMIT_PATTERNS = [
    r"usage limit",
    r"rate[ _-]?limit",
    r"limit reached",
    r"hit your limit",
    r"reached your limit",
    r"quota",
    r"resource[ _]exhausted",
    r"too many requests",
    r"\b429\b",
    r"credit balance is too low",
    r"overloaded",
]
_RATE_LIMIT_RE = re.compile("|".join(RATE_LIMIT_PATTERNS), re.IGNORECASE)


@dataclass
class TaskSpec:
    schema: str            # tên file trong schemas/
    effort: Optional[str]
    timeout: int
    label: str             # mô tả để log


class CLIAgent:
    """
    Wrapper chung cho các agent CLI headless (claude / agy) có cùng giao diện:
      <bin> --print <prompt> --output-format json --json-schema <schema> ...
    Kết quả JSON có trường `structured_output`.
    """

    name = "cli"
    default_bin = "cli"
    # agy nhận đường dẫn file schema, claude nhận nội dung JSON schema
    schema_as_path = True

    def __init__(
        self,
        add_dirs: List[str],
        tasks: Dict[str, TaskSpec],
        bin_path: Optional[str] = None,
        model: Optional[str] = None,
        effort: Optional[str] = None,
    ):
        self.add_dirs = [d for d in add_dirs if d]
        self.tasks = tasks
        self.bin_path = bin_path or self._resolve_bin()
        self.model = model
        self.effort = effort
        # Trạng thái lần chạy gần nhất: ok | rate_limited | error | timeout | unavailable
        self.last_status = "ok"
        self.last_detail = ""
        self.last_session_id: Optional[str] = None

    @property
    def label(self) -> str:
        return f"{self.name} ({self.model})" if self.model else self.name

    def _resolve_bin(self) -> str:
        candidates = [os.path.expanduser(f"~/.local/bin/{self.default_bin}"), shutil.which(self.default_bin)]
        for c in candidates:
            if c and os.path.exists(c):
                return c
        return self.default_bin

    def _subprocess_env(self) -> Dict[str, str]:
        """Loại bỏ các biến ANTIGRAVITY_* của phiên agent cha để tránh lỗi auth khi chạy CLI con."""
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANTIGRAVITY_")}
        oauth_token = env_str("CLAUDE_CODE_OAUTH_TOKEN", "")
        if oauth_token and not env.get("CLAUDE_CODE_OAUTH_TOKEN"):
            env["CLAUDE_CODE_OAUTH_TOKEN"] = oauth_token
        return env

    def is_available(self) -> bool:
        try:
            res = subprocess.run([self.bin_path, "--help"], capture_output=True, text=True, timeout=15, env=self._subprocess_env())
            return res.returncode == 0
        except Exception:
            return False

    def _set_status(self, status: str, detail: str = "") -> None:
        self.last_status = status
        self.last_detail = detail[:500]

    def _build_cmd(self, prompt: str, schema_path: str, effort: Optional[str]) -> List[str]:
        if self.schema_as_path:
            schema_arg = schema_path
        else:
            with open(schema_path, "r", encoding="utf-8") as f:
                schema_arg = json.dumps(json.load(f), ensure_ascii=False)

        cmd = [
            self.bin_path,
            "--print", prompt,
            "--dangerously-skip-permissions",
            "--output-format", "json",
            "--json-schema", schema_arg,
        ]
        if self.model:
            cmd.extend(["--model", self.model])
        if effort and not (self.model and any(self.model.endswith(f"-{e}") for e in ["low", "medium", "high", "xhigh", "max"])):
            cmd.extend(["--effort", effort])
        for d in self.add_dirs:
            if os.path.exists(d):
                cmd.extend(["--add-dir", d])
        return cmd

    def _cwd(self) -> Optional[str]:
        for d in self.add_dirs:
            if os.path.isdir(d):
                return d
        return None

    def run(self, task: str, prompt: str) -> Optional[Tuple[Dict[str, Any], float]]:
        """Chạy CLI headless cho một loại task, trả về (structured_output, elapsed) hoặc None nếu thất bại."""
        spec = self.tasks[task]
        schema_path = os.path.join(SCHEMAS_DIR, spec.schema)
        effort = spec.effort or self.effort
        self.last_session_id = None

        if not os.path.exists(schema_path):
            self._set_status("error", f"Không tìm thấy schema file: {schema_path}")
            print(f"[{self.name}] {self.last_detail}")
            return None

        if not self.is_available():
            self._set_status("unavailable", f"Không chạy được CLI `{self.bin_path}`")
            print(f"[{self.name}] {self.last_detail}")
            return None

        cmd = self._build_cmd(prompt, schema_path, effort)
        print(f"[{self.name}] Đang chạy {self.label}, effort={effort} {spec.label}...")
        start_time = time.time()

        try:
            process = subprocess.run(cmd, capture_output=True, text=True, timeout=spec.timeout, cwd=self._cwd(), env=self._subprocess_env())
        except subprocess.TimeoutExpired:
            self._set_status("timeout", f"Timeout sau {spec.timeout}s")
            print(f"[{self.name}] {self.last_detail}")
            return None
        except Exception as e:
            self._set_status("error", f"Ngoại lệ khi chạy CLI: {e}")
            print(f"[{self.name}] {self.last_detail}")
            return None

        elapsed = time.time() - start_time
        raw_out = (process.stdout or "").strip()
        raw_err = (process.stderr or "").strip()

        data: Optional[Dict[str, Any]] = None
        try:
            data = json.loads(raw_out) if raw_out else None
        except json.JSONDecodeError:
            data = None

        structured = data.get("structured_output") if isinstance(data, dict) else None
        is_error = bool(data.get("is_error")) if isinstance(data, dict) else True
        if isinstance(data, dict) and data.get("session_id"):
            self.last_session_id = str(data["session_id"])

        if process.returncode == 0 and structured and not is_error:
            self._set_status("ok")
            print(f"[{self.name}] Hoàn thành {spec.label} trong {elapsed:.1f}s.")
            return structured, elapsed

        # Thất bại: phân loại lý do (rate limit hay lỗi khác)
        result_text = str(data.get("result", "")) if isinstance(data, dict) else ""
        api_status = str(data.get("api_error_status", "")) if isinstance(data, dict) else ""
        haystack = " ".join([result_text, api_status, raw_err, raw_out if data is None else ""])
        detail = (result_text or raw_err or raw_out or f"exit code {process.returncode}").strip()

        if _RATE_LIMIT_RE.search(haystack):
            self._set_status("rate_limited", detail)
            print(f"[{self.name}] ⚠️ Hết quota / rate limit: {self.last_detail[:200]}")
        else:
            if not structured and process.returncode == 0 and not is_error:
                detail = "Không tìm thấy structured_output trong phản hồi"
            self._set_status("error", f"exit={process.returncode}: {detail}")
            print(f"[{self.name}] Lỗi: {self.last_detail[:300]}")
        return None


class ClaudeAgent(CLIAgent):
    name = "Claude CLI"
    default_bin = "claude"
    schema_as_path = False


class AntigravityAgent(CLIAgent):
    name = "Antigravity"
    default_bin = "agy"
    schema_as_path = True


class NoModelAvailableError(Exception):
    def __init__(self, failures: List[Tuple[str, str, str]]):
        self.failures = failures  # [(label, status, detail)]
        super().__init__("; ".join(f"{l}: {s}" for l, s, _ in failures))


def normalize_investigation(res: Dict[str, Any], label: str, elapsed: float, session_id: Optional[str] = None) -> Dict[str, Any]:
    """Chuẩn hóa kết quả điều tra (lần đầu hoặc follow-up) cho formatter / notifier."""
    is_issue = bool(res.get("is_issue", True))
    findings = res.get("verified_db_findings") or []
    issue_info = {
        "is_issue": is_issue,
        "summary": res.get("summary", "Phát hiện sự cố kỹ thuật mới"),
        "error_text": res.get("error_text"),
        "project": res.get("project", ""),
    }
    investigation = {
        "verified_by_db": bool(findings),
        "root_cause": res.get("final_root_cause", ""),
        "primary_file": res.get("primary_file", "N/A"),
        "verified_db_data": {"key_findings": findings},
        "action_plan": res.get("action_plan") or [],
        "detailed_explanation": res.get("detailed_explanation", ""),
        "need_user_input": bool(res.get("need_user_input", False)),
        "question_for_client": res.get("question_for_client"),
        "full_markdown_report": res.get("full_markdown_report"),
        "client_reply": (res.get("client_reply") or "").strip(),
        "what_changed": res.get("what_changed"),
        "root_cause_changed": res.get("root_cause_changed"),
        "agent_steps": [f"{label} tự động trace codebase & phân tích hoàn tất trong {elapsed:.1f}s."],
        "llm_model": label,
        "elapsed": elapsed,
        "session_id": session_id,
    }
    return {
        "is_issue": is_issue,
        "issue_info": issue_info,
        "investigation": investigation,
        "raw_structured": res,
    }


class AgentChain:
    """Chạy lần lượt các agent (vd: agy -> Claude CLI). Tất cả đều fail -> raise NoModelAvailableError."""

    def __init__(self, agents: List[CLIAgent], prompts: ProjectPrompts, reviewer: Optional[CLIAgent] = None, review_max_rounds: int = 2):
        self.agents = agents
        self.prompts = prompts
        self.reviewer = reviewer
        self.review_max_rounds = max(1, int(review_max_rounds))

    def _first_success(self, task: str, prompt: str) -> Tuple[Dict[str, Any], float, CLIAgent]:
        failures: List[Tuple[str, str, str]] = []
        for agent in self.agents:
            out = agent.run(task, prompt)
            if out:
                return out[0], out[1], agent
            failures.append((agent.label, agent.last_status, agent.last_detail))
            print(f" -> ⚠️ {agent.label} không khả dụng ({agent.last_status}), chuyển sang model kế tiếp...")
        raise NoModelAvailableError(failures)

    # ----- tin nhắn mới -----
    def triage(self, sender: str, text: str) -> Dict[str, Any]:
        res, elapsed, agent = self._first_success("triage", self.prompts.triage(sender, text))
        return {
            "is_issue": bool(res.get("is_issue", False)),
            "summary": res.get("summary", ""),
            "project": res.get("project", ""),
            "llm_model": agent.label,
            "elapsed": elapsed,
        }

    def investigate(self, sender: str, text: str) -> Dict[str, Any]:
        res, elapsed, agent = self._first_success("investigate", self.prompts.investigate(sender, text))
        return normalize_investigation(res, agent.label, elapsed, agent.last_session_id)

    # ----- follow-up trong thread -----
    def followup_triage(self, incident_summary: str, previous_root_cause: str, transcript: str, new_replies: str) -> Dict[str, Any]:
        prompt = self.prompts.followup_triage(incident_summary, previous_root_cause, transcript, new_replies)
        res, elapsed, agent = self._first_success("followup_triage", prompt)
        return {
            "category": res.get("category", "other"),
            "summary": res.get("summary", ""),
            "llm_model": agent.label,
            "elapsed": elapsed,
        }

    def followup(
        self, sender: str, text: str, previous: Optional[Dict[str, Any]], transcript: str, new_replies: str, category: str,
    ) -> Dict[str, Any]:
        prompt = self.prompts.followup(sender, text, previous, transcript, new_replies, category)
        res, elapsed, agent = self._first_success("followup", prompt)
        return normalize_investigation(res, agent.label, elapsed, agent.last_session_id)

    # ----- review -----
    def review(self, sender: str, text: str, res: Dict[str, Any], is_followup: bool = False) -> Dict[str, Any]:
        """Đưa kết quả điều tra cho reviewer tối đa `review_max_rounds` vòng; có vấn đề thì cập nhật rồi review lại."""
        if not self.reviewer or not res.get("is_issue"):
            return res

        current_res = res
        current_raw = current_res.get("raw_structured")
        if not isinstance(current_raw, dict):
            return current_res

        orig_model = current_res["investigation"].get("llm_model", "Agent")
        session_id = current_res["investigation"].get("session_id")
        steps = list(current_res["investigation"].get("agent_steps") or [])
        was_updated = False
        rv = self.reviewer

        for round_idx in range(1, self.review_max_rounds + 1):
            print(f" -> 🔍 {rv.label} review vòng {round_idx}/{self.review_max_rounds}...")
            out = rv.run("review", self.prompts.review(sender, text, current_raw, is_followup=is_followup))
            if not out:
                print(f" -> ⚠️ {rv.label} review vòng {round_idx} không khả dụng ({rv.last_status}), dừng review.")
                steps.append(f"{rv.label} review vòng {round_idx} không khả dụng ({rv.last_status}).")
                break

            review_res, elapsed = out
            approved = bool(review_res.get("approved", False))
            issues_found = review_res.get("issues_found") or []
            updated_raw = review_res.get("updated_investigation")

            if not approved and isinstance(updated_raw, dict) and updated_raw:
                was_updated = True
                print(f" -> 🔄 Vòng {round_idx}: {rv.label} phát hiện {len(issues_found)} vấn đề và đã cập nhật lại báo cáo ({elapsed:.1f}s).")
                for idx, item in enumerate(issues_found, 1):
                    print(f"    {idx}. {item}")
                issues_note = "; ".join(issues_found[:3]) if issues_found else review_res.get("review_summary", "")
                steps.append(
                    f"Vòng {round_idx}/{self.review_max_rounds}: {rv.label} ({elapsed:.1f}s) phát hiện vấn đề ({issues_note}) và cập nhật lại kết quả."
                )
                # Giữ các trường follow-up nếu reviewer không trả lại
                for key in ("what_changed", "root_cause_changed"):
                    if updated_raw.get(key) is None and current_raw.get(key) is not None:
                        updated_raw[key] = current_raw[key]
                current_res = normalize_investigation(updated_raw, f"{orig_model} -> updated by {rv.label}", elapsed, session_id)
                current_raw = updated_raw
                continue

            if approved:
                print(f" -> ✅ Vòng {round_idx}: {rv.label} xác nhận kết quả đạt chuẩn ({elapsed:.1f}s).")
                steps.append(f"Vòng {round_idx}/{self.review_max_rounds}: {rv.label} xác nhận kết quả chính xác trong {elapsed:.1f}s.")
                suffix = "updated & approved by" if was_updated else "reviewed by"
                current_res["investigation"]["llm_model"] = f"{orig_model} ({suffix} {rv.label})"
                break

            print(f" -> ⚠️ Vòng {round_idx}: {rv.label} chưa approve nhưng không trả về bản cập nhật, dừng review.")
            steps.append(f"Vòng {round_idx}/{self.review_max_rounds}: {rv.label} không trả về bản cập nhật.")
            break

        current_res["investigation"]["agent_steps"] = steps
        return current_res


def build_agent_chain(project: ProjectConfig, agent_cfg: Dict[str, Any]) -> AgentChain:
    timeout = agent_cfg.get("timeout_seconds", 1800)
    triage_cfg = agent_cfg.get("triage", {})
    review_cfg = agent_cfg.get("review", {})
    triage_timeout = triage_cfg.get("timeout_seconds", 300)
    triage_effort = triage_cfg.get("effort", "low")

    def tasks_for(cfg: Dict[str, Any]) -> Dict[str, TaskSpec]:
        t = cfg.get("timeout_seconds", timeout)
        return {
            "triage": TaskSpec("triage.json", triage_effort, triage_timeout, "phân loại tin nhắn"),
            "investigate": TaskSpec("investigation.json", None, t, "điều tra tin nhắn"),
            "review": TaskSpec("review.json", review_cfg.get("effort") or None, review_cfg.get("timeout_seconds", 900), "review kết quả điều tra"),
            "followup_triage": TaskSpec("followup_triage.json", triage_effort, triage_timeout, "phân loại reply trong thread"),
            "followup": TaskSpec("followup.json", None, t, "điều tra follow-up"),
        }

    # Agent được đọc: các repo của dự án + thư mục knowledge
    add_dirs = list(project.workspaces.values()) + [project.knowledge_dir]

    claude_cfg = agent_cfg.get("claude", {})
    agy_cfg = agent_cfg.get("antigravity", {})
    builders = {}
    if claude_cfg.get("enabled", True):
        builders["claude"] = lambda: ClaudeAgent(
            add_dirs=add_dirs, tasks=tasks_for(claude_cfg), bin_path=claude_cfg.get("bin_path"),
            model=claude_cfg.get("model"), effort=claude_cfg.get("effort"),
        )
    if agy_cfg.get("enabled", True):
        builders["antigravity"] = lambda: AntigravityAgent(
            add_dirs=add_dirs, tasks=tasks_for(agy_cfg), bin_path=agy_cfg.get("bin_path"),
            model=agy_cfg.get("model", "gemini-4-hydrogen-medium"), effort=agy_cfg.get("effort", "medium"),
        )

    order = agent_cfg.get("order", ["antigravity", "claude"])
    agents: List[CLIAgent] = [builders[name]() for name in order if name in builders]

    reviewer: Optional[CLIAgent] = None
    if review_cfg.get("enabled", True) and "claude" in builders:
        reviewer = next((a for a in agents if isinstance(a, ClaudeAgent)), None) or builders["claude"]()

    return AgentChain(agents, ProjectPrompts(project), reviewer=reviewer, review_max_rounds=review_cfg.get("max_rounds", 2))
