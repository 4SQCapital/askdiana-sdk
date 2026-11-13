"""
SAR Invoke Service — Post-conversation workflow handler.

When the platform triggers this extension at the end of a conversation,
it stores the conversation context and redirects the user to the SAR
form UI, pre-populated with extracted details.
"""

import json
import logging
import uuid

from flask import jsonify, render_template, request

logger = logging.getLogger(__name__)

# In-memory store for demo purposes. In production this would use
# the AskDiana data API (client.set_data / client.get_data).
_pending_reports = {}

_DOC_EXTENSIONS = {"pdf", "docx", "xlsx", "csv", "png", "jpg", "msg"}


class SarInvokeService:
    """Handles POST /api/invoke and GET /ui for the SAR form."""

    def __init__(self, ext_app):
        self._app = ext_app
        self._register_routes()

    def _register_routes(self):
        @self._app.flask.route("/api/invoke", methods=["POST"])
        def _invoke():
            self._app.verify_request()
            body = request.get_json() or {}
            return self._handle_invoke(body)

        @self._app.flask.route("/ui")
        def _ui():
            return self._serve_ui()

        @self._app.flask.route("/api/sar/submit", methods=["POST"])
        def _submit():
            return self._handle_submit()

    def _handle_invoke(self, body: dict):
        install_id = body.get("install_id", "")
        context = self._extract_context(body.get("last_response", ""), body.get("conversation", []))
        context["priority"] = body.get("parameters", {}).get("priority", "high")

        report_id = str(uuid.uuid4())[:8]
        _pending_reports[report_id] = context

        logger.info(
            "SAR invoke: install=%s report=%s subject=%s",
            install_id, report_id, context.get("subject_name", "unknown"),
        )

        form_url = f"{request.host_url.rstrip('/')}/ui?report_id={report_id}&install_id={install_id}"
        return jsonify({"result_type": "redirect", "url": form_url}), 200

    def _serve_ui(self):
        report_id = request.args.get("report_id", "")
        install_id = request.args.get("install_id", "")

        context = _pending_reports.get(report_id) or self._mock_context()
        return render_template(
            "index.html",
            context_json=json.dumps(context),
            install_id=install_id,
        )

    def _handle_submit(self):
        body = request.get_json() or {}
        ref = body.get("reference", "unknown")
        logger.info("SAR submitted: %s", ref)

        # In production: persist via client.set_data or forward to
        # the company's compliance system.
        return jsonify({"ok": True, "reference": ref}), 200

    @staticmethod
    def _extract_context(last_response: str, conversation: list) -> dict:
        """The AI's last response as the narrative, plus file names mentioned in the conversation.

        A production version could ask an LLM to extract the subject, amounts and dates.
        """
        docs = []
        for msg in conversation:
            for word in msg.get("content", "").split():
                if "." in word and word.rsplit(".", 1)[-1].lower() in _DOC_EXTENSIONS:
                    clean = word.strip("(),;:\"'")
                    if clean not in docs:
                        docs.append(clean)

        return {
            "subject_name": "",
            "account_reference": "",
            "activity_start_date": "",
            "activity_end_date": "",
            "transaction_amounts": "",
            "currency": "USD",
            "activity_type": "",
            "narrative": last_response[:2000] if last_response else "",
            "supporting_docs": docs,
        }

    @staticmethod
    def _mock_context() -> dict:
        """Demo / standalone mock data — used when the form is opened
        directly (not via a real invoke from the platform)."""
        return {
            "subject_name": "Meridian Holdings Ltd.",
            "account_reference": "TXN-4820193-MHL",
            "activity_start_date": "2026-01-15",
            "activity_end_date": "2026-03-28",
            "transaction_amounts": "$142,500.00; $89,300.00; $67,200.00",
            "currency": "USD",
            "activity_type": "Unusual Transaction Pattern",
            "narrative": (
                "Multiple high-value cross-border transfers identified between "
                "Meridian Holdings Ltd. (Singapore) and three shell entities in "
                "jurisdictions with weak AML controls. Transactions were split "
                "into amounts just below the $150,000 reporting threshold over "
                "a 10-week period. Funds were routed through correspondent "
                "accounts in two intermediary banks before settling in a newly "
                "opened account with no prior transaction history. Pattern "
                "consistent with layering and structuring to evade detection."
            ),
            "supporting_docs": [
                "Transaction_Ledger_Q1_2026.pdf",
                "KYC_Profile_Meridian_Holdings.docx",
                "SWIFT_Messages_Jan-Mar_2026.csv",
                "Sanctions_Screening_Result.pdf",
            ],
            "priority": "high",
        }
