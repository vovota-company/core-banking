"""Staff portal: SWIFT / ISO 20022 pacs.008 payments.

Who does what (see core_apps/portal/rbac.py):
* payments.view     – Payments Officer, Head of Operations, Compliance Officer, MLRO, Internal Auditor:
                      list payments, translate (read) a message, download the XML or a readable PDF.
* payments.initiate – Payments Officer: prepare an outgoing payment; record it as sent through SWIFT.
* payments.receive  – Payments Officer: import incoming SWIFT files (pacs.008, pacs.002, ...); request the credit
                      to the beneficiary, decline a payment, request a refund of a payment the other bank rejected.
* payments.approve  – Head of Operations: release outgoing payments, approve incoming credits and refunds.
"""

from io import BytesIO

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from core_apps.common.exceptions import BankingError
from core_apps.mandates import services as mandates
from core_apps.portal.audit import audit
from core_apps.portal.rbac import has_perm, require_perm

from . import iso20022 as iso
from . import services
from .forms import (BankTransferForm, BookingForm, CorrespondentForm, CreditForm, DeclineForm, NoticeToReceiveForm,
                    OutgoingPaymentForm, RecallForm, RefuseRecallForm, ReturnForm, TransmittedForm, VostroStatementForm,
                    XmlUploadForm)
from .models import CorrespondentAccount, Payment, StatementEntry, SwiftMessage

S = Payment.Status


def _translation(payment: Payment):
    if not payment.xml:  # a bank transfer gets its message when it is released
        return [], ""
    try:
        return iso.translate_any(payment.xml)[1], ""
    except iso.IsoError as exc:  # stored messages were validated on the way in; this is defensive
        return [], str(exc)


@require_perm("payments.view")
def payment_list(request):
    qs = Payment.objects.select_related("account", "created_by")
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(reference__icontains=q) | Q(message_id__icontains=q) | Q(uetr__icontains=q)
                       | Q(end_to_end_id__icontains=q) | Q(debtor_name__icontains=q) | Q(creditor_name__icontains=q)
                       | Q(account__account_number=q))
    direction, status = request.GET.get("direction", ""), request.GET.get("status", "")
    if direction:
        qs = qs.filter(direction=direction)
    if status:
        qs = qs.filter(status=status)
    page = Paginator(qs, 40).get_page(request.GET.get("page"))
    return render(request, "payments/list.html", {
        "page": page, "q": q, "direction": direction, "status": status,
        "directions": Payment.Direction.choices, "statuses": Payment.Status.choices,
    })


@require_perm("payments.view")
def payment_detail(request, reference):
    payment = get_object_or_404(
        Payment.objects.select_related("account__customer", "transaction", "created_by", "approved_by",
                                       "transmitted_by"), reference=reference)
    sections, error = _translation(payment)
    audit(request, "payment_viewed", object_type="payment", object_id=str(payment.pk), reference=payment.reference)
    user = request.user
    ctx = {"payment": payment, "sections": sections, "error": error}
    if payment.kind == Payment.Kind.BANK and payment.direction == Payment.Direction.INCOMING \
            and payment.status in (S.RECEIVED, S.FAILED, S.REJECTED) and has_perm(user, "payments.receive"):
        ctx["booking_form"] = BookingForm()
    elif payment.direction == Payment.Direction.INCOMING and payment.status in (S.RECEIVED, S.FAILED, S.REJECTED) \
            and has_perm(user, "payments.receive"):
        ctx["credit_form"] = CreditForm(initial={"account_number": payment.account.account_number
                                                 if payment.account_id else ""})
    if payment.direction == Payment.Direction.INCOMING and payment.status in (S.RECEIVED, S.FAILED, S.REJECTED) \
            and has_perm(user, "payments.receive"):
        ctx["decline_form"] = DeclineForm()
    if payment.status in (S.REJECTED_REMOTE, S.RETURNED_REMOTE) and has_perm(user, "payments.receive"):
        ctx["can_refund"] = True
    if payment.direction == Payment.Direction.INCOMING and payment.kind == Payment.Kind.CUSTOMER \
            and payment.status in services.RETURNABLE \
            and has_perm(user, "payments.receive"):
        ctx["return_form"] = ReturnForm(initial={"reason_code": "FOCR"} if payment.cancellation_status == "received" else None)
        if payment.cancellation_status == Payment.Cancellation.RECEIVED:
            ctx["refuse_form"] = RefuseRecallForm()
    if payment.direction == Payment.Direction.OUTGOING and payment.status in (S.TRANSMITTED, S.COMPLETED) \
            and payment.cancellation_status not in ("requested", "pending") and has_perm(user, "payments.initiate"):
        ctx["recall_form"] = RecallForm()
    if payment.status == S.RELEASED and has_perm(user, "payments.initiate"):
        ctx["transmit_form"] = TransmittedForm()
    ctx["swift_messages"] = payment.messages.all()
    if payment.received_in_id:
        ctx["received_in"] = payment.received_in
    return render(request, "payments/detail.html", ctx)


