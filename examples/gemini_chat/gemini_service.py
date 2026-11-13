"""
Gemini Chat Service — Ask DIANA AI Chat Extension

Implements ChatService to add "Ask Gemini" as a chat mode in Ask DIANA.
Uses Google's GenAI SDK to call Gemini models.

The service:
1. Reads the user's API key from extension config (or falls back to env var)
2. Builds conversation context from message history
3. Calls Gemini API and returns the response text
"""

import logging
import os

from google import genai

from askdiana import ChatService

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "gemini-2.5-flash-lite"


class GeminiChatService(ChatService):
    """Ask Gemini — AI chat extension powered by Google Gemini."""

    def respond(self, install_id, message, history=None, chat_id=None, **kwargs):
        """Process a user message through Gemini and return the response.

        Args:
            install_id: The install UUID (identifies the user).
            message: The user's message text.
            history: Recent conversation history.
            chat_id: Optional Ask DIANA chat UUID.

        Returns:
            The Gemini response text.
        """
        api_key = self.get_api_key(install_id) or os.environ.get("GEMINI_API_KEY")
        if not api_key:
            return (
                "No Gemini API key configured. Please add your API key "
                "in the extension settings, or ask the admin to configure "
                "a default key."
            )

        model_name = self.get_config(install_id, "model", DEFAULT_MODEL)
        contents = [
            {"role": "user" if msg.get("role") == "user" else "model", "parts": [{"text": msg["content"]}]}
            for msg in history or []
            if msg.get("content")
        ]
        contents.append({"role": "user", "parts": [{"text": message}]})

        logger.info("Gemini call: install=%s model=%s history_len=%d", install_id, model_name, len(contents) - 1)
        try:
            response = genai.Client(api_key=api_key).models.generate_content(model=model_name, contents=contents)
        except Exception as e:
            logger.exception("Gemini API error for install %s", install_id)
            return _friendly_error(str(e))
        return response.text

    def on_install(self, install_id, data):
        """Store user config on install."""
        config = data.get("config", {})
        for key in ("api_key", "model"):
            if config.get(key):
                self.set_config(install_id, key, config[key])
        logger.info("Gemini extension installed: %s", install_id)

    def on_uninstall(self, install_id, data):
        """Clean up on uninstall."""
        logger.info("Gemini extension uninstalled: %s", install_id)


def _friendly_error(error_msg: str) -> str:
    if "API_KEY_INVALID" in error_msg or "PERMISSION_DENIED" in error_msg:
        return "Your Gemini API key is invalid. Please check your key in the extension settings."
    if "SAFETY" in error_msg:
        return "The response was blocked by Gemini's safety filters. Please try rephrasing your question."
    return f"Sorry, I encountered an error calling Gemini: {error_msg}"
