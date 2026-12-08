import uuid

from django.db import transaction
from django.utils import timezone

from core_apps.portal.audit import audit
from core_apps.portal.rbac import has_perm
from core_apps.security.models import SuspiciousActivity

from .models import AMLAlert, AMLNote

SCENARIOS = {
    SuspiciousActivity.ActivityType.LARGE_TRANSACTION: ("Unusual large transaction", 60),
    SuspiciousActivity.ActivityType.RAPID_TRANSACTIONS: ("Rapid movement of funds", 75),
}


class AMLError(Exception):
    pass


def sync_alerts() -> int:
    """Turn new monitoring hits into alerts (idempotent: one alert per source)."""
    created = 0
    for act in SuspiciousActivity.objects.filter(activity_type__in=SCENARIOS, aml_alert__isnull=True).select_related("user"):
        label, score = SCENARIOS[act.activity_type]
        amount = act.details.get("amount")
        AMLAlert.objects.create(
            source=act, scenario=act.activity_type, customer=act.user, risk_score=score, details=act.details,
            summary=f"{label}" + (f": {amount} {act.details.get('currency', '')}" if amount else ""))
        created += 1
    return created


def can_open(user, alert: AMLAlert) -> bool:
    """Investigators see only alerts assigned to them (or unassigned new ones). MLRO and auditors see all."""
    if has_perm(user, "aml.decide") or not has_perm(user, "aml.investigate"):
        return has_perm(user, "aml.view")
    return alert.assigned_to_id == user.pk or (alert.assigned_to_id is None and alert.status == AMLAlert.Status.NEW)


def _note(alert, user, text):
    AMLNote.objects.create(alert=alert, author=user, text=text[:2000])


@transaction.atomic
def assign_to_me(alert, user, request=None):
    alert = AMLAlert.objects.select_for_update().get(pk=alert.pk)
    if alert.assigned_to_id and alert.assigned_to_id != user.pk:
        raise AMLError("This alert is already assigned to another analyst.")
    if alert.status not in (AMLAlert.Status.NEW, AMLAlert.Status.UNDER_REVIEW):
        raise AMLError("Only open alerts can be assigned.")
    alert.assigned_to, alert.status = user, AMLAlert.Status.UNDER_REVIEW
    alert.save(update_fields=["assigned_to", "status", "updated_at"])
    audit(request, "aml_assigned", actor=user, object_type="aml", object_id=str(alert.pk), reference=alert.reference)
    return alert


def _require_owner(alert, user, allowed):
    if alert.assigned_to_id != user.pk:
        raise AMLError("Only the assigned analyst can do this.")
    if alert.status not in allowed:
        raise AMLError(f"Not possible while the alert is '{alert.get_status_display()}'.")


@transaction.atomic
def add_note(alert, user, text, request=None):
    alert = AMLAlert.objects.select_for_update().get(pk=alert.pk)
    _require_owner(alert, user, {AMLAlert.Status.UNDER_REVIEW})
    if not text.strip():
        raise AMLError("A note cannot be empty.")
    _note(alert, user, text)
    audit(request, "aml_note", actor=user, object_type="aml", object_id=str(alert.pk), reference=alert.reference)


@transaction.atomic
def escalate(alert, user, text, request=None):
    alert = AMLAlert.objects.select_for_update().get(pk=alert.pk)
    _require_owner(alert, user, {AMLAlert.Status.UNDER_REVIEW})
    if not text.strip():
        raise AMLError("Explain why this is being escalated.")
    _note(alert, user, "ESCALATED: " + text)
    alert.status = AMLAlert.Status.ESCALATED
    alert.save(update_fields=["status", "updated_at"])
    audit(request, "aml_escalated", actor=user, object_type="aml", object_id=str(alert.pk), reference=alert.reference)


@transaction.atomic
def close_alert(alert, user, rationale, request=None):
    alert = AMLAlert.objects.select_for_update().get(pk=alert.pk)
    _require_owner(alert, user, {AMLAlert.Status.UNDER_REVIEW})
    if not rationale.strip():
        raise AMLError("A closure rationale is required.")
    alert.status, alert.closure_rationale = AMLAlert.Status.CLOSED, rationale[:1000]
    alert.decided_by, alert.decided_at = user, timezone.now()
    alert.save()
    _note(alert, user, "CLOSED: " + rationale)
    audit(request, "aml_closed", actor=user, object_type="aml", object_id=str(alert.pk), reference=alert.reference,
          detail=rationale)


@transaction.atomic
def mlro_decide(alert, user, *, report: bool, rationale, request=None):
    alert = AMLAlert.objects.select_for_update().get(pk=alert.pk)
    if alert.status != AMLAlert.Status.ESCALATED:
        raise AMLError("Only escalated alerts can be decided by the MLRO.")
    if alert.assigned_to_id == user.pk:
        raise AMLError("You investigated this alert, so you cannot also decide it.")
    if not rationale.strip():
        raise AMLError("A documented rationale is required.")
    alert.decided_by, alert.decided_at, alert.closure_rationale = user, timezone.now(), rationale[:1000]
    if report:
        alert.status, alert.report_reference = AMLAlert.Status.REPORTED, "STR" + uuid.uuid4().hex[:10].upper()
    else:
        alert.status = AMLAlert.Status.CLOSED
    alert.save()
    _note(alert, user, ("REPORTED " + alert.report_reference + ": " if report else "CLOSED (MLRO): ") + rationale)
    audit(request, "aml_reported" if report else "aml_closed", actor=user, object_type="aml",
          object_id=str(alert.pk), reference=alert.reference, detail=rationale)
