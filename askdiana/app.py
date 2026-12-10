"""
Application wrapper for structured Ask DIANA extensions.

``ExtensionApp`` wraps Flask and provides auto-discovery of models and
controllers, built-in health endpoint, webhook verification, and
client initialisation from environment variables.

Usage::

    from askdiana import ExtensionApp

    app = ExtensionApp(__name__)

    if __name__ == "__main__":
        app.run(port=5000)
"""

import inspect
import logging
import os
import sys
from typing import Any, Dict, List, Optional, Type

import urllib3
from flask import Flask, g, has_request_context, jsonify, request

from .client import AskDianaClient
from .context import ContextError, RequestContext, request_context
from .discovery import discover_blueprints, discover_models
from .models import ExtModel, register_all_models
from .webhooks import WebhookVerificationError, verify_bearer_token

logger = logging.getLogger(__name__)


class ExtensionApp:
    """Wrapper around Flask for structured extensions.

    Features:
    - ``AskDianaClient`` initialised from env vars or explicit params
    - Auto-discovery of ``ExtModel`` subclasses from a ``models/`` package
    - Auto-discovery and registration of Flask Blueprints from ``controllers/``
    - Built-in ``/health`` endpoint
    - ``setup_models()`` to register + apply all discovered models
    """

    def __init__(
        self,
        import_name: str,
        *,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        auto_discover: bool = True,
        models_package: Optional[str] = None,
        controllers_package: Optional[str] = None,
        **flask_kwargs: Any,
    ):
        """
        Args:
            import_name: Passed to Flask (usually ``__name__``).
            api_key: Override ``ASKDIANA_API_KEY`` env var.
            base_url: Platform URL (optional — resolved dynamically from
                incoming requests if not provided).
            auto_discover: Scan ``models/`` and ``controllers/`` packages.
            models_package: Dotted path to models package.
            controllers_package: Dotted path to controllers package.
            **flask_kwargs: Extra keyword arguments forwarded to ``Flask()``.
        """
        try:
            self.flask = Flask(import_name, **flask_kwargs)
        except RuntimeError:
            # Flask can't find the root path of a namespace package.
            self.flask = Flask(import_name, root_path=os.getcwd(), **flask_kwargs)
        self.flask.config["ext_app"] = self

        self._api_key = api_key or os.environ.get("ASKDIANA_API_KEY", "")
        self._base_url = base_url or os.environ.get("ASKDIANA_BASE_URL", "")
        self._verify_ssl = os.environ.get("ASKDIANA_VERIFY_SSL", "true").lower() not in ("0", "false", "no")
        if not self._verify_ssl:
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

        # Used outside a request (CLI, setup scripts). Requests get their own client on flask.g,
        # so concurrent calls from different Ask DIANA instances never share a base_url.
        self._fallback_client: Optional[AskDianaClient] = None
        if self._api_key and self._base_url:
            self._fallback_client = AskDianaClient(
                api_key=self._api_key,
                base_url=self._base_url,
                verify_ssl=self._verify_ssl,
            )

        self._models: List[Type[ExtModel]] = []

        self._register_health()
        self._register_base_url_resolver()
        self._register_auth_error_handler()

        if auto_discover:
            base_pkg = self._resolve_base_package(import_name)
            self._add_project_to_path()
            self._models = discover_models(models_package or f"{base_pkg}.models")
            for blueprint in discover_blueprints(controllers_package or f"{base_pkg}.controllers"):
                self.flask.register_blueprint(blueprint)

    @property
    def client(self) -> Optional[AskDianaClient]:
        """Return the active ``AskDianaClient`` for the current context.

        Inside a request context this is the per-request client built from
        ``askdiana_base_url`` in the payload. Outside a request context
        (CLI tools, setup scripts) it falls back to the long-lived client
        constructed from ``ASKDIANA_API_KEY`` + ``ASKDIANA_BASE_URL``.
        """
        if has_request_context():
            request_client = g.get("askdiana_client", None)
            if request_client is not None:
                return request_client
        return self._fallback_client

    @client.setter
    def client(self, value: Optional[AskDianaClient]) -> None:
        """Override the fallback (non-request) client, e.g. in tests. Does not affect the per-request client."""
        self._fallback_client = value

    def verify_request(self) -> None:
        """Verify the current Flask request's Bearer token.

        Compares the ``Authorization: Bearer <token>`` header against
        this extension's ``ASKDIANA_API_KEY``.

        Raises:
            WebhookVerificationError: If verification fails. ExtensionApp turns it
            into a 401 JSON response, so handlers don't need their own try/except.
        """
        try:
            verify_bearer_token(
                authorization_header=request.headers.get("Authorization", ""),
                expected_key=self._api_key,
            )
        except ValueError as exc:
            raise WebhookVerificationError(str(exc)) from exc

    def request_context(self, required: bool = False) -> Optional[RequestContext]:
        """The verified user and persona of the current request, or None when the platform sent none.

        See ``askdiana.context``. A context that can't be trusted (or a missing
        one when ``required``) becomes a 401, like ``verify_request``.
        """
        return request_context(self._api_key, required=required)

    @property
    def models(self) -> List[Type[ExtModel]]:
        """All discovered ExtModel subclasses."""
        return list(self._models)

    def register_model(self, model: Type[ExtModel]) -> None:
        """Manually register an ExtModel subclass."""
        if model not in self._models:
            self._models.append(model)

    def register_blueprint(self, blueprint, **kwargs) -> None:
        """Register a Flask Blueprint on the underlying app."""
        self.flask.register_blueprint(blueprint, **kwargs)

    def setup_models(self, install_id: str, version: str) -> Dict[str, Any]:
        """Register and apply all discovered models for a given install.

        Args:
            install_id: The install UUID from the webhook payload.
            version: Extension version string (e.g. ``"1.0.0"``).

        Returns:
            Dict with ``"registered"`` and ``"applied"`` results.
        """
        if not self.client:
            raise RuntimeError(
                "AskDianaClient not initialised. Set ASKDIANA_API_KEY or pass api_key= to ExtensionApp."
            )
        if not self._models:
            return {"registered": None, "applied": []}

        registered = register_all_models(self.client, install_id, version, *self._models)
        applied = [model.apply(self.client, install_id) for model in self._models]
        return {"registered": registered, "applied": applied}

    def run(self, host: str = "0.0.0.0", port: int = 5000, **kwargs):
        """Run the Flask development server. Use ``askdiana dev`` to register with the platform first."""
        self.flask.run(host=host, port=port, **kwargs)

    def __call__(self, environ, start_response):
        """WSGI entry point — delegates to the Flask app."""
        return self.flask(environ, start_response)

    def _register_health(self) -> None:
        @self.flask.route("/health", methods=["GET"])
        def _health():
            return jsonify({"status": "ok"}), 200

    def _register_auth_error_handler(self) -> None:
        """Answer failed verification with a 401 JSON body instead of Flask's opaque 500 page."""

        @self.flask.errorhandler(WebhookVerificationError)
        @self.flask.errorhandler(ContextError)
        def _handle_auth_error(exc):
            return jsonify({"ok": False, "error": "unauthorized", "reason": str(exc)}), 401

    def _register_base_url_resolver(self) -> None:
        """Give each request its own ``AskDianaClient`` for the instance that sent it.

        One deployed extension serves several Ask DIANA instances at once. Each payload carries
        ``askdiana_base_url``, so the client is built per request instead of mutating a shared one.
        """

        @self.flask.before_request
        def _resolve_base_url():
            base_url = request.args.get("askdiana_base_url")
            body = request.get_json(silent=True) if request.is_json else None
            if isinstance(body, dict):
                data = body["data"] if isinstance(body.get("data"), dict) else body
                base_url = data.get("askdiana_base_url") or base_url

            if not (isinstance(base_url, str) and base_url and self._api_key):
                return

            g.askdiana_client = AskDianaClient(
                api_key=self._api_key,
                base_url=base_url.rstrip("/"),
                verify_ssl=self._verify_ssl,
            )

    @staticmethod
    def _add_project_to_path() -> None:
        """Make ``<project>.controllers`` importable when running ``python app.py`` inside the project."""
        cwd = os.getcwd()
        parent = os.path.dirname(cwd)
        if parent and parent not in sys.path:
            sys.path.insert(0, parent)
        if cwd not in sys.path:
            sys.path.insert(0, cwd)

    @staticmethod
    def _resolve_base_package(import_name: str) -> str:
        """Derive the base package name for auto-discovery.

        If *import_name* is ``"__main__"``, inspects the call stack to
        find the parent directory name.
        """
        if import_name != "__main__":
            parts = import_name.rsplit(".", 1)
            return parts[0] if len(parts) > 1 else import_name

        caller_file = inspect.stack()[2].filename
        return os.path.basename(os.path.dirname(os.path.abspath(caller_file)))
