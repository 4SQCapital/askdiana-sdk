"""Route helpers shared by ChatService and ConnectorService."""

import logging
from functools import wraps
from typing import TYPE_CHECKING, Any, Callable

from flask import jsonify

from .client import AskDianaClient
from .webhooks import WebhookVerificationError

if TYPE_CHECKING:
    from .app import ExtensionApp

logger = logging.getLogger(__name__)


def bind_request_client(service: Any, ext_app: "ExtensionApp", data: Any) -> None:
    """Point ``service.client`` at the instance that sent the request, creating the client on first use.

    Removes ``askdiana_base_url`` from *data*.
    """
    base_url = data.pop("askdiana_base_url", None) if isinstance(data, dict) else None
    if not base_url:
        return
    if service.client:
        service.client.base_url = base_url.rstrip("/")
    elif ext_app._api_key:
        service.client = AskDianaClient(
            api_key=ext_app._api_key,
            base_url=base_url.rstrip("/"),
            verify_ssl=ext_app._verify_ssl,
        )
        ext_app.client = service.client


def signature_required(ext_app: "ExtensionApp", enabled: bool = True) -> Callable:
    """Reject requests without this extension's bearer token with a 401."""

    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            if enabled:
                try:
                    ext_app.verify_request()
                except WebhookVerificationError as e:
                    logger.warning("Bearer token verification failed: %s", e)
                    return jsonify({"error": "Unauthorized"}), 401
            return f(*args, **kwargs)

        return wrapper

    return decorator


def json_errors(label: str) -> Callable:
    """Turn an unexpected error in a route into a logged 500 with ``{"error": ...}``."""

    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            try:
                return f(*args, **kwargs)
            except Exception as e:
                logger.exception("%s error", label)
                return jsonify({"error": str(e)}), 500

        return wrapper

    return decorator
