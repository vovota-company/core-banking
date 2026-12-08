# Marov Bank – core banking (Django 5.2 · Python 3.13 · SQLite)

Two front doors on one core:

* **Customers** use **mobile banking** through the REST API (`/api/v1/…`, JWT): they see the accounts a banker linked
  to them, every transaction on those accounts (including what a teller posted at the counter) and they transfer money.
  They cannot deposit, withdraw, open, close or freeze anything: cash moves only through a teller.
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
python manage.py seed_demo             # demo branches, one user per role, 2 linked mobile customers (development only)
python manage.py runserver
```

* Staff portal: <http://127.0.0.1:8000/staff/login/> – e.g. `teller@marov.test` / `Demo!Passw0rd#2026`
  (every role has `<role>@marov.test`, e.g. `branch.manager@marov.test`, `kyc.analyst@marov.test`, `cfo@marov.test`).
* Mobile banking API docs: <http://127.0.0.1:8000/api/v1/schema/swagger-ui/> – demo mobile logins
  `customer1@marov.test` / `customer2@marov.test`, same password.
* Real installation: skip `seed_demo`; create the first administrator with
  `python manage.py create_staff you@bank.bi --role system_admin --branch HO`, then add staff from **Administration → Staff users**.
* Tests: `python manage.py test core_apps` (127 tests).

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

## Customers, mobile banking and KYC

* **Customer (CIF) ≠ login.** A banker onboards a customer in the staff portal (**Customers → Capture customer**):
  identity data, the email address, a **picture of the national ID card or passport** and a **picture of the
  specimen signature** are all required. This creates a `Customer` record with a CIF number and a KYC case; it
  creates no login. KYC is done by staff only, never in the app.
* Pictures are stored with random names under `MEDIA_ROOT/kyc/`, never served from a public URL, and shown only
  through an audited staff view (ID: `kyc.documents`; tellers may see the signature to check a withdrawal slip).
* An account can only be opened (maker/checker) for a customer with verified KYC **and** both pictures on file.
* **Mobile access.** The customer installs the app and registers with their email (OTP-verified). At the branch, a
  banker (Customer Service or Branch Manager, permission `accounts.link_mobile`) links that login to the account
  on the customer page. The link is refused unless the login's email is **exactly the email captured at
  onboarding**, the login is a verified customer login, and the account is not already linked. An account holds
  at most one mobile login (a card belongs to an account, so a card has one too). Link and unlink are audited.
* **Cash only at the counter.** The services refuse deposits and withdrawals unless posted by a teller; the mobile
  API has no deposit or withdrawal endpoint. Counter transactions record the teller's branch and show in the
  customer's mobile history as `"performed_by": "Teller at <branch>"`, with `direction` credit/debit.
* Staff cannot sign in to the mobile API, and customers cannot sign in to the staff portal.
* Card numbers are not stored: only a keyed hash (`CARD_PAN_HASH_KEY`, defaults to `SECRET_KEY`) and the last four
  digits. The full number and CVV are shown once, when the card is issued.

**Upgrading an existing database:** `python manage.py migrate` copies every existing customer login into a
`Customer` record, keeps self-registered users linked to their accounts, and removes the placeholder logins staff
onboarding used to create (so those customers can now register in the app with their own email). Existing KYC cases
have no pictures: upload them through *Resubmit* before opening new accounts for those customers.

## Roles and what they can do

| Role | Permissions |
|---|---|
| Teller | accounts.view, customers.view, teller.cash, teller.session, teller.transfer |
| Customer Service Officer | accounts.link_mobile, accounts.open_request, accounts.restrict_request, accounts.view, customers.capture, customers.view, kyc.documents |
| KYC Analyst | customers.view, kyc.documents, kyc.review |
| Compliance Officer | aml.investigate, aml.view, customers.view, kyc.approve, kyc.documents, payments.view |
| MLRO | aml.decide, aml.investigate, aml.view, customers.view, kyc.approve, kyc.documents, payments.view |
| Branch Manager | accounts.approve, accounts.link_mobile, accounts.restrict_request, accounts.view, customers.view, kyc.documents, reports.operational, teller.approve, teller.journal_all, teller.tills_review |
| Head of Operations | accounts.approve, accounts.view, approvals.any_branch, customers.view, gl.view, payments.approve, payments.view, reports.operational, teller.approve, teller.journal_all, teller.tills_review |
| Payments Officer | accounts.view, customers.view, payments.initiate, payments.receive, payments.view |
| Treasury Dealer | accounts.view |
| Credit Officer | accounts.view, customers.view |
| Finance Officer | gl.journal_create, gl.view, reports.operational |
| Chief Financial Officer | approvals.any_branch, gl.journal_approve, gl.view, reports.operational |
| Risk Officer | gl.view, reports.operational, security.matrix |
| Internal Auditor | accounts.view, aml.view, audit.export, audit.view, customers.view, gl.view, kyc.documents, payments.view, reports.operational, security.matrix, teller.journal_all |
| Chief Executive Officer | gl.view, reports.operational, security.matrix |
| System Administrator | security.matrix, users.manage |
| Security Administrator / CISO | audit.export, audit.view, security.matrix |

