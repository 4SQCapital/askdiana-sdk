"""The AI step, with the developer's own key: Anthropic, OpenAI, or any OpenAI-compatible service."""

import base64
import json
import re
from typing import Callable, Iterator, List, Optional

import requests

ANTHROPIC_MODEL = "claude-sonnet-5-5"
OPENAI_MODEL = "gpt-5"
OPENAI_URL = "https://api.openai.com/v1"
MAX_OUTPUT_TOKENS = 16000
_TIMEOUT = 600

ALLOWED_IMPORTS = ("react", "askdiana-ui")


class AIError(Exception):
    """The AI step failed; the message says why."""


class TemporaryError(AIError):
    """Worth one more try: no connection, a busy service, or an answer without the code."""


class LimitReached(AIError):
    """The AI account's rate limit or quota is used up, so the remaining screens are skipped."""


class AI:
    label = ""
    # Set to follow the answer as it arrives (called with the characters so far).
    on_text: Optional[Callable[[int], None]] = None
    tokens_in = tokens_out = 0  # totals reported by the service

    def write(self, instructions: str, text: str, image: Optional[bytes]) -> str:
        raise NotImplementedError

    def _count_tokens(self, usage: Optional[dict], in_key: Optional[str], out_key: Optional[str]) -> None:
        if usage:
            self.tokens_in += usage.get(in_key) or 0
            self.tokens_out += usage.get(out_key) or 0


class AnthropicAI(AI):
    def __init__(self, key: str, model: Optional[str] = None):
        self.key, self.model = key, model or ANTHROPIC_MODEL
        self.label = f"your Anthropic key ({self.model})"

    def write(self, instructions: str, text: str, image: Optional[bytes]) -> str:
        content: List[dict] = []
        if image:
            content.append({"type": "image", "source": {
                "type": "base64", "media_type": "image/png", "data": base64.b64encode(image).decode()}})
        content.append({"type": "text", "text": text})
        stream = self.on_text is not None
        try:
            r = requests.post(
                "https://api.anthropic.com/v1/messages",
                headers={"x-api-key": self.key, "anthropic-version": "2023-06-01"},
                json={"model": self.model, "max_tokens": MAX_OUTPUT_TOKENS, "system": instructions,
                      "messages": [{"role": "user", "content": content}], **({"stream": True} if stream else {})},
                timeout=_TIMEOUT,
                stream=stream,
            )
            if stream and r.status_code == 200:
                return self._follow(r)
        except requests.RequestException as e:
            raise TemporaryError(f"could not reach Anthropic: {e}") from e
        data = _json(r)
        if r.status_code != 200:
            _raise("Anthropic", r, data)
        _check_complete(data.get("stop_reason"))
        self._count_tokens(data.get("usage"), "input_tokens", "output_tokens")
        return "".join(part.get("text", "") for part in data.get("content") or [] if part.get("type") == "text")

    def _follow(self, r: requests.Response) -> str:
        parts: List[str] = []
        size = 0
        for event in _events(r):
            kind = event.get("type")
            if kind == "content_block_delta":
                piece = (event.get("delta") or {}).get("text") or ""
                parts.append(piece)
                size += len(piece)
                self.on_text(size)
            elif kind == "message_start":
                self._count_tokens((event.get("message") or {}).get("usage"), "input_tokens", None)
            elif kind == "message_delta":
                _check_complete((event.get("delta") or {}).get("stop_reason"))
                self._count_tokens(event.get("usage"), None, "output_tokens")
            elif kind == "error":
                message = (event.get("error") or {}).get("message") or "the answer was cut off"
                raise TemporaryError(f"Anthropic: {message}")
        return "".join(parts)


