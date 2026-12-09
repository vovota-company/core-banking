"""Role-based access control for the Marov Bank staff portal (FRS sections 21, 22 and 27).

Least privilege: a role gets *only* the permissions listed here. Nothing is granted by Django
flags such as is_staff / is_superuser: a technical administrator has no business authority
(FRS 21: "No business approval by virtue of technical privilege").

The same checks drive both layers of defence:
  * the sidebar and template buttons use `{% if request.user|can:"x" %}` so a person never
    even sees a link outside their department, and
  * every view is wrapped in `@require_perm(...)`, so typing the URL by hand still gives a 403.
"""

from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.shortcuts import render
from django.urls import reverse

from core_apps.users.models import User

R = User.Role

PERMISSIONS = {
    "customers.view": "View customer profiles",
    "customers.capture": "Capture customer applications (onboarding maker)",
    "kyc.review": "Review KYC evidence and screening (analyst)",
    "kyc.approve": "Approve or reject escalated KYC / EDD cases",
    "accounts.view": "View customer accounts and balances",
    "accounts.open_request": "Request account opening (maker)",
    "accounts.restrict_request": "Request freeze / unfreeze / closure (maker)",
    "accounts.approve": "Approve account opening and status changes (checker)",
    "accounts.link_mobile": "Link / unlink a mobile banking login to a customer's account",
    "mandates.capture": "Capture company signatories and signing rules (mandate maker)",
    "kyc.documents": "View KYC document images (ID / passport, signature)",
    "teller.session": "Open and close own till session",
    "teller.cash": "Post cash deposits and withdrawals",
    "teller.transfer": "Post counter transfers",
    "teller.approve": "Approve teller withdrawals / transfers above limit",
    "teller.journal_all": "Read every teller's journal (supervision / audit)",
    "teller.tills_review": "Review till sessions and cash variances",
    "vault.view": "View branch vault balances, movements and counts",
    "vault.operate": "Vault custodian: issue cash to tills, receive returns, count the vault, request cash in/out",
    "vault.approve": "Approve cash coming into or leaving the vault (checker)",
    "lending.view": "View loans, schedules and the loan portfolio",
    "lending.originate": "Prepare loan applications, request disbursement, collect repayments (maker)",
    "lending.approve": "Approve loan applications up to the large-loan limit (checker)",
    "lending.approve_large": "Approve large loans and loan write-offs (checker)",
    "lending.disburse": "Approve the disbursement of an approved loan (checker)",
    "lending.products": "Set up loan products (rates, limits, fees)",
    "fx.convert": "Exchange money between a customer's accounts in different currencies (counter)",
    "fx.approve": "Approve large customer currency exchanges (checker)",
    "fx.rates": "Publish exchange rates",
    "treasury.view": "View rates, open currency positions, limits and treasury deals",
    "treasury.deal": "Book interbank FX deals (maker)",
    "treasury.approve": "Approve interbank FX deals and large rate moves (checker)",
    "eod.view": "View end-of-day runs and their results",
    "eod.run": "Run the end-of-day batch and close the business day",
    "risk.view": "View the risk register, key risk indicators and loss events",
    "risk.manage": "Maintain the risk register: add and re-score risks, actions, review loss events",
    "risk.approve": "Accept risks above the bank's risk appetite (checker)",
    "risk.report_event": "Report a loss event or near miss",
    "regreport.view": "View regulatory returns and download them",
    "regreport.prepare": "Generate financial and prudential returns and send them for approval (maker)",
    "regreport.prepare_fiu": "Generate FIU returns (large cash, suspicious transactions) (maker)",
    "regreport.approve": "Approve financial and prudential returns (checker)",
    "aml.view": "View AML alerts (assigned alerts only unless MLRO/auditor)",
    "aml.investigate": "Investigate, annotate and escalate AML alerts",
    "aml.decide": "Decide escalated AML cases (MLRO)",
    "gl.view": "View chart of accounts, journals and trial balance",
    "gl.journal_create": "Prepare manual journals and reversals (maker)",
    "gl.journal_approve": "Approve manual journals and reversals (checker)",
    "payments.view": "View SWIFT payments; translate (read) and download ISO 20022 pacs.008 messages",
    "payments.initiate": "Prepare outgoing SWIFT payments and record them as sent (maker)",
    "payments.receive": "Import incoming pacs.008 messages and request the beneficiary credit (maker)",
    "payments.approve": "Release outgoing / approve crediting of incoming SWIFT payments (checker)",
    "payments.bank_transfer": "Prepare bank-to-bank transfers (pacs.009) out of a nostro account (maker)",
    "payments.correspondents": "Set up nostro / vostro correspondent accounts",
    "payments.reconcile": "Reconcile nostro statements (camt.053 / camt.054) with our payments",
    "sanctions.manage": "Maintain the sanctions lists payments are screened against",
    "approvals.any_branch": "Approve requests raised in any branch",
    "reports.operational": "Operational dashboards and till/branch reports",
    "audit.view": "Search the audit trail (read-only)",
    "audit.export": "Export audit evidence",
    "security.matrix": "View the role and permission matrix",
    "users.manage": "Create, suspend and re-assign staff users",
}