@require_perm("payments.view")
def download_xml(request, reference):
    payment = get_object_or_404(Payment, reference=reference)
    audit(request, "payment_downloaded", object_type="payment", object_id=str(payment.pk),
          reference=payment.reference, detail="xml")
    resp = HttpResponse(payment.xml, content_type="application/xml; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="{payment.outbox_filename}"'
    return resp


def _pdf(title: str, subtitle: str, sections) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from xml.sax.saxutils import escape

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=15 * mm,
                            bottomMargin=15 * mm, title=title)
    st = getSampleStyleSheet()
    small = st["BodyText"].clone("small", fontSize=8, leading=10)
    story = [Paragraph(escape(title), st["Title"]), Paragraph(escape(subtitle), st["Normal"]), Spacer(1, 6 * mm)]
    for section in sections:
        story.append(Paragraph(escape(section["title"]), st["Heading3"]))
        rows = [[Paragraph(escape(l), small), Paragraph(escape(str(v)), small), Paragraph(escape(e), small)]
                for l, v, e in section["rows"]]
        table = Table(rows, colWidths=[45 * mm, 60 * mm, 75 * mm])
        table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
                                   ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                   ("BACKGROUND", (0, 0), (0, -1), colors.whitesmoke)]))
        story += [table, Spacer(1, 4 * mm)]
    doc.build(story)
    return buf.getvalue()


