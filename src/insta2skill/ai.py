"""AI backends: the `claude` CLI (default), the Anthropic Messages API, or any OpenAI-compatible API.

ask() returns text; ask_json() returns a dict that matches a JSON schema. Images (video
frames) are passed as file paths: the CLI reads them itself, the APIs get them inline.
"""

import base64
import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from .config import USER_AGENT


class AIError(RuntimeError):
    pass


class UsageLimit(AIError):
    """The subscription or API quota is used up; the job should wait, not count as a failure."""


LIMIT_RE = re.compile(r"hit your .*limit|usage limit|rate[ _]limit|overloaded|quota", re.I)


@dataclass
class AI:
    backend: str = "claude"  # claude | anthropic | openai
    model: str | None = None
    timeout: int = 1800
    usage: dict = field(default_factory=lambda: {"calls": 0, "cost_usd": 0.0})

    def check(self) -> str | None:
        if self.backend == "claude":
            return None if shutil.which("claude") else "`claude` CLI not found on PATH"
        if self.backend == "anthropic":
            return None if os.environ.get("ANTHROPIC_API_KEY") else "ANTHROPIC_API_KEY is not set"
        if self.backend == "openai":
            return None if os.environ.get("OPENAI_API_KEY") else "OPENAI_API_KEY is not set"
        return f"unknown AI backend {self.backend!r}"

    def ask(self, prompt: str, images: list[Path] = (), system: str = "") -> str:
        return self._call(prompt, images, system, schema=None)

    def ask_json(self, prompt: str, schema: dict, images: list[Path] = (), system: str = "") -> dict:
        out = self._call(prompt, images, system, schema=schema)
        return out if isinstance(out, dict) else parse_json(out)

    # ---------- backends ----------

    def _call(self, prompt, images, system, schema):
        self.usage["calls"] += 1
        if self.backend == "claude":
            return self._claude(prompt, images, system, schema)
        if self.backend == "anthropic":
            return self._anthropic(prompt, images, system, schema)
        if self.backend == "openai":
            return self._openai(prompt, images, system, schema)
        raise AIError(f"unknown backend {self.backend}")

    def _claude(self, prompt, images, system, schema):
        # A plain `claude -p` loads the user's whole setup (CLAUDE.md, skills, MCP tool definitions):
        # hundreds of thousands of tokens per call. Replace the system prompt and load nothing else.
        cmd = ["claude", "-p", "--output-format", "json", "--no-session-persistence",
               "--system-prompt", system or "You are a careful analyst. Follow the instructions exactly.",
               "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
               "--disable-slash-commands", "--setting-sources", ""]
        if self.model:
            cmd += ["--model", self.model]
        if schema:
            cmd += ["--json-schema", json.dumps(schema)]
        if images:
            dirs = sorted({str(Path(p).resolve().parent) for p in images})
            cmd += ["--tools", "Read", "--allowedTools", "Read", "--add-dir", *dirs]
            prompt += "\n\nLook at each of these frames with the Read tool before answering:\n" + "\n".join(
                str(Path(p).resolve()) for p in images)
        else:
            cmd += ["--tools", ""]
        try:
            p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=self.timeout)
        except subprocess.TimeoutExpired as e:
            raise AIError(f"claude timed out after {self.timeout}s") from e
        try:
            out = json.loads(p.stdout)
        except json.JSONDecodeError as e:
            raise AIError(f"claude failed (exit {p.returncode}): {(p.stderr or p.stdout)[-600:]}") from e
        self.usage["cost_usd"] += out.get("total_cost_usd") or 0
        if out.get("is_error"):
            msg = str(out.get("result"))[:600]
            raise (UsageLimit if LIMIT_RE.search(msg) else AIError)(f"claude error: {msg}")
        if schema and isinstance(out.get("structured_output"), dict):
            return out["structured_output"]
        return out.get("result") or ""

    def _anthropic(self, prompt, images, system, schema):
        base = os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com").rstrip("/")
        key = os.environ["ANTHROPIC_API_KEY"]
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
        if urllib.parse.urlparse(base).hostname != "api.anthropic.com":
            headers["Authorization"] = f"Bearer {key}"
        content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                 "data": b64(p)}} for p in images]
        content.append({"type": "text", "text": prompt + json_instruction(schema)})
        body = {"model": self.model or "claude-sonnet-5-5", "max_tokens": 32000,
                "messages": [{"role": "user", "content": content}]}
        if system:
            body["system"] = system
        out = post(f"{base}/v1/messages", body, headers, self.timeout)
        return "".join(b.get("text", "") for b in out.get("content", []) if b.get("type") == "text")

    def _openai(self, prompt, images, system, schema):
        base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        headers = {"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}", "content-type": "application/json"}
        content = [{"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64(p)}"}} for p in images]
        content.append({"type": "text", "text": prompt + json_instruction(schema)})
        messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": content}]
        body = {"model": self.model or os.environ.get("OPENAI_MODEL", "gpt-5"), "messages": messages}
        if schema:
            body["response_format"] = {"type": "json_object"}
        out = post(f"{base}/chat/completions", body, headers, self.timeout)
        return out["choices"][0]["message"]["content"] or ""


def b64(path) -> str:
    return base64.b64encode(Path(path).read_bytes()).decode()


def json_instruction(schema) -> str:
    if not schema:
        return ""
    return ("\n\nReply with one JSON object only, no prose and no code fences, matching this JSON schema:\n"
            + json.dumps(schema))


def post(url, body, headers, timeout) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={**headers, "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        if e.code in (429, 529):
            raise UsageLimit(f"HTTP {e.code} from {urllib.parse.urlparse(url).hostname}") from e
        raise AIError(f"HTTP {e.code} from {urllib.parse.urlparse(url).hostname}: {e.read()[:500]!r}") from e
    except (urllib.error.URLError, TimeoutError) as e:
        raise AIError(f"{type(e).__name__}: {e}") from e


def parse_json(text: str) -> dict:
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise AIError(f"no JSON object in reply: {text[:300]}")
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError as e:
        raise AIError(f"bad JSON in reply: {e}") from e
