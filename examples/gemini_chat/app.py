"""
Ask Gemini — Ask DIANA AI Chat Extension

A standalone Flask app that:
1. Receives install/uninstall webhooks from Ask DIANA
2. Provides a /api/chat endpoint for chat_respond capability
3. Processes messages through Google Gemini API
4. Stores user API keys in extension data storage

Uses the SDK's ExtensionApp, ChatService, and Data API.

Run:
    askdiana dev --port 5003
"""

import logging
import os

from dotenv import load_dotenv
from flask import jsonify, request
from gemini_service import GeminiChatService

from askdiana import ExtensionApp

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

app = ExtensionApp(__name__, auto_discover=False)
gemini = GeminiChatService(app.client)
gemini.register_routes(app)


@app.flask.route("/webhooks/install", methods=["POST"])
def on_install():
    """Handle extension.installed — store user config."""
    app.verify_request()
    data = request.get_json().get("data", {})
    gemini.on_install(data.get("install_id"), data)
    return jsonify({"ok": True}), 200


@app.flask.route("/webhooks/uninstall", methods=["POST"])
def on_uninstall():
    """Handle extension.uninstalled."""
    app.verify_request()
    install_id = request.get_json().get("data", {}).get("install_id")
    if install_id:
        logger.info("Extension uninstalled: %s", install_id)
    return jsonify({"ok": True}), 200


@app.flask.route("/webhooks/events", methods=["POST"])
def on_event():
    """Handle general events."""
    app.verify_request()
    logger.info("Event: %s", request.get_json().get("event"))
    return jsonify({"ok": True}), 200


@app.flask.route("/health", methods=["GET"])
def health():
    """Simple health check endpoint."""
    return jsonify({
        "status": "ok",
        "extension": "ask-gemini",
        "gemini_key_configured": bool(os.environ.get("GEMINI_API_KEY")),
    }), 200


if __name__ == "__main__":
    app.run(port=int(os.environ.get("PORT", 5003)), debug=True)