@require_perm("payments.view")
def download_readable(request, reference):
    payment = get_object_or_404(Payment, reference=reference)
    sections, error = _translation(payment)
    if error:
        messages.error(request, error)
        return redirect("payments:detail", reference=reference)
    audit(request, "payment_downloaded", object_type="payment", object_id=str(payment.pk),
          reference=payment.reference, detail="readable pdf")
    pdf = _pdf(f"pacs.008 {payment.reference}",
               f"{payment.get_direction_display()} payment · {payment.get_status_display()} · "
               f"SHA-256 of the XML {payment.xml_sha256}", sections)
    resp = HttpResponse(pdf, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="pacs008_{payment.reference}_readable.pdf"'
    return resp


@require_perm("payments.view")
def translate(request):
    """Read any supported ISO 20022 file in plain language. Nothing is stored and no money moves."""
    form = XmlUploadForm(request.POST or None, request.FILES or None)
    sections, error = None, ""
    if request.method == "POST" and form.is_valid():
        try:
            _definition, sections = iso.translate_any(form.data_bytes)
        except iso.IsoError as exc:
            error = str(exc)
        audit(request, "payment_translated", success=not error, object_type="payment",
              detail=form.cleaned_data["file"].name[:120], failure_reason=error)
        if sections is not None and request.POST.get("as") == "pdf":
            resp = HttpResponse(_pdf("ISO 20022 translation", form.cleaned_data["file"].name, sections),
                                content_type="application/pdf")
            resp["Content-Disposition"] = 'attachment; filename="iso20022_readable.pdf"'
            return resp
    return render(request, "payments/translate.html", {"form": form, "sections": sections, "error": error})


@require_perm("payments.initiate")
def new_outgoing(request):
    form = OutgoingPaymentForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            note = mandates.check(form.account, d["amount"], d["signed_by"])
            if note:
                audit(request, "mandate_checked", object_type="account", object_id=str(form.account.pk),
                      reference=form.account.account_number, detail=note[:255])
            payment = services.prepare_outgoing(
                maker=request.user, account=form.account, amount=d["amount"], creditor_name=d["creditor_name"],
                creditor_account=d["creditor_account"], creditor_bic=d["creditor_bic"],
                creditor_country=d["creditor_country"], creditor_address=d["creditor_address"],
                correspondent_bic=d["correspondent_bic"], charge_bearer=d["charge_bearer"],
                remittance_info=d["remittance_info"], end_to_end_id=d["end_to_end_id"], purpose=d["purpose"],
                customer_instruction_ref=d["customer_instruction_ref"], settlement=d["settlement"],
                correspondent=d["nostro"], allow_duplicate=d["confirm_not_duplicate"], request=request)
        except services.DuplicateSuspected as exc:
            form.add_error("confirm_not_duplicate", str(exc.detail))
        except mandates.MandateError as exc:
            form.add_error("signed_by", str(exc.detail))
        except BankingError as exc:
            form.add_error(None, str(exc.detail))
        else:
            if payment.status == S.ON_HOLD:
                messages.warning(request, f"Payment {payment.reference} is held: the beneficiary is a possible "
                                          "sanctions match. Compliance must review it before it can be released.")
            else:
                messages.success(request, f"Payment {payment.reference} prepared and sent for release approval "
                                          f"({payment.approval_reference}). Nothing is debited until a different, "
                                          "authorised person approves it.")
            return redirect("payments:detail", reference=payment.reference)
    return render(request, "payments/new.html", {"form": form})


@require_perm("payments.receive")
def import_incoming(request):
    """Import any incoming SWIFT file the bank handles; what it does depends on the message type."""
    form = XmlUploadForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        name = form.cleaned_data["file"].name
        try:
            result = services.import_message(maker=request.user, data=form.data_bytes, filename=name, request=request)
        except iso.IsoError as exc:
            audit(request, "payment_import_refused", success=False, object_type="swift_message", detail=name[:120],
                  failure_reason=str(exc))
            form.add_error("file", str(exc))
        else:
            if result.skipped:
                messages.warning(request, "Already imported, skipped: " + "; ".join(result.skipped))
            for line in result.lines:
                messages.info(request, line)
            if result.message.msg_type == "pacs.008" and len(result.payments) == 1:
                return redirect("payments:detail", reference=result.payments[0].reference)
            return redirect("payments:message", reference=result.message.reference)
    return render(request, "payments/import.html", {"form": form})


@require_POST
@require_perm("payments.receive")
def request_credit(request, reference):
    payment = get_object_or_404(Payment, reference=reference)
    if payment.kind == Payment.Kind.BANK:
        form = BookingForm(request.POST)
        try:
            if not form.is_valid():
                raise services.PaymentError("Choose the GL account.")
            payment = services.request_booking(payment, maker=request.user, gl_account=form.cleaned_data["gl_account"],
                                               request=request)
        except BankingError as exc:
            messages.error(request, str(exc.detail))
        else:
            messages.success(request, f"Booking sent for approval ({payment.approval_reference}).")
        return redirect("payments:detail", reference=reference)
    form = CreditForm(request.POST)
    if not form.is_valid():
        for errors in form.errors.values():
            messages.error(request, " ".join(errors))
        return redirect("payments:detail", reference=reference)
    try:
        payment = services.request_credit(payment, maker=request.user, account=form.account, request=request)
    except BankingError as exc:
        messages.error(request, str(exc.detail))
    else:
        messages.success(request, f"Credit sent for approval ({payment.approval_reference}). The account is "
                                  "credited only after a different, authorised person approves it.")
    return redirect("payments:detail", reference=reference)


@require_POST
@require_perm("payments.initiate")
def mark_transmitted(request, reference):
    payment = get_object_or_404(Payment, reference=reference)
    form = TransmittedForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Enter the reference the SWIFT interface gave for this message.")
        return redirect("payments:detail", reference=reference)
    message = payment.messages.filter(msg_type="pacs.008", status=SwiftMessage.Status.QUEUED).first()
    try:
        if message is None:
            raise services.PaymentError("This payment has no message waiting in the outbox.")
        services.mark_transmitted(message, user=request.user, swift_ack_ref=form.cleaned_data["swift_ack_ref"],
                                  request=request)
    except BankingError as exc:
        messages.error(request, str(exc.detail))
    else:
        messages.success(request, "Recorded as sent through SWIFT.")
    return redirect("payments:detail", reference=reference)


@require_perm("payments.initiate", "payments.approve")
def outbox(request):
    items = SwiftMessage.objects.filter(direction=SwiftMessage.Direction.OUTGOING,
                                        status=SwiftMessage.Status.QUEUED).select_related("payment", "created_by")
    return render(request, "payments/outbox.html", {"items": items.order_by("created_at")})


@require_POST
@require_perm("payments.receive")
def decline(request, reference):
    payment = get_object_or_404(Payment, reference=reference)
    form = DeclineForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Choose a reason code; details may use only the SWIFT character set.")
        return redirect("payments:detail", reference=reference)
    try:
        services.decline_incoming(payment, user=request.user, reason_code=form.cleaned_data["reason_code"],
                                  reason_text=form.cleaned_data["reason_text"], request=request)
    except BankingError as exc:
        messages.error(request, str(exc.detail))
    else:
        messages.success(request, "Declined. A pacs.002 rejection is in the SWIFT outbox for the sending bank.")
    return redirect("payments:detail", reference=reference)


@require_POST
@require_perm("payments.receive")
def refund(request, reference):
    payment = get_object_or_404(Payment, reference=reference)
    try:
        payment = services.request_refund(payment, maker=request.user, request=request)
    except BankingError as exc:
        messages.error(request, str(exc.detail))
    else:
        messages.success(request, f"Refund sent for approval ({payment.approval_reference}).")
    return redirect("payments:detail", reference=reference)


# ------------------------------------------------------------------ SWIFT messages (all types)
@require_perm("payments.view")
def message_list(request):
    qs = SwiftMessage.objects.select_related("payment", "created_by")
    direction, msg_type, status = (request.GET.get(k, "") for k in ("direction", "type", "status"))
    q = request.GET.get("q", "").strip()
    if direction:
        qs = qs.filter(direction=direction)
    if msg_type:
        qs = qs.filter(msg_type=msg_type)
    if status:
        qs = qs.filter(status=status)
    if q:
        qs = qs.filter(Q(reference__icontains=q) | Q(message_id__icontains=q) | Q(counterparty_bic__icontains=q)
                       | Q(payment__reference__icontains=q))
    page = Paginator(qs, 40).get_page(request.GET.get("page"))
    types = sorted(set(iso.DESCRIPTIONS))
    return render(request, "payments/messages.html", {
        "page": page, "q": q, "direction": direction, "type": msg_type, "status": status, "types": types,
        "directions": SwiftMessage.Direction.choices, "statuses": SwiftMessage.Status.choices})


@require_perm("payments.view")
def message_detail(request, reference):
    message = get_object_or_404(SwiftMessage.objects.select_related("payment", "created_by", "transmitted_by"),
                                reference=reference)
    try:
        _definition, sections = iso.translate_any(message.xml)
        error = ""
    except iso.IsoError as exc:
        sections, error = [], str(exc)
    audit(request, "swift_message_viewed", object_type="swift_message", object_id=str(message.pk),
          reference=message.reference)
    ctx = {"message": message, "sections": sections, "error": error,
           "received_payments": message.received_payments.all()}
    if message.status == SwiftMessage.Status.QUEUED and has_perm(request.user, "payments.initiate"):
        ctx["transmit_form"] = TransmittedForm()
    return render(request, "payments/message.html", ctx)


@require_perm("payments.view")
def message_xml(request, reference):
    message = get_object_or_404(SwiftMessage, reference=reference)
    audit(request, "swift_message_downloaded", object_type="swift_message", object_id=str(message.pk),
          reference=message.reference)
    resp = HttpResponse(message.xml, content_type="application/xml; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="{message.filename}"'
    return resp


@require_POST
@require_perm("payments.initiate")
def message_transmitted(request, reference):
    message = get_object_or_404(SwiftMessage, reference=reference)
    form = TransmittedForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Enter the reference the SWIFT interface gave for this message.")
        return redirect("payments:message", reference=reference)
    try:
        services.mark_transmitted(message, user=request.user, swift_ack_ref=form.cleaned_data["swift_ack_ref"],
                                  request=request)
    except BankingError as exc:
        messages.error(request, str(exc.detail))
    else:
        messages.success(request, "Recorded as sent through SWIFT.")
    return redirect("payments:message", reference=reference)


def _reason_action(request, reference, form_class, action, success):
    payment = get_object_or_404(Payment, reference=reference)
    form = form_class(request.POST)
    if not form.is_valid():
        messages.error(request, "Choose a reason code; details may use only the SWIFT character set.")
        return redirect("payments:detail", reference=reference)
    try:
        action(payment, form.cleaned_data)
    except BankingError as exc:
        messages.error(request, str(exc.detail))
    else:
        messages.success(request, success)
    return redirect("payments:detail", reference=reference)


@require_POST
@require_perm("payments.receive")
def return_payment(request, reference):
    return _reason_action(
        request, reference, ReturnForm,
        lambda p, d: services.request_return(p, maker=request.user, reason_code=d["reason_code"],
                                             reason_text=d["reason_text"], request=request),
        "Return sent for approval. Once approved, a pacs.004 goes to the sending bank.")


@require_POST
@require_perm("payments.receive")
def refuse_recall(request, reference):
    return _reason_action(
        request, reference, RefuseRecallForm,
        lambda p, d: services.refuse_cancellation(p, user=request.user, reason_code=d["reason_code"],
                                                  reason_text=d["reason_text"], request=request),
        "Recall refused. A camt.029 answer is in the SWIFT outbox.")


@require_POST
@require_perm("payments.initiate")
def recall(request, reference):
    return _reason_action(
        request, reference, RecallForm,
        lambda p, d: services.request_cancellation(p, user=request.user, reason_code=d["reason_code"],
                                                   reason_text=d["reason_text"], request=request),
        "Recall requested. A camt.056 is in the SWIFT outbox for the receiving bank.")



# ------------------------------------------------------------------ bank-to-bank and correspondents
@require_perm("payments.bank_transfer")
def new_bank_transfer(request):
    form = BankTransferForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            payment = services.prepare_bank_transfer(
                maker=request.user, correspondent=d["nostro"], amount=d["amount"], creditor_bic=d["creditor_bic"],
                creditor_account=d["creditor_account"], gl_account=d["gl_account"],
                remittance_info=d["remittance_info"], document_ref=d["document_ref"], request=request)
        except BankingError as exc:
            form.add_error(None, str(exc.detail))
        else:
            messages.success(request, f"Bank transfer {payment.reference} sent for release approval "
                                      f"({payment.approval_reference}).")
            return redirect("payments:detail", reference=payment.reference)
    return render(request, "payments/bank_transfer.html", {"form": form})


@require_perm("payments.bank_transfer")
def notice_to_receive(request):
    form = NoticeToReceiveForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            msg = services.send_notice_to_receive(
                user=request.user, correspondent=d["nostro"], amount=d["amount"], value_date=d["value_date"],
                debtor_agent_bic=d["debtor_agent_bic"], uetr=d["uetr"], info=d["info"], request=request)
        except BankingError as exc:
            form.add_error(None, str(exc.detail))
        else:
            messages.success(request, f"camt.057 {msg.reference} is in the SWIFT outbox.")
            return redirect("payments:message", reference=msg.reference)
    return render(request, "payments/notice.html", {"form": form})


@require_perm("payments.reconcile")
def vostro_statement(request):
    form = VostroStatementForm(request.POST or request.GET or None)
    preview = None
    if form.is_bound and form.is_valid():
        d = form.cleaned_data
        try:
            if request.method == "POST" and request.POST.get("action") == "send":
                msg = services.send_vostro_statement(user=request.user, correspondent=d["vostro"],
                                                     from_date=d["from_date"], to_date=d["to_date"], request=request)
                messages.success(request, f"camt.053 {msg.reference} is in the SWIFT outbox.")
                return redirect("payments:message", reference=msg.reference)
            opening, lines, closing = services.vostro_movements(d["vostro"], d["from_date"], d["to_date"])
            preview = {"opening": opening, "lines": lines, "closing": closing, "corr": d["vostro"]}
        except BankingError as exc:
            form.add_error(None, str(exc.detail))
    return render(request, "payments/vostro_statement.html", {"form": form, "preview": preview})


@require_perm("payments.view", "payments.correspondents")
def correspondents(request):
    can_manage = has_perm(request.user, "payments.correspondents")
    form = CorrespondentForm(request.POST or None) if can_manage else None
    if request.method == "POST":
        if not can_manage:
            return render(request, "portal/forbidden.html", status=403)
        if "toggle" in request.POST:
            acct = get_object_or_404(CorrespondentAccount, pk=request.POST["toggle"])
            acct.is_active = not acct.is_active
            acct.save(update_fields=["is_active", "updated_at"])
            audit(request, "correspondent_toggled", object_type="correspondent", object_id=str(acct.pk),
                  detail=f"{acct} active={acct.is_active}")
            return redirect("payments:correspondents")
        if form.is_valid():
            acct = form.save(commit=False)
            acct.created_by = request.user
            acct.save()
            audit(request, "correspondent_added", object_type="correspondent", object_id=str(acct.pk), detail=str(acct))
            messages.success(request, f"{acct} added.")
            return redirect("payments:correspondents")
    return render(request, "payments/correspondents.html", {
        "items": CorrespondentAccount.objects.all(), "form": form, "can_manage": can_manage})



@require_perm("payments.view", "payments.reconcile")
def reconcile(request, pk):
    corr = get_object_or_404(CorrespondentAccount, pk=pk)
    can = has_perm(request.user, "payments.reconcile")
    if request.method == "POST":
        if not can:
            return render(request, "portal/forbidden.html", status=403)
        entry = get_object_or_404(StatementEntry, pk=request.POST.get("entry"), statement__correspondent=corr)
        try:
            if request.POST.get("action") == "match":
                services.match_entry(entry, payment_reference=request.POST.get("payment", ""), user=request.user,
                                     request=request)
                messages.success(request, "Entry matched.")
            else:
                services.explain_entry(entry, user=request.user, explanation=request.POST.get("explanation", ""),
                                       book_to_gl=request.POST.get("book_to_gl", ""), request=request)
                messages.success(request, "Entry explained.")
        except BankingError as exc:
            messages.error(request, str(exc.detail))
        return redirect("payments:reconcile", pk=corr.pk)
    data = services.reconciliation(corr)
    rows = [(e, [p for p, amount in services._candidates(corr, e) if amount == e.amount]) for e in data["open_entries"]]
    from .forms import _gl_choices

    return render(request, "payments/reconcile.html", {"corr": corr, "rows": rows, "can": can,
                                                       "gl_choices": _gl_choices(), **data})



# ------------------------------------------------------------------ sanctions screening
@require_perm("aml.investigate")
def screening_queue(request):
    if request.method == "POST":
        payment = get_object_or_404(Payment, reference=request.POST.get("payment"))
        try:
            services.decide_screening(payment, user=request.user, clear=request.POST.get("decision") == "clear",
                                      note=request.POST.get("note", ""), request=request)
        except BankingError as exc:
            messages.error(request, str(exc.detail))
        else:
            messages.success(request, f"Decision recorded for {payment.reference}.")
        return redirect("payments:screening")
    held = Payment.objects.filter(screening_status=Payment.Screening.HIT).select_related("created_by")
    decided = Payment.objects.filter(screening_status__in=[Payment.Screening.CLEARED, Payment.Screening.BLOCKED]) \
        .select_related("screening_decided_by").order_by("-screening_decided_at")[:30]
    return render(request, "payments/screening.html", {"held": held, "decided": decided})


@require_perm("sanctions.manage", "aml.view")
def sanctions_list(request):
    import csv
    import io

    from .forms import SanctionsEntryForm, SanctionsImportForm
    from .models import SanctionsEntry

    can = has_perm(request.user, "sanctions.manage")
    form = SanctionsEntryForm(request.POST if request.POST.get("action") == "add" else None)
    upload = SanctionsImportForm(request.POST if request.POST.get("action") == "import" else None,
                                 request.FILES if request.POST.get("action") == "import" else None)
    if request.method == "POST":
        if not can:
            return render(request, "portal/forbidden.html", status=403)
        action = request.POST.get("action")
        if action == "toggle":
            entry = get_object_or_404(SanctionsEntry, pk=request.POST.get("entry"))
            entry.is_active = not entry.is_active
            entry.save(update_fields=["is_active", "updated_at"])
            audit(request, "sanctions_entry_toggled", object_type="sanctions", object_id=str(entry.pk),
                  detail=f"{entry} active={entry.is_active}")
            return redirect("payments:sanctions")
        if action == "add" and form.is_valid():
            entry = SanctionsEntry.objects.create(added_by=request.user, **{
                k: (v.upper() if k == "country" else v) for k, v in form.cleaned_data.items()})
            audit(request, "sanctions_entry_added", object_type="sanctions", object_id=str(entry.pk), detail=str(entry))
            messages.success(request, f"{entry} added.")
            return redirect("payments:sanctions")
        if action == "import" and upload.is_valid():
            raw = upload.cleaned_data["file"].read(5 * 1024 * 1024 + 1)
            if len(raw) > 5 * 1024 * 1024:
                messages.error(request, "The file is larger than 5 MB.")
                return redirect("payments:sanctions")
            rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig", errors="replace"))))[1:]
            rows = [r for r in rows if r and r[0].strip()]
            sources = {(r[3].strip() if len(r) > 3 else "") or "Imported list" for r in rows}
            if upload.cleaned_data["replace_source"]:
                SanctionsEntry.objects.filter(source__in=sources).update(is_active=False)
            SanctionsEntry.objects.bulk_create([SanctionsEntry(
                name=r[0].strip()[:200], aliases=(r[1] if len(r) > 1 else "").strip(),
                country=(r[2] if len(r) > 2 else "").strip().upper()[:2],
                source=((r[3] if len(r) > 3 else "").strip() or "Imported list")[:60],
                list_ref=(r[4] if len(r) > 4 else "").strip()[:60], added_by=request.user) for r in rows])
            audit(request, "sanctions_list_imported", object_type="sanctions",
                  detail=f"{len(rows)} entries from {upload.cleaned_data['file'].name}"[:255])
            messages.success(request, f"{len(rows)} entries imported.")
            return redirect("payments:sanctions")
    q = request.GET.get("q", "").strip()
    qs = SanctionsEntry.objects.all()
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(aliases__icontains=q) | Q(list_ref__icontains=q))
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    return render(request, "payments/sanctions.html", {"page": page, "q": q, "form": form, "upload": upload,
                                                       "can": can, "active": SanctionsEntry.objects.filter(is_active=True).count()})
