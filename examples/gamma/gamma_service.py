"""
Gamma Service — Gamma.app Presentation Generator for Ask DIANA

Integrates with the Gamma.app public API to generate presentations,
documents, webpages, and social posts directly from chat.
"""

import json
import logging
import os
import re
import time
from typing import Optional

import requests
from flask import jsonify, request

from askdiana import AskDianaClient, ChatService

logger = logging.getLogger(__name__)

GAMMA_API_BASE = "https://public-api.gamma.app/v1.0"
POLL_INTERVAL = 5
MAX_POLL_ATTEMPTS = 24  # 24 x 5 s = 2 minutes

CONFIG_KEYS = (
    "api_key",
    "format",
    "num_cards",
    "export_format",
    "tone",
    "language",
    "template_mode",
    "template_id",
    "content_amount",
    "logo_url",
    "brand_name",
)
DEFAULT_OPTIONS = {
    "format": "presentation",
    "num_cards": 8,
    "export_format": "pdf",
    "tone": "professional",
    "language": "en",
    "template_mode": "none",
    "template_id": "",
    "content_amount": "medium",
    "logo_url": "",
    "brand_name": "",
}

FORMAT_LABELS = {
    "presentation": "Presentation",
    "document": "Document",
    "webpage": "Webpage",
    "social": "Social Post",
}
_ALLOWED_OPTIONS = {
    "format": (set(FORMAT_LABELS), "presentation"),
    "export_format": ({"pdf", "pptx", "png"}, "pdf"),
    "language": ({"en", "ar", "fr", "es", "de", "zh", "ja", "ko"}, "en"),
    "content_amount": ({"brief", "medium", "detailed"}, "medium"),
    "template_mode": ({"none", "manual", "auto_select"}, "none"),
}
_MAX_CARDS = 25
_EMBED_ID_RE = re.compile(r"gamma\.app/(?:docs|embed)/([^/?#]+)")


def api_key_for(client: Optional[AskDianaClient], install_id: str) -> Optional[str]:
    """The install's Gamma API key, falling back to GAMMA_API_KEY."""
    if client and install_id:
        try:
            api_key = (client.get_config(install_id) or {}).get("api_key")
        except (requests.RequestException, RuntimeError):
            api_key = None
        if api_key:
            return api_key
    return os.environ.get("GAMMA_API_KEY")


def _alert_block(message: str) -> dict:
    return {"type": "alert", "variant": "error", "content": message}


def _rich(blocks: list) -> str:
    return json.dumps({"type": "rich_response", "blocks": blocks})


def _error(message: str) -> str:
    return _rich([_alert_block(message)])


def _safe_int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _normalize_options(raw: dict, defaults: dict) -> dict:
    """Merge *raw* over *defaults* and replace anything invalid with a safe value."""

    def pick(key: str, fallback: str) -> str:
        return raw.get(key) or defaults.get(key) or fallback

    opts = {
        "format": pick("format", "presentation").lower(),
        "num_cards": _safe_int(pick("num_cards", 8), 8),
        "export_format": pick("export_format", "pdf").lower(),
        "tone": raw.get("tone") if raw.get("tone") is not None else defaults.get("tone", "professional"),
        "language": pick("language", "en").lower(),
        "template_mode": pick("template_mode", "none").lower(),
        "template_id": pick("template_id", "").strip(),
        "content_amount": pick("content_amount", "medium").lower(),
        "logo_url": pick("logo_url", "").strip(),
        "brand_name": pick("brand_name", "").strip(),
    }
    for key, (allowed, fallback) in _ALLOWED_OPTIONS.items():
        if opts[key] not in allowed:
            opts[key] = fallback
    opts["num_cards"] = min(max(opts["num_cards"], 1), _MAX_CARDS)
    return opts


def _fetch_templates(headers: dict) -> list:
    """Try the known template endpoints and return the first non-empty list."""
    for path in ("/templates", "/design-templates", "/user/templates"):
        try:
            resp = requests.get(f"{GAMMA_API_BASE}{path}", headers=headers, timeout=15)
            body = resp.json() if resp.status_code in (200, 201) else {}
        except (requests.RequestException, ValueError) as e:
            logger.debug("Template fetch failed at %s: %s", path, e)
            continue
        if not isinstance(body, dict):
            continue
        results = []
        for item in body.get("templates") or body.get("items") or body.get("data") or []:
            template_id = str(item.get("id") or item.get("templateId") or "").strip()
            if template_id:
                name = str(item.get("name") or item.get("title") or template_id).strip()
                results.append({"id": template_id, "name": name})
        if results:
            return results
    return []


