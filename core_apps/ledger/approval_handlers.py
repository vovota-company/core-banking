from decimal import Decimal

from core_apps.approvals.registry import register

from . import services
from .models import Journal


def execute_manual_journal(req, checker, request):
    p = req.payload
    lines = [(l["account"], Decimal(l["debit"] or 0), Decimal(l["credit"] or 0), l.get("memo", "")) for l in p["lines"]]
    journal = services.post_journal(
        source=Journal.Source.MANUAL, description=p["description"], currency=p["currency"], lines=lines,
        created_by=req.maker, approved_by=checker, source_ref=req.reference, document_ref=p.get("document_ref", ""))
    return journal.reference


def execute_reversal(req, checker, request):
    original = Journal.objects.get(reference=req.payload["journal"])
    return services.reverse_journal(original, created_by=req.maker, approved_by=checker,
                                    reason=req.payload.get("reason", "")).reference


register("manual_journal", "Manual journal", "gl.journal_approve", execute_manual_journal, "book")
register("journal_reversal", "Journal reversal", "gl.journal_approve", execute_reversal, "book")
