"""Risk register workflow and key risk indicators (KRIs) read live from the system."""

from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core_apps.approvals import services as approvals
from core_apps.common.exceptions import BankingError
from core_apps.portal.audit import audit

from .models import LossEvent, Risk, RiskAction, RiskAssessment

S = Risk.Status
SCORE_FIELDS = ("inherent_likelihood", "inherent_impact", "residual_likelihood", "residual_impact")


class RiskError(BankingError):
    default_detail = "This risk cannot be changed that way."
    default_code = "risk_error"


def _check_scores(d):
    for f in SCORE_FIELDS:
        if not 1 <= int(d[f]) <= 5:
            raise RiskError("Scores go from 1 to 5.")
    if d["residual_likelihood"] * d["residual_impact"] > d["inherent_likelihood"] * d["inherent_impact"]:
        raise RiskError("The residual score (after controls) cannot be higher than the inherent score.")


@transaction.atomic
def create(*, user, data: dict, request=None) -> Risk:
    _check_scores(data)
    risk = Risk.objects.create(created_by=user, **data)
    RiskAssessment.objects.create(risk=risk, assessed_by=user, note="Initial assessment",
                                  **{f: data[f] for f in SCORE_FIELDS})
    audit(request, "risk_created", actor=user, object_type="risk", object_id=str(risk.pk), reference=risk.reference,
          detail=f"residual {risk.residual_score}")
    return risk


@transaction.atomic
def reassess(risk: Risk, *, user, scores: dict, controls: str, next_review, note: str, request=None) -> Risk:
    risk = Risk.objects.select_for_update().get(pk=risk.pk)
    if risk.status in (S.CLOSED, S.ACCEPTANCE_PENDING):
        raise RiskError("A closed risk, or one waiting for an acceptance decision, cannot be re-scored.")
    if not note.strip():
        raise RiskError("Say why the scores changed.")
    _check_scores(scores)
    before = risk.residual_score
    for f in SCORE_FIELDS:
        setattr(risk, f, scores[f])
    risk.controls, risk.next_review = controls, next_review
    if risk.status == S.ACCEPTED and risk.above_appetite and risk.residual_score > before:
        risk.status = S.OPEN  # got worse than what was accepted: must be decided again
    risk.save()
    RiskAssessment.objects.create(risk=risk, assessed_by=user, note=note.strip()[:500], **scores)
    audit(request, "risk_reassessed", actor=user, object_type="risk", object_id=str(risk.pk),
          reference=risk.reference, detail=f"residual {before} -> {risk.residual_score}")
    return risk


@transaction.atomic
def request_acceptance(risk: Risk, *, user, reason: str, request=None) -> Risk:
    """Accepting a risk above appetite needs the CEO; within appetite the risk manager decides."""
    risk = Risk.objects.select_for_update().get(pk=risk.pk)
    if risk.status not in (S.OPEN, S.MITIGATING):
        raise RiskError("Only an open risk can be accepted.")
    if not reason.strip():
        raise RiskError("Give the reason for accepting the risk.")
    risk.acceptance_reason = reason.strip()
    if not risk.above_appetite:
        risk.status = S.ACCEPTED
        risk.save()
        audit(request, "risk_accepted", actor=user, object_type="risk", object_id=str(risk.pk),
              reference=risk.reference, detail="within appetite")
        return risk
    req = approvals.create_request(
        kind="risk_acceptance", maker=user, request=request, payload={"risk": str(risk.pk)},
        summary=f"Accept risk {risk.reference} '{risk.title}' at residual score {risk.residual_score} "
                f"(appetite {settings.RISK_APPETITE_SCORE}): {risk.acceptance_reason[:200]}")
    risk.status, risk.approval_reference = S.ACCEPTANCE_PENDING, req.reference
    risk.save()
    return risk


def execute_acceptance(req, checker, request):
    risk = Risk.objects.select_for_update().get(pk=req.payload["risk"])
    if risk.status != S.ACCEPTANCE_PENDING:
        raise RiskError("Already decided.")
    risk.status = S.ACCEPTED
    risk.save(update_fields=["status", "updated_at"])
    audit(request, "risk_accepted", actor=checker, object_type="risk", object_id=str(risk.pk),
          reference=risk.reference, detail="above appetite, approved")
    return risk.reference


