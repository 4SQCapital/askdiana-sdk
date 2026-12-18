"""
API client for the Ask DIANA Extension API (``/api/ext``).

Extensions use this client to read data from Ask DIANA on behalf of the
users who installed them.

Usage::

    from askdiana import AskDianaClient

    client = AskDianaClient(api_key="askd_xxxxx")

    # Use the install_id from the webhook payload
    docs = client.list_documents(install_id="...")
    for doc in docs["documents"]:
        print(doc["file_name"])

    # Read a document's extracted text
    content = client.get_document_content(install_id="...", document_id="...")["content"]

    # Get user config
    config = client.get_config(install_id="...", key="google_api_key")
"""

import copy
import os
import threading
import time
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

import requests

if TYPE_CHECKING:
    from .notify_email import SmtpSettings


def _install_info_ttl() -> int:
    """Seconds to cache install metadata; ASKDIANA_SDK_CACHE_TTL, default 30."""
    return int(os.environ.get("ASKDIANA_SDK_CACHE_TTL", "30"))


def _scope(scope: str) -> Optional[Dict[str, str]]:
    if scope not in ("install", "tenant"):
        raise ValueError("scope must be 'install' or 'tenant'")
    return {"scope": scope} if scope == "tenant" else None


def _json(response: requests.Response) -> Dict[str, Any]:
    try:
        return response.json()
    except ValueError as exc:
        raise RuntimeError(f"Non-JSON response from API ({response.status_code}): {response.text[:200]}") from exc


