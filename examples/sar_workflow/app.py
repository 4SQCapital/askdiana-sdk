"""
SAR Workflow — Suspicious Activity Report Extension for Ask DIANA

Post-conversation workflow that generates a pre-populated SAR form
from the analyst's compliance review conversation.

Run:
    askdiana dev --port 5005
"""

import logging
import os

from dotenv import load_dotenv
from flask import jsonify, request
from sar_service import SarInvokeService

from askdiana import ExtensionApp

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

app = ExtensionApp(__name__, auto_discover=False)
sar_invoke = SarInvokeService(app)


@app.flask.route("/webhooks/install", methods=["POST"])
def on_install():
    """Handle extension.installed."""
    app.verify_request()
    logger.info("SAR Workflow installed: %s", request.get_json().get("data", {}).get("install_id"))
    return jsonify({"ok": True}), 200


@app.flask.route("/webhooks/uninstall", methods=["POST"])
def on_uninstall():
    """Handle extension.uninstalled."""
    app.verify_request()
    install_id = request.get_json().get("data", {}).get("install_id")
    if install_id:
        logger.info("SAR Workflow uninstalled: %s", install_id)
    return jsonify({"ok": True}), 200


@app.flask.route("/webhooks/events", methods=["POST"])
def on_event():
    """Handle general events."""
    app.verify_request()
    logger.info("Event: %s", request.get_json().get("event"))
    return jsonify({"ok": True}), 200


@app.flask.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok", "extension": "sar-workflow"}), 200


if __name__ == "__main__":
    app.run(port=int(os.environ.get("PORT", 5005)), debug=True)
