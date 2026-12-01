import os
import json
import time
import socket
import urllib.request
import urllib.parse
import urllib.error
import http.client
from typing import Optional, Dict, Any, List

class SlackClient:
    def __init__(self, read_token: Optional[str] = None, send_token: Optional[str] = None):
        self.read_token = read_token or self._resolve_read_token()
        self.send_token = send_token or self._resolve_send_token() or self.read_token

        if not self.read_token:
            raise ValueError("Không tìm thấy Slack Read Token. Vui lòng kiểm tra SLACK_READ_TOKEN hoặc mcp_config.json")

        self._dm_channel_cache: Dict[str, str] = {}
        self._user_cache: Dict[str, str] = {}

    def _get_env_file_values(self) -> Dict[str, str]:
        vals = {}
        env_path = os.path.join(os.path.dirname(__file__), ".env")
        if os.path.exists(env_path):
            with open(env_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if "=" in line and not line.startswith("#"):
                        k, v = line.split("=", 1)
                        vals[k.strip()] = v.strip().strip('"').strip("'")
        return vals

    def _resolve_read_token(self) -> Optional[str]:
        # 1. Environment variable
        token = os.environ.get("SLACK_READ_TOKEN") or os.environ.get("SLACK_USER_TOKEN")
        if token:
            return token.strip()

        # 2. .env file
        env_vals = self._get_env_file_values()
        if "SLACK_READ_TOKEN" in env_vals and env_vals["SLACK_READ_TOKEN"]:
            return env_vals["SLACK_READ_TOKEN"]
        if "SLACK_USER_TOKEN" in env_vals and env_vals["SLACK_USER_TOKEN"]:
            return env_vals["SLACK_USER_TOKEN"]

        # 3. ~/.gemini/config/mcp_config.json
        mcp_path = os.path.expanduser("~/.gemini/config/mcp_config.json")
        if os.path.exists(mcp_path):
            try:
                with open(mcp_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    val = data.get("mcpServers", {}).get("slack", {}).get("env", {}).get("SLACK_BOT_TOKEN")
                    if val:
                        return val.strip()
            except Exception:
                pass

        return None

    def _resolve_send_token(self) -> Optional[str]:
        # 1. Environment variable
        token = os.environ.get("SLACK_SEND_TOKEN") or os.environ.get("SLACK_BOT_TOKEN")
        if token and token.startswith("xoxb-"):
            return token.strip()

        # 2. .env file
        env_vals = self._get_env_file_values()
        if "SLACK_SEND_TOKEN" in env_vals and env_vals["SLACK_SEND_TOKEN"]:
            return env_vals["SLACK_SEND_TOKEN"]
        if "SLACK_BOT_TOKEN" in env_vals and env_vals["SLACK_BOT_TOKEN"]:
            val = env_vals["SLACK_BOT_TOKEN"]
            if val.startswith("xoxb-"):
                return val

        return None

    def _api_call(
        self,
        endpoint: str,
        token: str,
        params: Optional[Dict[str, Any]] = None,
        data: Optional[Dict[str, Any]] = None,
        is_json: bool = False,
        max_retries: int = 3,
        backoff_factor: float = 1.5
    ) -> Dict[str, Any]:
        """
        Thực hiện HTTP call tới Slack API kèm cơ chế Retry tự động khi gặp:
        - HTTP 429 Too Many Requests (tôn trọng header Retry-After)
        - HTTP 500, 502, 503, 504 Gateway/Server Error
        - Lỗi mạng (URLError, Timeout, ConnectionReset)
        """
        url = f"https://slack.com/api/{endpoint}"
        headers = {
            "Authorization": f"Bearer {token}"
        }

        body = None
        if data is not None:
            if is_json:
                headers["Content-Type"] = "application/json; charset=utf-8"
                body = json.dumps(data).encode("utf-8")
            else:
                headers["Content-Type"] = "application/x-www-form-urlencoded"
                body = urllib.parse.urlencode(data).encode("utf-8")
        elif params is not None:
            url += f"?{urllib.parse.urlencode(params)}"

        last_err: Dict[str, Any] = {"ok": False, "error": "unknown_error"}

        for attempt in range(max_retries + 1):
            req = urllib.request.Request(url, data=body, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    res = json.loads(resp.read().decode("utf-8"))

                    # Slack application-level rate limit
                    if not res.get("ok"):
                        error_code = res.get("error", "")
                        if error_code in ("ratelimited",) and attempt < max_retries:
                            retry_after = 3.0
                            print(f"[SlackClient] Bị rate limit ({error_code}) khi gọi {endpoint}. Chờ {retry_after}s trước khi thử lại (lần {attempt + 1}/{max_retries})...")
                            time.sleep(retry_after)
                            continue
                    return res

            except urllib.error.HTTPError as e:
                # HTTP 429 Rate Limit
                if e.code == 429 and attempt < max_retries:
                    retry_header = e.headers.get("Retry-After")
                    try:
                        retry_after = float(retry_header) if retry_header else (backoff_factor * (2 ** attempt))
                    except (ValueError, TypeError):
                        retry_after = backoff_factor * (2 ** attempt)
                    retry_after = min(max(retry_after, 1.0), 30.0)
                    print(f"[SlackClient] HTTP 429 Rate Limit ({endpoint}). Chờ {retry_after:.1f}s trước khi thử lại (lần {attempt + 1}/{max_retries})...")
                    time.sleep(retry_after)
                    continue

                # HTTP 5xx Server Error
                if e.code in (500, 502, 503, 504) and attempt < max_retries:
                    retry_after = backoff_factor * (2 ** attempt)
                    print(f"[SlackClient] HTTP {e.code} Server Error ({endpoint}). Chờ {retry_after:.1f}s trước khi thử lại (lần {attempt + 1}/{max_retries})...")
                    time.sleep(retry_after)
                    continue

                try:
                    return json.loads(e.read().decode("utf-8"))
                except Exception:
                    last_err = {"ok": False, "error": f"HTTP_{e.code}"}
                    return last_err

            except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionResetError, http.client.RemoteDisconnected) as e:
                if attempt < max_retries:
                    retry_after = backoff_factor * (2 ** attempt)
                    print(f"[SlackClient] Network/Timeout error ({e}) khi gọi {endpoint}. Chờ {retry_after:.1f}s trước khi thử lại (lần {attempt + 1}/{max_retries})...")
                    time.sleep(retry_after)
                    continue
                last_err = {"ok": False, "error": f"NetworkError: {str(e)}"}
                return last_err

            except Exception as e:
                last_err = {"ok": False, "error": str(e)}
                return last_err

        return last_err

    def get_channel_history(self, channel_id: str, oldest: Optional[float] = None, limit: int = 15) -> List[Dict[str, Any]]:
        params: Dict[str, Any] = {
            "channel": channel_id,
            "limit": limit
        }
        if oldest:
            params["oldest"] = str(oldest)

        # Sử dụng read_token (User Token xoxp-...) để đọc channel
        res = self._api_call("conversations.history", token=self.read_token, params=params)
        if not res.get("ok"):
            print(f"[SlackClient] Lỗi đọc tin nhắn channel {channel_id}: {res.get('error')}")
            return []

        messages = res.get("messages", [])
        messages.reverse()
        return messages

    def get_user_name(self, user_id: str) -> str:
        if not user_id:
            return "System"
        if user_id in self._user_cache:
            return self._user_cache[user_id]

        res = self._api_call("users.info", token=self.read_token, params={"user": user_id})
        if res.get("ok"):
            user = res.get("user", {})
            name = user.get("real_name") or user.get("profile", {}).get("display_name") or user.get("name") or user_id
            self._user_cache[user_id] = name
            return name

        self._user_cache[user_id] = user_id
        return user_id

    def open_dm(self, user_id: str) -> Optional[str]:
        cache_key = f"{user_id}_{self.send_token[:10]}"
        if cache_key in self._dm_channel_cache:
            return self._dm_channel_cache[cache_key]

        # Mở DM bằng send_token (Bot token xoxb-... để bot mở hội thoại với user)
        res = self._api_call("conversations.open", token=self.send_token, data={"users": user_id})
        if res.get("ok"):
            channel_id = res.get("channel", {}).get("id")
            if channel_id:
                self._dm_channel_cache[cache_key] = channel_id
                return channel_id

        # Nếu lỗi, xóa cache đề phòng cache cũ bị hỏng
        self._dm_channel_cache.pop(cache_key, None)
        print(f"[SlackClient] Lỗi mở DM với user {user_id}: {res.get('error')}")
        return None

    def send_dm(
        self,
        user_id: str,
        text: str,
        blocks: Optional[List[Dict[str, Any]]] = None,
        max_attempts: int = 3
    ) -> bool:
        """
        Gửi DM tới user trên Slack.
        Hỗ trợ:
        - Tự động mention user trong text để kích hoạt popup/chuông
        - Gửi Block Kit rich UI
        - Tự động Fallback về Plain Text/Markdown nếu Slack từ chối blocks (invalid_blocks, msg_too_long)
        - Cơ chế Retry nhiều lần nếu gặp lỗi mạng hoặc lỗi API tạm thời
        """
        notification_text = f"<@{user_id}> {text}"

        for attempt in range(1, max_attempts + 1):
            dm_channel_id = self.open_dm(user_id)
            if not dm_channel_id:
                if attempt < max_attempts:
                    time.sleep(1.5 * attempt)
                    continue
                return False

            payload: Dict[str, Any] = {
                "channel": dm_channel_id,
                "text": notification_text
            }
            if blocks:
                payload["blocks"] = blocks

            res = self._api_call("chat.postMessage", token=self.send_token, data=payload, is_json=True)

            if res.get("ok"):
                return True

            err = res.get("error", "unknown")
            meta = res.get("response_metadata", {}).get("messages", [])
            err_details = res.get("errors", [])
            print(f"[SlackClient] Lỗi gửi DM đến {user_id} (lần {attempt}/{max_attempts}): error={err}, meta={meta}, details={err_details}")

            # Nếu lỗi xuất phát từ blocks (invalid_blocks, msg_too_long, invalid_arguments...)
            if blocks and err in ("invalid_blocks", "msg_too_long", "invalid_arguments", "fatal_error"):
                print(f"[SlackClient] ⚠️ Slack từ chối blocks do giới hạn định dạng ({err}). Tự động Fallback sang gửi Plain Text Markdown...")
                fallback_payload = {
                    "channel": dm_channel_id,
                    "text": notification_text
                }
                res_fb = self._api_call("chat.postMessage", token=self.send_token, data=fallback_payload, is_json=True)
                if res_fb.get("ok"):
                    print(f"[SlackClient] ✅ Đã gửi báo cáo qua Fallback Plain Text thành công đến {user_id}!")
                    return True
                else:
                    print(f"[SlackClient] ❌ Gửi Fallback Plain Text cũng thất bại: {res_fb.get('error')}")

            if attempt < max_attempts:
                time.sleep(2.0 * attempt)

        return False

    def post_dm(self, user_id: str, text: str, mention: bool = True) -> Optional[Dict[str, str]]:
        """Gửi DM text đơn giản, trả về {"channel", "ts"} để có thể cập nhật lại tin nhắn sau (chat.update)."""
        dm_channel_id = self.open_dm(user_id)
        if not dm_channel_id:
            return None
        payload = {"channel": dm_channel_id, "text": f"<@{user_id}> {text}" if mention else text}
        res = self._api_call("chat.postMessage", token=self.send_token, data=payload, is_json=True)
        if not res.get("ok"):
            print(f"[SlackClient] Lỗi gửi DM đến {user_id}: {res.get('error')}")
            return None
        return {"channel": res.get("channel", dm_channel_id), "ts": res.get("ts", "")}

    def update_message(self, channel_id: str, ts: str, text: str) -> bool:
        """Sửa nội dung tin nhắn bot đã gửi trước đó."""
        res = self._api_call(
            "chat.update", token=self.send_token,
            data={"channel": channel_id, "ts": ts, "text": text}, is_json=True,
        )
        if not res.get("ok"):
            print(f"[SlackClient] Lỗi cập nhật tin nhắn {ts}: {res.get('error')}")
            return False
        return True

    def upload_file(
        self,
        target_id: str,
        content: str,
        filename: str = "investigation_report.md",
        title: str = "Báo cáo điều tra sự cố kỹ thuật",
        initial_comment: Optional[str] = None
    ) -> bool:
        """
        Upload file (.md, .txt, .log) tới channel hoặc DM user bằng modern Slack file upload API:
        1. files.getUploadURLExternal
        2. HTTP POST binary data
        3. files.completeUploadExternal
        """
        channel_id = target_id
        if target_id.startswith("U"):
            dm_channel_id = self.open_dm(target_id)
            if not dm_channel_id:
                return False
            channel_id = dm_channel_id

        data_bytes = content.encode("utf-8") if isinstance(content, str) else content

        # Bước 1: Lấy Upload URL từ Slack
        step1_params = {
            "filename": filename,
            "length": len(data_bytes)
        }
        res_step1 = self._api_call("files.getUploadURLExternal", token=self.send_token, params=step1_params)
        if not res_step1.get("ok"):
            print(f"[SlackClient] Lỗi files.getUploadURLExternal: {res_step1.get('error')}")
            return False

        upload_url = res_step1.get("upload_url")
        file_id = res_step1.get("file_id")
        if not upload_url or not file_id:
            print(f"[SlackClient] Không nhận được upload_url hoặc file_id từ Slack.")
            return False

        # Bước 2: Upload binary trực tiếp tới upload_url của Slack CDN
        try:
            req = urllib.request.Request(
                upload_url,
                data=data_bytes,
                headers={"Content-Type": "text/markdown; charset=utf-8"}
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                if resp.status not in (200, 201):
                    print(f"[SlackClient] Upload binary tới Slack storage thất bại: status={resp.status}")
                    return False
        except Exception as e:
            print(f"[SlackClient] Ngoại lệ khi upload binary file: {e}")
            return False

        # Bước 3: Hoàn tất upload và chia sẻ vào channel/DM
        complete_data: Dict[str, Any] = {
            "files": [{"id": file_id, "title": title}],
            "channel_id": channel_id
        }
        if initial_comment:
            complete_data["initial_comment"] = initial_comment

        res_step3 = self._api_call("files.completeUploadExternal", token=self.send_token, data=complete_data, is_json=True)
        if not res_step3.get("ok"):
            print(f"[SlackClient] Lỗi files.completeUploadExternal: {res_step3.get('error')}")
            return False

        print(f"[SlackClient] ✅ Đã upload file '{filename}' thành công tới {channel_id}!")
        return True
