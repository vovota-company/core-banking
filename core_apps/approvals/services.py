from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import APIException

from core_apps.portal.audit import audit
from core_apps.portal.rbac import has_perm

from .models import ApprovalRequest
from .registry import KINDS


class ApprovalError(Exception):
    """A request cannot be decided (wrong state, own request, outside authority...)."""


def create_request(*, kind, maker, summary, payload, request=None, amount=None, currency="") -> ApprovalRequest:
    if kind not in KINDS:
        raise ApprovalError(f"Unknown approval kind {kind}.")
    req = ApprovalRequest.objects.create(
        kind=kind, summary=summary[:255], payload=payload, amount=amount, currency=currency,
        branch=maker.branch, maker=maker,
    )
    audit(request, "approval_requested", actor=maker, object_type="approval", object_id=str(req.pk),
          reference=req.reference, detail=f"{kind}: {summary}")
    return req


def can_decide(user, req: ApprovalRequest) -> tuple[bool, str]:
    kind = KINDS.get(req.kind)
    if kind is None:
        return False, "Unknown request type."
    if req.status != ApprovalRequest.Status.PENDING:
        return False, "Already decided."
    if req.maker_id == user.pk:
        return False, "You cannot approve your own request (segregation of duties)."
    if not has_perm(user, kind.approve_perm):
        return False, "Outside your authority."
    if req.branch_id and not has_perm(user, "approvals.any_branch") and user.branch_id != req.branch_id:
        return False, "This request belongs to another branch."
    return True, ""


def pending_for(user):
    """Pending requests this user is allowed to decide (own requests excluded)."""
    kinds = [k.code for k in KINDS.values() if has_perm(user, k.approve_perm)]
    if not kinds:
        return ApprovalRequest.objects.none()
    qs = ApprovalRequest.objects.filter(status=ApprovalRequest.Status.PENDING, kind__in=kinds).exclude(maker=user)
    if not has_perm(user, "approvals.any_branch"):
        qs = qs.filter(Q(branch=user.branch) | Q(branch__isnull=True)) if user.branch_id else qs.filter(branch__isnull=True)
    return qs.select_related("maker", "branch")


def decide(req_id, checker, *, approve: bool, comment: str = "", request=None) -> ApprovalRequest:
    """Approve (and execute atomically) or reject. Raises ApprovalError if not permitted."""
    with transaction.atomic():
        req = ApprovalRequest.objects.select_for_update().select_related("maker", "branch").get(pk=req_id)
        ok, why = can_decide(checker, req)
        if not ok:
            audit(request, "approval_denied", actor=checker, success=False, object_type="approval",
                  object_id=str(req.pk), reference=req.reference, failure_reason=why)
            raise ApprovalError(why)
        comment = (comment or "").strip()
        if not approve and not comment:
            raise ApprovalError("A reason is required to reject a request.")
        req.checker, req.decided_at, req.decision_comment = checker, timezone.now(), comment[:500]
        if not approve:
            req.status = ApprovalRequest.Status.REJECTED
            req.save()
            audit(request, "approval_rejected", actor=checker, object_type="approval", object_id=str(req.pk),
                  reference=req.reference, detail=comment)
            _not_executed(req)
            return req
        try:
            with transaction.atomic():  # rolls back any partial execution if it fails
                result = KINDS[req.kind].executor(req, checker, request)
        except (APIException, ApprovalError, ValueError) as exc:
            detail = getattr(exc, "detail", None)
            reason = str(detail if detail is not None else exc)
            req.status, req.failure_reason = ApprovalRequest.Status.FAILED, reason[:255]
            req.save()
            audit(request, "approval_failed", actor=checker, success=False, object_type="approval",
                  object_id=str(req.pk), reference=req.reference, failure_reason=reason)
            _not_executed(req)
            return req
        req.status, req.result_reference = ApprovalRequest.Status.APPROVED, str(result or "")[:40]
        req.save()
        audit(request, "approval_approved", actor=checker, object_type="approval", object_id=str(req.pk),
              reference=req.reference, detail=f"{req.kind} -> {req.result_reference}")
        return req


def _not_executed(req: ApprovalRequest) -> None:
    hook = KINDS[req.kind].on_not_executed
    if hook is not None:
        hook(req)
