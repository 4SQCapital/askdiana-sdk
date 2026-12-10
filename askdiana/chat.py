"""
Base class for building AI chat extensions.

Chat extensions add custom AI models (Gemini, OpenAI, local LLMs, etc.)
as chat modes in Ask DIANA.  ``ChatService`` provides a single abstract
method ``respond()`` that receives the user's message and conversation
history, and returns the AI response text.

Usage::

    import google.generativeai as genai

    from askdiana import ChatService, ExtensionApp

    class GeminiChatService(ChatService):
        def respond(self, install_id, message, history=None, **kwargs):
            genai.configure(api_key=self.get_api_key(install_id))
            model = genai.GenerativeModel("gemini-2.0-flash")
            return model.generate_content(message).text

    app = ExtensionApp(__name__, auto_discover=False)
    GeminiChatService(app.client).register_routes(app)
"""

import logging
import uuid
from typing import TYPE_CHECKING, Any, Dict, List, Optional

import requests
from flask import jsonify, request

from .client import AskDianaClient
from .routes import bind_request_client, signature_required

if TYPE_CHECKING:
    from .app import ExtensionApp

logger = logging.getLogger(__name__)


class ChatService:
    """Base class for AI chat extensions.

    Subclasses must implement:

    - :meth:`respond` — Process a message and return AI response text.

    Optional overrides:

    - :meth:`on_install` — Called when the extension is installed.
    - :meth:`on_uninstall` — Called when the extension is uninstalled.
    """

    def __init__(self, client: Optional[AskDianaClient]):
        self.client = client

    def respond(
        self,
        install_id: str,
        message: str,
        history: Optional[List[Dict[str, str]]] = None,
        chat_id: Optional[str] = None,
        **kwargs: Any,
    ) -> str:
        """Process a user message and return the AI response.

        Args:
            install_id: The install UUID (identifies the user + extension).
            message: The user's message text.
            history: Recent conversation history as a list of
                ``{"role": "user"|"ai", "content": "..."}`` dicts.
            chat_id: Optional Ask DIANA chat UUID for context.
            **kwargs: Additional data passed by the proxy.

        Returns:
            The AI response text (string).
        """
        raise NotImplementedError("Subclasses must implement respond()")

    def on_install(self, install_id: str, data: Dict[str, Any]) -> None:
        """Called when a user installs the extension.  Override to perform setup."""

    def on_uninstall(self, install_id: str, data: Dict[str, Any]) -> None:
        """Called when a user uninstalls the extension.  Override to clean up."""

    def get_config(self, install_id: str, key: str, default: Any = None) -> Any:
        """Read a config value from the extension data storage."""
        try:
            result = self.client.get_data(install_id, "config", key)
        except (requests.RequestException, RuntimeError):
            return default
        return result.get("data", {}).get("value", default)

    def set_config(self, install_id: str, key: str, value: Any) -> None:
        """Write a config value to the extension data storage."""
        self.client.set_data(install_id, "config", key, value)

    def get_api_key(self, install_id: str) -> Optional[str]:
        """Convenience method to read the extension's stored API key."""
        return self.get_config(install_id, "api_key")

    def store_conversation(self, install_id: str, chat_id: str, message: str, response: str) -> None:
        """Optionally store conversation in extension's own data storage."""
        self.client.set_data(
            install_id,
            "conversations",
            str(uuid.uuid4()),
            {"chat_id": chat_id, "message": message, "response": response},
        )

    def register_routes(self, ext_app: "ExtensionApp", verify_signature: bool = True) -> None:
        """Register ``POST /api/chat`` → :meth:`respond` on the ExtensionApp.

        Args:
            ext_app: The ExtensionApp instance.
            verify_signature: If True, verify ``Authorization: Bearer`` token.
        """

        @ext_app.flask.route("/api/chat", methods=["POST"])
        @signature_required(ext_app, verify_signature)
        def _chat_respond():
            data = request.get_json() or {}
            bind_request_client(self, ext_app, data)

            install_id = data.get("install_id", "")
            message = data.get("message", "")
            history = data.get("history", [])
            chat_id = data.get("chat_id")

            if not install_id or not message:
                logger.warning("[CHAT] Missing install_id or message in request")
                return jsonify({"error": "install_id and message required"}), 400

            logger.debug(
                "[CHAT] Incoming request: install_id=%s chat_id=%s message_len=%d history_len=%d",
                install_id, chat_id, len(message), len(history),
            )

            try:
                response_text = self.respond(
                    install_id=install_id,
                    message=message,
                    history=history,
                    chat_id=chat_id,
                )
            except Exception as e:
                logger.exception("[CHAT] Respond error for install_id=%s", install_id)
                return jsonify({"error": str(e)}), 500

            logger.debug(
                "[CHAT] Response generated: install_id=%s response_len=%d",
                install_id, len(response_text) if response_text else 0,
            )
            return jsonify({"response": response_text}), 200

        logger.info("ChatService routes registered: POST /api/chat")