def acceptance_not_executed(req):
    Risk.objects.filter(pk=req.payload.get("risk"), status=S.ACCEPTANCE_PENDING).update(
        status=S.OPEN, updated_at=timezone.now())


def close(risk: Risk, *, user, reason: str, request=None) -> Risk:
    if risk.actions.filter(status=RiskAction.Status.OPEN).exists():
        raise RiskError("Finish or cancel the open actions first.")
    if risk.status == S.ACCEPTANCE_PENDING:
        raise RiskError("An acceptance decision is pending.")
    if not reason.strip():
        raise RiskError("Say why the risk no longer exists.")
    risk.status = S.CLOSED
    risk.save(update_fields=["status", "updated_at"])
    RiskAssessment.objects.create(risk=risk, assessed_by=user, note=("Closed: " + reason.strip())[:500],
                                  **{f: getattr(risk, f) for f in SCORE_FIELDS})
    audit(request, "risk_closed", actor=user, object_type="risk", object_id=str(risk.pk), reference=risk.reference)
    return risk


def add_action(risk: Risk, *, user, description: str, owner, due_date, request=None) -> RiskAction:
    if risk.status == S.CLOSED:
        raise RiskError("The risk is closed.")
    a = RiskAction.objects.create(risk=risk, description=description, owner=owner, due_date=due_date)
    if risk.status == S.OPEN:
        risk.status = S.MITIGATING
        risk.save(update_fields=["status", "updated_at"])
    audit(request, "risk_action_added", actor=user, object_type="risk", object_id=str(risk.pk),
          reference=risk.reference, detail=description[:255])
    return a


def complete_action(action: RiskAction, *, user, note: str, cancel=False, request=None) -> RiskAction:
    from core_apps.portal.rbac import has_perm

    if action.status != RiskAction.Status.OPEN:
        raise RiskError("This action is already finished.")
    if user != action.owner and not has_perm(user, "risk.manage"):
        raise RiskError("Only the action owner or the risk manager can finish it.")
    if cancel and not has_perm(user, "risk.manage"):
        raise RiskError("Only the risk manager can cancel an action.")
    if not note.strip():
        raise RiskError("Describe what was done (evidence).")
    action.status = RiskAction.Status.CANCELLED if cancel else RiskAction.Status.DONE
    action.completed_at, action.completion_note = timezone.now(), note.strip()[:500]
    action.save()
    audit(request, "risk_action_" + action.status, actor=user, object_type="risk", object_id=str(action.risk_id),
          reference=action.risk.reference, detail=action.description[:255])
    return action


def report_event(*, user, data: dict, request=None) -> LossEvent:
    if data["recovered"] > data["gross_loss"]:
        raise RiskError("The recovery cannot exceed the gross loss.")
    if data["discovered_on"] < data["occurred_on"]:
        raise RiskError("An event cannot be discovered before it happened.")
    if data["occurred_on"] > timezone.localdate():
        raise RiskError("The date is in the future.")
    e = LossEvent.objects.create(reported_by=user, branch=user.branch, **data)
    audit(request, "loss_event_reported", actor=user, object_type="loss_event", object_id=str(e.pk),
          reference=e.reference, detail=f"{e.gross_loss} {e.currency}")
    return e


def review_event(event: LossEvent, *, user, risk, root_cause: str, close_it: bool, request=None) -> LossEvent:
    if event.reported_by_id == user.pk:
        raise RiskError("Someone other than the reporter reviews the event.")
    if not root_cause.strip():
        raise RiskError("Give the root cause.")
    event.risk, event.root_cause, event.reviewed_by = risk, root_cause.strip(), user
    event.status = LossEvent.Status.CLOSED if close_it else LossEvent.Status.REVIEWED
    event.save()
    audit(request, "loss_event_reviewed", actor=user, object_type="loss_event", object_id=str(event.pk),
          reference=event.reference)
    return event