ROLE_PERMISSIONS = {
    R.TELLER: {"teller.session", "teller.cash", "teller.transfer", "customers.view", "accounts.view", "fx.convert"},
    R.HEAD_TELLER: {"risk.report_event", "vault.view", "vault.operate", "teller.tills_review", "teller.journal_all", "customers.view",
                     "accounts.view"},
    R.CUSTOMER_SERVICE: {"customers.view", "customers.capture", "accounts.view", "kyc.documents",
                         "accounts.open_request", "accounts.restrict_request", "accounts.link_mobile", "fx.convert",
                         "mandates.capture"},
    R.KYC_ANALYST: {"customers.view", "kyc.review", "kyc.documents"},
    R.COMPLIANCE_OFFICER: {"risk.report_event", "regreport.prepare_fiu", "customers.view", "kyc.approve", "kyc.documents", "aml.view", "aml.investigate",
                           "payments.view", "sanctions.manage"},
    R.MLRO: {"risk.report_event", "regreport.prepare_fiu", "customers.view", "kyc.approve", "kyc.documents", "aml.view", "aml.investigate", "aml.decide",
             "payments.view", "sanctions.manage"},
    R.BRANCH_MANAGER: {"risk.report_event", "customers.view", "accounts.view", "accounts.approve", "accounts.restrict_request",
                       "accounts.link_mobile", "kyc.documents",
                       "teller.approve", "teller.journal_all", "teller.tills_review", "reports.operational",
                       "vault.view", "vault.approve", "lending.view"},
    R.HEAD_OPERATIONS: {"risk.view", "risk.report_event", "customers.view", "accounts.view", "accounts.approve", "teller.approve",
                        "teller.journal_all", "teller.tills_review", "reports.operational",
                        "approvals.any_branch", "gl.view", "payments.view", "payments.approve",
                        "payments.correspondents", "vault.view", "vault.approve", "lending.view", "lending.disburse", "treasury.view", "eod.view", "eod.run"},
    R.PAYMENTS_OFFICER: {"risk.report_event", "customers.view", "accounts.view", "payments.view", "payments.initiate", "payments.receive",
                         "payments.reconcile"},
    R.TREASURY_DEALER: {"risk.report_event", "accounts.view", "payments.view", "payments.bank_transfer", "fx.approve", "fx.rates", "treasury.view", "treasury.deal"},
    R.CREDIT_OFFICER: {"customers.view", "accounts.view", "lending.view", "lending.originate"},
    R.CREDIT_MANAGER: {"risk.report_event", "customers.view", "accounts.view", "lending.view", "lending.approve", "lending.products",
                        "approvals.any_branch"},
    R.FINANCE_OFFICER: {"risk.report_event", "regreport.view", "regreport.prepare", "gl.view", "gl.journal_create", "reports.operational", "payments.view", "payments.reconcile",
                        "vault.view", "lending.view", "treasury.view", "eod.view"},
    R.CFO: {"risk.view", "risk.report_event", "regreport.view", "regreport.approve", "gl.view", "gl.journal_approve", "reports.operational", "approvals.any_branch", "payments.view",
            "payments.correspondents", "vault.view", "lending.view", "lending.approve_large", "fx.approve", "treasury.view", "treasury.approve", "eod.view"},
    R.RISK_OFFICER: {"risk.view", "risk.manage", "risk.report_event", "regreport.view", "gl.view", "reports.operational", "security.matrix", "lending.view", "treasury.view", "eod.view"},
    R.INTERNAL_AUDITOR: {"risk.view", "regreport.view", "audit.view", "audit.export", "teller.journal_all", "gl.view", "aml.view", "kyc.documents",
                         "customers.view", "accounts.view", "reports.operational", "security.matrix",
                         "payments.view", "vault.view", "lending.view", "treasury.view", "eod.view"},
    R.CEO: {"risk.view", "risk.approve", "regreport.view", "gl.view", "reports.operational", "security.matrix", "lending.view", "lending.approve_large",
            "approvals.any_branch", "treasury.view", "eod.view"},
    R.SYSTEM_ADMIN: {"users.manage", "security.matrix"},
    R.SECURITY_ADMIN: {"risk.report_event", "audit.view", "audit.export", "security.matrix"},
}

# Roles a System Administrator may NOT hand out (FRS 20: high-risk changes need extra control).
PRIVILEGED_ROLES = {R.SYSTEM_ADMIN, R.SECURITY_ADMIN}

ROLE_PERMISSIONS = {role.value: frozenset(perms) for role, perms in ROLE_PERMISSIONS.items()}
for _perms in ROLE_PERMISSIONS.values():
    assert _perms <= set(PERMISSIONS), _perms - set(PERMISSIONS)

STAFF_ROLES = [r for r in User.Role.values if r != User.Role.CUSTOMER]


def user_perms(user) -> frozenset:
    if not (user and getattr(user, "is_authenticated", False) and user.is_active):
        return frozenset()
    return ROLE_PERMISSIONS.get(user.role, frozenset())


def has_perm(user, perm: str) -> bool:
    return perm in user_perms(user)


def has_any(user, *perms) -> bool:
    granted = user_perms(user)
    return any(p in granted for p in perms)


def is_staff_member(user) -> bool:
    return bool(user and user.is_authenticated and user.is_active and user.role in ROLE_PERMISSIONS)


def require_perm(*perms):
    """Login first, then require at least one of `perms`. Denials are written to the audit trail."""

    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            user = request.user
            if not user.is_authenticated:
                return redirect_to_login(request.get_full_path(), login_url=reverse("portal:login"))
            if not has_any(user, *perms):
                from .audit import audit

                audit(request, "access_denied", success=False, detail=request.path[:255],
                      failure_reason="Missing permission: " + " or ".join(perms))
                return render(request, "portal/forbidden.html", status=403)
            return view(request, *args, **kwargs)

        return wrapper

    return decorator


def staff_required(view):
    """Any signed-in staff member (no specific permission); customers are refused."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path(), login_url=reverse("portal:login"))
        if not is_staff_member(request.user):
            return render(request, "portal/forbidden.html", status=403)
        return view(request, *args, **kwargs)

    return wrapper
