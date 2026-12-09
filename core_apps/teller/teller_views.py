"""Teller portal views. Every view is permission-guarded (see core_apps/portal/rbac.py).

Rules enforced here:
* signed in as staff, and holding the specific permission for the page (otherwise 403 + audit event)
* cash needs an OPEN till session for the teller (FRS 8.1)
* every operation needs an identity confirmation and an ID document number
* withdrawals/transfers at or above the configured limit become maker/checker requests (FRS 15)
* every operation writes a TellerAction audit row (success *and* failure)
* money movements are tagged channel=teller, post a GL journal and link to their TXN reference
* forms carry a one-time token so a refresh / back-button cannot repeat a cash movement
"""

import csv
import uuid
from decimal import Decimal

from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction as db_transaction
from django.db.models import Count, Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date

from core_apps.accounts.models import BankAccount
from core_apps.approvals import services as approvals
from core_apps.common.exceptions import BankingError
from core_apps.common.utils import get_client_ip
from core_apps.mandates import services as mandates
from core_apps.portal.rbac import has_perm, require_perm
from core_apps.transactions import services
from core_apps.transactions.models import Transaction
from core_apps.transactions.statements import build_statement_pdf

from . import till as till_helpers
from .audit import log_action
from .forms import CashForm, JournalFilterForm, TillCloseForm, TillOpenForm, TransferForm
from .models import TellerAction, TillSession

Action = TellerAction.Action
TOKENS_KEY = "teller_form_tokens"

VIEW_ACCOUNTS = ("teller.session", "accounts.view")
JOURNAL_PERMS = ("teller.session", "teller.journal_all")


# ------------------------------------------------------------------ small helpers
def _issue_token(request) -> str:
    token = uuid.uuid4().hex
    request.session[TOKENS_KEY] = request.session.get(TOKENS_KEY, [])[-9:] + [token]
    return token


def _consume_token(request, token: str) -> bool:
    tokens = request.session.get(TOKENS_KEY, [])
    if token and token in tokens:
        tokens.remove(token)
        request.session[TOKENS_KEY] = tokens
        return True
    return False


def _lookup(number):
    number = (number or "").strip()
    if not (number.isdigit() and len(number) == 10):
        return None
    return BankAccount.objects.select_related("customer", "mobile_user").filter(account_number=number).first()


def _describe(label: str, narration: str) -> str:
    return (f"{label}: {narration}" if narration else label)[:255]


def _start_of_today():
    return timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)


def _branch_scope(user) -> bool:
    """True if the user's journal/till views must be limited to their own branch."""
    return not (has_perm(user, "approvals.any_branch") or has_perm(user, "audit.view"))


# -------------------------------------------------------------------- dashboard
@require_perm("teller.session")
def dashboard(request):
    todays = Transaction.objects.filter(
        created_by=request.user, channel=Transaction.Channel.TELLER,
        status=Transaction.Status.COMPLETED, created_at__gte=_start_of_today(),
    )
    rows = (
        todays.values("currency")
        .annotate(
            count=Count("id"),
            deposits=Sum("amount", filter=Q(transaction_type=Transaction.Type.DEPOSIT)),
            withdrawals=Sum("amount", filter=Q(transaction_type=Transaction.Type.WITHDRAWAL)),
            transfers=Sum("amount", filter=Q(transaction_type=Transaction.Type.TRANSFER)),
        )
        .order_by("currency")
    )
    cash_rows = []
    for row in rows:
        deposits, withdrawals = row["deposits"] or 0, row["withdrawals"] or 0
        cash_rows.append({**row, "deposits": deposits, "withdrawals": withdrawals,
                          "transfers": row["transfers"] or 0, "net_cash": deposits - withdrawals})
    recent = (
        TellerAction.objects.filter(teller=request.user)
        .exclude(action__in=[Action.LOGIN, Action.LOGOUT])
        .select_related("transaction")[:10]
    )
    return render(request, "teller/dashboard.html", {
        "cash_rows": cash_rows, "recent": recent, "session": till_helpers.get_open_session(request.user)})


