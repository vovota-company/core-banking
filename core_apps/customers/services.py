from datetime import date

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core_apps.portal.audit import audit

from .models import Customer, KYCCase


class KYCError(Exception):
    pass


def find_duplicate(*, first_name, last_name, date_of_birth, id_number, email):
    """FRS 3.2: possible duplicates by ID number or name + date of birth."""
    match = (KYCCase.objects.filter(id_number__iexact=id_number).exclude(customer__email__iexact=email)
             .select_related("customer").first())
    if match:
        return match.customer
    if date_of_birth:
        return Customer.objects.filter(first_name__iexact=first_name, last_name__iexact=last_name,
                                       date_of_birth=date_of_birth).exclude(email__iexact=email).first()
    return None


def _add_years(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:  # 29 Feb
        return d.replace(year=d.year + years, day=28)


@transaction.atomic
def capture(*, maker, user_data, case_data, request=None) -> KYCCase:
    """Create the customer record (CIF) and its KYC case. No login is created: the customer registers in
    the mobile app with the same email, and a banker then links that login to the account."""
    if not (case_data.get("id_document_image") and case_data.get("signature_image")):
        raise KYCError("Upload the ID / passport picture and the signature picture.")
    dup = find_duplicate(email=user_data["email"], id_number=case_data["id_number"], **{
        k: user_data.get(k) for k in ("first_name", "last_name", "date_of_birth")})
    customer = Customer.objects.create(branch=maker.branch, created_by=maker, **user_data)
    case = KYCCase.objects.create(customer=customer, captured_by=maker, branch=maker.branch, duplicate_of=dup,
                                  **case_data)
    audit(request, "kyc_captured", actor=maker, object_type="kyc", object_id=str(case.pk), reference=case.reference,
          detail=f"customer {customer.email}" + (" (possible duplicate)" if dup else ""))
    return case


@transaction.atomic
def review(case: KYCCase, analyst, data, request=None) -> KYCCase:
    case = KYCCase.objects.select_for_update().get(pk=case.pk)
    if case.status != KYCCase.Status.PENDING_REVIEW:
        raise KYCError("This case is not awaiting analyst review.")
    if analyst.pk == case.captured_by_id:
        raise KYCError("You captured this application, so you cannot review it (segregation of duties).")
    if data["documents_verified"] and not case.has_documents:
        raise KYCError("The ID / passport and signature pictures are missing, so documents cannot be verified.")
    if data["documents_verified"] and (data["risk_rating"] == "high" or data["is_pep"]) and not data["edd_completed"]:
        raise KYCError("High-risk and PEP customers need enhanced due diligence before the case can proceed.")
    case.documents_verified = data["documents_verified"]
    case.screening_result, case.screening_notes = data["screening_result"], data["screening_notes"]
    case.is_pep, case.risk_rating = data["is_pep"], data["risk_rating"]
    case.edd_completed, case.review_notes = data["edd_completed"], data["review_notes"]
    case.duplicate_reviewed = bool(case.duplicate_of_id) and data["duplicate_reviewed"] or not case.duplicate_of_id
    case.reviewed_by, case.reviewed_at = analyst, timezone.now()

    S = KYCCase.Status
    if not case.documents_verified:
        case.status = S.INFO_REQUESTED
    elif (case.screening_result in (KYCCase.Screening.CONFIRMED, KYCCase.Screening.POTENTIAL)
          or case.needs_edd):
        case.status = S.PENDING_APPROVAL
    else:
        case.status, case.decided_by, case.decided_at = S.VERIFIED, analyst, timezone.now()
        case.decision_note = "Standard due diligence completed."
        case.next_review_date = _add_years(date.today(), settings.KYC_REVIEW_YEARS[case.risk_rating])
    case.save()
    audit(request, "kyc_reviewed", actor=analyst, object_type="kyc", object_id=str(case.pk),
          reference=case.reference, detail=f"{case.status}; risk={case.risk_rating}; screening={case.screening_result}")
    return case


@transaction.atomic
def decide(case: KYCCase, approver, *, approve: bool, note: str, request=None) -> KYCCase:
    case = KYCCase.objects.select_for_update().get(pk=case.pk)
    if case.status != KYCCase.Status.PENDING_APPROVAL:
        raise KYCError("This case is not awaiting compliance approval.")
    if approver.pk in (case.captured_by_id, case.reviewed_by_id):
        raise KYCError("You took part in this case, so you cannot decide it (segregation of duties).")
    note = (note or "").strip()
    if not note:
        raise KYCError("A rationale is required.")
    if approve and case.screening_result == KYCCase.Screening.CONFIRMED:
        raise KYCError("A confirmed sanctions match cannot be approved; it can only be rejected.")
    if approve and case.needs_edd and not case.edd_completed:
        raise KYCError("Enhanced due diligence has not been completed.")
    S = KYCCase.Status
    case.status = S.VERIFIED if approve else S.REJECTED
    case.decided_by, case.decided_at, case.decision_note = approver, timezone.now(), note[:500]
    if approve:
        case.next_review_date = _add_years(date.today(), settings.KYC_REVIEW_YEARS[case.risk_rating])
    case.save()
    audit(request, "kyc_approved" if approve else "kyc_rejected", actor=approver, object_type="kyc",
          object_id=str(case.pk), reference=case.reference, detail=note)
    return case


@transaction.atomic
def resubmit(case: KYCCase, maker, request=None, *, id_document_image=None, signature_image=None) -> KYCCase:
    case = KYCCase.objects.select_for_update().get(pk=case.pk)
    if case.status != KYCCase.Status.INFO_REQUESTED:
        raise KYCError("Only cases with a request for information can be resubmitted.")
    replaced = []
    if id_document_image:
        case.id_document_image = id_document_image
        replaced.append("ID picture")
    if signature_image:
        case.signature_image = signature_image
        replaced.append("signature")
    if not case.has_documents:
        raise KYCError("Upload the ID / passport picture and the signature picture before resubmitting.")
    case.status = KYCCase.Status.PENDING_REVIEW
    case.save()
    audit(request, "kyc_resubmitted", actor=maker, object_type="kyc", object_id=str(case.pk), reference=case.reference,
          detail=("replaced " + ", ".join(replaced)) if replaced else "")
    return case
