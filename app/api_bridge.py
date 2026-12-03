from __future__ import annotations

import hashlib
import json
import random
import re
import secrets
import time
from collections import deque

from PyQt6.QtCore import QObject, QPoint, QTimer, QUrl, Qt
from PyQt6.QtTest import QTest

from .humanize import human_click, human_key, typing_chunks, typing_delay
from .transfer import DRIVER_JS

# Extra helpers on top of the transfer driver: read the finished answer and
# press the site's "Stop" control when the caller's max_tokens is exceeded.
API_DRIVER_JS = r"""
(function () {
  var BS = window.__bs;
  if (!BS) { return; }
  if (BS.apiReady) { return; }
  BS.apiReady = true;

  function visible(el) {
    if (!el || !el.getBoundingClientRect) { return false; }
    var r = el.getBoundingClientRect();
    if (r.width < 12 || r.height < 8) { return false; }
    var cs = window.getComputedStyle(el);
    return cs.display !== "none" && cs.visibility !== "hidden" && cs.opacity !== "0";
  }

  function nodes() {
    var list = document.querySelectorAll(".ds-assistant-message-main-content");
    if (!list.length) {
      list = document.querySelectorAll(
        '[class*="assistant-message"], [data-message-author-role="assistant"], [data-role="assistant"]'
      );
    }
    var out = [];
    list.forEach(function (n) {
      if (!visible(n)) { return; }
      out.push(n);
    });
    return out;
  }

  function tidy(text) {
    var lines = String(text || "").replace(/\r/g, "").split("\n");
    var junk = /^(copy|копировать|download|скачать|regenerate|повторить|share|поделиться|edit|изменить|good response|bad response)$/i;
    while (lines.length && !lines[lines.length - 1].trim()) { lines.pop(); }
    while (lines.length && junk.test(lines[lines.length - 1].trim())) { lines.pop(); }
    return lines.join("\n").trim();
  }

  BS.replyText = function () {
    try {
      var list = nodes();
      if (!list.length) { return ""; }
      return tidy(list[list.length - 1].innerText || "");
    } catch (e) { return ""; }
  };

  // The site's "new chat" control is a plain DIV, so a synthetic .click()
  // is ignored; BigSeek performs a real (trusted) mouse click at its centre
  // instead. This returns the centre in CSS pixels, or null.
  BS.newChatRect = function () {
    var re = /(new chat|new conversation|новый чат|новый диалог|новая беседа|新对话|新建对话|新しいチャット|새 채팅)/i;
    var best = null;
    var bestArea = 0;
    document.querySelectorAll("div, span, a, button, [role='button'], [role='link']").forEach(function (b) {
      var label = ((b.getAttribute("aria-label") || "") + " " +
                   (b.getAttribute("title") || "") + " " + (b.innerText || "")).trim();
      if (!re.test(label) || label.length > 60) { return; }
      if (b.closest("form") || !visible(b)) { return; }
      var r = b.getBoundingClientRect();
      if (r.width < 40 || r.height < 18 || r.height > 90) { return; }
      var area = r.width * r.height;
      if (area > bestArea) { bestArea = area; best = r; }
    });
    if (!best) { return null; }
    return { x: best.x + best.width / 2, y: best.y + best.height / 2 };
  };

  BS.clickStop = function () {
    var found = false;
    document.querySelectorAll("button, [role='button'], [aria-label], [title]").forEach(function (b) {
      if (found || !visible(b)) { return; }
      var label = ((b.getAttribute("aria-label") || "") + " " +
                   (b.getAttribute("title") || "") + " " + (b.innerText || "")).toLowerCase();
      if (/stop|останов|стоп|中止|停止/.test(label)) {
        try { b.click(); found = true; } catch (e) {}
      }
    });
    return found;
  };

  // Remember the last assistant message that already existed before a new
  // prompt is sent. A new turn is only accepted when another assistant node
  // appears (or the marked node is replaced), which prevents returning the
  // previous answer while the site is still thinking about the new question.
  BS.markBaseline = function () {
    var list = nodes();
    document.querySelectorAll("[data-bs-baseline]").forEach(function (n) {
      n.removeAttribute("data-bs-baseline");
    });
    if (list.length) {
      list[list.length - 1].setAttribute("data-bs-baseline", "1");
    }
    var text = list.length ? tidy(list[list.length - 1].innerText || "") : "";
    BS._baseText = text;
    BS._baseCount = list.length;
    return { count: list.length, text: text };
  };

  // A "Continue" turn may extend the same bubble or create another assistant
  // bubble. Return everything that belongs to the current turn, not just the
  // last bubble, otherwise the first half of the answer is lost.
  BS.turnText = function () {
    var list = nodes();
    if (!list.length) { return ""; }
    var index = -1;
    for (var i = 0; i < list.length; i++) {
      if (list[i].hasAttribute("data-bs-baseline")) { index = i; break; }
    }
    var include = [];
    if (index === -1) {
      var start = Math.max(0, Number(BS._baseCount || 0));
      include = list.slice(start);
      if (!include.length) { include = list.slice(-1); }
    } else {
      var markedText = tidy(list[index].innerText || "");
      if (BS._baseText !== undefined && markedText !== BS._baseText) {
        // The answer is being extended in the same bubble.
        include = list.slice(index);
      } else {
        include = list.slice(index + 1);
      }
    }
    var parts = [];
    include.forEach(function (node) {
      var t = tidy(node.innerText || "");
      if (t) { parts.push(t); }
    });
    return parts.join("\n");
  };

  function continueLabel(el) {
    var parts = [
      el.getAttribute("aria-label") || "",
      el.getAttribute("title") || "",
      el.innerText || ""
    ];
    for (var i = 0; i < parts.length; i++) {
      var v = String(parts[i] || "").replace(/\s+/g, " ").trim();
      if (v && v.length <= 48 && /continue|продолж|继续|계속/i.test(v)) {
        return v;
      }
    }
    return "";
  }

  function isButtonLike(el) {
    var tag = String(el.tagName || "").toUpperCase();
    return tag === "BUTTON" || tag === "A" ||
      String(el.getAttribute("role") || "").toLowerCase() === "button";
  }

  // The site offers a "Continue" / «Продолжить» button when generation was
  // paused or the answer was cut off. It can appear while the answer is still
  // being generated, so it must be checked on every poll.
  BS.continueRect = function (scroll) {
    var list = nodes();
    var lastTop = list.length ? list[list.length - 1].getBoundingClientRect().top : 0;
    var lastBottom = list.length ? list[list.length - 1].getBoundingClientRect().bottom : 0;
    var best = null;
    document.querySelectorAll("button, [role='button'], a, div, span").forEach(function (b) {
      if (!continueLabel(b)) { return; }
      if (!visible(b)) { return; }
      if (!list.length && !isButtonLike(b)) { return; }
      var r = b.getBoundingClientRect();
      if (r.width < 20 || r.height < 12 || r.width > 480 || r.height > 110) { return; }
      // Accept a control inside the latest answer or right below it. An old
      // "Continue" higher up in the chat must not be clicked again.
      if (list.length && (r.top < lastTop - 80 || r.top > lastBottom + 420)) { return; }
      if (!best) { best = b; return; }
      if (isButtonLike(b) && !isButtonLike(best)) { best = b; return; }
      if (isButtonLike(b) === isButtonLike(best)) { best = b; }
    });
    BS._continueEl = best;
    if (!best) { return null; }
    if (scroll) { try { best.scrollIntoView({ block: "center" }); } catch (e) {} }
    var r = best.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height };
  };

  BS.clickContinue = function () {
    var el = BS._continueEl;
    if (!el || !el.isConnected) {
      BS.continueRect(true);
      el = BS._continueEl;
    }
    if (!el) { return false; }
    var target = el.closest("button, [role='button'], a") || el;
    try { target.click(); return true; } catch (e) { return false; }
  };

  BS.apiState = function () {
    var base = BS.state();
    var list = nodes();
    base.replyText = BS.turnText();
    base.replyChars = base.replyText.length;
    base.assistantCount = list.length;
    base.lastMarked = list.length
      ? list[list.length - 1].hasAttribute("data-bs-baseline")
      : false;
    base.continueVisible = !!(BS.continueRect ? BS.continueRect(false) : null);
    return base;
  };
})();
"""