# ------------------------------------------------------------------ till sessions
@require_perm("teller.session")
def till(request):
    session = till_helpers.get_open_session(request.user)
    if session is None:
        form = TillOpenForm(request.POST or None)
        if request.method == "POST" and form.is_valid():
            if request.user.branch_id is None:
                messages.error(request, "You have no branch assigned. Ask a system administrator.")
            else:
                session = TillSession.objects.create(
                    teller=request.user, branch=request.user.branch, opening_float=form.cleaned_data["opening_float"])
                log_action(request, Action.TILL_OPEN, narration=f"Opening float {session.opening_float}",
                           detail=session.reference)
                messages.success(request, f"Till {session.reference} opened.")
                return redirect("teller:till")
        history = TillSession.objects.filter(teller=request.user)[:8]
        return render(request, "teller/till_open.html", {"form": form, "history": history})

    position = till_helpers.cash_position(session)
    form = TillCloseForm(request.POST or None, currencies=position.keys())
    if request.method == "POST" and form.is_valid():
        counted = {c: form.cleaned_data[f"counted_{c}"] for c in position}
        variance = {c: counted[c] - position[c]["expected"] for c in position}
        note = form.cleaned_data["close_note"].strip()
        if any(v != 0 for v in variance.values()) and not note:
            form.add_error("close_note", "The count differs from the system. Explain the difference.")
        else:
            session.status, session.closed_at, session.close_note = TillSession.Status.CLOSED, timezone.now(), note
            session.expected_cash = {c: str(p["expected"]) for c, p in position.items()}
            session.counted_cash = {c: str(v) for c, v in counted.items()}
            session.variance = {c: str(v) for c, v in variance.items()}
            session.save()
            log_action(request, Action.TILL_CLOSE, success=not session.has_variance,
                       failure_reason="Cash variance " + str(session.variance) if session.has_variance else "",
                       detail=session.reference, narration=note)
            messages.success(request, "Till closed." + (" The variance has been escalated to your branch manager."
                                                        if session.has_variance else " Cash balances."))
            return redirect("teller:till")
    from core_apps.vault.forms import ReturnForm

    return render(request, "teller/till_close.html", {
        "session": session, "position": position, "form": form, "return_form": ReturnForm(),
        "vault_pending": session.vault_movements.filter(status="pending").order_by("created_at")})


@require_perm("teller.tills_review")
def till_review(request):
    qs = TillSession.objects.select_related("teller", "branch")
    if _branch_scope(request.user):
        qs = qs.filter(branch=request.user.branch)
    if request.GET.get("variance") == "1":
        qs = qs.exclude(variance={}).filter(status=TillSession.Status.CLOSED)
    page = Paginator(qs, 30).get_page(request.GET.get("page"))
    return render(request, "teller/till_review.html", {"page": page, "only_variance": request.GET.get("variance") == "1"})


# ------------------------------------------------------------------ account search
@require_perm(*VIEW_ACCOUNTS)
def account_search(request):
    q = request.GET.get("q", "").strip()
    results, error = [], ""
    if q:
        if len(q) < 3:
            error = "Type at least 3 characters."
        else:
            qs = BankAccount.objects.select_related("customer", "mobile_user")
            for term in q.split():
                qs = qs.filter(
                    Q(account_number__icontains=term) | Q(name__icontains=term)
                    | Q(customer__email__icontains=term) | Q(customer__first_name__icontains=term)
                    | Q(customer__last_name__icontains=term) | Q(customer__phone_number__icontains=term)
                    | Q(customer__cif_number__icontains=term)
                )
            results = list(qs.order_by("customer__last_name", "account_number")[:25])
            log_action(request, Action.SEARCH, detail=q[:255], narration=f"{len(results)} result(s)")
            if len(results) == 1 and q.isdigit() and len(q) == 10:
                return redirect("teller:account", account_id=results[0].pk)
    return render(request, "teller/search.html", {"q": q, "results": results, "error": error})


@require_perm(*VIEW_ACCOUNTS)
def account_detail(request, account_id):
    account = get_object_or_404(BankAccount.objects.select_related("customer", "mobile_user"), pk=account_id)
    log_action(request, Action.VIEW_ACCOUNT, account=account, account_number=account.account_number)
    history = (
        Transaction.objects.filter(Q(account=account) | Q(counterparty_account=account))
        .select_related("account", "counterparty_account", "created_by")
        .order_by("-created_at")[:20]
    )
    return render(request, "teller/account_detail.html", {"account": account, "history": history})