def _resolve_template(headers: dict, options: dict) -> dict:
    """A manual template id wins; otherwise auto_select picks by name, then the first available."""
    manual_id = options.get("template_id", "")
    if manual_id:
        return {"id": manual_id, "name": options.get("template_name") or manual_id, "source": "manual"}
    if options.get("template_mode", "none") != "auto_select":
        return {}

    templates = _fetch_templates(headers)
    if not templates:
        return {}

    preferred_name = options.get("template_name", "").lower()
    match = next((t for t in templates if preferred_name and preferred_name in t["name"].lower()), templates[0])
    return {"id": match["id"], "name": match["name"], "source": "auto_select"}


def _build_input_text(base_text: str, options: dict) -> str:
    """Append branding instructions only when they are set."""
    additions = []
    if options.get("brand_name"):
        additions.append(f"Use brand name '{options['brand_name']}' in the output.")
    if options.get("logo_url"):
        additions.append(f"If supported, apply this logo: {options['logo_url']}")
    return "\n\n".join([base_text, "\n".join(additions)]) if additions else base_text


def _build_generation_payload(input_text: str, options: dict, template: dict) -> dict:
    payload = {
        "inputText": input_text,
        "textMode": "generate",
        "format": options["format"],
        "numCards": options["num_cards"],
        "exportAs": options["export_format"],
        "textOptions": {
            "amount": options["content_amount"],
            "language": options["language"],
        },
        "imageOptions": {"source": "aiGenerated"},
    }
    if options.get("tone"):
        payload["textOptions"]["tone"] = options["tone"]
    if template.get("id"):
        payload["themeId"] = template["id"]
    return payload


def _build_success_response(data: dict, fmt: str, export_format: str, context: Optional[dict] = None) -> str:
    gamma_url = data.get("gammaUrl", "") or data.get("url", "")
    export_url = data.get("exportUrl", "") or data.get("downloadUrl", "")
    thumbnail_url = data.get("thumbnailUrl", "") or data.get("imageUrl", "")
    format_label = FORMAT_LABELS.get(fmt, "Presentation")
    display_title = data.get("title", "") or f"Gamma {format_label}"

    # gamma.app/docs/<id> -> gamma.app/embed/<id>
    match = _EMBED_ID_RE.search(gamma_url) if gamma_url else None
    embed_url = f"https://gamma.app/embed/{match.group(1)}" if match else ""

    blocks = []
    if embed_url:
        blocks.append({
            "type": "embed",
            "url": embed_url,
            "title": display_title,
            "description": f"Your {format_label} is ready",
            "aspect_ratio": "16:9",
            "allow_fullscreen": True,
        })
    elif thumbnail_url:
        blocks.append({
            "type": "image",
            "url": thumbnail_url,
            "alt": display_title,
            "caption": display_title,
            "width": "full",
        })
    else:
        card_body = f"Your {format_label} is ready."
        if context and context.get("template_name"):
            card_body += f" Theme: **{context['template_name']}**"
        blocks.append({
            "type": "card",
            "title": display_title,
            "body": card_body,
            "icon": "🎨",
            "url": gamma_url or None,
        })

    buttons = []
    if gamma_url:
        buttons.append({"label": "Open in Gamma", "url": gamma_url, "style": "primary"})
    if export_url:
        buttons.append({"label": f"Download {export_format.upper()}", "url": export_url, "style": "outline"})
    if buttons:
        blocks.append({"type": "buttons", "items": buttons})

    return _rich(blocks)


def _run_generation(headers: dict, payload: dict, options: dict, response_context: dict) -> str:
    resp = requests.post(f"{GAMMA_API_BASE}/generations", headers=headers, json=payload, timeout=30)
    if resp.status_code not in (200, 201):
        logger.error("Gamma API error %d: %s", resp.status_code, resp.text)
        return _error(f"Gamma API error ({resp.status_code}): {resp.text[:200]}")

    gen_data = resp.json()
    generation_id = gen_data.get("id") or gen_data.get("generationId")
    if not generation_id:
        return _error("Gamma API returned no generation ID. Please try again.")

    for attempt in range(MAX_POLL_ATTEMPTS):
        time.sleep(POLL_INTERVAL)
        try:
            poll_resp = requests.get(f"{GAMMA_API_BASE}/generations/{generation_id}", headers=headers, timeout=15)
            if poll_resp.status_code not in (200, 201):
                logger.warning("Gamma poll %d: status=%d", attempt, poll_resp.status_code)
                continue
            data = poll_resp.json()
        except (requests.RequestException, ValueError) as e:
            logger.warning("Gamma poll error attempt %d: %s", attempt, e)
            continue

        status = data.get("status", "").lower()
        if status == "completed":
            logger.info("Gamma generation complete: id=%s", generation_id)
            return _build_success_response(data, options["format"], options["export_format"], response_context)
        if status == "failed":
            return _error(f"Gamma generation failed: {data.get('error', 'Unknown error')}")

    return _error("Generation timed out after 2 minutes. Please check your Gamma.app dashboard.")


