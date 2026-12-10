"""
Webhook Echo — the simplest possible Ask DIANA extension.

Receives any webhook event, logs the payload, and returns 200.
Great for testing that your webhook endpoint is reachable.

Run:
    export ASKDIANA_API_KEY="askd_your_key"
    python app.py

Then expose via ngrok for testing:
    ngrok http 5001
"""

import json
import logging
import os

from flask import Flask, jsonify, request

from askdiana import verify_bearer_token

app = Flask(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
logger = logging.getLogger(__name__)


@app.route("/webhooks", methods=["POST"])
def handle_webhook():
    """Receive and log any webhook event from Ask DIANA."""
    try:
        verify_bearer_token(
            authorization_header=request.headers.get("Authorization", ""),
            expected_key=os.environ.get("ASKDIANA_API_KEY", ""),
        )
    except ValueError as e:
        logger.warning("Verification failed: %s", e)
        return jsonify({"error": str(e)}), 401

    event = request.headers.get("X-AskDiana-Event", "unknown")
    body = request.get_json(silent=True) or {}
    logger.info("Event: %s", event)
    logger.info("Payload:\n%s", json.dumps(body, indent=2))
    return jsonify({"received": True, "event": event}), 200


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"ok": True}), 200


if __name__ == "__main__":
    app.run(port=5001, debug=True)