## SWIFT payments (ISO 20022 pacs.008)

Staff portal → **Payments**. pacs.008 is the message one bank sends another to pay a customer.

| Step | Who (permission) | What happens |
|---|---|---|
| Translate and download | Payments Officer, Head of Operations, Compliance Officer, MLRO, Internal Auditor (`payments.view`) | Any stored payment, or any uploaded pacs.008 file (**Translate a message**, nothing stored), shown field by field in plain language; download the original XML or a readable PDF. Every view and download is audited. |
| Prepare an outgoing payment | Payments Officer (`payments.initiate`) | From the customer's signed payment order: debit account, beneficiary, IBAN/account, BIC, charges. Builds the pacs.008.001.08 draft. **No money moves.** |
| Release it (send money out) | Head of Operations (`payments.approve`), never the person who prepared it | Customer debited, ledger Dr 2010 customer deposits / Cr 1030 nostro, final XML written to the SWIFT outbox (`SWIFT_OUTBOX_DIR`). |
| Transmit | Payments Officer (`payments.initiate`) | Loads the outbox file into the bank's SWIFT interface and records the SWIFT reference. There is no live SWIFT connection in this system. |
| Import an incoming payment | Payments Officer (`payments.receive`) | Upload the pacs.008 received through SWIFT. Refused if it is not addressed to our BIC (`BANK_BIC`); a payment can never be imported twice. The beneficiary account is matched by account number or IBAN. **No money moves.** |
| Credit the customer | Payments Officer requests (`payments.receive`), Head of Operations approves (`payments.approve`) | Customer credited, ledger Dr 1030 nostro / Cr 2010 customer deposits. |

Released and credited payments appear in the customer's mobile history and statements as *Outgoing/Incoming payment (SWIFT)*,
`"performed_by": "Bank payments department (SWIFT)"`, and on the teller's account view. Uploaded XML is parsed with DTDs and
entities refused. Set `BANK_BIC` (placeholder `MAROBIBI`) and `BANK_NAME` in the environment before real use.

## FRS coverage (Marov Bank Functional Requirements Specification)

| FRS area | Status |
|---|---|
| Roles, least privilege, SoD (21, 22) | Built – permission matrix, server-side enforcement, hidden navigation |
| Maker / checker approvals (15) | Built – generic engine with thresholds, branch scope, no self-approval |
| Customer onboarding & KYC (4) | Built – customer record (CIF), mandatory ID/passport and signature pictures, duplicate detection, analyst review, risk/PEP/EDD, compliance approval, review dates |
| Sanctions / AML monitoring (5) | Partly – alerts from suspicious-activity rules, investigation, escalation, MLRO decision. Screening result is entered manually; no external list feed |
| Teller, tills, vault (8) | Built for tills and cash operations (open/close, counted vs expected, variance). Vault and inter-till transfers not built |
| General ledger (12) | Built – chart of accounts, journals, manual journal with approval, reversal, trial balance |
| Audit (17) | Built – hash chain, verify, export |
| Payments / ISO 20022 | Built for SWIFT pacs.008: outgoing (maker/checker release, outbox file), incoming (import, credit with approval), plain-language translation. No live SWIFT link, no pacs.002/004/009, camt or clearing |
| Mobile banking | Built – banker-linked accounts, full history incl. teller operations, transfers, cards. No cash in or out |

**Not built** (outside this delivery): payment status reports, returns and cover messages (pacs.002/004/009), camt statements, local clearing, a live SWIFT connection, lending and credit workflows, treasury and FX,
bank reconciliation and EOD batch, corporate accounts and mandates, MFA for staff, risk register, regulatory reporting
packs, vault management. Treat this as a secure base to extend, not a complete bank.

## Layout

`core_apps/portal` (RBAC, layout, users, audit) · `approvals` · `customers` (KYC) · `aml` · `ledger` · `teller` ·
plus `users`, `accounts`, `transactions`, `cards`, `security` for the mobile banking API.

Production notes: set the environment variables `DEBUG=False` and a real `SECRET_KEY`, serve over HTTPS,
and move to PostgreSQL before real money – SQLite is for development and evaluation.