@require_perm(*VIEW_ACCOUNTS)
def account_statement(request, account_id):
    account = get_object_or_404(BankAccount.objects.select_related("customer", "mobile_user"), pk=account_id)
    date_from = parse_date(request.GET.get("date_from", "") or "")
    date_to = parse_date(request.GET.get("date_to", "") or "")
    qs = Transaction.objects.filter(Q(account=account) | Q(counterparty_account=account)).select_related(
        "account", "counterparty_account")
    if date_from:
        qs = qs.filter(created_at__date__gte=date_from)
    if date_to:
        qs = qs.filter(created_at__date__lte=date_to)
    log_action(request, Action.STATEMENT, account=account, account_number=account.account_number,
               detail=f"{date_from or ''}..{date_to or ''}")
    pdf = build_statement_pdf(account, list(qs.order_by("created_at")), date_from, date_to)
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="statement-{account.account_number}.pdf"'
    return response


# ------------------------------------------------------------ account mandates (company signatories)
def _mandate_error(account, data, applies: bool) -> str:
    """Check the signatories on the slip against the account's mandate; sets data['mandate_note']."""
    if not applies:
        return ""
    try:
        data["mandate_note"] = mandates.check(account, data["amount"], data.get("signed_by", ""))
    except mandates.MandateError as exc:
        return str(exc.detail)
    return ""


def _with_mandate(narration: str, note: str | None) -> str:
    return f"{narration} [{note}]"[:200] if note else narration


# ------------------------------------------------------------ cash deposit / withdraw
CASH_KINDS = {
    "deposit": {"service": services.deposit, "action": Action.CASH_DEPOSIT, "label": "Cash deposit",
                "title": "Cash deposit", "button": "Accept cash & post deposit"},
    "withdraw": {"service": services.withdraw, "action": Action.CASH_WITHDRAWAL, "label": "Cash withdrawal",
                 "title": "Cash withdrawal", "button": "Post withdrawal & pay out cash"},
}


def _cash_view(request, kind):
    cfg = CASH_KINDS[kind]
    account = None
    session = till_helpers.get_open_session(request.user)
    if request.method == "POST":
        form = CashForm(request.POST, kind=kind)
        account = _lookup(request.POST.get("account_number"))
        if form.is_valid():
            data = form.cleaned_data
            if session is None:
                form.add_error(None, "Open your till session before handling cash.")
            elif account is None:
                form.add_error("account_number", "Account not found.")
            elif (mandate_error := _mandate_error(account, data, kind == "withdraw")):
                form.add_error("signed_by", mandate_error)
            elif not _consume_token(request, data["form_token"]):
                form.add_error(None, "This form was already submitted or has expired. "
                                     "Check the journal before trying again.")
            else:
                audit_fields = dict(
                    account=account, account_number=account.account_number, amount=data["amount"],
                    currency=account.currency, customer_id_ref=data["customer_id_ref"].strip(),
                    narration=_with_mandate(data["narration"], data.get("mandate_note")),
                )
                if kind == "withdraw" and data["amount"] >= settings.TELLER_WITHDRAWAL_APPROVAL_THRESHOLD:
                    req = approvals.create_request(
                        kind="cash_withdrawal", maker=request.user, request=request, amount=data["amount"],
                        currency=account.currency,
                        summary=f"Cash withdrawal {data['amount']} {account.currency} from {account.account_number}",
                        payload={"account_id": str(account.pk), "amount": str(data["amount"]),
                                 "narration": data["narration"], "customer_id_ref": audit_fields["customer_id_ref"]})
                    log_action(request, Action.APPROVAL_REQUESTED, detail=req.reference, **audit_fields)
                    messages.info(request, f"This withdrawal is at or above {settings.TELLER_WITHDRAWAL_APPROVAL_THRESHOLD} "
                                           f"and needs a supervisor's approval ({req.reference}). Do not pay out cash yet.")
                    return redirect("approvals:detail", reference=req.reference)
                try:
                    with db_transaction.atomic():  # ledger entry + GL journal + audit row commit together
                        txn = cfg["service"](
                            account_id=account.pk, amount=data["amount"], actor=request.user,
                            description=_describe(f"Teller {cfg['label'].lower()}", data["narration"]),
                            ip=get_client_ip(request), channel=Transaction.Channel.TELLER,
                        )
                        log_action(request, cfg["action"], transaction=txn,
                                   transaction_reference=txn.reference, **audit_fields)
                except BankingError as exc:
                    reason = str(exc.detail)
                    log_action(request, cfg["action"], success=False, failure_reason=reason[:255], **audit_fields)
                    form.add_error(None, reason)
                else:
                    messages.success(request, f"{cfg['label']} posted. Reference {txn.reference}.")
                    return redirect("teller:receipt", reference=txn.reference)
        form.data = form.data.copy()
        form.data["form_token"] = _issue_token(request)
    else:
        account = _lookup(request.GET.get("account"))
        form = CashForm(initial={
            "account_number": request.GET.get("account", ""), "form_token": _issue_token(request)}, kind=kind)
    return render(request, "teller/cash_form.html", {
        "form": form, "account": account, "cfg": cfg, "kind": kind, "session": session,
        "threshold": settings.TELLER_WITHDRAWAL_APPROVAL_THRESHOLD})