class OpenAIAI(AI):
    """OpenAI, or any service with the same chat completions API (base_url), e.g. Ollama or OpenRouter."""

    def __init__(self, key: str, model: Optional[str] = None, base_url: Optional[str] = None):
        self.key, self.model = key, model or OPENAI_MODEL
        self.url = (base_url or OPENAI_URL).rstrip("/") + "/chat/completions"
        self.name = "OpenAI" if not base_url else base_url
        self.label = f"your OpenAI key ({self.model})" if not base_url else f"{base_url} ({self.model})"

    def write(self, instructions: str, text: str, image: Optional[bytes]) -> str:
        content: List[dict] = [{"type": "text", "text": text}]
        if image:
            content.append({"type": "image_url", "image_url": {
                "url": "data:image/png;base64," + base64.b64encode(image).decode()}})
        stream = self.on_text is not None
        extra = {"stream": True} if stream else {}
        if stream and self.name == "OpenAI":  # other services may reject the option
            extra["stream_options"] = {"include_usage": True}
        try:
            r = requests.post(
                self.url,
                headers={"Authorization": f"Bearer {self.key}"},
                json={"model": self.model, "max_completion_tokens": MAX_OUTPUT_TOKENS,
                      "messages": [{"role": "system", "content": instructions},
                                   {"role": "user", "content": content}], **extra},
                timeout=_TIMEOUT,
                stream=stream,
            )
            if stream and r.status_code == 200:
                return self._follow(r)
        except requests.RequestException as e:
            raise TemporaryError(f"could not reach {self.name}: {e}") from e
        data = _json(r)
        if r.status_code != 200:
            _raise(self.name, r, data)
        self._count_tokens(data.get("usage"), "prompt_tokens", "completion_tokens")
        choices = data.get("choices") or [{}]
        _check_complete(choices[0].get("finish_reason"))
        return (choices[0].get("message") or {}).get("content") or ""

    def _follow(self, r: requests.Response) -> str:
        parts: List[str] = []
        size = 0
        for event in _events(r):
            if event.get("error"):
                raise TemporaryError(f"{self.name}: the answer was cut off")
            self._count_tokens(event.get("usage"), "prompt_tokens", "completion_tokens")
            for choice in event.get("choices") or []:
                _check_complete(choice.get("finish_reason"))
                piece = (choice.get("delta") or {}).get("content") or ""
                parts.append(piece)
                size += len(piece)
                self.on_text(size)
        return "".join(parts)


def own_ai(key: Optional[str], provider: Optional[str], model: Optional[str],
           env_anthropic: Optional[str], env_openai: Optional[str], base_url: Optional[str] = None) -> AI:
    """The developer's own key: --ai-key (provider from --ai-provider or the key's prefix), else the env keys.

    base_url (--ai-url) means an OpenAI-compatible service; a local one like Ollama needs no key.
    """
    if base_url:
        return OpenAIAI(key or env_openai or "none", model, base_url)
    if key:
        provider = provider or ("anthropic" if key.startswith("sk-ant-") else "openai")
        return AnthropicAI(key, model) if provider == "anthropic" else OpenAIAI(key, model)
    if provider in (None, "anthropic") and env_anthropic:
        return AnthropicAI(env_anthropic, model)
    if provider in (None, "openai") and env_openai:
        return OpenAIAI(env_openai, model)
    raise AIError("an AI key is needed: put ANTHROPIC_API_KEY or OPENAI_API_KEY in .env, or pass --ai-key "
                  "(or --ai-url for an OpenAI-compatible service)")


# -- checking the answer -------------------------------------------------------

_FENCE = re.compile(r"```(?:tsx|typescript|ts|jsx)?[ \t]*\n(.*?)```", re.S)
_IMPORT = re.compile(r"^\s*import\s+(?:[^'\"]*?\s+from\s+)?['\"]([^'\"]+)['\"]", re.M)


def extract_code(answer: str) -> str:
    """The code from the AI's answer: the first fenced block, or the whole answer if it has none."""
    blocks = _FENCE.findall(answer or "")
    code = max(blocks, key=len) if blocks else (answer or "")
    code = code.strip()
    if "export default" not in code:
        raise TemporaryError("the AI's answer has no component (no export default)")
    return code + "\n"


def bad_imports(code: str) -> List[str]:
    """Imports the extension can't build with: only react, askdiana-ui and ./assets files are allowed."""
    return [m for m in _IMPORT.findall(code)
            if m not in ALLOWED_IMPORTS and not m.startswith("react/") and not m.startswith("./assets/")]


def _check_complete(stop_reason: Optional[str]) -> None:
    """A screen cut off at the length limit can still look like a component, so it's refused here."""
    if stop_reason in ("max_tokens", "length"):
        raise TemporaryError("the AI's answer was cut off before the end of the file")


def _raise(name: str, r: requests.Response, data: dict) -> None:
    message = (data.get("error") or {}).get("message") if isinstance(data.get("error"), dict) else data.get("error")
    message = f"{name} {r.status_code}: {message or r.text[:200]}"
    if r.status_code == 429:
        raise LimitReached(message)
    if r.status_code == 401:
        raise AIError(message + " (check your AI key)")
    raise (TemporaryError if r.status_code >= 500 else AIError)(message)


def _events(r: requests.Response) -> Iterator[dict]:
    """The JSON of each "data:" line of a streamed answer."""
    for line in r.iter_lines():
        line = line.decode("utf-8", "replace")
        if not line.startswith("data:"):
            continue
        try:
            event = json.loads(line[5:])
        except ValueError:
            continue  # "[DONE]"
        if isinstance(event, dict):
            yield event


def _json(r: requests.Response) -> dict:
    try:
        data = r.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}
