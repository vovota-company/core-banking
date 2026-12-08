# Marov Bank – core banking (Django 5.2 · Python 3.13 · SQLite)

Two front doors on one core:

* **Customers** use online banking through the REST API (`/api/v1/…`, JWT) – unchanged.
* **Bank employees** use the **staff portal** (Django templates, `/staff/` and `/teller/`). It has a sidebar that
  shows **only what the signed-in role may use**: links and buttons outside a department are not rendered, and every
  URL is also enforced on the server (403 + audit record).

No Docker. Just a Python venv.

## Run it

```bash
python3.13 -m venv .venv
source .venv/bin/activate              # Windows: .venv\Scripts\activate
pip install -r requirements/local.txt
cp .envs/.env.example .envs/.env.local   # then set a real SECRET_KEY; this file is never committed
python manage.py migrate
python manage.py seed_demo             # demo branches, one user per role, 2 customers (development only)
python manage.py runserver
```

* Staff portal: <http://127.0.0.1:8000/staff/login/> – e.g. `teller@marov.test` / `Demo!Passw0rd#2026`
  (every role has `<role>@marov.test`, e.g. `branch.manager@marov.test`, `kyc.analyst@marov.test`, `cfo@marov.test`).
* Customer API docs: <http://127.0.0.1:8000/api/v1/schema/swagger-ui/>
* Real installation: skip `seed_demo`; create the first administrator with
  `python manage.py create_staff you@bank.bi --role system_admin --branch HO`, then add staff from **Administration → Staff users**.
* Tests: `python manage.py test core_apps` (82 tests).

## How security works

* **One permission matrix** (`core_apps/portal/rbac.py`) – roles → permissions. Menu, buttons and views all read it.
  The live matrix is shown in-app at **Administration → Access matrix**.
* Django's `is_staff` / `is_superuser` flags grant **nothing** in the portal. Customers cannot sign in to it.
* System / Security administrators manage users but have **no** teller, ledger, KYC or AML rights.
* **Maker / checker** for money-moving or risk-changing actions: manual journals and reversals, account opening,
  freeze / close, teller withdrawals ≥ 3,000 and transfers ≥ 5,000 (settings). The maker can never approve their own
  request; approvers are role-restricted and branch-scoped (head office roles can act across branches).
* **Segregation of duties** in code: KYC capturer ≠ analyst ≠ approver; AML investigator ≠ MLRO decision; AML alerts
  visible only to the assignee, MLRO and audit.
* **Tamper-evident audit**: every login, denial, view of sensitive data and decision is written to a SHA-256 hash-chained
  `AuditEvent`; the database refuses UPDATE/DELETE on audit, ledger, teller-audit and AML-note tables (SQLite triggers);
  **Verify integrity** re-computes the chain.
* **Double-entry general ledger**: every deposit, withdrawal and transfer (online API, teller, approved) posts a balanced
  journal. Journals are immutable; corrections are reversals. Trial balance and customer sub-ledger ⇄ GL reconciliation page.
* Session hardening: 30-minute inactivity timeout, login lock-out (5 failures / 15 min), temporary passwords must be
  changed at first sign-in, secure cookies outside DEBUG.

## Roles and what they can do

| Role | Permissions |
|---|---|
| Teller | accounts.view, customers.view, teller.cash, teller.session, teller.transfer |
| Customer Service Officer | accounts.open_request, accounts.restrict_request, accounts.view, customers.capture, customers.view |
| KYC Analyst | customers.view, kyc.review |
| Compliance Officer | aml.investigate, aml.view, customers.view, kyc.approve |
| MLRO | aml.decide, aml.investigate, aml.view, customers.view, kyc.approve |
| Branch Manager | accounts.approve, accounts.restrict_request, accounts.view, customers.view, reports.operational, teller.approve, teller.journal_all, teller.tills_review |
| Head of Operations | accounts.approve, accounts.view, approvals.any_branch, customers.view, gl.view, reports.operational, teller.approve, teller.journal_all, teller.tills_review |
| Payments Officer | accounts.view, customers.view |
| Treasury Dealer | accounts.view |
| Credit Officer | accounts.view, customers.view |
| Finance Officer | gl.journal_create, gl.view, reports.operational |
| Chief Financial Officer | approvals.any_branch, gl.journal_approve, gl.view, reports.operational |
| Risk Officer | gl.view, reports.operational, security.matrix |
| Internal Auditor | accounts.view, aml.view, audit.export, audit.view, customers.view, gl.view, reports.operational, security.matrix, teller.journal_all |
| Chief Executive Officer | gl.view, reports.operational, security.matrix |
| System Administrator | security.matrix, users.manage |
| Security Administrator / CISO | audit.export, audit.view, security.matrix |

## FRS coverage (Marov Bank Functional Requirements Specification)

| FRS area | Status |
|---|---|
| Roles, least privilege, SoD (21, 22) | Built – permission matrix, server-side enforcement, hidden navigation |
| Maker / checker approvals (15) | Built – generic engine with thresholds, branch scope, no self-approval |
| Customer onboarding & KYC (4) | Built – capture, duplicate detection, analyst review, risk/PEP/EDD, compliance approval, review dates |
| Sanctions / AML monitoring (5) | Partly – alerts from suspicious-activity rules, investigation, escalation, MLRO decision. Screening result is entered manually; no external list feed |
| Teller, tills, vault (8) | Built for tills and cash operations (open/close, counted vs expected, variance). Vault and inter-till transfers not built |
| General ledger (12) | Built – chart of accounts, journals, manual journal with approval, reversal, trial balance |
| Audit (17) | Built – hash chain, verify, export |
| Customer online banking | Unchanged REST API |

**Not built** (outside this delivery): payments / ISO 20022 and clearing, lending and credit workflows, treasury and FX,
bank reconciliation and EOD batch, corporate accounts and mandates, MFA for staff, risk register, regulatory reporting
packs, vault management. Treat this as a secure base to extend, not a complete bank.

## Layout

`core_apps/portal` (RBAC, layout, users, audit) · `approvals` · `customers` (KYC) · `aml` · `ledger` · `teller` ·
plus the original `users`, `accounts`, `transactions`, `cards`, `security` apps for the customer API.

Production notes: set the environment variables `DEBUG=False` and a real `SECRET_KEY`, serve over HTTPS,
and move to PostgreSQL before real money – SQLite is for development and evaluation.