@require_perm("teller.cash")
def cash_deposit(request):
    return _cash_view(request, "deposit")


@require_perm("teller.cash")
def cash_withdraw(request):
    return _cash_view(request, "withdraw")


# ------------------------------------------------------------------------ transfer
@require_perm("teller.transfer")
def transfer(request):
    source = destination = None
    if request.method == "POST":
        form = TransferForm(request.POST)
        source, destination = _lookup(request.POST.get("from_account")), _lookup(request.POST.get("to_account"))
        if form.is_valid():
            data = form.cleaned_data
            if source is None:
                form.add_error("from_account", "Account not found.")
            if destination is None:
                form.add_error("to_account", "Account not found.")
            if source and destination and (mandate_error := _mandate_error(source, data, True)):
                form.add_error("signed_by", mandate_error)
            elif source and destination:
                if not _consume_token(request, data["form_token"]):
                    form.add_error(None, "This form was already submitted or has expired. "
                                         "Check the journal before trying again.")
                else:
                    audit_fields = dict(
                        account=source, account_number=source.account_number,
                        counterparty_account_number=destination.account_number, amount=data["amount"],
                        currency=source.currency, customer_id_ref=data["customer_id_ref"].strip(),
                        narration=_with_mandate(data["narration"], data.get("mandate_note")),
                    )
                    if data["amount"] >= settings.TELLER_TRANSFER_APPROVAL_THRESHOLD:
                        req = approvals.create_request(
                            kind="cash_transfer", maker=request.user, request=request, amount=data["amount"],
                            currency=source.currency,
                            summary=f"Transfer {data['amount']} {source.currency} {source.account_number} → {destination.account_number}",
                            payload={"source_id": str(source.pk), "destination_id": str(destination.pk),
                                     "amount": str(data["amount"]), "narration": data["narration"],
                                     "customer_id_ref": audit_fields["customer_id_ref"]})
                        log_action(request, Action.APPROVAL_REQUESTED, detail=req.reference, **audit_fields)
                        messages.info(request, f"This transfer needs a supervisor's approval ({req.reference}).")
                        return redirect("approvals:detail", reference=req.reference)
                    try:
                        with db_transaction.atomic():
                            txn = services.transfer(
                                source_id=source.pk, destination_id=destination.pk, amount=data["amount"],
                                actor=request.user, description=_describe("Teller transfer", data["narration"]),
                                ip=get_client_ip(request), channel=Transaction.Channel.TELLER,
                            )
                            log_action(request, Action.TRANSFER, transaction=txn,
                                       transaction_reference=txn.reference, **audit_fields)
                    except BankingError as exc:
                        reason = str(exc.detail)
                        log_action(request, Action.TRANSFER, success=False, failure_reason=reason[:255],
                                   **audit_fields)
                        form.add_error(None, reason)
                    else:
                        messages.success(request, f"Transfer posted. Reference {txn.reference}.")
                        return redirect("teller:receipt", reference=txn.reference)
        form.data = form.data.copy()
        form.data["form_token"] = _issue_token(request)
    else:
        source, destination = _lookup(request.GET.get("from")), _lookup(request.GET.get("to"))
        form = TransferForm(initial={
            "from_account": request.GET.get("from", ""), "to_account": request.GET.get("to", ""),
            "form_token": _issue_token(request)})
    return render(request, "teller/transfer.html", {
        "form": form, "source": source, "destination": destination,
        "threshold": settings.TELLER_TRANSFER_APPROVAL_THRESHOLD})


