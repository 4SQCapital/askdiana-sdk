"""Ask DIANA Extension SDK."""

from .client import AskDianaClient
from .context import ContextError, Persona, RequestContext, verify_context
from .notify_email import SmtpNotConfigured, SmtpSettings
from .models import (
    BooleanField,
    DateField,
    DateTimeField,
    ExtModel,
    Field,
    FloatField,
    IntegerField,
    JsonField,
    StringField,
    TextField,
    register_all_models,
)
from .service import ExtensionService
from .webhooks import WebhookVerificationError, verify_bearer_token, verify_webhook

__all__ = [
    "AskDianaClient",
    "BooleanField",
    "ContextError",
    "DateField",
    "DateTimeField",
    "ExtModel",
    "ExtensionService",
    "Field",
    "FloatField",
    "IntegerField",
    "JsonField",
    "Persona",
    "RequestContext",
    "SmtpNotConfigured",
    "SmtpSettings",
    "StringField",
    "TextField",
    "WebhookVerificationError",
    "register_all_models",
    "verify_bearer_token",
    "verify_context",
    "verify_webhook",
]

# The web layer needs Flask: pip install askdiana[app]
try:
    from .app import ExtensionApp
    from .chat import ChatService
    from .connector import ConnectorService
    from .controller import install_id_required, webhook_required
except ImportError:
    pass
else:
    __all__ += [
        "ChatService",
        "ConnectorService",
        "ExtensionApp",
        "install_id_required",
        "webhook_required",
    ]

__version__ = "0.2.0"
