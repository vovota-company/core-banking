"""Staff portal: SWIFT / ISO 20022 pacs.008 payments.

Who does what (see core_apps/portal/rbac.py):
* payments.view     – Payments Officer, Head of Operations, Compliance Officer, MLRO, Internal Auditor:
                      list payments, translate (read) a message, download the XML or a readable PDF.
* payments.initiate – Payments Officer: prepare an outgoing payment; record it as sent through SWIFT.
* payments.receive  – Payments Officer: import an incoming pacs.008; request the credit to the beneficiary.
* payments.approve  – Head of Operations: release outgoing payments and approve incoming credits.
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
from core_apps.portal.audit import audit
from core_apps.portal.rbac import has_perm, require_perm

from . import iso20022 as iso
from . import services
from .forms import CreditForm, OutgoingPaymentForm, TransmittedForm, XmlUploadForm
from .models import Payment

S = Payment.Status


def _translation(payment: Payment):
    try:
        return iso.translate(iso.parse(payment.xml)), ""
    except iso.Pacs008Error as exc:  # stored messages were validated on the way in; this is defensive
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
    if payment.direction == Payment.Direction.INCOMING and payment.status in (S.RECEIVED, S.FAILED) \
            and has_perm(user, "payments.receive"):
        ctx["credit_form"] = CreditForm(initial={"account_number": payment.account.account_number
                                                 if payment.account_id else ""})
    if payment.status == S.RELEASED and has_perm(user, "payments.initiate"):
        ctx["transmit_form"] = TransmittedForm()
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
    """Read any pacs.008 file in plain language. Nothing is stored and no money moves."""
    form = XmlUploadForm(request.POST or None, request.FILES or None)
    sections, error = None, ""
    if request.method == "POST" and form.is_valid():
        try:
            sections = iso.translate(iso.parse(form.data_bytes))
        except iso.Pacs008Error as exc:
            error = str(exc)
        audit(request, "payment_translated", success=not error, object_type="payment",
              detail=form.cleaned_data["file"].name[:120], failure_reason=error)
        if sections is not None and request.POST.get("as") == "pdf":
            resp = HttpResponse(_pdf("pacs.008 translation", form.cleaned_data["file"].name, sections),
                                content_type="application/pdf")
            resp["Content-Disposition"] = 'attachment; filename="pacs008_readable.pdf"'
            return resp
    return render(request, "payments/translate.html", {"form": form, "sections": sections, "error": error})


@require_perm("payments.initiate")
def new_outgoing(request):
    form = OutgoingPaymentForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            payment = services.prepare_outgoing(
                maker=request.user, account=form.account, amount=d["amount"], creditor_name=d["creditor_name"],
                creditor_account=d["creditor_account"], creditor_bic=d["creditor_bic"],
                creditor_country=d["creditor_country"], creditor_address=d["creditor_address"],
                correspondent_bic=d["correspondent_bic"], charge_bearer=d["charge_bearer"],
                remittance_info=d["remittance_info"], end_to_end_id=d["end_to_end_id"], purpose=d["purpose"],
                customer_instruction_ref=d["customer_instruction_ref"], request=request)
        except BankingError as exc:
            form.add_error(None, str(exc.detail))
        else:
            messages.success(request, f"Payment {payment.reference} prepared and sent for release approval "
                                      f"({payment.approval_reference}). Nothing is debited until a different, "
                                      "authorised person approves it.")
            return redirect("payments:detail", reference=payment.reference)
    return render(request, "payments/new.html", {"form": form})


@require_perm("payments.receive")
def import_incoming(request):
    form = XmlUploadForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        name = form.cleaned_data["file"].name
        try:
            created, skipped = services.import_incoming(maker=request.user, data=form.data_bytes, filename=name,
                                                        request=request)
        except iso.Pacs008Error as exc:
            audit(request, "payment_import_refused", success=False, object_type="payment", detail=name[:120],
                  failure_reason=str(exc))
            form.add_error("file", str(exc))
        else:
            if skipped:
                messages.warning(request, "Already imported, skipped: " + "; ".join(skipped))
            if created:
                messages.success(request, f"{len(created)} payment(s) imported. Check the beneficiary account and "
                                          "request the credit.")
                if len(created) == 1:
                    return redirect("payments:detail", reference=created[0].reference)
            return redirect(f"{reverse('payments:list')}?direction=in&status=received")
    return render(request, "payments/import.html", {"form": form})


@require_POST
@require_perm("payments.receive")
def request_credit(request, reference):
    payment = get_object_or_404(Payment, reference=reference)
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
    try:
        services.mark_transmitted(payment, user=request.user, swift_ack_ref=form.cleaned_data["swift_ack_ref"],
                                  request=request)
    except BankingError as exc:
        messages.error(request, str(exc.detail))
    else:
        messages.success(request, "Recorded as sent through SWIFT.")
    return redirect("payments:detail", reference=reference)


@require_perm("payments.initiate", "payments.approve")
def outbox(request):
    items = Payment.objects.filter(direction=Payment.Direction.OUTGOING, status=S.RELEASED).select_related(
        "account", "approved_by").order_by("approved_at")
    return render(request, "payments/outbox.html", {"items": items})