class AskDianaClient:
    """Client for the Ask DIANA Extension API."""

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://app.askdiana.ai",
        timeout: int = 30,
        verify_ssl: bool = True,
    ):
        """
        Args:
            api_key: Your developer API key (``askd_...`` format).
            base_url: Ask DIANA instance URL (no trailing slash).
            timeout: HTTP request timeout in seconds.
            verify_ssl: If False, skip SSL cert verification (local dev).
        """
        if not api_key:
            raise ValueError("api_key is required")
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._session = requests.Session()
        self._session.verify = verify_ssl
        self._session.headers["X-API-Key"] = self.api_key
        self._install_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._install_cache_lock = threading.Lock()
        self._context: Optional[str] = None

    def with_context(self, context) -> "AskDianaClient":
        """A client that acts for the user in ``context``, under their persona.

        ``context`` is a ``RequestContext`` (or the raw token, or None for this
        client unchanged). The platform then reads and searches only the
        documents that user's persona may see. Without it, the user's default
        persona applies. The copy shares this client's connection and cache.
        """
        token = getattr(context, "token", context)
        if not token:
            return self
        scoped = copy.copy(self)
        scoped._context = str(token)
        return scoped

    def _headers(self, install_id: str) -> Dict[str, str]:
        headers = {"X-Install-Id": install_id}
        if self._context:
            headers["X-AskDiana-Context"] = self._context
        return headers

    def _invalidate_install_cache(self, install_id: str) -> None:
        with self._install_cache_lock:
            self._install_cache.pop(install_id, None)

    def _request(
        self,
        method: str,
        path: str,
        install_id: str,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        response = self._session.request(
            method,
            f"{self.base_url}/api/ext{path}",
            headers=self._headers(install_id),
            params=params,
            json=json_body,
            timeout=self.timeout,
        )
        # A 4xx means a revoke, scope change or disabled install: don't serve the cached snapshot again.
        if 400 <= response.status_code < 500:
            self._invalidate_install_cache(install_id)
        response.raise_for_status()
        return _json(response)

    def list_documents(
        self,
        install_id: str,
        limit: int = 50,
        offset: int = 0,
        mine: bool = False,
    ) -> Dict[str, Any]:
        """List documents the installing user can read: their own, ones shared
        with Everyone, and ones shared with their teams and projects (only the
        persona's documents while they work in a persona). ``mine=True`` lists
        only their own uploads.

        Requires scope: ``documents:read``

        Returns::

            {
                "success": true,
                "documents": [
                    {"id": "...", "file_name": "...", "file_type": "...",
                     "file_size": 12345, "created_at": "...",
                     "mine": true, "shared_with_everyone": false}
                ]
            }
        """
        params: Dict[str, Any] = {"limit": limit, "offset": offset}
        if mine:
            params["mine"] = 1
        return self._request("GET", "/documents", install_id, params=params)

    def list_chats(
        self,
        install_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> Dict[str, Any]:
        """List chats for the installing user.

        Requires scope: ``chats:read``

        Returns::

            {
                "success": true,
                "chats": [
                    {"id": "...", "title": "...", "created_at": "..."}
                ]
            }
        """
        return self._request(
            "GET", "/chats", install_id,
            params={"limit": limit, "offset": offset},
        )

    def get_user_profile(self, install_id: str) -> Dict[str, Any]:
        """Get the installing user's profile.

        Requires scope: ``user:profile``

        Returns::

            {
                "success": true,
                "user": {"id": "...", "name": "...", "email": "...",
                         "tenant_id": "..."}
            }
        """
        return self._request("GET", "/user/profile", install_id)

    def list_projects(
        self,
        install_id: str,
    ) -> Dict[str, Any]:
        """List active projects for the install's tenant.

        Requires scope: ``projects:read``

        Returns::

            {
                "success": true,
                "projects": [
                    {"id": "...", "name": "...", "description": "...",
                     "icon": "...", "color": "..."}
                ]
            }
        """
        return self._request("GET", "/projects", install_id)

    def list_teams(
        self,
        install_id: str,
    ) -> Dict[str, Any]:
        """List teams (departments) for the install's tenant.

        Requires scope: ``teams:read``

        Returns::

            {
                "success": true,
                "teams": [
                    {"id": "...", "name": "...", "description": "..."}
                ]
            }
        """
        return self._request("GET", "/teams", install_id)

    def list_project_documents(
        self,
        install_id: str,
        project_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> Dict[str, Any]:
        """List documents shared into a project.

        The installing user must be a member of the project; otherwise the
        call returns 404.

        Requires scopes: ``projects:read`` and ``documents:read``

        Returns::

            {
                "success": true,
                "project": {"id": "...", "name": "..."},
                "documents": [{"id": "...", "file_name": "...", ...}]
            }
        """
        return self._request(
            "GET", f"/projects/{project_id}/documents", install_id,
            params={"limit": limit, "offset": offset},
        )

    def list_team_documents(
        self,
        install_id: str,
        team_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> Dict[str, Any]:
        """List documents shared with a team (department).

        The installing user must be a member of the team; otherwise the call
        returns 404.

        Requires scopes: ``teams:read`` and ``documents:read``

        Returns::

            {
                "success": true,
                "team": {"id": "...", "name": "..."},
                "documents": [{"id": "...", "file_name": "...", ...}]
            }
        """
        return self._request(
            "GET", f"/teams/{team_id}/documents", install_id,
            params={"limit": limit, "offset": offset},
        )

    def list_team_members(self, install_id: str, team_id: str) -> Dict[str, Any]:
        """People in a team the installing user belongs to.

        Requires scopes: ``teams:read`` and ``members:read``

        Returns::

            {
                "success": true,
                "team": {"id": "...", "name": "..."},
                "members": [{"id": "...", "name": "...", "email": "...", "role": "member"}]
            }
        """
        return self._request("GET", f"/teams/{team_id}/members", install_id)

    def list_project_members(self, install_id: str, project_id: str) -> Dict[str, Any]:
        """People in a project the installing user belongs to.

        Requires scopes: ``projects:read`` and ``members:read``

        Returns the same shape as :meth:`list_team_members`, with ``project``.
        """
        return self._request("GET", f"/projects/{project_id}/members", install_id)

    def list_personas(self, install_id: str) -> Dict[str, Any]:
        """The personas the installing user belongs to, and which one they
        work in now. Pass an id to :meth:`list_persona_members` to see who is
        in it.

        Requires scope: ``personas:read``

        Returns::

            {
                "success": true,
                "current": "...",        # the active persona's id, or null
                "personas": [
                    {"id": "...", "name": "...", "kind": "admin_managed",
                     "is_default": false, "current": true}
                ]
            }
        """
        return self._request("GET", "/personas", install_id)

    def list_persona_members(self, install_id: str, persona_id: str = "current") -> Dict[str, Any]:
        """People in a persona. ``"current"`` is the persona the user works in
        now; another persona must be one the user belongs to.

        Requires scope: ``members:read``

        Returns::

            {
                "success": true,
                "persona": {"id": "...", "name": "..."},
                "members": [{"id": "...", "name": "...", "email": "...", "role": null}]
            }
        """
        return self._request("GET", f"/personas/{persona_id}/members", install_id)

    def notify(
        self,
        install_id: str,
        title: str,
        user_ids: Optional[List[str]] = None,
        emails: Optional[List[str]] = None,
        message: Optional[str] = None,
        link_params: Optional[Dict[str, Any]] = None,
        email: bool = False,
        smtp: Optional["SmtpSettings"] = None,
    ) -> Dict[str, Any]:
        """Put a notification in the bell of people in the user's organization,
        and with ``email=True`` email them too.

        Emails go through **your own SMTP server**, never Ask DIANA's: set
        ``SMTP_HOST``, ``SMTP_USER`` and ``SMTP_PASSWORD`` (and optionally
        ``SMTP_PORT``, ``SMTP_FROM``, ``SMTP_FROM_NAME``, ``SMTP_SECURITY``) in
        the extension's environment, or pass ``smtp=SmtpSettings(...)``.
        Without them ``email=True`` raises ``SmtpNotConfigured`` before anyone
        is notified. Ask DIANA still checks who may receive it.

        Clicking it opens your extension in Ask DIANA; ``link_params`` (e.g.
        ``{"post": "123"}``) are added to your UI page's URL so you can show
        the right item. The title is shown as "<Extension name>: <title>".
        Limits: 50 recipients per call, 300 an hour per install, title 120
        characters, message 1000. Recipients outside the organization are
        returned in ``unknown`` and not notified.

        Requires scope: ``notifications:send``

        Returns::

            {"success": true, "notified": 1, "emailed": 1, "unknown": [],
             "email_failed": []}             # with email=True; "email_error" if any failed
        """
        settings = None
        if email:
            from .notify_email import SmtpSettings

            settings = smtp or SmtpSettings.from_env()  # raises SmtpNotConfigured
        body: Dict[str, Any] = {"title": title, "email": email}
        if user_ids:
            body["user_ids"] = user_ids
        if emails:
            body["emails"] = emails
        if message:
            body["message"] = message
        if link_params:
            body["link_params"] = link_params
        result = self._request("POST", "/notifications", install_id, json_body=body)
        details = result.pop("email", None)
        if details is None:  # no email asked for (or an older Ask DIANA)
            result.setdefault("emailed", 0)
            return result
        from .notify_email import send_emails

        sent, failed, error = send_emails(settings, details)
        result["emailed"] = sent
        result["email_failed"] = failed
        if error:
            result["email_error"] = error
        return result

    def get_install_info(self, install_id: str) -> Dict[str, Any]:
        """Get install metadata (scopes, config, status).

        Cached in-process for ASKDIANA_SDK_CACHE_TTL seconds (default 30).
        Callers that read multiple config keys (``get_config(... "a")`` then
        ``get_config(... "b")``) hit the cache and avoid one round-trip per
        key. The cache is invalidated whenever any request for this install
        returns 4xx, so revokes/scope changes surface within one failed call.
        """
        with self._install_cache_lock:
            entry = self._install_cache.get(install_id)
            if entry and entry[0] > time.time():
                return entry[1]
        info = self._request("GET", "/install", install_id)
        with self._install_cache_lock:
            self._install_cache[install_id] = (time.time() + _install_info_ttl(), info)
        return info

    def upload_document(
        self,
        install_id: str,
        file_content: bytes,
        file_name: str,
        source_type: str = "extension",
        source_reference: Optional[str] = None,
        project_id: Optional[str] = None,
        team_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Upload a document on behalf of the installing user.

        It is the user's own document. With ``project_id`` or ``team_id`` it is
        also shared with that project or team, if the user may add documents
        there: a project member (or an admin) for a project, an admin or a
        manager of that team for a team. Otherwise the upload is refused (403) before
        anything is stored.

        Requires scope: ``documents:write`` (+ ``projects:read`` with
        ``project_id``, ``teams:read`` with ``team_id``)

        Args:
            install_id: Install UUID from webhook payload.
            file_content: Raw file bytes.
            file_name: Original file name (e.g. ``report.pdf``).
            source_type: Source identifier (e.g. ``google_drive``). Ask DIANA keeps the
                original file unless it is a cloud drive (``google_drive``, ``onedrive``,
                ``dropbox``, ``sharepoint``, ``box``), whose files stay in the drive.
            source_reference: Optional reference ID in the source system.
            project_id: Optional project to share it with (from ``list_projects``).
            team_id: Optional team to share it with (from ``list_teams``).

        Returns::

            {
                "success": true,
                "upload_id": "...",
                "project_id": "...",          # or "team_id", when given
                "message": "Document accepted for processing"
            }
        """
        if project_id and team_id:
            raise ValueError("Give project_id or team_id, not both")
        data: Dict[str, str] = {"source_type": source_type}
        if source_reference:
            data["source_reference"] = source_reference
        if project_id:
            data["project_id"] = project_id
        if team_id:
            data["team_id"] = team_id

        response = self._session.post(
            f"{self.base_url}/api/ext/documents/upload",
            headers=self._headers(install_id),
            files={"file": (file_name, file_content)},
            data=data,
            timeout=max(self.timeout, 300),
        )
        response.raise_for_status()
        return _json(response)

    def get_upload_status(self, install_id: str, upload_id: str) -> Dict[str, Any]:
        """Progress of an upload started with ``upload_document``, to show it live.

        Poll it every second or two until ``done``. Kept for about 5 minutes
        after the upload ends. Only the user who uploaded it can read it.

        Requires scope: ``documents:write``

        Returns::

            {
                "success": true,
                "upload_id": "...",
                "file_name": "plan.pdf",
                "stage": "embedding",      # ... then "completed" or "error"
                "progress": 40,            # 0-100
                "message": "Embedding chunks",
                "done": false,
                "document_id": null        # set when completed
            }

        ``stage`` can also be ``"pending_mapping"``: a spreadsheet waits for the
        user to map its columns in Ask DIANA (not ``done``; stop polling).
        """
        return self._request("GET", f"/documents/uploads/{upload_id}", install_id)

    def get_document(
        self,
        install_id: str,
        document_id: str,
    ) -> Dict[str, Any]:
        """Get a single document by ID.

        Requires scope: ``documents:read``

        Args:
            install_id: Install UUID from webhook payload.
            document_id: The document UUID.

        Returns::

            {
                "success": true,
                "document": {"id": "...", "file_name": "...", ...}
            }
        """
        return self._request("GET", f"/documents/{document_id}", install_id)

    def get_document_content(
        self,
        install_id: str,
        document_id: str,
    ) -> Dict[str, Any]:
        """Get the extracted text of a document.

        Text is re-extracted from the original upload when it is still on disk
        (``content_source: "file"``), otherwise reassembled from the document's
        indexed chunks (``content_source: "chunks"``).

        Requires scope: ``documents:read``

        Args:
            install_id: Install UUID from webhook payload.
            document_id: The document UUID.

        Returns::

            {
                "success": true,
                "document": {"id": "...", "file_name": "...", ...},
                "content": "the extracted text...",
                "content_source": "file",
                "length": 12345
            }
        """
        return self._request("GET", f"/documents/{document_id}/content", install_id)

    def search_documents(
        self,
        install_id: str,
        query: str,
        project_id: Optional[str] = None,
        team_id: Optional[str] = None,
        document_ids: Optional[List[str]] = None,
        limit: int = 8,
    ) -> Dict[str, Any]:
        """Search the knowledge base with Ask DIANA's own hybrid search.

        Only documents the installing user can read are searched. Narrow it to
        one project or team (the user must be a member) and/or to a list of
        documents.

        Requires scope: ``documents:read`` (plus ``projects:read`` with
        ``project_id``, ``teams:read`` with ``team_id``)

        Args:
            install_id: Install UUID from webhook payload.
            query: What to look for, in plain words.
            project_id: Only this project's documents.
            team_id: Only this team's documents.
            document_ids: Only these documents.
            limit: Number of chunks to return, 1 to 20.

        Returns::

            {
                "success": true,
                "results": [
                    {
                        "document_id": "...",
                        "file_name": "AML Procedures Manual.pdf",
                        "content": "the matching chunk...",
                        "section": "5.2 Structuring",
                        "page": 4,
                        "chunk_index": 7,
                        "score": 0.82
                    }
                ]
            }
        """
        body: Dict[str, Any] = {"query": query, "limit": limit}
        if project_id:
            body["project_id"] = project_id
        if team_id:
            body["team_id"] = team_id
        if document_ids is not None:
            body["document_ids"] = list(document_ids)
        return self._request("POST", "/documents/search", install_id, json_body=body)

    def delete_document(
        self,
        install_id: str,
        document_id: str,
    ) -> Dict[str, Any]:
        """Delete a document.

        Requires scope: ``documents:write``

        Args:
            install_id: Install UUID from webhook payload.
            document_id: The document UUID to delete.

        Returns::

            {"success": true, "message": "Document deleted"}
        """
        return self._request("DELETE", f"/documents/{document_id}", install_id)


    def create_chat(
        self,
        install_id: str,
        title: Optional[str] = None,
        message: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create a new chat, optionally with an initial message.

        Requires scope: ``chats:write``

        Args:
            install_id: Install UUID from webhook payload.
            title: Optional chat title.
            message: Optional initial message to send.

        Returns::

            {
                "success": true,
                "chat": {"id": "...", "title": "...", "created_at": "..."}
            }
        """
        body: Dict[str, Any] = {}
        if title:
            body["title"] = title
        if message:
            body["message"] = message
        return self._request("POST", "/chats", install_id, json_body=body)

    def get_chat_messages(
        self,
        install_id: str,
        chat_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> Dict[str, Any]:
        """Get messages from a chat.

        Requires scope: ``chats:read``

        Args:
            install_id: Install UUID from webhook payload.
            chat_id: The chat UUID.
            limit: Maximum number of messages.
            offset: Pagination offset.

        Returns::

            {
                "success": true,
                "messages": [
                    {"id": "...", "role": "user", "content": "...",
                     "created_at": "..."}
                ]
            }
        """
        return self._request(
            "GET", f"/chats/{chat_id}/messages", install_id,
            params={"limit": limit, "offset": offset},
        )

    def send_message(
        self,
        install_id: str,
        chat_id: str,
        message: str,
    ) -> Dict[str, Any]:
        """Send a message to a chat.

        Requires scope: ``chats:write``

        Args:
            install_id: Install UUID from webhook payload.
            chat_id: The chat UUID.
            message: The message text.

        Returns::

            {
                "success": true,
                "message": {"id": "...", "content": "...", ...}
            }
        """
        return self._request(
            "POST", f"/chats/{chat_id}/messages", install_id,
            json_body={"message": message},
        )


    def get_config(
        self,
        install_id: str,
        key: Optional[str] = None,
    ) -> Any:
        """Get the user's extension config (or a single key).

        Convenience wrapper around :meth:`get_install_info`.

        Args:
            install_id: Install UUID from webhook payload.
            key: If provided, return only this config key's value.
                 Returns ``None`` if the key doesn't exist.

        Returns:
            The full config dict, or the value for *key*.
        """
        info = self.get_install_info(install_id)
        config = info.get("install", {}).get("config", {}) or {}
        if key is not None:
            return config.get(key)
        return config

    def get_scopes(self, install_id: str) -> List[str]:
        """Get the scopes granted by the user for this install.

        Convenience wrapper around :meth:`get_install_info`.

        Returns:
            List of scope strings (e.g. ``["documents:read", "user:profile"]``).
        """
        info = self.get_install_info(install_id)
        return info.get("install", {}).get("scopes_granted", [])


    def get_data(
        self,
        install_id: str,
        namespace: str,
        key: str,
        scope: str = "install",
    ) -> Dict[str, Any]:
        """Get a stored value by namespace and key.

        No specific scope required.

        Returns::

            {
                "success": true,
                "data": {"namespace": "...", "key": "...",
                         "value": ..., "updated_at": "..."}
            }

        Raises:
            requests.HTTPError: 404 if key not found.
        """
        return self._request("GET", f"/data/{namespace}/{key}", install_id, params=_scope(scope))

    def set_data(
        self,
        install_id: str,
        namespace: str,
        key: str,
        value: Any,
        scope: str = "install",
        if_match: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Store a value under namespace/key (creates or updates).

        No specific scope required.

        Args:
            install_id: Install UUID from webhook payload.
            namespace: Data namespace (e.g. ``"settings"``).
            key: The key to store under.
            value: Any JSON-serializable value.
            scope: ``"install"`` (default) or ``"tenant"`` to share the
                value with every install of this extension in the tenant.
            if_match: Save only if the stored value still has this
                ``etag`` (from :meth:`get_data`); ``""`` means the key
                must not exist yet. A mismatch raises ``HTTPError`` 412.

        Returns::

            {"success": true, "message": "Data saved"}
        """
        return self._request(
            "PUT", f"/data/{namespace}/{key}", install_id,
            params=_scope(scope),
            json_body={"value": value} if if_match is None else {"value": value, "if_match": if_match},
        )

    def delete_data(
        self,
        install_id: str,
        namespace: str,
        key: str,
        scope: str = "install",
    ) -> Dict[str, Any]:
        """Delete a stored value by namespace and key.

        No specific scope required.

        Returns::

            {"success": true, "message": "Data deleted"}

        Raises:
            requests.HTTPError: 404 if key not found.
        """
        return self._request("DELETE", f"/data/{namespace}/{key}", install_id, params=_scope(scope))

    def list_data(
        self,
        install_id: str,
        namespace: str,
        scope: str = "install",
    ) -> Dict[str, Any]:
        """List all keys and values in a namespace.

        No specific scope required.

        Returns::

            {
                "success": true,
                "data": [
                    {"key": "...", "value": ..., "updated_at": "..."},
                    ...
                ]
            }
        """
        return self._request("GET", f"/data/{namespace}", install_id, params=_scope(scope))


    def register_schema(
        self,
        install_id: str,
        version: str,
        schema: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Register a schema declaration for this extension.

        Table names must start with ``ext_``.  No specific scope required.

        Args:
            install_id: Install UUID from webhook payload.
            version: Extension version string (e.g. ``"1.0.0"``).
            schema: Schema dict::

                {"tables": [{"name": "ext_...", "columns": [...]}]}

        Returns::

            {"success": true, "message": "Schema registered",
             "schema_id": "uuid"}

        Raises:
            requests.HTTPError: 400 if schema validation fails.
        """
        return self._request(
            "POST", "/schema/register", install_id,
            json_body={"version": version, "schema": schema},
        )

    def apply_schema(
        self,
        install_id: str,
        table_name: str,
    ) -> Dict[str, Any]:
        """Apply a registered schema to create/update a table.

        Must be called after :meth:`register_schema`.

        Args:
            install_id: Install UUID from webhook payload.
            table_name: The ``ext_*`` table name to apply.

        Returns::

            {"success": true, "message": "Schema applied"}
        """
        return self._request(
            "POST", "/schema/apply", install_id,
            json_body={"table_name": table_name},
        )