def _js(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def content_text(value) -> str:
    """Flatten an OpenAI message ``content`` into plain text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if item.get("type") in ("text", "input_text", "output_text"):
                    parts.append(str(item.get("text") or ""))
                elif "text" in item:
                    parts.append(str(item.get("text") or ""))
        return "\n".join(p for p in parts if p)
    return str(value)


def render_messages(messages, tools=None) -> str:
    """Turn an OpenAI message list into one prompt for the web chat."""
    out = []
    normalized = normalize_tools(tools)
    if normalized:
        # The site's model cannot receive a native tools array, so the
        # protocol is described in text (it already speaks this markup).
        out.append("[System]\n" + tool_protocol(normalized))
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "user")
        calls = message.get("tool_calls")
        if role == "assistant" and isinstance(calls, list):
            for call in calls:
                if not isinstance(call, dict):
                    continue
                fn = call.get("function") or {}
                name = str(fn.get("name") or "")
                args = fn.get("arguments")
                if not isinstance(args, str):
                    args = json.dumps(args or {}, ensure_ascii=False)
                if name:
                    out.append(f"[Assistant tool call: {name}]\n{args}")
        text = content_text(message.get("content")).strip()
        if not text:
            continue
        label = {
            "system": "System",
            "developer": "System",
            "user": "User",
            "assistant": "Assistant",
            "tool": "Tool result",
        }.get(role, role.capitalize())
        out.append(f"[{label}]\n{text}")
    return "\n\n".join(out).strip()


def _digest(value: str) -> str:
    return hashlib.sha1(value.encode("utf-8", "replace")).hexdigest()


def conversation_key(messages, user: str = "") -> str:
    """Identify a conversation across requests.

    Only the first user message is used: API clients such as opencode resend
    the whole transcript, and their system prompt (environment, date, tool
    list) changes between requests. Hashing it made every request look like a
    new conversation, which forced a full page reload each time.
    """
    if user:
        return "user:" + _digest(str(user))
    for message in messages or []:
        if isinstance(message, dict) and str(message.get("role") or "") == "user":
            text = content_text(message.get("content")).strip()[:4000]
            if text:
                return "chat:" + _digest("user:" + text)
    return "chat:" + _digest("empty")


def _conversation_messages(messages) -> list:
    """Drop system/developer prompts that clients rewrite between requests."""
    return [
        m
        for m in messages or []
        if isinstance(m, dict) and str(m.get("role") or "") not in ("system", "developer")
    ]


def history_digest(messages) -> str:
    clean = _conversation_messages(messages)
    return _digest(json.dumps(clean, ensure_ascii=False, sort_keys=True))


# The web model emits tool calls with DeepSeek's markup, for example:
#   <||DSML||calls><||DSML||invoke name="write">
#     <||DSML||parameter name="filePath" string="true">/tmp/a.html</||DSML||parameter>
#   </||DSML||invoke></||DSML||calls>
# The site may render special tokens with spaces around the pipes, full-width
# bars ("<｜｜DSML｜｜ calls>") or a different short token name, so tags are matched
# tolerantly instead of requiring the literal "DSML".
_DSML_TAG = (
    r"<\s*/?\s*(?:[|｜]\s*)+"
    r"(?:[A-Za-z0-9_\u2581\u00b7]+\s*)?"
    r"(?:[|｜]\s*)+"
)
DSML_INVOKE = re.compile(
    _DSML_TAG + r"invoke\b([^>]*)>(.*?)" + _DSML_TAG + r"invoke\s*>",
    re.S | re.I,
)
DSML_PARAM = re.compile(
    _DSML_TAG + r"parameter\b([^>]*)>(.*?)" + _DSML_TAG + r"parameter\s*>",
    re.S | re.I,
)
DSML_MARK = re.compile(_DSML_TAG + r"(?:calls|invoke|parameter)\b", re.I)


def _attr(attrs: str, key: str) -> str:
    """Read an attribute from a tag body (double or single quotes)."""
    match = re.search(rf'{key}\s*=\s*"([^"]*)"', attrs or "", re.I)
    if not match:
        match = re.search(rf"{key}\s*=\s*'([^']*)'", attrs or "", re.I)
    return match.group(1) if match else ""


_PARAM_GROUPS = (
    {"filepath", "path", "file", "filename", "file_name"},
    {"content", "text", "body", "code", "data"},
    {"command", "cmd"},
    {"oldstring", "old_string", "oldstr"},
    {"newstring", "new_string", "newstr"},
    {"pattern", "regex", "query"},
    {"url", "uri", "href"},
)


def _canonical_param(key: str, properties: dict) -> str:
    """Map a model-invented name (``path``) to the schema name (``filePath``)."""
    if not isinstance(properties, dict) or not properties:
        return key
    if key in properties:
        return key
    norm = re.sub(r"[^a-z0-9]", "", str(key).lower())
    for prop in properties:
        if re.sub(r"[^a-z0-9]", "", str(prop).lower()) == norm:
            return prop
    for group in _PARAM_GROUPS:
        if norm not in group:
            continue
        for prop in properties:
            if re.sub(r"[^a-z0-9]", "", str(prop).lower()) in group:
                return prop
    return key


def normalize_tools(raw) -> list[dict]:
    """Keep only usable OpenAI function tools as {name, description, parameters}."""
    tools = []
    seen = set()
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        fn = item.get("function") if item.get("type") == "function" else item
        if not isinstance(fn, dict):
            continue
        name = str(fn.get("name") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        tools.append(
            {
                "name": name,
                "description": str(fn.get("description") or ""),
                "parameters": fn.get("parameters") or {},
            }
        )
    return tools


def request_tools(payload) -> list[dict]:
    """Tools the client actually wants this turn (``tool_choice: none`` wins)."""
    choice = str((payload or {}).get("tool_choice") or "")
    if choice in ("none", "None"):
        return []
    return normalize_tools((payload or {}).get("tools"))


def tool_protocol(tools) -> str:
    """Describe the available tools and the markup the web model should use."""
    lines = [
        "[Tool protocol]",
        "You are the model behind a local API that a coding agent calls. The agent "
        "executes tools for you and sends their results back.",
        "When a tool is needed, reply with ONLY this markup (no code fences, no text "
        "after it):",
        '<||DSML||calls><||DSML||invoke name="TOOL">'
        '<||DSML||parameter name="ARG" string="true">VALUE</||DSML||parameter>'
        "</||DSML||invoke></||DSML||calls>",
        'Use the exact tool and parameter names below. Put several invokes inside one '
        'calls block when several tools are needed. For numbers, booleans, objects and '
        'arrays omit string="true" and write JSON.',
        "Available tools:",
    ]
    for index, tool in enumerate(tools, 1):
        try:
            params = json.dumps(
                tool.get("parameters") or {}, ensure_ascii=False, separators=(",", ":")
            )
        except (TypeError, ValueError):
            params = "{}"
        if len(params) > 1400:
            params = params[:1400] + "…"
        desc = re.sub(r"\s+", " ", str(tool.get("description") or "")).strip()[:240]
        lines.append(f"{index}. {tool['name']}({params}) — {desc}")
    lines.append("If no tool is needed, answer normally without this markup.")
    return "\n".join(lines)


def tool_reminder(tools) -> str:
    """Compact reminder with exact tool and parameter names.

    The full protocol is sent when the tool set changes. On later turns the
    model can forget exact names (for example it writes ``path`` instead of
    opencode's ``filePath``), so a short reminder is prepended every time.
    """
    lines = [
        "[Tool protocol]",
        "Reply with ONLY the DSML markup when a tool is needed. Use these exact "
        "names and parameter keys:",
    ]
    for tool in tools:
        schema = tool.get("parameters") or {}
        props = schema.get("properties") if isinstance(schema, dict) else {}
        keys = ",".join(props.keys()) if isinstance(props, dict) else ""
        lines.append(f"- {tool['name']}({keys})")
    lines.append(
        'Example: <||DSML||calls><||DSML||invoke name="TOOL">'
        '<||DSML||parameter name="ARG" string="true">VALUE</||DSML||parameter>'
        "</||DSML||invoke></||DSML||calls>"
    )
    return "\n".join(lines)


def _norm_tool_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())


def _match_tool(name: str, tools) -> dict | None:
    wanted = _norm_tool_name(name)
    if not wanted:
        return None
    for tool in tools:
        if _norm_tool_name(tool["name"]) == wanted:
            return tool
    return None


def _loose_json(value: str):
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return value


def _coerce_arguments(params: dict, schema: dict) -> dict:
    properties = (schema or {}).get("properties") if isinstance(schema, dict) else None
    if not isinstance(properties, dict):
        properties = {}
    out = {}
    for key, value in params.items():
        spec = properties.get(key) if isinstance(properties.get(key), dict) else {}
        kind = str(spec.get("type") or "")
        if kind in ("number", "integer") and isinstance(value, str):
            try:
                value = int(value) if kind == "integer" else float(value)
            except ValueError:
                value = _loose_json(value)
        elif kind == "boolean" and isinstance(value, str):
            value = value.strip().lower() in ("true", "1", "yes")
        elif kind in ("object", "array") and isinstance(value, str):
            value = _loose_json(value)
        out[key] = value
    return out


def parse_tool_calls(text: str, tools) -> tuple[list, str]:
    """Split DeepSeek tool markup from the answer; return (calls, visible text)."""
    if not text:
        return [], text
    if not tools:
        # Even when the client did not offer tools this turn, an earlier turn
        # may have taught the chat the markup. Never show it to the user.
        cut = DSML_MARK.search(text)
        return [], (text[: cut.start()] if cut else text).strip()
    calls = []
    for match in DSML_INVOKE.finditer(text):
        attrs = match.group(1)
        tool = _match_tool(_attr(attrs, "name"), tools)
        if tool is None:
            continue
        schema = tool.get("parameters") or {}
        properties = schema.get("properties") if isinstance(schema, dict) else {}
        params = {}
        for param in DSML_PARAM.finditer(match.group(2)):
            p_attrs = param.group(1)
            key = _attr(p_attrs, "name")
            if not key:
                continue
            value = param.group(2)
            is_string = _attr(p_attrs, "string").lower() != "false"
            params[_canonical_param(key, properties)] = (
                value if is_string else _loose_json(value)
            )
        args = _coerce_arguments(params, schema)
        calls.append(
            {
                "id": "call_" + secrets.token_hex(12),
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "arguments": json.dumps(args, ensure_ascii=False),
                },
            }
        )
    # Strip markup from the visible answer even when no call could be parsed
    # (unknown tool, truncated answer): the user must never see DSML tags.
    cut = DSML_MARK.search(text)
    visible = text[: cut.start()] if cut else text
    if not calls:
        return [], visible.strip()
    # Everything before the markup is the readable part of the answer (often
    # empty — the model goes straight to the tool call).
    return calls, visible.strip()



class ApiError(Exception):
    def __init__(self, message: str, status: int = 500, kind: str = "server_error"):
        super().__init__(message)
        self.message = message
        self.status = status
        self.kind = kind


class ChatJob:
    """A request handed from an HTTP thread to the Qt main thread."""

    def __init__(self, payload: dict):
        import threading

        self.payload = payload
        self.event = threading.Event()
        self.result: dict | None = None
        self.error: ApiError | None = None
        self.aborted = False
        self.created = int(time.time())

    def cancel(self) -> None:
        self.aborted = True


class _Run:
    def __init__(self, job: ChatJob, prompt: str, mode: str, sid: str, chat_url: str, max_tokens: int):
        self.job = job
        self.prompt = prompt
        self.mode = mode
        self.sid = sid
        self.chat_url = chat_url
        self.max_tokens = max_tokens
        self.started = time.time()
        self.deadline = self.started + 30
        self.baseline_len = 0
        self.baseline_tail = ""
        self.last_sig = None
        self.stable_since = 0.0
        self.sent_at = 0.0
        self.reply_len = 0
        self.ticks = 0
        self.stop_clicked = False
        self.quota = None
        self.chat = ""
        self.expect_url = ""
        self.wait_nav = False
        self.baseline_msg = ""
        self.baseline_acc = -1
        self.baseline_count = 0
        self.baseline_text = ""
        self.continues = 0
        self.last_continue = 0.0
        self.continue_pending = False


class ApiBridge(QObject):
    """Executes queued API requests inside the embedded browser."""

    def __init__(self, window, parent=None):
        super().__init__(parent)
        self.window = window
        self._queue: deque[ChatJob] = deque()
        self._run: _Run | None = None
        self._conversations: dict[str, dict] = {}

    # ------------------------------------------------------------- queueing
    def enqueue(self, job: ChatJob) -> None:
        self._queue.append(job)
        self._pump()

    def _pump(self) -> None:
        if self._run is not None or not self._queue:
            return
        job = self._queue.popleft()
        if job.aborted:
            QTimer.singleShot(0, self._pump)
            return
        try:
            self._start(job)
        except ApiError as exc:
            self._finish_error(job, exc)

    def _finish_error(self, job: ChatJob, exc: ApiError) -> None:
        job.error = exc
        job.event.set()
        self._run = None
        QTimer.singleShot(0, self._pump)

    # -------------------------------------------------------------- planning
    def _settings(self):
        return self.window.settings

    def _usable(self, session) -> bool:
        if session is None:
            return False
        from .sessions import STATE_BLOCKED, STATE_EXHAUSTED, STATE_LIMITED

        if self.window.effective_state(session) in (STATE_BLOCKED, STATE_EXHAUSTED, STATE_LIMITED):
            return False
        settings = self._settings()
        if getattr(settings, "api_auto_transfer", True):
            limit = self.window.context_limit_for(session)
            percent = max(1, min(100, int(getattr(settings, "auto_transfer_percent", 90))))
            if limit > 0 and session.used_context_tokens >= limit * percent / 100.0:
                return False
        return True

    def _choose_session(self, preferred: str = ""):
        settings = self._settings()
        wanted = str(getattr(settings, "api_session_id", "auto") or "auto")
        if wanted not in ("", "auto"):
            session = self.window.store.get(wanted)
            if self._usable(session):
                return session
            if not getattr(settings, "api_swap_on_unavailable", True):
                raise ApiError(
                    "Выбранная сессия недоступна или заполнена, а автопереключение выключено.",
                    503,
                    "session_unavailable",
                )
        elif preferred:
            # Keep a conversation in the session that already answers it,
            # even in "least used" mode: otherwise every request switches to
            # another session and starts a brand-new chat.
            session = self.window.store.get(preferred)
            if self._usable(session):
                return session

        candidates = [s for s in self.window.store.sessions if self._usable(s)]
        strategy = str(getattr(settings, "api_swap_strategy", "least_used") or "least_used")
        if strategy == "current" and self._usable(self.window.store.get(self.window.current_sid or "")):
            candidates = [self.window.store.get(self.window.current_sid or "")]
        elif strategy == "new":
            # Only empty sessions count as "new"; otherwise make one below.
            candidates = [s for s in candidates if not int(s.context_tokens or 0)]
        else:
            candidates.sort(key=lambda s: (int(s.used_context_tokens or 0), int(s.usage_count or 0)))
        if candidates:
            return candidates[0]

        if not getattr(settings, "api_swap_on_unavailable", True):
            raise ApiError(
                "Нет доступных сессий. Включите автопереключение или разблокируйте сессию.",
                503,
                "no_session",
            )
        session = self.window.create_session()
        return session

    def _plan(self, job: ChatJob, session) -> tuple[str, str, str]:
        messages = job.payload.get("messages") or []
        if not isinstance(messages, list) or not messages:
            raise ApiError("messages must be a non-empty array", 400, "invalid_request_error")
        tools = request_tools(job.payload)
        tools_digest = (
            _digest(json.dumps(tools, ensure_ascii=False, sort_keys=True)) if tools else ""
        )
        last_user = None
        has_tool_result = False
        for message in reversed(messages):
            if not isinstance(message, dict):
                continue
            role = str(message.get("role") or "")
            if role == "user":
                last_user = content_text(message.get("content")).strip()
                break
            if role == "tool":
                # After a tool call the agent sends results without a new user
                # turn; that is still a valid request.
                has_tool_result = True
                break
        if not last_user and not has_tool_result:
            raise ApiError("messages contain no user prompt", 400, "invalid_request_error")

        key = conversation_key(messages, str(job.payload.get("user") or ""))
        state = self._conversations.get(key) or {}
        reuse = bool(getattr(self._settings(), "api_reuse_chat", True))
        history = _conversation_messages(messages)
        sent_count = int(state.get("sent_count") or 0)
        if (
            reuse
            and state
            and state.get("session_id") == session.id
            and sent_count > 0
            and state.get("chat_url")
            and len(history) > sent_count
            and history_digest(history[:sent_count]) == state.get("digest")
        ):
            # Send only what the chat has not seen yet. Assistant messages are
            # skipped: the site already contains the answer it produced.
            fresh = [
                m
                for m in history[sent_count:]
                if str(m.get("role") or "") not in ("assistant",)
            ]
            prompt = render_messages(fresh).strip()
            if tools:
                if state.get("tools_digest") != tools_digest:
                    prompt = "[System]\n" + tool_protocol(tools) + "\n\n" + prompt
                else:
                    prompt = "[System]\n" + tool_reminder(tools) + "\n\n" + prompt
            if not prompt:
                prompt = last_user or ""
            if prompt:
                return prompt, "delta", str(state.get("chat_url") or "")

        prompt = render_messages(messages, tools)
        if not prompt:
            prompt = last_user or ""
        return prompt, "full", ""

    def _remember(self, job: ChatJob, session, chat_url: str) -> None:
        messages = job.payload.get("messages") or []
        key = conversation_key(messages, str(job.payload.get("user") or ""))
        tools = request_tools(job.payload)
        self._conversations[key] = {
            "session_id": session.id,
            "chat_url": chat_url,
            "sent_count": len(_conversation_messages(messages)),
            "digest": history_digest(messages),
            "tools_digest": (
                _digest(json.dumps(tools, ensure_ascii=False, sort_keys=True)) if tools else ""
            ),
            "at": time.time(),
        }
        while len(self._conversations) > 200:
            oldest = min(self._conversations, key=lambda k: self._conversations[k].get("at", 0))
            self._conversations.pop(oldest, None)

    def _start(self, job: ChatJob) -> None:
        messages = job.payload.get("messages") or []
        key = conversation_key(messages, str(job.payload.get("user") or ""))
        state = self._conversations.get(key) or {}
        session = self._choose_session(str(state.get("session_id") or ""))
        prompt, mode, chat_url = self._plan(job, session)
        max_tokens = job.payload.get("max_completion_tokens") or job.payload.get("max_tokens")
        try:
            max_tokens = int(max_tokens or 0)
        except (TypeError, ValueError):
            max_tokens = 0
        if max_tokens <= 0:
            max_tokens = int(getattr(self._settings(), "api_max_output_tokens", 8192) or 0)
        run = _Run(job, prompt, mode, session.id, chat_url, max_tokens)
        self._run = run
        try:
            self.window.activate_session(session.id)
        except Exception:
            pass
        self._open(run, fresh=(mode != "delta"))

    # ----------------------------------------------------------- navigation
    def _page(self, sid: str):
        try:
            view = self.window._ensure_runtime(sid)
        except Exception:
            return None
        return view.page() if view is not None else None

    def _open(self, run: _Run, fresh: bool) -> None:
        page = self._page(run.sid)
        if page is None:
            return self._fail(run, "Не удалось открыть сессию браузера.", 503)
        settings = self._settings()
        root_target = str(getattr(settings, "domain", "") or "https://chat.deepseek.com/")
        current = page.url().toString() if hasattr(page, "url") else ""
        base = current.split("#")[0].rstrip("/")

        # Reloading the page on every request was slow and threw away the
        # live quota hooks. A new chat now uses the site's own button, and a
        # follow-up simply stays where it is.
        need_nav = False
        if fresh:
            if "/a/chat/s/" in base:
                run.expect_url = root_target
                run.wait_nav = True
                self._click_new_chat(run, root_target)
        elif run.chat_url:
            # A stored root URL means the site had not updated the address bar
            # yet. Never navigate back to the home screen on a follow-up: that
            # would silently start a brand-new chat.
            target = run.chat_url.split("#")[0].rstrip("/")
            if (
                target
                and target != root_target.rstrip("/")
                and base != target
            ):
                need_nav = True

        if need_nav:
            run.expect_url = run.chat_url
            run.wait_nav = True
            page.setUrl(QUrl(run.chat_url))
        self._wait_composer(run, time.time() + 40)

    def _click_new_chat(self, run: _Run, target: str) -> None:
        """Start a new chat in-place so the page does not reload."""
        page = self._page(run.sid)
        view = self.window.views.get(run.sid)
        if page is None:
            return self._fail(run, "Сессия закрыта.", 503)

        def got(pos) -> None:
            if self._run is not run or not run.wait_nav or self._aborted(run):
                return
            if not isinstance(pos, dict) or view is None:
                return self._reload_root(run, target)
            zoom = 1.0
            try:
                zoom = max(0.5, min(2.5, float(view.zoomFactor() or 1.0)))
            except Exception:
                pass
            x = int(round(float(pos.get("x") or 0) * zoom))
            y = int(round(float(pos.get("y") or 0) * zoom))
            widget = view.focusProxy() or view
            point = QPoint(x, y)

            human_click(
                widget,
                point,
                done=lambda: QTimer.singleShot(
                    4000, lambda: self._nav_fallback(run, target)
                ),
                alive=lambda: self._run is run and not self._aborted(run),
            )

        page.runJavaScript(
            DRIVER_JS + API_DRIVER_JS + "; window.__bs.newChatRect ? window.__bs.newChatRect() : null",
            got,
        )

    def _reload_root(self, run: _Run, target: str) -> None:
        """Last resort: a single page load when no usable new-chat button."""
        page = self._page(run.sid)
        if page is None or not run.wait_nav:
            return
        run.expect_url = target
        page.setUrl(QUrl(target))
        QTimer.singleShot(8000, lambda: self._nav_fallback(run, target))

    def _nav_fallback(self, run: _Run, target: str) -> None:
        """Reload only if clicking "new chat" did not leave the old chat."""
        if self._run is not run or not run.wait_nav or self._aborted(run):
            return
        page = self._page(run.sid)
        if page is None:
            return
        current = page.url().toString() if hasattr(page, "url") else ""
        if "/a/chat/s/" in current:
            page.setUrl(QUrl(target))

    def _url_ready(self, run: _Run, href: str) -> bool:
        if not run.wait_nav:
            return True
        href = str(href or "")
        settings = self._settings()
        domain = str(getattr(settings, "domain", "") or "").rstrip("/")
        expect = run.expect_url.rstrip("/")
        if expect == domain:
            # A fresh chat lives on the home screen, not on /a/chat/s/<id>.
            return "/a/chat/s/" not in href
        return href.split("#")[0].startswith(expect)

    def _wait_composer(self, run: _Run, deadline: float) -> None:
        if self._run is not run or self._aborted(run):
            return
        page = self._page(run.sid)
        if page is None:
            return self._fail(run, "Сессия закрыта.", 503)

        def got(state) -> None:
            if self._run is not run or self._aborted(run):
                return
            if isinstance(state, dict):
                href = str(state.get("href") or "")
                if "/sign_in" in href or "/login" in href:
                    return self._fail(
                        run, "В выбранной сессии открыта страница входа. Войдите в аккаунт.", 503
                    )
                if state.get("ready") and self._url_ready(run, href):
                    navigated = run.wait_nav
                    run.wait_nav = False
                    # Let the freshly loaded page settle and "read" it before
                    # any interaction, like a person would.
                    delay = (
                        random.randint(900, 1800)
                        if navigated
                        else random.randint(350, 850)
                    )
                    QTimer.singleShot(delay, lambda: self._capture_baseline(run))
                    return
            if time.time() >= deadline:
                return self._composer_missing(run)
            QTimer.singleShot(500, lambda: self._wait_composer(run, deadline))

        page.runJavaScript(
            DRIVER_JS
            + API_DRIVER_JS
            + "; ({ready: !!(window.__bs && window.__bs.hasComposer()), href: location.href})",
            got,
        )

    def _composer_missing(self, run: _Run) -> None:
        page = self._page(run.sid)

        def got(url) -> None:
            text = str(url or "")
            if "/sign_in" in text or "/login" in text:
                self._fail(run, "В выбранной сессии открыта страница входа. Войдите в аккаунт.", 503)
            else:
                self._fail(run, "Не нашёл поле ввода в выбранной сессии.", 503)

        if page is None:
            return self._fail(run, "Сессия закрыта.", 503)
        page.runJavaScript("location.href", got)

    def _capture_baseline(self, run: _Run) -> None:
        if self._run is not run or self._aborted(run):
            return
        page = self._page(run.sid)
        if page is None:
            return self._fail(run, "Сессия закрыта.", 503)

        def got(state) -> None:
            if self._run is not run or self._aborted(run):
                return
            if isinstance(state, dict):
                text = str(state.get("text") or "")
                run.baseline_text = text
                run.baseline_len = len(text)
                run.baseline_tail = text[-160:]
                run.baseline_count = int(state.get("count") or 0)
            else:
                run.baseline_text = ""
                run.baseline_len = 0
                run.baseline_tail = ""
                run.baseline_count = 0

            def noted(scan) -> None:
                if self._run is not run or self._aborted(run):
                    return
                quota = (scan or {}).get("usageQuota") if isinstance(scan, dict) else None
                if isinstance(quota, dict):
                    run.baseline_msg = str(quota.get("messageId") or "")
                    try:
                        run.baseline_acc = int(quota.get("accumulated") or 0)
                    except (TypeError, ValueError):
                        run.baseline_acc = -1
                QTimer.singleShot(
                    random.randint(180, 480), lambda: self._inject(run)
                )

            page.runJavaScript(
                "window.__dsmScan ? window.__dsmScan() : null", noted
            )

        page.runJavaScript(
            DRIVER_JS
            + API_DRIVER_JS
            + "; window.__bs.markBaseline ? window.__bs.markBaseline() : null",
            got,
        )

    # --------------------------------------------------------------- sending
    def _inject(self, run: _Run) -> None:
        if self._run is not run or self._aborted(run):
            return
        page = self._page(run.sid)
        if page is None:
            return self._fail(run, "Сессия закрыта.", 503)

        def got(pos) -> None:
            if self._run is not run or self._aborted(run):
                return
            view = self.window.views.get(run.sid)
            if not isinstance(pos, dict) or view is None:
                return self._inject_fallback(run)
            zoom = 1.0
            try:
                zoom = max(0.5, min(2.5, float(view.zoomFactor() or 1.0)))
            except Exception:
                pass
            point = QPoint(
                int(round(float(pos.get("x") or 0) * zoom)),
                int(round(float(pos.get("y") or 0) * zoom)),
            )
            widget = view.focusProxy() or view

            def click_composer() -> None:
                if self._run is not run or self._aborted(run):
                    return

                def focus_done() -> None:
                    if self._run is run and not self._aborted(run):
                        QTimer.singleShot(
                            random.randint(160, 420),
                            lambda: self._clear_composer(run),
                        )

                human_click(
                    widget,
                    point,
                    done=focus_done,
                    alive=lambda: self._run is run and not self._aborted(run),
                )

            # A short pause before reaching for the input field.
            QTimer.singleShot(random.randint(90, 260), click_composer)

        page.runJavaScript(
            DRIVER_JS
            + API_DRIVER_JS
            + "; window.__bs.composerRect ? window.__bs.composerRect() : null",
            got,
        )

    def _inject_fallback(self, run: _Run) -> None:
        if self._run is not run or self._aborted(run):
            return
        page = self._page(run.sid)
        if page is None:
            return self._fail(run, "Сессия закрыта.", 503)

        def injected(ok) -> None:
            if self._aborted(run):
                return
            if not ok:
                return self._fail(run, "Не удалось вставить текст в поле ввода.", 503)
            QTimer.singleShot(random.randint(300, 700), lambda: self._enter(run, 0))

        page.runJavaScript(
            DRIVER_JS + API_DRIVER_JS + "; window.__bs.setText(" + _js(run.prompt) + ")",
            injected,
        )

    def _clear_composer(self, run: _Run) -> None:
        if self._run is not run or self._aborted(run):
            return
        page = self._page(run.sid)
        if page is None:
            return self._fail(run, "Сессия закрыта.", 503)

        def cleared(_ok) -> None:
            if self._aborted(run):
                return
            self._type_start(run)

        page.runJavaScript(
            DRIVER_JS
            + API_DRIVER_JS
            + "; window.__bs.clearComposer ? window.__bs.clearComposer() : false",
            cleared,
        )

    def _type_start(self, run: _Run) -> None:
        if self._run is not run or self._aborted(run):
            return
        chunks = typing_chunks(run.prompt)
        if not chunks:
            return self._enter(run, 0)
        QTimer.singleShot(
            random.randint(120, 300), lambda: self._type_chunk(run, chunks, 0)
        )

    def _type_chunk(self, run: _Run, chunks: list[str], index: int) -> None:
        if self._run is not run or self._aborted(run):
            return
        page = self._page(run.sid)
        if page is None:
            return self._fail(run, "Сессия закрыта.", 503)

        def inserted(ok) -> None:
            if self._run is not run or self._aborted(run):
                return
            if not ok:
                return self._fail(run, "Не удалось ввести текст в поле ввода.", 503)
            if index + 1 >= len(chunks):
                QTimer.singleShot(
                    random.randint(320, 760), lambda: self._enter(run, 0)
                )
                return
            QTimer.singleShot(
                typing_delay(index, chunks[index], len(chunks)),
                lambda: self._type_chunk(run, chunks, index + 1),
            )

        page.runJavaScript(
            DRIVER_JS
            + API_DRIVER_JS
            + "; window.__bs.insertChunk("
            + _js(chunks[index])
            + ")",
            inserted,
        )

    def _enter(self, run: _Run, attempt: int) -> None:
        if self._run is not run or self._aborted(run):
            return
        page = self._page(run.sid)
        if page is None:
            return self._fail(run, "Сессия закрыта.", 503)
        if attempt == 0:
            # A real key press on the focused page is trusted by the browser,
            # unlike a synthetic KeyboardEvent from JavaScript. The shared
            # helper adds a reaction pause and a non-zero key hold time.
            view = self.window.views.get(run.sid)
            widget = (view.focusProxy() or view) if view is not None else None
            if widget is not None:
                human_key(
                    widget,
                    Qt.Key.Key_Return,
                    alive=lambda: self._run is run and not self._aborted(run),
                )
            else:
                page.runJavaScript(
                    DRIVER_JS + API_DRIVER_JS + "; window.__bs.pressEnter()",
                    lambda _r: None,
                )
        else:
            page.runJavaScript(DRIVER_JS + API_DRIVER_JS + "; window.__bs.clickSend()", lambda _r: None)
        QTimer.singleShot(2600, lambda: self._verify_sent(run, attempt))

    def _verify_sent(self, run: _Run, attempt: int) -> None:
        if self._run is not run or self._aborted(run):
            return
        page = self._page(run.sid)
        if page is None:
            return self._fail(run, "Сессия закрыта.", 503)

        def got(state) -> None:
            if self._aborted(run):
                return
            composer = str((state or {}).get("composer") or "") if isinstance(state, dict) else ""
            if not composer.strip():
                return self._begin_poll(run)
            if attempt == 0:
                return self._enter(run, 1)
            self._fail(run, "Не удалось отправить сообщение: поле ввода не очистилось.", 503)

        page.runJavaScript(DRIVER_JS + API_DRIVER_JS + "; window.__bs.apiState()", got)

    @staticmethod
    def _point_from(pos, zoom: float) -> QPoint:
        cx = float(pos.get("x") or 0)
        cy = float(pos.get("y") or 0)
        w = float(pos.get("w") or 0)
        h = float(pos.get("h") or 0)
        tx = cx + random.uniform(-0.28, 0.28) * w
        ty = cy + random.uniform(-0.22, 0.22) * h
        return QPoint(int(round(tx * zoom)), int(round(ty * zoom)))

    def _human_click(self, run: _Run, widget, point: QPoint, done=None) -> None:
        """Delegate to the shared human pointer model (curved, randomised)."""
        human_click(
            widget,
            point,
            done=done,
            alive=lambda: self._run is run and not self._aborted(run),
        )

    def _click_continue(self, run: _Run) -> None:
        """Click the site's Continue button with a human-like mouse event."""
        if self._run is not run or self._aborted(run) or run.continue_pending:
            return
        page = self._page(run.sid)
        if page is None:
            return
        run.continue_pending = True

        def done() -> None:
            run.continue_pending = False

        def fallback() -> None:
            if self._run is not run or self._aborted(run):
                return
            page.runJavaScript(
                DRIVER_JS
                + API_DRIVER_JS
                + "; window.__bs.clickContinue ? window.__bs.clickContinue() : false",
                lambda _r: None,
            )
            QTimer.singleShot(1500, done)

        def got(pos) -> None:
            if self._run is not run or self._aborted(run):
                return
            view = self.window.views.get(run.sid)
            if not isinstance(pos, dict) or view is None:
                return fallback()
            zoom = 1.0
            try:
                zoom = max(0.5, min(2.5, float(view.zoomFactor() or 1.0)))
            except Exception:
                pass
            widget = view.focusProxy() or view

            def click() -> None:
                if self._run is not run or self._aborted(run):
                    return done()

                def confirmed(pos2) -> None:
                    if self._run is not run or self._aborted(run):
                        return done()
                    if not isinstance(pos2, dict):
                        # The button disappeared while we were reaching for
                        # it: do not click blindly somewhere else.
                        return done()
                    point = self._point_from(pos2, zoom)
                    run.last_continue = time.time()
                    run.stable_since = time.time()
                    run.last_sig = None
                    self._human_click(run, widget, point, done)

                page.runJavaScript(
                    DRIVER_JS
                    + API_DRIVER_JS
                    + "; window.__bs.continueRect ? window.__bs.continueRect(false) : null",
                    confirmed,
                )

            # A human reaction pause before moving to the button.
            QTimer.singleShot(random.randint(900, 2400), click)

        page.runJavaScript(
            DRIVER_JS
            + API_DRIVER_JS
            + "; window.__bs.continueRect ? window.__bs.continueRect(true) : null",
            got,
        )

    def _begin_poll(self, run: _Run) -> None:
        run.sent_at = time.time()
        run.deadline = run.sent_at + max(30, int(getattr(self._settings(), "api_timeout", 300)))
        run.last_sig = None
        run.stable_since = 0.0
        self._poll(run)

    # -------------------------------------------------------------- polling
    def _poll(self, run: _Run) -> None:
        if self._aborted(run):
            return
        page = self._page(run.sid)
        if page is None:
            return self._fail(run, "Сессия закрыта.", 503)
        page.runJavaScript(
            DRIVER_JS + API_DRIVER_JS + "; window.__bs ? window.__bs.apiState() : null",
            lambda state, r=run: self._on_state(r, state),
        )

    def _on_state(self, run: _Run, state) -> None:
        if self._aborted(run):
            return
        now = time.time()
        elapsed = now - run.sent_at
        if not isinstance(state, dict):
            if elapsed > 20:
                return self._fail(run, "Страница перестала отвечать.", 504)
            return self._later(run, 700)

        text = str(state.get("replyText") or "")
        rlen = len(text)
        rtail = text[-160:]
        stop = bool(state.get("stop"))
        url = str(state.get("url") or "")
        count = int(state.get("assistantCount") or 0)
        last_marked = bool(state.get("lastMarked"))

        if rlen <= 0:
            sig = (int(state.get("len") or 0), str(state.get("tail") or "")[-80:])
        else:
            sig = (rlen, rtail)
        if sig != run.last_sig:
            run.last_sig = sig
            run.stable_since = now
        quiet = (now - run.stable_since) if run.stable_since else 0.0

        # The previous answer must never be returned. A turn is fresh only
        # when the last assistant bubble is a new node, or its text differs
        # from the snapshot taken right before Enter was pressed.
        text_diff = rlen > 0 and (
            rlen != run.baseline_len or rtail != run.baseline_tail
        )
        changed = text_diff or count > run.baseline_count
        if last_marked and not text_diff:
            # Same bubble as before the prompt: the site is still thinking.
            changed = count > run.baseline_count
        ready = (
            changed
            and quiet >= 1.8
            and not stop
            and elapsed >= 2.0
            and now - run.last_continue >= 2.5
        )

        # DeepSeek pauses long answers and shows "Continue" / «Продолжить».
        # Click it instead of returning a truncated answer.
        if bool(state.get("continueVisible")):
            if run.continue_pending:
                return self._later(run, 700)
            if not run.stop_clicked and run.continues < 8:
                if quiet >= 0.8 and now - run.last_continue >= 1.5:
                    run.continues += 1
                    run.last_continue = now
                    timeout = max(30, int(getattr(self._settings(), "api_timeout", 300)))
                    run.deadline = max(
                        run.deadline, min(run.sent_at + timeout * 2, now + timeout)
                    )
                    self._click_continue(run)
                    run.last_sig = None
                    run.stable_since = now
                    return self._later(run, 1500)
                return self._later(run, 700)

        if run.max_tokens > 0 and rlen / 2.5 > run.max_tokens * 1.05 and stop:
            if not run.stop_clicked:
                run.stop_clicked = True
                page = self._page(run.sid)
                if page is not None:
                    page.runJavaScript(
                        DRIVER_JS + API_DRIVER_JS + "; window.__bs.clickStop()", lambda _r: None
                    )
            if quiet >= 1.0:
                ready = True

        if ready:
            return self._extract(run, url, timed_out=False)
        if now >= run.deadline:
            if text.strip():
                return self._extract(run, url, timed_out=True)
            return self._fail(run, "Ассистент не ответил за отведённое время.", 504)

        run.ticks += 1
        self._later(run, 700)

    def _later(self, run: _Run, ms: int) -> None:
        QTimer.singleShot(ms, lambda: self._poll(run))

    # ------------------------------------------------------------ extraction
    def _extract(self, run: _Run, url: str, timed_out: bool) -> None:
        page = self._page(run.sid)
        if page is None:
            return self._fail(run, "Сессия закрыта.", 503)

        def got(text) -> None:
            answer = str(text or "").strip()
            if not answer:
                return self._fail(run, "Не удалось прочитать ответ ассистента.", 503)
            self._collect(run, answer, url, timed_out, 0)

        def checked(pos) -> None:
            # The button can appear in the same instant the answer looked
            # stable. Never return while it is still on screen.
            if (
                isinstance(pos, dict)
                and not run.stop_clicked
                and run.continues < 8
            ):
                run.continues += 1
                run.last_continue = time.time()
                timeout = max(30, int(getattr(self._settings(), "api_timeout", 300)))
                run.deadline = max(
                    run.deadline, min(run.sent_at + timeout * 2, time.time() + timeout)
                )
                self._click_continue(run)
                run.last_sig = None
                run.stable_since = time.time()
                return self._later(run, 1500)
            page.runJavaScript(
                DRIVER_JS
                + API_DRIVER_JS
                + "; window.__bs.turnText ? window.__bs.turnText() : window.__bs.replyText()",
                got,
            )

        page.runJavaScript(
            DRIVER_JS
            + API_DRIVER_JS
            + "; window.__bs.continueRect ? window.__bs.continueRect(false) : null",
            checked,
        )

    def _collect(self, run: _Run, answer: str, url: str, timed_out: bool, attempt: int) -> None:
        """Wait for the site to write this turn's quota, then answer."""
        if self._aborted(run):
            return
        page = self._page(run.sid)
        if page is None:
            return self._fail(run, "Сессия закрыта.", 503)

        def scanned(scan) -> None:
            scan = scan if isinstance(scan, dict) else {}
            quota = scan.get("usageQuota")
            quota = quota if isinstance(quota, dict) else None
            fresh = False
            if quota:
                msg = str(quota.get("messageId") or "")
                try:
                    acc = int(quota.get("accumulated") or 0)
                except (TypeError, ValueError):
                    acc = 0
                if run.baseline_acc >= 0 and acc > run.baseline_acc:
                    fresh = True
                elif run.baseline_msg and msg and msg != run.baseline_msg:
                    fresh = True
                elif run.baseline_acc < 0 and not run.baseline_msg and msg:
                    fresh = True
            if fresh or attempt >= 9:
                used_chat = str(scan.get("url") or "")
                exact = int(scan.get("exactTokens") or 0)
                chat_key = str(scan.get("chat") or "")
                try:
                    ctx_window = int(scan.get("ctxWindow") or 0)
                except (TypeError, ValueError):
                    ctx_window = 0
                self._succeed(
                    run,
                    answer,
                    quota,
                    exact,
                    url or used_chat,
                    timed_out,
                    chat_key=chat_key,
                    ctx_window=ctx_window,
                )
                return
            QTimer.singleShot(
                650, lambda: self._collect(run, answer, url, timed_out, attempt + 1)
            )

        page.runJavaScript("window.__dsmScan ? window.__dsmScan(true) : null", scanned)

    def _succeed(
        self,
        run: _Run,
        text: str,
        quota,
        exact: int,
        chat_url: str,
        timed_out: bool,
        chat_key: str = "",
        ctx_window: int = 0,
    ) -> None:
        job = run.job
        session = self.window.store.get(run.sid)
        if session is not None:
            self._remember(job, session, chat_url or "")
            try:
                session.measure_context(
                    0,
                    0,
                    chat_key,
                    None,
                    exact_tokens=int(exact or 0),
                    quota=quota if isinstance(quota, dict) else None,
                    context_window=int(ctx_window or 0),
                )
                self.window._schedule_save()
                self.window.refresh_cards()
                self.window._sync_header()
            except Exception:
                pass
        prompt_tokens = int(round(len(run.prompt) / 2.5))
        completion_tokens = int(round(len(text) / 2.5))
        if isinstance(quota, dict):
            try:
                prompt_tokens = int(quota.get("cacheHit") or 0) + int(quota.get("cacheMiss") or 0)
                completion_tokens = int(quota.get("output") or 0)
            except (TypeError, ValueError):
                pass
        tools = request_tools(job.payload)
        calls, visible = parse_tool_calls(text, tools)
        text = visible
        finish_reason = "length" if (timed_out or run.stop_clicked) else "stop"
        if calls:
            finish_reason = "tool_calls"
        job.result = {
            "text": text,
            "tool_calls": calls,
            "prompt_tokens": max(0, prompt_tokens),
            "completion_tokens": max(0, completion_tokens),
            "total_tokens": max(0, prompt_tokens) + max(0, completion_tokens),
            "session_id": run.sid,
            "session_name": session.name if session is not None else run.sid,
            "quota": quota if isinstance(quota, dict) else None,
            "exact_context": exact,
            "finish_reason": finish_reason,
        }
        job.event.set()
        self._run = None
        QTimer.singleShot(0, self._pump)

    def _fail(self, run: _Run, message: str, status: int) -> None:
        job = run.job
        job.error = ApiError(message, status, "upstream_error")
        job.event.set()
        self._run = None
        QTimer.singleShot(0, self._pump)

    def _aborted(self, run: _Run) -> bool:
        if run.job.aborted:
            job = run.job
            job.error = ApiError("Запрос отменён клиентом.", 499, "cancelled")
            job.event.set()
            self._run = None
            QTimer.singleShot(0, self._pump)
            return True
        return False
