"""Prepare (maker) → approve (checker) → submit. A report waiting for approval or approved is frozen."""

from datetime import date

from django.db import transaction
from django.utils import timezone

from core_apps.approvals import services as approvals
from core_apps.common.exceptions import BankingError
from core_apps.portal.audit import audit

from .builders import build
from .models import FIU_KINDS, RegulatoryReport

K, S = RegulatoryReport.Kind, RegulatoryReport.Status


class ReportError(BankingError):
    default_detail = "This report cannot be changed now."
    default_code = "report_error"


def _today():
    return timezone.localdate()


def prepare_perm(kind: str) -> str:
    return "regreport.prepare_fiu" if kind in FIU_KINDS else "regreport.prepare"


def generate(*, maker, kind: str, start: date, end: date, request=None) -> RegulatoryReport:
    from django.conf import settings

    if kind not in K.values:
        raise ReportError("Unknown report.")
    if start > end:
        raise ReportError("The period starts after it ends.")
    if end >= _today():
        raise ReportError("A return covers closed days only: end the period yesterday or earlier.")
    data = build(kind, start, end)
    report = RegulatoryReport.objects.create(kind=kind, period_start=start, period_end=end, data=data,
                                             base_currency=settings.BANK_BASE_CURRENCY, prepared_by=maker)
    audit(request, "regreport_generated", actor=maker, object_type="regreport", object_id=str(report.pk),
          reference=report.reference, detail=f"{kind} {start}..{end}")
    return report


@transaction.atomic
def submit_for_approval(report: RegulatoryReport, *, maker, request=None) -> RegulatoryReport:
    report = RegulatoryReport.objects.select_for_update().get(pk=report.pk)
    if report.status != S.DRAFT:
        raise ReportError("Only a draft can be sent for approval.")
    if RegulatoryReport.objects.filter(kind=report.kind, period_start=report.period_start,
                                       period_end=report.period_end,
                                       status__in=[S.PENDING, S.APPROVED, S.SUBMITTED]).exists():
        raise ReportError("This return for this period is already approved or waiting for approval.")
    req = approvals.create_request(
        kind="regreport_fiu" if report.is_fiu else "regreport", maker=maker, request=request,
        payload={"report": str(report.pk)},
        summary=f"{report.get_kind_display()} {report.period_start} to {report.period_end} ({report.reference})")
    report.status, report.approval_reference = S.PENDING, req.reference
    report.save(update_fields=["status", "approval_reference", "updated_at"])
    return report


def execute(req, checker, request):
    report = RegulatoryReport.objects.select_for_update().get(pk=req.payload["report"])
    if report.status != S.PENDING:
        raise ReportError("This report was already handled.")
    report.status, report.approved_by, report.approved_at = S.APPROVED, checker, timezone.now()
    report.save()
    audit(request, "regreport_approved", actor=checker, object_type="regreport", object_id=str(report.pk),
          reference=report.reference)
    return report.reference


def not_executed(req):
    report = RegulatoryReport.objects.filter(pk=req.payload.get("report"), status=S.PENDING).first()
    if report:
        report.status, report.rejection_reason = S.REJECTED, (req.decision_comment or "")[:500]
        report.save(update_fields=["status", "rejection_reason", "updated_at"])


@transaction.atomic
def mark_submitted(report: RegulatoryReport, *, user, acknowledgement: str, request=None) -> RegulatoryReport:
    report = RegulatoryReport.objects.select_for_update().get(pk=report.pk)
    if report.status != S.APPROVED:
        raise ReportError("Only an approved report can be marked as submitted.")
    if not acknowledgement.strip():
        raise ReportError("Give the regulator's acknowledgement or the submission reference.")
    report.status, report.submitted_by, report.submitted_at = S.SUBMITTED, user, timezone.now()
    report.submission_reference = acknowledgement.strip()[:60]
    report.save()
    audit(request, "regreport_submitted", actor=user, object_type="regreport", object_id=str(report.pk),
          reference=report.reference, detail=report.submission_reference)
    return report
