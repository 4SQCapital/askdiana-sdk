"""
analytics_dashboard -- Ask DIANA Extension.
"""

import logging
import os

from analytics_chat_service import AnalyticsChatService
from dotenv import load_dotenv
from flask import jsonify, request, send_from_directory

from askdiana import ExtensionApp

load_dotenv()
logging.basicConfig(level=logging.INFO)

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")

app = ExtensionApp("analytics_dashboard")
analytics_chat = AnalyticsChatService(app.client)
analytics_chat.register_routes(app)


@app.flask.route("/webhooks/install", methods=["POST"])
def on_install():
    app.verify_request()
    install_id = request.get_json()["data"]["install_id"]
    app.setup_models(install_id, version="1.0.0")
    return jsonify({"ok": True}), 200


@app.flask.route("/webhooks/uninstall", methods=["POST"])
def on_uninstall():
    app.verify_request()
    return jsonify({"ok": True}), 200


@app.flask.route("/ui")
def extension_ui():
    return send_from_directory(STATIC_DIR, "index.html")


@app.flask.route("/ui/<path:filename>")
def extension_ui_assets(filename):
    return send_from_directory(STATIC_DIR, filename)


if __name__ == "__main__":
    app.run(port=int(os.environ.get("PORT", 5001)), debug=False)
