"""
Gamma — Presentation Generator Extension for Ask DIANA

Integrates with Gamma.app to generate beautiful presentations,
documents, and webpages directly from chat messages.

Run:
    askdiana dev --port 5004
"""

import logging
import os

import requests
from dotenv import load_dotenv
from flask import jsonify, request
from gamma_service import CONFIG_KEYS, GammaChatService, GammaInvokeService, api_key_for

from askdiana import ExtensionApp

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

app = ExtensionApp(__name__, auto_discover=False)
gamma = GammaChatService(app.client)
gamma.register_routes(app)
gamma_invoke = GammaInvokeService(app)


@app.flask.route("/webhooks/install", methods=["POST"])
def on_install():
    """Handle extension.installed."""
    app.verify_request()
    data = request.get_json().get("data", {})
    install_id = data.get("install_id")
    config = data.get("config", {})
    for key in CONFIG_KEYS:
        if config.get(key):
            gamma.set_config(install_id, key, config[key])
    logger.info("Gamma installed: %s", install_id)
    return jsonify({"ok": True}), 200


@app.flask.route("/webhooks/uninstall", methods=["POST"])
def on_uninstall():
    """Handle extension.uninstalled."""
    app.verify_request()
    install_id = request.get_json().get("data", {}).get("install_id")
    if install_id:
        logger.info("Gamma uninstalled: %s", install_id)
    return jsonify({"ok": True}), 200


@app.flask.route("/webhooks/events", methods=["POST"])
def on_event():
    """Handle general events."""
    app.verify_request()
    logger.info("Event: %s", request.get_json().get("event"))
    return jsonify({"ok": True}), 200


@app.flask.route("/api/themes", methods=["GET"])
def list_themes():
    """Return workspace themes from Gamma API for the requesting install."""
    app.verify_request()
    api_key = api_key_for(app.client, request.args.get("install_id", ""))
    if not api_key:
        return jsonify({"themes": [], "error": "No API key configured"}), 200

    try:
        resp = requests.get(
            "https://public-api.gamma.app/v1.0/themes",
            headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
            timeout=10,
        )
        if resp.status_code not in (200, 201):
            return jsonify({"themes": [], "error": f"Gamma API {resp.status_code}"}), 200
        body = resp.json()
    except (requests.RequestException, ValueError) as e:
        logger.error("Failed to fetch Gamma themes: %s", e)
        return jsonify({"themes": [], "error": str(e)}), 200

    items = body if isinstance(body, list) else (body.get("themes") or body.get("data") or [])
    themes = []
    for item in items:
        theme_id = str(item.get("id") or item.get("themeId") or "").strip()
        if theme_id:
            themes.append({"value": theme_id, "label": str(item.get("name") or item.get("title") or theme_id).strip()})
    return jsonify({"themes": themes}), 200


@app.flask.route("/health", methods=["GET"])
def health():
    return jsonify({
        "status": "ok",
        "extension": "gamma",
        "gamma_key_configured": bool(os.environ.get("GAMMA_API_KEY")),
    }), 200


if __name__ == "__main__":
    app.run(port=int(os.environ.get("PORT", 5004)), debug=True)
