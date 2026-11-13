"""
OneDrive Connector — Ask DIANA Extension

A standalone Flask app that:
1. Receives install/uninstall webhooks from Ask DIANA
2. Handles Microsoft OAuth on behalf of users
3. Lists files from the user's OneDrive via Microsoft Graph API
4. Downloads files and uploads them to Ask DIANA via the Extension API

Run:
    askdiana dev --port 5005
"""

import logging
import os

import requests
from dotenv import load_dotenv
from flask import jsonify, request
from onedrive_service import OneDriveService

from askdiana import ExtensionApp

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

app = ExtensionApp(__name__, auto_discover=False)
onedrive_svc = OneDriveService(app.client)
onedrive_svc.register_routes(app)


@app.flask.route("/webhooks/install", methods=["POST"])
def on_install():
    """Handle extension.installed."""
    app.verify_request()
    install_id = request.get_json()["data"]["install_id"]
    logger.info("Extension installed: %s", install_id)
    return jsonify({"ok": True}), 200


@app.flask.route("/webhooks/uninstall", methods=["POST"])
def on_uninstall():
    """Handle extension.uninstalled — clean up stored tokens."""
    app.verify_request()
    install_id = request.get_json().get("data", {}).get("install_id")
    if install_id:
        try:
            onedrive_svc.disconnect(install_id)
        except (requests.RequestException, RuntimeError) as e:
            logger.warning("Failed to clean up tokens on uninstall: %s", e)
        logger.info("Extension uninstalled: %s", install_id)
    return jsonify({"ok": True}), 200


@app.flask.route("/webhooks/events", methods=["POST"])
def on_event():
    """Handle general events."""
    app.verify_request()
    logger.info("Event: %s", request.get_json().get("event"))
    return jsonify({"ok": True}), 200


if __name__ == "__main__":
    app.run(port=int(os.environ.get("PORT", 5005)), debug=True)
