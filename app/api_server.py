from __future__ import annotations

import hmac
import json
import threading
import time
from collections import deque
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from PyQt6.QtCore import QObject, pyqtSignal

from .api_bridge import ApiError, ChatJob
from .config import app_version


def _token_estimate(text: str) -> int:
    return max(0, int(round(len(text or "") / 2.5)))


class UsageMeter:
    """Persistent daily token counter for the local API."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._day = date.today().isoformat()
        self._tokens = 0
        self._requests = 0
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self._day = str(data.get("date") or self._day)
        self._tokens = max(0, int(data.get("tokens") or 0))
        self._requests = max(0, int(data.get("requests") or 0))

    def _save_locked(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(
                    {"date": self._day, "tokens": self._tokens, "requests": self._requests},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            tmp.replace(self.path)
        except OSError:
            pass

    def _roll_locked(self) -> None:
        today = date.today().isoformat()
        if self._day != today:
            self._day = today
            self._tokens = 0
            self._requests = 0

    def snapshot(self) -> dict:
        with self._lock:
            self._roll_locked()
            return {"date": self._day, "tokens": self._tokens, "requests": self._requests}

    def add(self, tokens: int, requests: int = 1) -> None:
        with self._lock:
            self._roll_locked()
            self._tokens += max(0, int(tokens or 0))
            self._requests += max(0, int(requests or 0))
            self._save_locked()


class _RateGate:
    def __init__(self):
        self._lock = threading.Lock()
        self._stamps: deque[float] = deque()

    def check(self, per_minute: int) -> None:
        if per_minute <= 0:
            return
        now = time.time()
        with self._lock:
            while self._stamps and now - self._stamps[0] > 60:
                self._stamps.popleft()
            if len(self._stamps) >= per_minute:
                wait = max(1, int(60 - (now - self._stamps[0])) + 1)
                raise ApiError(
                    f"Превышен лимит {per_minute} запросов в минуту. Повторите через {wait} с.",
                    429,
                    "rate_limit_error",
                )
            self._stamps.append(now)


class _Httpd(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    api_server = None


class ApiServer(QObject):
    """OpenAI-compatible HTTP endpoint served by the desktop app."""

    submitted = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, window, parent=None):
        super().__init__(parent)
        self.window = window
        self.usage = UsageMeter(Path(window.root) / "api_usage.json")
        self._gate = _RateGate()
        self._httpd: _Httpd | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.last_error = ""

    # ---------------------------------------------------------------- lifecycle
    @property
    def settings(self):
        return self.window.settings

    def running(self) -> bool:
        return self._httpd is not None

    def base_url(self) -> str:
        settings = self.settings
        host = str(getattr(settings, "api_host", "127.0.0.1") or "127.0.0.1")
        shown = "127.0.0.1" if host in ("0.0.0.0", "::") else host
        return f"http://{shown}:{int(getattr(settings, 'api_port', 8765) or 8765)}/v1"

    def start(self) -> bool:
        self.stop()
        settings = self.settings
        host = str(getattr(settings, "api_host", "127.0.0.1") or "127.0.0.1")
        port = int(getattr(settings, "api_port", 8765) or 8765)
        try:
            httpd = _Httpd((host, port), _Handler)
        except OSError as exc:
            self.last_error = f"Не удалось запустить API на {host}:{port}: {exc}"
            self.failed.emit(self.last_error)
            return False
        httpd.api_server = self
        thread = threading.Thread(target=httpd.serve_forever, name="bigseek-api", daemon=True)
        thread.start()
        with self._lock:
            self._httpd = httpd
            self._thread = thread
        self.last_error = ""
        return True

    def stop(self) -> None:
        with self._lock:
            httpd = self._httpd
            thread = self._thread
            self._httpd = None
            self._thread = None
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=3)

    def ensure_key(self) -> str:
        settings = self.settings
        key = str(getattr(settings, "api_key", "") or "")
        if not key:
            import secrets

            key = "bs-" + secrets.token_urlsafe(24)
            settings.api_key = key
            try:
                settings.save(Path(self.window.root) / "settings.json")
            except Exception:
                pass
        return key

    # ------------------------------------------------------------------ limits
    def _check_request(self, payload: dict) -> None:
        settings = self.settings
        rpm = int(getattr(settings, "api_rpm", 0) or 0)
        self._gate.check(rpm)

        limit = int(getattr(settings, "api_daily_token_limit", 0) or 0)
        if limit > 0:
            used = self.usage.snapshot()["tokens"]
            if used >= limit:
                raise ApiError(
                    f"Дневной лимит токенов исчерпан ({used} из {limit}).",
                    429,
                    "insufficient_quota",
                )

        messages = payload.get("messages") or []
        prompt = ""
        for message in messages:
            if not isinstance(message, dict):
                continue
            content = message.get("content")
            if isinstance(content, str):
                prompt += content
            elif isinstance(content, list):
                for item in content:
                    if isinstance(item, dict):
                        prompt += str(item.get("text") or "")
        estimate = _token_estimate(prompt)
        session = None
        if str(getattr(settings, "api_session_id", "auto")) not in ("", "auto"):
            session = self.window.store.get(str(settings.api_session_id))
        try:
            model_limit = int(self.window.context_limit_for(session) or 0)
        except Exception:
            model_limit = int(getattr(settings, "context_limit", 0) or 0)
        if model_limit <= 0:
            model_limit = int(getattr(settings, "context_limit", 0) or 0)
        if model_limit > 0 and estimate > model_limit * 0.92:
            raise ApiError(
                f"Запрос слишком большой: ~{estimate} токенов при окне {model_limit}.",
                400,
                "context_length_exceeded",
            )

    def submit_chat(self, payload: dict) -> dict:
        self._check_request(payload)
        job = ChatJob(payload)
        self.submitted.emit(job)
        timeout = max(30, int(getattr(self.settings, "api_timeout", 300) or 300)) + 45
        finished = job.event.wait(timeout=timeout)
        if not finished:
            job.cancel()
            raise ApiError("Приложение не ответило вовремя.", 504, "timeout")
        if job.error is not None:
            raise job.error
        result = job.result or {}
        tokens = int(result.get("total_tokens") or 0)
        self.usage.add(tokens, 1)
        return result

    def models(self) -> list[dict]:
        settings = self.settings
        now = int(time.time())
        model = str(getattr(settings, "api_model", "deepseek-web") or "deepseek-web")
        names = [model]
        if model != "deepseek-web":
            names.append("deepseek-web")
        return [
            {"id": name, "object": "model", "created": now, "owned_by": "bigseek"}
            for name in names
        ]

    def usage_snapshot(self) -> dict:
        snap = self.usage.snapshot()
        limit = int(getattr(self.settings, "api_daily_token_limit", 0) or 0)
        return {
            "date": snap["date"],
            "tokens_used": snap["tokens"],
            "token_limit": limit,
            "requests": snap["requests"],
            "rpm_limit": int(getattr(self.settings, "api_rpm", 0) or 0),
            "sessions": [
                {
                    "id": s.id,
                    "name": s.name,
                    "status": self.window.effective_state(s),
                    "context_tokens": int(s.context_tokens or 0),
                }
                for s in self.window.store.sessions
            ],
        }


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "BigSeekAPI/1.0"

    # ---------------------------------------------------------------- plumbing
    @property
    def api(self) -> ApiServer:
        return self.server.api_server

    def log_message(self, fmt, *args):  # noqa: N802 - BaseHTTPRequestHandler API
        return

    def _cors(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, X-API-Key")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

    def _send(self, status: int, body: bytes, content_type: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, status: int, payload: dict) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    def _error(self, status: int, message: str, kind: str = "invalid_request_error") -> None:
        self._json(status, {"error": {"message": message, "type": kind, "code": status}})

    def _auth_ok(self) -> bool:
        settings = self.api.settings
        if not bool(getattr(settings, "api_require_key", True)):
            return True
        expected = str(getattr(settings, "api_key", "") or "")
        if not expected:
            return True
        header = self.headers.get("Authorization") or ""
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        if not token:
            token = (self.headers.get("X-API-Key") or "").strip()
        if not token:
            query = parse_qs(urlsplit(self.path).query)
            token = (query.get("key") or [""])[0]
        return bool(token) and hmac.compare_digest(token, expected)

    def _body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError("Некорректный Content-Length", 400)
        if length <= 0:
            return {}
        if length > 12 * 1024 * 1024:
            raise ApiError("Слишком большой запрос", 413, "request_too_large")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ApiError("Тело запроса должно быть JSON", 400)
        if not isinstance(data, dict):
            raise ApiError("Тело запроса должно быть JSON-объектом", 400)
        return data

    # -------------------------------------------------------------------- HTTP
    def do_OPTIONS(self):  # noqa: N802
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):  # noqa: N802
        if not self._auth_ok():
            return self._error(401, "Неверный или отсутствующий API-ключ", "authentication_error")
        path = urlsplit(self.path).path.rstrip("/") or "/"
        try:
            if path in ("/health", "/v1/health"):
                return self._json(
                    200,
                    {
                        "ok": True,
                        "service": "BigSeek Desktop",
                        "version": app_version(),
                        "api": self.api.base_url(),
                    },
                )
            if path in ("/v1/models", "/models"):
                return self._json(200, {"object": "list", "data": self.api.models()})
            if path in ("/v1/usage", "/usage"):
                return self._json(200, self.api.usage_snapshot())
            if path in ("/v1/sessions", "/sessions"):
                return self._json(200, {"object": "list", "data": self.api.usage_snapshot()["sessions"]})
            return self._error(404, "Неизвестный путь", "not_found")
        except ApiError as exc:
            return self._error(exc.status, exc.message, exc.kind)
        except Exception as exc:
            return self._error(500, str(exc))

    def do_POST(self):  # noqa: N802
        if not self._auth_ok():
            return self._error(401, "Неверный или отсутствующий API-ключ", "authentication_error")
        path = urlsplit(self.path).path.rstrip("/") or "/"
        if path not in ("/v1/chat/completions", "/chat/completions"):
            return self._error(404, "Неизвестный путь", "not_found")
        try:
            payload = self._body()
            result = self.api.submit_chat(payload)
        except ApiError as exc:
            return self._error(exc.status, exc.message, exc.kind)
        except Exception as exc:
            return self._error(500, f"Внутренняя ошибка: {exc}")

        model = str(payload.get("model") or getattr(self.api.settings, "api_model", "deepseek-web"))
        created = int(time.time())
        response_id = "chatcmpl-" + str(result.get("session_id") or "")[:8] + f"-{created}"
        text = str(result.get("text") or "")
        calls = result.get("tool_calls") or []
        finish_reason = "tool_calls" if calls else (result.get("finish_reason") or "stop")
        prompt_tokens = int(result.get("prompt_tokens") or 0)
        completion_tokens = int(result.get("completion_tokens") or 0)
        usage = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        }

        if payload.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self._cors()
            self.end_headers()
            delta = {"role": "assistant", "content": text or None}
            if calls:
                delta["tool_calls"] = [
                    {
                        "index": index,
                        "id": call.get("id"),
                        "type": "function",
                        "function": call.get("function") or {},
                    }
                    for index, call in enumerate(calls)
                ]
            first = {
                "id": response_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
            }
            final = {
                "id": response_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "delta": {},
                        "finish_reason": finish_reason,
                    }
                ],
                "usage": usage,
            }
            try:
                self.wfile.write(f"data: {json.dumps(first, ensure_ascii=False)}\n\n".encode("utf-8"))
                self.wfile.write(f"data: {json.dumps(final, ensure_ascii=False)}\n\n".encode("utf-8"))
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            self.close_connection = True
            return

        message = {"role": "assistant", "content": text if (text or not calls) else None}
        if calls:
            message["tool_calls"] = calls
        response = {
            "id": response_id,
            "object": "chat.completion",
            "created": created,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": message,
                    "finish_reason": finish_reason,
                }
            ],
            "usage": usage,
            "bigseek": {
                "session": result.get("session_name"),
                "session_id": result.get("session_id"),
                "quota": result.get("quota"),
                "context_tokens": result.get("exact_context"),
            },
        }
        return self._json(200, response)
