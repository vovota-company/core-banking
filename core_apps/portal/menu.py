"""Sidebar definition. An item is rendered only if the user holds one of its permissions."""

from django.urls import reverse

from .rbac import has_any

APPROVER_PERMS = ("teller.approve", "accounts.approve", "gl.journal_approve", "payments.approve", "vault.approve",
                  "lending.approve", "lending.approve_large", "lending.disburse", "fx.approve", "treasury.approve",
                  "regreport.approve", "aml.decide", "risk.approve")

# (section, label, url name, icon, any-of permissions)  - empty perms = every staff member
MENU = [
    ("Overview", "Dashboard", "portal:dashboard", "home", ()),
    ("Work queue", "Approval inbox", "approvals:inbox", "inbox", APPROVER_PERMS),
    ("Work queue", "My requests", "approvals:mine", "clipboard", ()),
    ("Customers", "Customers", "customers:list", "users", ("customers.view",)),
    ("Customers", "Capture customer", "customers:capture", "user-plus", ("customers.capture",)),
    ("Customers", "KYC queue", "customers:kyc_queue", "shield-check", ("kyc.review", "kyc.approve")),
    ("Customers", "Account mandates", "mandates:index", "pen-tool", ("mandates.capture", "accounts.approve")),
    ("Branch & teller", "My till", "teller:till", "landmark", ("teller.session",)),
    ("Branch & teller", "Find account", "teller:search", "search", ("teller.session", "accounts.view")),
    ("Branch & teller", "Cash deposit", "teller:deposit", "arrow-down", ("teller.cash",)),
    ("Branch & teller", "Cash withdrawal", "teller:withdraw", "arrow-up", ("teller.cash",)),
    ("Branch & teller", "Transfer", "teller:transfer", "transfer", ("teller.transfer",)),
    ("Branch & teller", "Trace reference", "teller:trace", "link", ("teller.session", "teller.journal_all")),
    ("Branch & teller", "Teller journal", "teller:journal", "file-text", ("teller.session", "teller.journal_all")),
    ("Branch & teller", "Vault", "vault:home", "landmark", ("vault.view", "vault.operate")),
    ("Branch & teller", "Till review", "teller:till_review", "banknote", ("teller.tills_review",)),
    ("Lending", "Loans", "lending:list", "landmark", ("lending.view",)),
    ("Lending", "New loan application", "lending:new", "plus", ("lending.originate",)),
    ("Lending", "Loan portfolio", "lending:portfolio", "file-text", ("lending.view",)),
    ("Lending", "Loan products", "lending:products", "clipboard", ("lending.products", "lending.view")),
    ("Treasury & FX", "Currency exchange", "treasury:convert", "transfer", ("fx.convert",)),
    ("Treasury & FX", "Rates and positions", "treasury:home", "banknote", ("treasury.view", "fx.rates")),
    ("Treasury & FX", "Interbank FX deal", "treasury:interbank", "landmark", ("treasury.deal",)),
    ("Treasury & FX", "FX deals", "treasury:deals", "file-text", ("treasury.view",)),
    ("Operations", "End of day", "eod:home", "clipboard", ("eod.view", "eod.run")),
    ("Payments", "SWIFT payments", "payments:list", "transfer", ("payments.view",)),
    ("Payments", "New outgoing payment", "payments:new", "arrow-up", ("payments.initiate",)),
    ("Payments", "New bank transfer", "payments:bank_transfer", "landmark", ("payments.bank_transfer",)),
    ("Payments", "Notice to receive", "payments:notice", "arrow-down", ("payments.bank_transfer",)),
    ("Payments", "Import SWIFT file", "payments:import", "arrow-down", ("payments.receive",)),
    ("Payments", "SWIFT outbox", "payments:outbox", "inbox", ("payments.initiate", "payments.approve")),
    ("Payments", "SWIFT messages", "payments:messages", "file-text", ("payments.view",)),
    ("Payments", "Correspondent accounts", "payments:correspondents", "building",
     ("payments.view", "payments.correspondents")),
    ("Payments", "Vostro statements", "payments:vostro_statement", "file-text", ("payments.reconcile",)),
    ("Payments", "Translate a message", "payments:translate", "file-text", ("payments.view",)),
    ("Compliance", "AML alerts", "aml:list", "alert", ("aml.view",)),
    ("Compliance", "Payment screening", "payments:screening", "shield-check", ("aml.investigate",)),
    ("Compliance", "Sanctions lists", "payments:sanctions", "lock", ("sanctions.manage", "aml.view")),
    ("Finance", "Chart of accounts", "ledger:chart", "book", ("gl.view",)),
    ("Finance", "Journals", "ledger:journals", "file-text", ("gl.view",)),
    ("Finance", "New manual journal", "ledger:journal_new", "plus", ("gl.journal_create",)),
    ("Finance", "Trial balance", "ledger:trial_balance", "scale", ("gl.view",)),
    ("Finance", "Regulatory reporting", "regreport:index", "file-text",
     ("regreport.view", "regreport.prepare", "regreport.prepare_fiu", "regreport.approve")),
    ("Oversight", "Risk register", "risk:register", "shield-check", ("risk.view", "risk.manage")),
    ("Oversight", "Report a loss event", "risk:event_new", "alert", ("risk.report_event",)),
    ("Oversight", "Audit trail", "portal:audit", "eye", ("audit.view",)),
    ("Oversight", "Access matrix", "portal:matrix", "lock", ("security.matrix",)),
    ("Oversight", "Staff users", "portal:users", "key", ("users.manage",)),
]


def build_menu(user, path: str):
    sections, order = {}, []
    for section, label, url_name, icon, perms in MENU:
        if perms and not has_any(user, *perms):
            continue
        url = reverse(url_name)
        if section not in sections:
            sections[section] = []
            order.append(section)
        sections[section].append({
            "label": label, "url": url, "icon": icon, "name": url_name,
            "active": path == url or (url.count("/") > 3 and path.startswith(url)),
        })
    return [{"title": s, "items": sections[s]} for s in order]