# ------------------------------------------------------------------ key risk indicators
def _kri(name, value, amber, red, unit="", higher_is_worse=True, note=""):
    v = Decimal(str(value))
    if higher_is_worse:
        level = "red" if v >= red else "amber" if v >= amber else "green"
    else:
        level = "red" if v <= red else "amber" if v <= amber else "green"
    return {"name": name, "value": value, "unit": unit, "amber": amber, "red": red, "level": level, "note": note}


def key_risk_indicators() -> list[dict]:
    """Read live from the books. Thresholds in RISK_KRI_THRESHOLDS can be tuned per indicator."""
    from django.db.models import Sum

    from core_apps.aml.models import AMLAlert
    from core_apps.approvals.models import ApprovalRequest
    from core_apps.lending.models import Loan
    from core_apps.portal.models import AuditEvent
    from core_apps.teller.models import TillSession

    t = settings.RISK_KRI_THRESHOLDS
    now = timezone.now()
    week = now - timedelta(days=7)
    out = []

    variances = 0
    for s in TillSession.objects.filter(closed_at__gte=now - timedelta(days=30)).exclude(variance={}):
        if any(Decimal(str(v)) != 0 for v in s.variance.values()):
            variances += 1
    out.append(_kri("Till sessions with a cash difference (30 days)", variances, *t["till_variances"]))

    failed = AuditEvent.objects.filter(created_at__gte=week, success=False,
                                       action__in=["login_failed", "login_denied", "login_locked", "mfa_failed", "mfa_locked_out"]).count()
    out.append(_kri("Failed staff sign-ins (7 days)", failed, *t["failed_logins"]))

    denied = AuditEvent.objects.filter(created_at__gte=week, action="access_denied").count()
    out.append(_kri("Access denied to staff pages (7 days)", denied, *t["access_denied"]))

    old = ApprovalRequest.objects.filter(status="pending", created_at__lt=now - timedelta(days=2)).count()
    out.append(_kri("Approvals waiting more than 2 days", old, *t["stale_approvals"]))

    aml_open = AMLAlert.objects.filter(status__in=["new", "under_review", "escalated"],
                                       created_at__lt=now - timedelta(days=10)).count()
    out.append(_kri("AML alerts open more than 10 days", aml_open, *t["aml_backlog"]))

    active = Loan.objects.filter(status=Loan.Status.ACTIVE)
    total = active.aggregate(s=Sum("outstanding_principal"))["s"] or Decimal(0)
    npl = active.filter(classification__in=["substandard", "doubtful", "loss"]).aggregate(
        s=Sum("outstanding_principal"))["s"] or Decimal(0)
    npl_pct = (npl / total * 100).quantize(Decimal("0.1")) if total else Decimal(0)
    out.append(_kri("Non-performing loans", npl_pct, *t["npl_percent"], unit="%",
                    note="All currencies added at face value"))

    try:
        from core_apps.treasury.services import positions

        usage = max((p["usage"] for p in positions() if p["usage"] is not None), default=Decimal(0))
    except Exception:  # noqa: BLE001  (no rates yet)
        usage = Decimal(0)
    out.append(_kri("Highest FX position, % of its limit", usage, *t["fx_limit_usage"], unit="%"))

    overdue = RiskAction.objects.filter(status=RiskAction.Status.OPEN, due_date__lt=timezone.localdate()).count()
    out.append(_kri("Overdue risk actions", overdue, *t["overdue_actions"]))

    losses = LossEvent.objects.filter(occurred_on__gte=timezone.localdate() - timedelta(days=90),
                                      near_miss=False).count()
    out.append(_kri("Loss events (90 days)", losses, *t["loss_events"]))
    return out


def heat_map(qs) -> list[dict]:
    """5x5 counts of residual scores; rows impact 5..1, columns likelihood 1..5."""
    from .models import rating

    grid = [[0] * 5 for _ in range(5)]
    for r in qs:
        grid[5 - r.residual_impact][r.residual_likelihood - 1] += 1
    return [{"impact": 5 - i, "cells": [{"count": n, "rating": rating((5 - i) * (j + 1))} for j, n in enumerate(row)]}
            for i, row in enumerate(grid)]
