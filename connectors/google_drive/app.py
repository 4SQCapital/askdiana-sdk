"""
Google Drive Connector — Ask DIANA Extension

A standalone Flask app that:
1. Receives install/uninstall webhooks from Ask DIANA
2. Handles Google OAuth on behalf of users
3. Lists files from the user's Google Drive
4. Downloads files and uploads them to Ask DIANA via the Extension API

Run:
    askdiana dev --port 5004
"""

import json
import logging
import os

import jwt
import requests
from dotenv import load_dotenv
from drive_service import GoogleDriveService
from flask import jsonify, request

from askdiana import ExtensionApp

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

app = ExtensionApp(__name__, auto_discover=False)
drive = GoogleDriveService(app.client)
drive.register_routes(app)

_RISC_CONFIG_URL = "https://accounts.google.com/.well-known/risc-configuration"
_RISC_REVOKE_EVENTS = {
    "https://schemas.openid.net/secevent/risc/event-type/sessions-revoked",
    "https://schemas.openid.net/secevent/risc/event-type/token-revoked",
    "https://schemas.openid.net/secevent/risc/event-type/account-disabled",
    "https://schemas.openid.net/secevent/risc/event-type/account-purged",
    "https://schemas.openid.net/secevent/oauth/event-type/tokens-revoked",
}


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
            drive.disconnect(install_id)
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


@app.flask.route("/webhooks/risc", methods=["POST"])
def risc_webhook():
    """Google Cross-Account Protection webhook.

    Receives signed Security Event Tokens (SETs) from Google when a
    user's account is compromised or tokens are revoked. We respond by
    disconnecting the affected install so stale tokens are never used.
    """
    token = request.data.decode("utf-8")
    if not token:
        return jsonify({"error": "Empty body"}), 400

    try:
        risc_config = requests.get(_RISC_CONFIG_URL, timeout=10).json()
        jwks = requests.get(risc_config["jwks_uri"], timeout=10).json()
        kid = jwt.get_unverified_header(token).get("kid")
        signing_key = next((key for key in jwks.get("keys", []) if key.get("kid") == kid), None)
        if signing_key is None:
            logger.warning("RISC: unknown key id=%s", kid)
            return jsonify({"error": "Unknown signing key"}), 400

        payload = jwt.decode(
            token,
            jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(signing_key)),
            algorithms=["RS256"],
            options={"verify_exp": False},  # Security events describe the past; old ones are still valid.
            audience=os.environ.get("GOOGLE_CLIENT_ID", ""),
            issuer=risc_config["issuer"],
        )
    except jwt.ExpiredSignatureError:
        logger.warning("RISC: expired token received")
        return jsonify({"error": "Token expired"}), 400
    except jwt.InvalidTokenError as e:
        logger.warning("RISC: invalid token: %s", e)
        return jsonify({"error": "Invalid token"}), 400
    except (requests.RequestException, KeyError, ValueError):
        logger.exception("RISC webhook error")
        return jsonify({"error": "Internal error"}), 500

    events = payload.get("events", {})
    logger.info("RISC event received: events=%s", list(events))
    for event_type, event_data in events.items():
        if event_type in _RISC_REVOKE_EVENTS:
            subject = event_data.get("subject", {}).get("sub") or payload.get("sub")
            logger.warning("RISC: revoking tokens for subject=%s event=%s", subject, event_type)
            if subject:
                drive.revoke_tokens_for_google_id(subject)
            break

    return "", 202


if __name__ == "__main__":
    app.run(port=int(os.environ.get("PORT", 5004)), debug=False)