# --------------------------------------------------------------- receipt & tracing
@require_perm(*JOURNAL_PERMS)
def receipt(request, reference):
    txn = get_object_or_404(
        Transaction.objects.select_related("account__customer", "counterparty_account__customer", "created_by"),
        reference=reference,
    )
    actions = TellerAction.objects.filter(transaction=txn).order_by("created_at")
    from core_apps.ledger.models import Journal

    journal = Journal.objects.filter(source_ref=txn.reference).first() if has_perm(request.user, "gl.view") else None
    return render(request, "teller/receipt.html", {"txn": txn, "actions": actions, "journal": journal})


@require_perm(*JOURNAL_PERMS)
def trace(request):
    ref = request.GET.get("reference", "").strip().upper()
    txn = action = None
    related = []
    if ref:
        if ref.startswith("AUD"):
            action = TellerAction.objects.select_related("transaction").filter(audit_ref=ref).first()
            txn = action.transaction if action else None
        else:
            txn = Transaction.objects.filter(reference=ref).first()
        if txn:
            related = list(TellerAction.objects.filter(transaction=txn).order_by("created_at"))
        elif action:
            related = [action]
        if txn:
            txn = Transaction.objects.select_related(
                "account__customer", "counterparty_account__customer", "created_by").get(pk=txn.pk)
    return render(request, "teller/trace.html", {
        "ref": ref, "txn": txn, "action": action, "related": related, "searched": bool(ref),
    })


# ---------------------------------------------------------------------------- journal
def _csv_safe(value) -> str:
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in {"=", "+", "-", "@"} else text


@require_perm(*JOURNAL_PERMS)
def journal(request):
    supervisor = has_perm(request.user, "teller.journal_all")
    form = JournalFilterForm(request.GET or None)
    qs = TellerAction.objects.select_related("teller")
    if not supervisor:
        qs = qs.filter(teller=request.user)
    elif _branch_scope(request.user):
        qs = qs.filter(teller__branch=request.user.branch)

    if form.is_valid():
        d = form.cleaned_data
        if d["date_from"]:
            qs = qs.filter(created_at__date__gte=d["date_from"])
        if d["date_to"]:
            qs = qs.filter(created_at__date__lte=d["date_to"])
        if d["action"]:
            qs = qs.filter(action=d["action"])
        if d["outcome"]:
            qs = qs.filter(success=(d["outcome"] == "ok"))
        if d["reference"]:
            ref = d["reference"].strip().upper()
            qs = qs.filter(Q(transaction_reference=ref) | Q(audit_ref=ref))
        if d["account_number"]:
            qs = qs.filter(Q(account_number=d["account_number"]) | Q(counterparty_account_number=d["account_number"]))
        if d["teller"] and supervisor:
            qs = qs.filter(teller_email__icontains=d["teller"])

    if request.GET.get("export") == "csv":
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = 'attachment; filename="teller-journal.csv"'
        writer = csv.writer(response)
        writer.writerow(["audit_ref", "time_utc", "teller", "action", "success", "failure_reason", "account",
                         "counterparty", "transaction_ref", "amount", "currency", "customer_id_ref",
                         "narration", "detail", "ip"])
        for a in qs.order_by("-created_at")[:10000]:
            writer.writerow([_csv_safe(v) for v in (
                a.audit_ref, a.created_at.isoformat(), a.teller_email, a.action, a.success, a.failure_reason,
                a.account_number, a.counterparty_account_number, a.transaction_reference, a.amount, a.currency,
                a.customer_id_ref, a.narration, a.detail, a.ip_address)])
        from core_apps.portal.audit import audit

        audit(request, "export", object_type="teller_journal", detail="csv")
        return response

    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    params = request.GET.copy()
    params.pop("page", None)
    return render(request, "teller/journal.html", {
        "form": form, "page": page, "supervisor": supervisor, "querystring": params.urlencode(),
    })
