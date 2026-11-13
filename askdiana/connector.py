"""
Base class for building file connector extensions.

Connectors sync files from external sources (Google Drive, OneDrive,
Dropbox, S3, etc.) into Ask DIANA.  ``ConnectorService`` provides
common patterns: OAuth authentication, tracking sync history,
downloading and uploading files, and reading user config.

Usage::

    from askdiana import ConnectorService

    class GoogleDriveService(ConnectorService):
        source_type = "google_drive"
        provider_name = "google_drive"

        def get_auth_url(self, install_id, redirect_uri):
            return "https://accounts.google.com/o/oauth2/v2/auth?..."

        def handle_auth_callback(self, install_id, code, redirect_uri):
            # Exchange code for tokens, store via client.set_data()
            return {"connected": True, "account_email": "user@gmail.com"}

        def get_auth_status(self, install_id):
            return {"connected": True, "account_email": "user@gmail.com"}

        def disconnect(self, install_id):
            return {"disconnected": True}

        def list_files(self, install_id, folder_id=None, page_token=None):
            return {"files": [...], "nextPageToken": None}

        def download_file(self, file_id, **kwargs):
            return content, file_name, mime_type

    app = ExtensionApp(__name__, auto_discover=False)
    svc = GoogleDriveService(app.client)
    svc.register_routes(app)
"""

import logging
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

import requests
from flask import jsonify, request

from .client import AskDianaClient
from .routes import bind_request_client, json_errors, signature_required

if TYPE_CHECKING:
    from .app import ExtensionApp

logger = logging.getLogger(__name__)


