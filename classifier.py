import os
import re
import json
import time
import urllib.request
import urllib.parse
from typing import Dict, Any, Optional, List

class IssueClassifier:
    def __init__(self, gemini_api_key: Optional[str] = None):
        self.gemini_api_key = gemini_api_key or self._resolve_key("GEMINI_API_KEY")
        self.gemini_models = ["gemini-2.5-flash-lite", "gemini-flash-latest", "gemini-2.5-flash"]
        self.active_provider = "gemini" if self.gemini_api_key else "none"

    def _resolve_key(self, env_name: str) -> Optional[str]:
        # 1. Environment variable
        key = os.environ.get(env_name)
        if key:
            return key.strip()

        # 2. .env file in project dir
        env_path = os.path.join(os.path.dirname(__file__), ".env")
        if os.path.exists(env_path):
            with open(env_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line.startswith(f"{env_name}="):
                        val = line.split("=", 1)[1].strip().strip('"').strip("'")
                        if val:
                            return val

        # 3. config.json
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
                        result = json.loads(resp.read().decode("utf-8"))
                        candidates = result.get("candidates", [])
                        if candidates:
                            content_text = candidates[0].get("content", {}).get("parts", [{}])[0].get("text", "")
                            content_text = re.sub(r"^```(?:json)?\s*", "", content_text.strip())
                            content_text = re.sub(r"\s*```$", "", content_text.strip())
                            parsed = json.loads(content_text)
                            parsed["_provider"] = f"gemini ({model_name})"
                            return parsed
                except urllib.error.HTTPError as e:
                    if e.code in (429, 503):
                        time.sleep(1.0)
                        continue
                    break
                except Exception:
                    break

        return None

    def classify(self, sender_name: str, message_text: str) -> Dict[str, Any]:
        if not self.gemini_api_key:
            return {
                "is_issue": False,
                "error": "Chưa cấu hình GEMINI_API_KEY trong .env."
            }

        prompt = f"""
Bạn là AI Triage Assistant chuyên phân loại tin nhắn từ kênh hỗ trợ khách hàng Gap Personnel (dự án CRS & CRM).
Nhiệm vụ: Phân tích tin nhắn Slack dưới đây và xác định xem đây có phải là một VẤN ĐỀ / LỖI / BUG / YÊU CẦU ĐIỀU TRA KỸ THUẬT (Client Issue) từ phía khách hàng cần developer kiểm tra code hay không.

QUY TẮC PHÂN LOẠI:
- `is_issue: true` KHI:
  + Khách hàng hoặc đồng nghiệp báo lỗi phần mềm (ví dụ: màn hình báo lỗi, không chuyển được ứng viên, lỗi sharecode, link tài liệu bị hỏng, crash, tính năng không hoạt động như mong đợi).
  + Yêu cầu kiểm tra một trường hợp cụ thể (ví dụ: "Would it be possible for someone to look into this one...", "error pops up when completing...").
- `is_issue: false` KHI:
  + Meeting notes tổng kết cuộc họp định kỳ.
  + Thông báo hoãn release / kế hoạch release chung.
  + Trao đổi chém gió, thảo luận ý tưởng logo/màu sắc (như màu abiliti).
  + Lời cảm ơn, lời chào hỏi thông thường.

TIN NHẮN CẦN PHÂN TÍCH:
Người gửi: {sender_name}
Nội dung:
{message_text}

Trả về định dạng JSON với schema sau:
{{
  "is_issue": boolean,
  "confidence": number (từ 0.0 đến 1.0),
  "project": "CRS" | "CRM" | "OTHER",
  "summary": string (mô tả tóm tắt ngắn gọn vấn đề bằng tiếng Việt),
  "error_text": string hoặc null (nếu có thông báo lỗi cụ thể được trích dẫn),
  "target_layers": ["backend"] | ["frontend"] | ["backend", "frontend"],
  "search_keywords": [string] (danh sách 3-6 từ khóa kỹ thuật bằng tiếng Anh hữu ích nhất để tìm kiếm trong codebase, ví dụ tên trường, tên màn hình, từ khóa lỗi, url, email),
  "entities": {{
    "candidate_email": string hoặc null,
    "url": string hoặc null,
    "feature_name": string hoặc null
  }}
}}
"""

        if self.gemini_api_key:
            res = self._call_gemini(prompt)
            if res:
                return res

        return {"is_issue": False, "error": "Gemini không phản hồi."}
