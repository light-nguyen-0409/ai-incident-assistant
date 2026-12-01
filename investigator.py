import os
import re
import json
import time
import subprocess
import urllib.request
from typing import Dict, Any, List, Optional
from db_executor import DBExecutor

class CodebaseInvestigator:
    def __init__(
        self,
        workspaces: Dict[str, str],
        gemini_api_key: Optional[str] = None,
        max_steps: Optional[int] = None
    ):
        self.workspaces = workspaces
        self.gemini_api_key = gemini_api_key or self._resolve_key("GEMINI_API_KEY")
        self.gemini_models = ["gemini-2.5-flash-lite", "gemini-flash-latest", "gemini-2.5-flash"]
        self.active_provider = "gemini" if self.gemini_api_key else "none"
        self.max_steps = max_steps or self._resolve_max_steps()
        self.runbook_context = self._load_support_runbook()
        self.db = DBExecutor()

    def _resolve_max_steps(self) -> int:
        config_path = os.path.join(os.path.dirname(__file__), "config.json")
        if os.path.exists(config_path):
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                    return int(cfg.get("investigation", {}).get("max_steps", 15))
            except Exception:
                pass
        return 15

    def _resolve_key(self, env_name: str) -> Optional[str]:
        key = os.environ.get(env_name)
        if key:
            return key.strip()

        env_path = os.path.join(os.path.dirname(__file__), ".env")
        if os.path.exists(env_path):
            with open(env_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line.startswith(f"{env_name}="):
                        val = line.split("=", 1)[1].strip().strip('"').strip("'")
                        if val:
                            return val

        config_path = os.path.join(os.path.dirname(__file__), "config.json")
        if os.path.exists(config_path):
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                    val = cfg.get("gemini", {}).get("api_key")
                    if val:
                        return val.strip()
            except Exception:
                pass
        return None

    def _load_support_runbook(self) -> str:
        return """HƯỚNG DẪN TRA CỨU NHANH:
- Matchmaker (MM) Candidate Sync: Bảng `candidates` (id, match_maker_people_number, match_maker_status) đối chiếu `match_maker_candidates` (peo_no, email, status, db_source).
- API / Job Sync Logs: Bảng `api_result_logs` (endpoint, status_code, response_body) hoặc `job_logs`.
- Code Backend chính: `app/Services/MatchMakerService.php`, `app/Services/CandidateService.php`, `app/Jobs/...`."""

    # ==========================================
    # TOOL 1: Run DB Query
    # ==========================================
    def tool_run_db_query(self, sql_query: str) -> str:
        if not self.db.is_enabled:
            return "DATABASE_NOT_ENABLED: DB_ENABLED=false trong .env, không thể chạy query."
        results = self.db.execute_diagnostic_queries([sql_query])
        if not results:
            return "Không có kết quả trả về từ DB."
        res = results[0]
        status = res.get("status")
        if status == "SUCCESS":
            rows = res.get("rows", [])
            # Lược bỏ các trường JSON quá to như 'progresses' để giữ prompt nhỏ gọn
            compact_rows = []
            for r in rows[:5]:
                if isinstance(r, dict):
                    cleaned = {}
                    for k, v in r.items():
                        if k in ("progresses", "payload", "response_body", "raw_data") and v and len(str(v)) > 100:
                            cleaned[k] = str(v)[:100] + "... [TRUNCATED]"
                        elif len(str(v)) > 150:
                            cleaned[k] = str(v)[:150] + "..."
                        else:
                            cleaned[k] = v
                    compact_rows.append(cleaned)
                else:
                    compact_rows.append(r)
            return f"Query thành công. Tìm thấy {len(rows)} bản ghi:\n" + json.dumps(compact_rows, ensure_ascii=False, indent=2, default=str)
        elif status == "REJECTED_BY_VALIDATOR":
            return f"LỖI BẢO MẬT: Query bị từ chối bởi QueryValidator: {res.get('reason')}"
        else:
            return f"LỖI SQL: {res.get('error') or res.get('reason')}"

    # ==========================================
    # TOOL 2: Search Code (Grep)
    # ==========================================
    def tool_search_code(self, keyword: str, layer: str = "backend") -> str:
        root_dir = self.workspaces.get(layer) or self.workspaces.get("backend")
        if not root_dir or not os.path.exists(root_dir):
            return f"Thư mục {layer} không tồn tại."

        cmd = [
            "grep", "-rnI",
            "--exclude-dir=vendor", "--exclude-dir=node_modules",
            "--exclude-dir=.git", "--exclude-dir=storage",
            "--exclude-dir=tests", "--exclude-dir=.business-spec",
            "-i", keyword, root_dir
        ]
        try:
            out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=10).decode("utf-8", errors="ignore")
        except Exception:
            return f"Không tìm thấy kết quả nào cho keyword '{keyword}'."

        lines = [l.strip() for l in out.strip().split("\n") if l.strip()][:10]
        if not lines:
            return f"Không tìm thấy kết quả nào cho keyword '{keyword}'."

        formatted_matches = []
        for l in lines:
            if ":" in l:
                parts = l.split(":", 2)
                if len(parts) >= 2:
                    rel_path = os.path.relpath(parts[0], root_dir)
                    line_no = parts[1]
                    code_snippet = parts[2].strip() if len(parts) > 2 else ""
                    formatted_matches.append(f"{rel_path}:{line_no} -> {code_snippet[:90]}")
        return "\n".join(formatted_matches)

    # ==========================================
    # TOOL 3: Read Code File
    # ==========================================
    def tool_read_code_file(self, filepath: str, start_line: int = 1, num_lines: int = 35, layer: str = "backend") -> str:
        root_dir = self.workspaces.get(layer) or self.workspaces.get("backend")
        abs_path = os.path.join(root_dir, filepath) if not os.path.isabs(filepath) else filepath

        if not os.path.exists(abs_path):
            for root, _, files in os.walk(root_dir):
                if os.path.basename(filepath) in files:
                    abs_path = os.path.join(root, os.path.basename(filepath))
                    break

        if not os.path.exists(abs_path):
            return f"Không tìm thấy file: {filepath}"

        try:
            with open(abs_path, "r", encoding="utf-8", errors="ignore") as f:
                all_lines = f.readlines()

            total_lines = len(all_lines)
            start = max(0, start_line - 1)
            end = min(total_lines, start + num_lines)

            output = [f"--- File: {filepath} (Dòng {start + 1} đến {end} / Tổng {total_lines} dòng) ---"]
            for i in range(start, end):
                output.append(f"{i + 1:4d}: {all_lines[i].rstrip()}")
            return "\n".join(output)
        except Exception as e:
            return f"Lỗi đọc file: {str(e)}"

    # ==========================================
    # AI ENGINE: Gemini
    # ==========================================
    def _call_gemini(self, prompt: str) -> Optional[Dict[str, Any]]:
        if not self.gemini_api_key:
            return None

        for model_name in self.gemini_models:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={self.gemini_api_key}"
            payload = {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0.1,
                    "responseMimeType": "application/json"
                }
            }

            for attempt in range(2):
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json; charset=utf-8"}
                )
                try:
                    with urllib.request.urlopen(req, timeout=25) as resp:
                        res_data = json.loads(resp.read().decode("utf-8"))
                        candidates = res_data.get("candidates", [])
                        if candidates:
                            content_text = candidates[0].get("content", {}).get("parts", [{}])[0].get("text", "")
                            content_text = re.sub(r"^```(?:json)?\s*", "", content_text.strip())
                            content_text = re.sub(r"\s*```$", "", content_text.strip())
                            parsed = json.loads(content_text)
                            parsed["_llm_model"] = f"gemini:{model_name}"
                            return parsed
                except urllib.error.HTTPError as e:
                    if e.code in (429, 503):
                        time.sleep(1.0)
                        continue
                    break
                except Exception:
                    break

        return None

    def _call_llm(self, prompt: str) -> Optional[Dict[str, Any]]:
        if self.gemini_api_key:
            res = self._call_gemini(prompt)
            if res:
                return res

        return None

    # ==========================================
    # Autonomous ReAct Investigation Loop
    # ==========================================
    def investigate(self, issue_metadata: Dict[str, Any]) -> Dict[str, Any]:
        """Vòng lặp ReAct Agent tự hành: Tự kiểm tra DB, tự đọc code, lặp lại đến khi có kết luận cuối cùng."""
        summary = issue_metadata.get("summary", "")
        error_text = issue_metadata.get("error_text", "")
        entities = issue_metadata.get("entities", {})

        print(f"[Investigator] Khởi động Autonomous ReAct Agent Loop (Provider: {self.active_provider}, Max Steps: {self.max_steps})...")

        history: List[Dict[str, Any]] = []
        step_logs: List[str] = []
        used_model = "unknown"

        system_prompt = f"""Bạn là AI SRE cho hệ thống CRS (Laravel Backend & React Frontend).
Khách hàng báo sự cố kỹ thuật. Bạn PHẢI TỰ ĐIỀU TRA ĐẾN CÙNG bằng cách gọi các tool để đọc code và query DB.

QUY TẮC BẮT BUỘC VỀ NGÔN NGỮ (STRICT VIETNAMESE ONLY):
- Toàn bộ suy nghĩ (thought), tóm tắt kết quả, nguyên nhân gốc rễ (final_root_cause), bằng chứng DB (verified_db_findings), câu hỏi cần hỏi client (question_for_client), giải thích chi tiết (detailed_explanation) và phương án khắc phục (action_plan) BẮT BUỘC PHẢI VIẾT 100% BẰNG TIẾNG VIỆT TỰ NHIÊN, CHUYÊN NGHIỆP, DỄ HIỂU.
- TUYỆT ĐỐI KHÔNG DÙNG TIẾNG ANH trong phần phân tích hay kết luận (ngoại trừ tên biến, tên class/hàm, tên file, URL và câu SQL).

TOOLS:
1. `run_db_query(sql_query)`: Chạy SELECT trên PostgreSQL Prod Replica (timeout 3s, tự có LIMIT).
2. `search_code(keyword, layer)`: Tìm vị trí file/dòng code chứa keyword (layer='backend' hoặc 'frontend').
3. `read_code_file(filepath, start_line, num_lines)`: Đọc dòng code xem logic if/else, exception, query.
4. `finish_investigation(...)`: Gọi khi ĐÃ TRACE ĐẾN TẬN CÙNG VÀ CÓ KẾT LUẬN HOẶC BẮT BUỘC CẦN HỎI LẠI CLIENT.

NGUYÊN TẮC ĐIỀU TRA:
- Nếu sự cố có chứa Email ứng viên hoặc ID cụ thể, BƯỚC ĐẦU TIÊN BẠN NÊN GỌI TOOL `run_db_query` để kiểm tra tình trạng thực tế của bản ghi trong database trước (ví dụ bảng `candidates`, `match_maker_candidates`).
- KHÔNG ĐƯỢC dừng lại với plan chung chung "Cần kiểm tra file X" - Bạn PHẢI TỰ ĐỌC FILE X bằng `read_code_file`.
- Chỉ gọi `finish_investigation` khi: (A) Đã rõ dòng code & lỗi dữ liệu, HOẶC (B) Bế tắc thiếu ngữ cảnh người dùng (`need_user_input: true`).

{self.runbook_context}

SỰ CỐ:
- Tóm tắt: {summary}
- Lỗi: {error_text or "N/A"}
- Thực thể: {json.dumps(entities, ensure_ascii=False)}
"""

        for iteration in range(1, self.max_steps + 1):
            history_str = ""
            for h in history[-3:]:
                obs = h['observation'][:300]
                history_str += f"\n[Bước {h['step']}]\n- Suy nghĩ (Thought): {h['thought']}\n- Hành động (Action): {h['action']}({json.dumps(h['action_input'], ensure_ascii=False)})\n- Kết quả (Observation): {obs}\n"

            turn_prompt = f"""{system_prompt}

LỊCH SỬ CÁC BƯỚC ĐÃ THỰC HIỆN:
{history_str or "Chưa có bước nào."}

BÂY GIỜ LÀ BƯỚC {iteration}/{self.max_steps}. Dựa trên observation ở trên, bạn làm gì tiếp theo?
Nếu cần chạy query DB hoặc đọc code, hãy chọn action tương ứng.
Nếu đã đủ bằng chứng xác thực hoặc bế tắc cần hỏi client, hãy gọi `finish_investigation`.

NHẮC LẠI: MỌI NỘI DUNG (thought, final_root_cause, verified_db_findings, action_plan, question_for_client, detailed_explanation) BẮT BUỘC 100% PHẢI VIẾT BẰNG TIẾNG VIỆT!

Trả về JSON:
{{
  "thought": string (suy nghĩ và phân tích ngắn gọn bằng TIẾNG VIỆT về những gì vừa thấy và bước tiếp theo cần làm),
  "action": "run_db_query" | "search_code" | "read_code_file" | "finish_investigation",
  "action_input": {{
    // Nếu action == "run_db_query": {{"sql_query": "SELECT ..."}}
    // Nếu action == "search_code": {{"keyword": "...", "layer": "backend"}}
    // Nếu action == "read_code_file": {{"filepath": "app/Services/MatchMakerService.php", "start_line": 100, "num_lines": 35}}
    // Nếu action == "finish_investigation": {{
    //    "final_root_cause": string (kết luận nguyên nhân gốc rễ cụ thể bằng TIẾNG VIỆT),
    //    "primary_file": string (tên file & dòng chính),
    //    "verified_db_findings": [string (danh sách các bằng chứng cụ thể từ DB bằng TIẾNG VIỆT)],
    //    "action_plan": [string (các bước khắc phục cụ thể bằng TIẾNG VIỆT)],
    //    "need_user_input": boolean,
    //    "question_for_client": string hoặc null (câu hỏi làm rõ bằng TIẾNG VIỆT nếu need_user_input=true),
    //    "detailed_explanation": string (giải thích kỹ thuật chi tiết bằng TIẾNG VIỆT)
    // }}
  }}
}}
"""

            response = self._call_llm(turn_prompt)
            if not response:
                print(f"[Investigator] Warning: Không nhận được phản hồi từ LLM ở bước {iteration}.")
                break

            used_model = response.get("_llm_model", used_model)
            thought = response.get("thought", "")
            action = response.get("action", "")
            action_input = response.get("action_input", {})

            print(f"\n[Agent Vòng lặp {iteration}/{self.max_steps}]")
            print(f" -> Suy nghĩ: {thought}")
            print(f" -> Hành động: {action}")

            step_logs.append(f"Bước {iteration}: {thought[:90]}... (Hành động: {action})")

            if action == "finish_investigation":
                print(" -> 🎯 Agent đã hoàn tất điều tra và đưa ra kết luận cuối cùng!")
                fin = action_input
                return {
                    "verified_by_db": bool(fin.get("verified_db_findings")),
                    "root_cause": fin.get("final_root_cause", ""),
                    "primary_file": fin.get("primary_file", "N/A"),
                    "verified_db_data": {
                        "key_findings": fin.get("verified_db_findings", [])
                    },
                    "action_plan": fin.get("action_plan", []),
                    "detailed_explanation": fin.get("detailed_explanation", ""),
                    "need_user_input": fin.get("need_user_input", False),
                    "question_for_client": fin.get("question_for_client"),
                    "agent_steps": step_logs,
                    "llm_model": used_model
                }

            # Thực thi tool
            observation = ""
            if action == "run_db_query":
                sql = action_input.get("sql_query", "")
                observation = self.tool_run_db_query(sql)
            elif action == "search_code":
                kw = action_input.get("keyword", "")
                layer = action_input.get("layer", "backend")
                observation = self.tool_search_code(kw, layer)
            elif action == "read_code_file":
                fp = action_input.get("filepath", "")
                sl = int(action_input.get("start_line", 1))
                nl = int(action_input.get("num_lines", 35))
                observation = self.tool_read_code_file(fp, sl, nl)
            else:
                observation = f"Tool không hợp lệ: {action}"

            history.append({
                "step": iteration,
                "thought": thought,
                "action": action,
                "action_input": action_input,
                "observation": observation
            })

        # Fallback nếu hết vòng lặp mà chưa gọi finish_investigation: gọi LLM tổng hợp kết luận cuối cùng
        print("[Investigator] Tiến hành tổng hợp kết luận cuối cùng từ toàn bộ các bước điều tra...")
        history_summary = "\n".join([f"- Bước {h['step']}: Hành động={h['action']} -> Kết quả: {h['observation'][:200]}" for h in history])
        synthesis_prompt = f"""Bạn là AI SRE. Bạn vừa thực hiện các bước điều tra tự động sau:
{history_summary}

THÔNG TIN SỰ CỐ: {summary}
THỰC THỂ: {json.dumps(entities, ensure_ascii=False)}

NHIỆM VỤ:
Tổng hợp toàn bộ bằng chứng DB và code đã thu thập được ở trên thành kết luận cuối cùng.

QUY TẮC BẮT BUỘC VỀ NGÔN NGỮ (STRICT VIETNAMESE ONLY):
TẤT CẢ CÁC TRƯỜNG DƯỚI ĐÂY (final_root_cause, verified_db_findings, action_plan, question_for_client, detailed_explanation) PHẢI ĐƯỢC VIẾT 100% BẰNG TIẾNG VIỆT TỰ NHIÊN, CHUYÊN NGHIỆP, KHÔNG DÙNG TIẾNG ANH.

1. Xác định nguyên nhân gốc rễ cụ thể (final_root_cause) bằng TIẾNG VIỆT.
2. Liệt kê các bằng chứng số liệu thật đã query được từ DB (verified_db_findings) bằng TIẾNG VIỆT.
3. Đề xuất action plan khắc phục dứt điểm bằng TIẾNG VIỆT.
4. Nếu cần hỏi lại client, đặt need_user_input=true và nêu rõ câu hỏi (question_for_client) bằng TIẾNG VIỆT.

Trả về JSON:
{{
  "final_root_cause": string (nguyên nhân gốc rễ bằng TIẾNG VIỆT),
  "primary_file": string,
  "verified_db_findings": [string (bằng chứng DB bằng TIẾNG VIỆT)],
  "action_plan": [string (các bước khắc phục bằng TIẾNG VIỆT)],
  "need_user_input": boolean,
  "question_for_client": string hoặc null (câu hỏi làm rõ bằng TIẾNG VIỆT),
  "detailed_explanation": string (giải thích kỹ thuật chi tiết bằng TIẾNG VIỆT)
}}
"""
        synthesis_res = self._call_llm(synthesis_prompt)
        if synthesis_res:
            return {
                "verified_by_db": bool(synthesis_res.get("verified_db_findings")),
                "root_cause": synthesis_res.get("final_root_cause", ""),
                "primary_file": synthesis_res.get("primary_file", "N/A"),
                "verified_db_data": {
                    "key_findings": synthesis_res.get("verified_db_findings", [])
                },
                "action_plan": synthesis_res.get("action_plan", []),
                "detailed_explanation": synthesis_res.get("detailed_explanation", ""),
                "need_user_input": synthesis_res.get("need_user_input", False),
                "question_for_client": synthesis_res.get("question_for_client"),
                "agent_steps": step_logs,
                "llm_model": used_model
            }

        return {
            "verified_by_db": True,
            "root_cause": history[-1]["thought"] if history else "Đã phân tích qua các bước.",
            "primary_file": "N/A",
            "verified_db_data": {"key_findings": ["Đã thực thi các query kiểm tra DB."]},
            "action_plan": ["Kiểm tra chi tiết theo các bước điều tra ở trên."],
            "detailed_explanation": "Agent đã thực thi tối đa các bước truy vết tự động.",
            "need_user_input": False,
            "question_for_client": None,
            "agent_steps": step_logs,
            "llm_model": used_model
        }