class ConnectorService:
    """Base class for file connector extensions with OAuth support.

    Subclass this and implement the OAuth methods
    (:meth:`get_auth_url`, :meth:`handle_auth_callback`,
    :meth:`get_auth_status`, :meth:`disconnect`) and the file methods
    (:meth:`list_files`, :meth:`download_file`).

    Call :meth:`register_routes` to wire up all API endpoints
    automatically on an ``ExtensionApp``.

    Attributes:
        source_type: Identifier for the external source (e.g.
            ``"google_drive"``).  Used when uploading documents to
            Ask DIANA.
        provider_name: Display name / identifier for this provider
            (e.g. ``"google_drive"``).  Returned in auth status.
        sync_namespace: KV namespace for storing sync history
            (default ``"sync_history"``).
        auth_namespace: KV namespace for storing OAuth tokens
            (default ``"oauth_tokens"``).
    """

    source_type: str = "extension"
    provider_name: str = "extension"
    sync_namespace: str = "sync_history"
    auth_namespace: str = "oauth_tokens"
    store_history: bool = False

    def __init__(self, client: Optional[AskDianaClient], store_history: bool = False):
        """
        Args:
            client: AskDianaClient instance.
            store_history: If ``True``, sync records are stored in the
                ``ask_extensions`` database via ``client.set_data()``.
                If ``False`` (default), only the main ``ask`` database
                is used through the scopes (documents:write, etc.).
        """
        self.client = client
        self.store_history = store_history

    def get_config_value(self, install_id: str, key: str) -> Any:
        """Read a single value from the user's extension config. Returns ``None`` if the key is not set."""
        return self.client.get_config(install_id, key)

    def require_config_value(self, install_id: str, key: str) -> Any:
        """Read a config value, raising ``ValueError`` if missing."""
        value = self.get_config_value(install_id, key)
        if not value:
            raise ValueError(f"Missing required config '{key}'. Update extension settings.")
        return value

    def get_auth_url(self, install_id: str, redirect_uri: str) -> str:
        """Return the OAuth authorization URL for this provider.

        Override in your subclass.

        Args:
            install_id: Install UUID from the webhook payload.
            redirect_uri: URL to redirect to after authorization.

        Returns:
            The full OAuth authorization URL.
        """
        raise NotImplementedError("Subclass must implement get_auth_url()")

    def handle_auth_callback(self, install_id: str, code: str, redirect_uri: str) -> Dict[str, Any]:
        """Exchange the OAuth authorization code for tokens.

        Override in your subclass.  Should store tokens via
        ``client.set_data()`` and return account info.

        Args:
            install_id: Install UUID.
            code: The OAuth authorization code.
            redirect_uri: The redirect URI used in the original request.

        Returns:
            Dict with ``"connected"`` bool, ``"account_email"`` str, etc.
        """
        raise NotImplementedError("Subclass must implement handle_auth_callback()")

    def get_auth_status(self, install_id: str) -> Dict[str, Any]:
        """Return the current OAuth connection status.

        Override in your subclass.

        Returns:
            Dict with ``"connected"`` bool, ``"account_email"`` str or None,
            and ``"provider"`` str.
        """
        raise NotImplementedError("Subclass must implement get_auth_status()")

    def disconnect(self, install_id: str) -> Dict[str, Any]:
        """Revoke OAuth tokens and clear stored credentials.

        Override in your subclass.

        Returns:
            Dict with ``"disconnected"`` bool.
        """
        raise NotImplementedError("Subclass must implement disconnect()")

    def store_tokens(self, install_id: str, tokens: Dict[str, Any]) -> None:
        """Store OAuth tokens in the extension data store."""
        self.client.set_data(install_id, self.auth_namespace, "tokens", tokens)

    def get_tokens(self, install_id: str) -> Optional[Dict[str, Any]]:
        """Retrieve stored OAuth tokens, or None if not found."""
        try:
            result = self.client.get_data(install_id, self.auth_namespace, "tokens")
        except (requests.RequestException, RuntimeError) as exc:
            logger.debug("get_tokens failed for install_id=%s: %s", install_id, exc)
            return None
        return result.get("data", {}).get("value")

    def clear_tokens(self, install_id: str) -> None:
        """Delete stored OAuth tokens."""
        try:
            self.client.delete_data(install_id, self.auth_namespace, "tokens")
        except (requests.RequestException, RuntimeError) as exc:
            logger.debug("clear_tokens failed for install_id=%s: %s", install_id, exc)

    def register_routes(self, ext_app: "ExtensionApp", verify_signature: bool = True) -> None:
        """Register all connector API routes on the ExtensionApp.

        Wires up:
        - ``GET  /api/auth/status``   → :meth:`get_auth_status`
        - ``GET  /api/auth/url``      → :meth:`get_auth_url`
        - ``POST /api/auth/callback`` → :meth:`handle_auth_callback`
        - ``POST /api/auth/disconnect`` → :meth:`disconnect`
        - ``GET  /api/files``         → :meth:`list_files`
        - ``POST /api/sync``          → :meth:`sync_file`

        Args:
            ext_app: The ExtensionApp instance.
            verify_signature: If True, verify the ``Authorization: Bearer``
                token on all connector routes.  Ensures only the Ask backend
                (or other trusted callers) can invoke these endpoints.
                Set to ``False`` for local development.
        """
        route = ext_app.flask.route
        signed = signature_required(ext_app, verify_signature)

        @route("/api/auth/status", methods=["GET"])
        @signed
        @json_errors("Auth status")
        def _auth_status():
            install_id = request.args.get("install_id")
            if not install_id:
                return jsonify({"error": "install_id required"}), 400
            bind_request_client(self, ext_app, dict(request.args))
            result = self.get_auth_status(install_id)
            result["provider"] = self.provider_name
            return jsonify({"success": True, **result}), 200

        @route("/api/auth/url", methods=["GET"])
        @signed
        @json_errors("Auth URL")
        def _auth_url():
            install_id = request.args.get("install_id")
            redirect_uri = request.args.get("redirect_uri", "")
            if not install_id:
                return jsonify({"error": "install_id required"}), 400
            bind_request_client(self, ext_app, dict(request.args))
            logger.info("Auth URL request: install_id=%s redirect_uri=%s", install_id, redirect_uri)
            return jsonify({"success": True, "auth_url": self.get_auth_url(install_id, redirect_uri)}), 200

        @route("/api/auth/callback", methods=["POST"])
        @signed
        @json_errors("Auth callback")
        def _auth_callback():
            data = request.get_json() or {}
            bind_request_client(self, ext_app, data)
            install_id = data.get("install_id")
            code = data.get("code")
            redirect_uri = data.get("redirect_uri", "")
            if not install_id or not code:
                return jsonify({"error": "install_id and code required"}), 400
            logger.info("Auth callback: install_id=%s redirect_uri=%s code=%s...", install_id, redirect_uri, code[:10])

            # The popup can post the same single-use code twice; a second exchange would fail.
            existing = self.get_tokens(install_id)
            if existing and existing.get("access_token"):
                logger.info("Auth callback: tokens already exist for install_id=%s, skipping exchange", install_id)
                result = self.get_auth_status(install_id)
                result["provider"] = self.provider_name
                return jsonify({"success": True, **result}), 200

            result = self.handle_auth_callback(install_id, code, redirect_uri)
            return jsonify({"success": True, **result}), 200

        @route("/api/auth/disconnect", methods=["POST"])
        @signed
        @json_errors("Disconnect")
        def _auth_disconnect():
            data = request.get_json() or {}
            bind_request_client(self, ext_app, data)
            install_id = data.get("install_id")
            if not install_id:
                return jsonify({"error": "install_id required"}), 400
            return jsonify({"success": True, **self.disconnect(install_id)}), 200

        @route("/api/files", methods=["GET"])
        @signed
        @json_errors("List files")
        def _list_files():
            install_id = request.args.get("install_id")
            if not install_id:
                return jsonify({"error": "install_id required"}), 400
            bind_request_client(self, ext_app, dict(request.args))
            result = self.list_files(
                install_id=install_id,
                folder_id=request.args.get("folder_id"),
                page_token=request.args.get("page_token"),
            )
            return jsonify({"success": True, **result}), 200

        @route("/api/sync", methods=["POST"])
        @signed
        @json_errors("Sync")
        def _sync_file():
            data = request.get_json() or {}
            bind_request_client(self, ext_app, data)
            install_id = data.get("install_id")
            file_id = data.get("file_id")
            if not install_id or not file_id:
                return jsonify({"error": "install_id and file_id required"}), 400
            result = self.sync_file(
                install_id=install_id,
                file_id=file_id,
                upload_id=data.get("upload_id"),
                progress_url=data.get("progress_url"),
                cancel_check_url=data.get("cancel_check_url"),
                progress_bearer_token=data.get("bearer_token"),
            )
            # Always 200: a cancelled sync is reported as "cancelled": true in the body.
            return jsonify(result), 200

    def list_files(
        self,
        install_id: str,
        folder_id: Optional[str] = None,
        page_token: Optional[str] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """List files from the external source.

        Override in your subclass.

        Returns:
            Dict with ``"files"`` list and optional ``"nextPageToken"``.
        """
        raise NotImplementedError("Subclass must implement list_files()")

    def download_file(self, file_id: str, **kwargs: Any) -> Tuple[bytes, str, str]:
        """Download a file from the external source.

        Override in your subclass.

        Args:
            file_id: The file identifier in the external system.

        Returns:
            Tuple of ``(content_bytes, file_name, mime_type)``.
        """
        raise NotImplementedError("Subclass must implement download_file()")

    def sync_file(
        self,
        install_id: str,
        file_id: str,
        upload_id: Optional[str] = None,
        progress_url: Optional[str] = None,
        cancel_check_url: Optional[str] = None,
        progress_bearer_token: Optional[str] = None,
        **download_kwargs: Any,
    ) -> Dict[str, Any]:
        """Download a file from the external source and upload to Ask DIANA.

        This is the main sync workflow:

        1. Check cancellation (before download)
        2. Download from external source via :meth:`download_file`
        3. Check cancellation (after download, before upload)
        4. Upload to Ask DIANA via ``client.upload_document``
           (stored in the main ``ask`` database)
        5. Optionally record sync history in ``ask_extensions`` DB
           (only when ``store_history=True``)

        Args:
            install_id: Install UUID from webhook payload.
            file_id: File identifier in the external source.
            upload_id: Optional upload ID provided by the Ask backend for
                progress tracking.  When supplied together with
                ``progress_url``, intermediate progress is reported back
                to the backend so the frontend poll stays up-to-date.
            progress_url: URL on the Ask backend to POST progress updates to.
            cancel_check_url: URL on the Ask backend to GET cancel status from.
                When set, the SDK will abort early if the user cancelled.
            progress_bearer_token: Bearer token to authenticate progress and
                cancel-check requests.
            **download_kwargs: Extra kwargs passed to :meth:`download_file`.

        Returns:
            Dict with ``"success"``, ``"file_name"``, and ``"document"``
            keys.  ``"document"`` may be ``None`` when the backend accepted
            the file asynchronously (HTTP 202).  Returns ``{"cancelled": True}``
            when the user cancelled the sync before the upload started.
        """
        progress = _SyncProgress(upload_id, progress_url, cancel_check_url, progress_bearer_token)
        file_name = file_id
        try:
            if progress.is_cancelled():
                logger.info("Sync cancelled before download: file_id=%s", file_id)
                return {"success": False, "cancelled": True, "file_name": file_name}

            progress.report(20, "Downloading file...", file_name)
            download_kwargs.setdefault("install_id", install_id)
            content, file_name, mime_type = self.download_file(file_id, **download_kwargs)
            logger.info("Downloaded: %s (%d bytes, %s)", file_name, len(content), mime_type)

            if progress.is_cancelled():
                logger.info("Sync cancelled after download: file=%s", file_name)
                return {"success": False, "cancelled": True, "file_name": file_name}

            progress.report(55, f"Uploading {file_name} to Ask DIANA...", file_name)
            result = self.client.upload_document(
                install_id=install_id,
                file_content=content,
                file_name=file_name,
                source_type=self.source_type,
                source_reference=file_id,
            )
            if not result.get("success"):
                raise RuntimeError(result.get("message", "Upload failed"))

            progress.report(90, "Processing document...", file_name)

            document = result.get("document")
            if self.store_history:
                self._record_sync(
                    install_id=install_id,
                    file_id=file_id,
                    file_name=file_name,
                    document_id=document.get("id") if document else None,
                    status="success",
                )

            return {
                "success": True,
                "file_name": file_name,
                "document": document,
                "ingestion_upload_id": result.get("upload_id"),
            }

        except Exception as exc:
            logger.exception("Sync error for %s", file_id)
            if self.store_history:
                self._record_sync(
                    install_id=install_id,
                    file_id=file_id,
                    file_name=file_name,
                    document_id=None,
                    status="error",
                    error_message=str(exc),
                )
            raise

    def get_sync_history(self, install_id: str) -> List[Dict[str, Any]]:
        """Get sync history for an install, newest first.

        Returns:
            List of sync records (dicts with ``file_name``, ``status``,
            ``synced_at``, etc.).
        """
        items = self.client.list_data(install_id, self.sync_namespace).get("data", [])
        records = [item.get("value", {}) for item in items if item.get("value")]
        return sorted(records, key=lambda r: r.get("synced_at", ""), reverse=True)

    def _record_sync(
        self,
        install_id: str,
        file_id: str,
        file_name: str,
        document_id: Optional[str],
        status: str,
        error_message: Optional[str] = None,
    ) -> None:
        record: Dict[str, Any] = {
            "source_file_id": file_id,
            "file_name": file_name,
            "askdiana_document_id": document_id,
            "status": status,
            "synced_at": datetime.utcnow().isoformat(),
        }
        if error_message:
            record["error_message"] = error_message
        try:
            self.client.set_data(install_id, self.sync_namespace, str(uuid.uuid4()), record)
        except (requests.RequestException, RuntimeError) as exc:
            logger.warning(
                "Failed to record sync history for install_id=%s file_id=%s: %s",
                install_id, file_id, exc,
            )


class _SyncProgress:
    """Best-effort progress and cancel checks against the Ask backend; failures never stop a sync."""

    def __init__(
        self,
        upload_id: Optional[str],
        progress_url: Optional[str],
        cancel_check_url: Optional[str],
        bearer_token: Optional[str],
    ):
        self.upload_id = upload_id
        self.progress_url = progress_url
        self.cancel_check_url = cancel_check_url
        self.headers = {"Authorization": f"Bearer {bearer_token}"} if bearer_token else {}

    def report(self, percent: int, message: str, file_name: str) -> None:
        if not (self.progress_url and self.upload_id):
            return
        try:
            requests.post(
                self.progress_url,
                json={
                    "upload_id": self.upload_id,
                    "stage": "processing",
                    "percent": percent,
                    "message": message,
                    "file_name": file_name,
                },
                headers=self.headers,
                timeout=5,
            )
        except requests.RequestException:
            logger.debug("Progress update failed for upload_id=%s", self.upload_id)

    def is_cancelled(self) -> bool:
        if not (self.cancel_check_url and self.upload_id):
            return False
        try:
            response = requests.get(
                self.cancel_check_url,
                params={"upload_id": self.upload_id},
                headers=self.headers,
                timeout=5,
            )
            data = response.json() if response.status_code == 200 else {}
        except (requests.RequestException, ValueError):
            return False
        return bool(isinstance(data, dict) and data.get("cancelled", False))