def _generate(api_key: str, input_text: str, options: dict, log_label: str, install_id: str) -> str:
    """Generate with Gamma and return a rich_response JSON string (an error alert on failure)."""
    headers = {"X-API-KEY": api_key, "Content-Type": "application/json"}
    template = _resolve_template(headers, options)
    payload = _build_generation_payload(_build_input_text(input_text, options), options, template)
    response_context = {"template_id": template.get("id", ""), "template_name": template.get("name", "")}

    logger.info(
        "Gamma %s: install=%s format=%s cards=%d template_mode=%s template=%s",
        log_label,
        install_id,
        options["format"],
        options["num_cards"],
        options["template_mode"],
        template.get("id", ""),
    )
    try:
        return _run_generation(headers, payload, options, response_context)
    except requests.Timeout:
        return _error("Gamma API request timed out. Please try again.")
    except Exception as e:
        logger.exception("Gamma %s error for install %s", log_label, install_id)
        return _error(f"Failed to generate: {e}")


class GammaChatService(ChatService):
    """Gamma — presentation generator powered by Gamma.app."""

    def respond(self, install_id, message, history=None, chat_id=None, **kwargs):
        """Generate a Gamma presentation from the user's message."""
        api_key = self.get_api_key(install_id) or os.environ.get("GAMMA_API_KEY")
        if not api_key:
            return _error(
                "No Gamma API key configured. Please add your Gamma.app API key "
                "in the extension settings (Account Settings > API Keys on gamma.app). "
                "Requires a Pro, Ultra, Teams, or Business plan."
            )

        defaults = {key: self.get_config(install_id, key, value) for key, value in DEFAULT_OPTIONS.items()}
        options = _normalize_options({}, defaults)
        return _generate(api_key, message, options, "generate", install_id)

    def on_install(self, install_id, data):
        config = data.get("config", {})
        for key in CONFIG_KEYS:
            if config.get(key):
                self.set_config(install_id, key, config[key])
        logger.info("Gamma extension installed: %s", install_id)

    def on_uninstall(self, install_id, data):
        logger.info("Gamma extension uninstalled: %s", install_id)


class GammaInvokeService:
    """Handles POST /api/invoke — post-conversation workflow invocations.

    The platform sends the full conversation context and user-selected
    parameters.  Gamma generates a presentation from the AI's last response.
    """

    def __init__(self, ext_app):
        self._app = ext_app
        self._register_route()

    def _register_route(self):
        @self._app.flask.route("/api/invoke", methods=["POST"])
        def _invoke():
            self._app.verify_request()
            return self._handle_invoke(request.get_json() or {})

    def _handle_invoke(self, body: dict):
        install_id = body.get("install_id", "")
        client = self._app.client

        api_key = api_key_for(client, install_id)
        if not api_key:
            return self._reply(_alert_block("No Gamma API key configured. Please add your key in extension settings."))

        defaults = dict(DEFAULT_OPTIONS)
        if client:
            try:
                defaults.update(client.get_config(install_id) or {})
            except (requests.RequestException, RuntimeError):
                logger.warning("Gamma invoke: could not read config for install %s", install_id)
        options = _normalize_options(body.get("parameters", {}), defaults)

        input_text = self._build_input_text(
            body.get("title", ""), body.get("last_response", ""), body.get("conversation", [])
        )
        # Store a dict, not the JSON string, so the result round-trips through the platform's DB cleanly.
        result = json.loads(_generate(api_key, input_text, options, "invoke", install_id))
        return jsonify({"result_type": "rich_response", "data": result}), 200

    @staticmethod
    def _reply(*blocks: dict):
        return jsonify({"result_type": "rich_response", "data": {"type": "rich_response", "blocks": list(blocks)}}), 200

    @staticmethod
    def _build_input_text(title: str, last_response: str, conversation: list) -> str:
        """The prompt for Gamma: the title, then the AI's last response or the last few messages."""
        parts = [f"Title: {title}"] if title else []
        if last_response:
            parts.append(last_response)
        elif conversation:
            parts.extend(f"[{msg.get('role', 'user')}] {msg.get('content', '')}" for msg in conversation[-4:])
        return "\n\n".join(parts) if parts else "Generate a presentation"
