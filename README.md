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
* Django admin: <http://127.0.0.1:8000/admin/> – demo superuser `admin@marov.test`, same password.
* Real installation: skip `seed_demo`; create the Django superuser with `python manage.py createsuperuser`
  (asks for email, names and password; nothing is stored in git); create the first administrator with
  `python manage.py create_staff you@bank.bi --role system_admin --branch HO`, then add staff from **Administration → Staff users**.
* Tests: `python manage.py test core_apps` (238 tests).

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
* **Two-step sign in (MFA) for all staff and Django admin**: after the password, a 6-digit code from an authenticator
  app (Google / Microsoft Authenticator, FreeOTP). First sign-in enrols the phone by QR code and shows 8 one-time
  recovery codes. Secrets are encrypted at rest, a code works once, 5 wrong codes sign the user out, every step is
  audited. Lost phone: **Administration → Staff users → Reset MFA**, or `python manage.py reset_staff_mfa <email>` for
  privileged accounts. `STAFF_MFA_REQUIRED=False` in `.envs/.env.local` turns it off (demo machines only).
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
| Customer Service Officer | accounts.link_mobile, accounts.open_request, accounts.restrict_request, accounts.view, customers.capture, customers.view, kyc.documents, mandates.capture |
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

## SWIFT payments (ISO 20022, CBPR+)

Staff portal → **Payments** and **Compliance**. Every file exchanged with SWIFT is kept in **SWIFT messages**; outgoing
files carry the Business Application Header (head.001.001.02) inside a `RequestPayload` and are written to the
outbox folder (`SWIFT_OUTBOX_DIR`) for the bank's SWIFT interface (Alliance Access / Lite2). There is no live SWIFT
connection in this system: a Payments Officer loads each file and records the reference SWIFT returns.

| Message | Out (we send) | In (we import) |
|---|---|---|
| pacs.008 customer credit transfer | Customer payment, serial or with cover | Payment to credit to a customer |
| pacs.009 bank transfer / COV | Bank-to-bank transfer from a nostro; cover for a COVE pacs.008 | Bank transfer to book to GL; cover matched to its pacs.008 by UETR |
| pacs.002 status report | ACCC after crediting; RJCT when we decline | Updates our payment (ACCC completes it, RJCT leads to a refund) |
| pacs.004 return | Return of an incoming payment (debits the customer if already credited) | Return of our payment: refund the customer the returned amount |
| camt.056 / camt.029 recall | Recall our payment / answer a recall (refuse) | Recall of a payment we received / answer to our recall |
| camt.053 / camt.054 statement | Statement of a vostro account, built from our ledger, to the bank that holds it | Nostro statement, auto-matched to payments, reconciliation |
| camt.052 intraday report | – | Kept for information during the day (reconciliation uses camt.053) |
| camt.057 notice to receive | Tell our nostro bank that money is coming (e.g. a treasury deal) | Money announced to us; linked to the payment by UETR when it arrives |

Any of these files can be read in plain language (**Translate a message**, nothing stored), and every stored payment
and message can be downloaded as XML or as a readable PDF. Views and downloads are audited.

**Who does what**

| Step | Who (permission) |
|---|---|
| Translate, read, download | Payments Officer, Head of Operations, Treasury Dealer, Compliance Officer, MLRO, Finance Officer, CFO, Internal Auditor (`payments.view`) |
| Prepare outgoing customer payments, record transmission, recall | Payments Officer (`payments.initiate`) |
| Import incoming files, request credits, decline, return, refund, refuse recalls | Payments Officer (`payments.receive`) |
| Prepare bank-to-bank transfers (pacs.009), send notices to receive (camt.057) | Treasury Dealer (`payments.bank_transfer`) |
| Release outgoing, approve credits, returns, refunds, bookings | Head of Operations (`payments.approve`), never the maker |
| Nostro / vostro correspondent accounts | Head of Operations, CFO (`payments.correspondents`) |
| Reconcile nostro statements, send vostro statements | Payments Officer, Finance Officer (`payments.reconcile`); charges booked through a manual journal approved by the CFO |
| Sanctions review of held payments | Compliance Officer, MLRO (`aml.investigate`), never the maker |
| Sanctions lists (add, CSV import) | Compliance Officer, MLRO (`sanctions.manage`) |

**Controls.** Every beneficiary and payer is screened against the sanctions lists (similar spellings and word order
included) and the high-risk countries (`HIGH_RISK_COUNTRIES`); a possible match holds the payment for compliance,
and a confirmed match blocks it and opens an AML alert. A payment identical to one from the last 48 hours needs an
explicit "not a duplicate" confirmation. Releases after the currency cut-off (`SWIFT_CUTOFFS`, bank local time) or on a
weekend/holiday (`BANK_HOLIDAYS`) take the next business day as value date. Cover payments are credited only once the
cover has arrived. Nothing moves money without a second person.

**Ledger.** Outgoing: Dr 2010 customer deposits / Cr the nostro of the bank we instruct. Incoming: Dr the vostro of the
sending bank (INDA), or our nostro with them or with the cover bank (INGA, COVE) / Cr 2010. Set up the correspondent
accounts (each mirrored by its own GL account) under **Payments → Correspondent accounts**; without one, 1030 nostro
and 2040 due-to-banks are used. Payments appear in the customer's mobile history and statements.

Set in `.envs/.env.local` before real use: `BANK_BIC` (placeholder `MAROBIBI`), `BANK_NAME`, `SWIFT_OUTBOX_DIR`,
`SWIFT_FILE_FORMAT` (`requestpayload`, or `document` if your interface adds the header), `SWIFT_CUTOFF_USD`/`_EUR`,
`BANK_HOLIDAYS`, `HIGH_RISK_COUNTRIES`, `TIME_ZONE` (default Africa/Bujumbura).

## Branch vault

Staff portal → **Branch & teller → Vault** (`core_apps/vault`). The vault's cash is GL **1011**, tills are **1010**.

| Step | Who | Ledger |
|---|---|---|
| Record cash coming in (central bank, cash centre, other branch) or leaving | Head Teller (vault custodian, `vault.operate`) prepares, Branch Manager / Head of Operations approves (`vault.approve`) | Dr 1011 / Cr chosen GL, or the reverse |
| Issue cash to a teller's open till | Head Teller hands it over, the teller confirms receipt on **My till** | Dr 1010 / Cr 1011 |
| Return cash from a till | Teller returns it from **My till**, the Head Teller confirms | Dr 1011 / Cr 1010 |
| Count the vault | Head Teller counts, a second person verifies; a difference is audited and booked by manual journal | – |

The vault can never go below zero, a teller cannot return more than their till holds, notes can be listed (e.g.
`100x20, 50x10`) and must add up, and every step is audited. The till's expected cash includes cash from and to the
vault. Demo login: `head.teller@marov.test`.

## Lending

Staff portal → **Lending** (`core_apps/lending`); customers see their loans and schedules at `GET /api/v1/loans/`.

| Step | Who | Ledger |
|---|---|---|
| Loan products (rate, method, limits, fee, penalty rate) | Credit Manager (`lending.products`) | – |
| Application: KYC must be verified, amount/term within the product, affordability check (repayments ≤ `LOAN_MAX_DTI`% of income unless justified) | Credit Officer (`lending.originate`) | – |
| Credit approval | Credit Manager (`lending.approve`); from `LOAN_LARGE_AMOUNT` the CEO or CFO (`lending.approve_large`) | – |
| Disbursement after the conditions are confirmed (contract, collateral) | Credit Officer requests, Head of Operations approves (`lending.disburse`) | Dr 1500 / Cr 2010, fee Dr 2010 / Cr 4010 |
| Interest of an instalment when it falls due | automatic | Dr 1510 / Cr 4020 |
| Repayment from the customer's account (penalty, interest, then principal, oldest first); early repayment recalculates the remaining instalments | Credit Officer (end-of-day batch collects automatically) | Dr 2010 / Cr 4020, 1510, 1500 |
| Write-off (after `LOAN_WRITE_OFF_MIN_DPD` days past due) | Credit Officer requests, CEO or CFO approves | Dr 5030 / Cr 1500, 1510 |

Schedules: equal instalments (annuity) or equal principal. Loans are classified by days past due: standard (0-30),
watch (31-90), substandard (91-180), doubtful (181-360), loss (over 360). Demo logins: `credit.officer@marov.test`,
`credit.manager@marov.test`.

## FX and treasury

Staff portal → **Treasury & FX** (`core_apps/treasury`); mobile: `GET /api/v1/fx/rates/`, `POST /api/v1/fx/quote/`,
`POST /api/v1/fx/convert/` (between the customer's own accounts).

* **Rates**: the Treasury Dealer publishes a mid rate and spread per currency (base currency `BANK_BASE_CURRENCY`,
  default BIF). A move above `FX_RATE_MAX_MOVE`% waits for the CFO.
* **Customer exchange**: Teller or Customer Service (`fx.convert`) quotes and books an exchange between two accounts of
  the same customer; from `FX_APPROVAL_LIMIT` (base equivalent) a Treasury Dealer or the CFO approves. Mobile customers
  can exchange up to `MOBILE_FX_LIMIT`; a quote is honoured only if the rate has not changed.
* **Interbank deals**: the Treasury Dealer records a deal with another bank (settled on our nostros); the CFO approves.
* **Positions and limits**: open position per currency with its base-currency cost, value at mid and usage of
  `FX_POSITION_LIMITS`; an exchange that would breach a limit is refused.
* **Ledger**: every leg at the mid rate on 1600 (currency position) and 1601 (base equivalent), the spread straight to
  4030; the end-of-day batch revalues positions to 4031.

## End of day

Staff portal → **Operations → End of day** (`core_apps/eod`), run by the Head of Operations (`eod.run`), or nightly:
`python manage.py run_eod --user <head-of-operations email>` (cron / Windows Task Scheduler; closes every missing day
up to yesterday, in order).

1. **Checks** (the day is not closed if one fails): all tills closed, no cash waiting between vault and tills, ledger
   balanced in every currency, customer balances equal to GL 2010. Pending approvals and unsent SWIFT files are warnings.
2. **Loans**: interest of instalments due, automatic collection from the repayment account, penalty for the day,
   days past due and classification.
3. **Deposit interest**: daily accrual on the end-of-day balance (`DEPOSIT_INTEREST_RATES`, e.g.
   `savings:BIF:4,savings:USD:1.5`), Dr 5010 / Cr 2020; on the last day of the month it is paid to the accounts, less
   `DEPOSIT_INTEREST_WHT_PERCENT` withholding tax (Cr 2030).
4. **FX revaluation** of open positions (4031).
5. **Trial balance snapshot** kept with the day. Each day runs in one database transaction: if a step fails, nothing
   of that day is kept and the error is shown.

## Company accounts and signing mandates

At capture, choose **Customer type: Company** and give the registered name, trade register number and NIF; the person
named is the legal representative. For any account (usually a company's), Customer Service opens the customer →
**Mandate** next to the account (`mandates.capture`) and enters, from the board resolution:

* the **signatories**: name, title, group (A, B, C), ID number, specimen signature picture, and optionally the email
  of the company's mobile banking login. They get codes S1, S2, ...
* the **signing rules**, one band per line, e.g. `5000: any 1`, `50000: A1 + B1`, `above: A2`.

The mandate takes effect when a Branch Manager / Head of Operations approves it (approval kind `mandate`,
`accounts.approve`); a new mandate replaces the old one, which is kept in the history. The active mandate is enforced:

* **Counter** withdrawals and transfers: the teller types the codes of the people who signed the slip ("Signed by",
  e.g. `S1,S3`); the account card shows each signatory's specimen signature (every view is audited). The signers are
  written into the teller journal.
* **Outgoing SWIFT payments**: same "Signed by" field on the payment order.
* **Mobile banking** (transfers and currency exchange): allowed only when the login's email is a signatory's and that
  person may sign alone for the amount; otherwise "sign at the branch".

Accounts without a mandate work as before (the holder's own signature).

## Regulatory reporting

Staff portal → **Finance → Regulatory reporting** (`core_apps/regreport`). Returns are generated from the books for a
closed period, in the base currency (foreign amounts at the mid rate in force, listed on the return):

| Return | Content | Prepared by → approved by |
|---|---|---|
| Statement of financial position | GL assets, liabilities, equity and result to date | Finance Officer → CFO |
| Income statement | Income and expenses of the period | Finance Officer → CFO |
| Prudential ratios | Core capital, risk-weighted assets, capital adequacy, liquidity, large exposures, open FX positions, each flagged OK / BREACH | Finance Officer → CFO |
| Loan classification | Loans by class, NPL ratio, required provisions, write-offs | Finance Officer → CFO |
| Deposits | By product and currency, by customer type, top 20 depositors | Finance Officer → CFO |
| Large cash transactions (FIU) | Counter cash at or above `REG_CASH_REPORT_THRESHOLD`, with the ID shown | Compliance Officer / MLRO → MLRO |
| Suspicious transaction reports (FIU) | Alerts the MLRO decided to report | Compliance Officer / MLRO → MLRO |

A return waiting for approval or approved is frozen; download it as CSV or XML, file it with the regulator, then
**Mark as submitted** with the acknowledgement. Rejections keep the reason. Limits, risk weights and provision rates are
`REG_*` settings with placeholder defaults: **set them to the central bank's current rules** before relying on them, and
map the CSV / XML to the regulator's own templates if it requires a specific layout.

## Risk register

Staff portal → **Oversight → Risk register** (`core_apps/risk`), kept by the Risk Officer (`risk.manage`), read by the
CEO, CFO, Head of Operations and Internal Audit (`risk.view`).

* **Risks** by category (operational, credit, market and FX, liquidity, compliance, IT and cyber, fraud, legal,
  strategic, reputation), with an owner, the controls in place, and scores likelihood × impact (1 to 5 each) before
  controls (inherent) and after (residual): low up to 4, medium 5-9, high 10-15, critical 16-25. Every re-scoring is
  kept with its reason. Heat map of open risks.
* **Actions** with an owner and due date; the owner finishes them with evidence. Overdue actions and risks due for
  review are listed.
* **Acceptance**: a risk within appetite (`RISK_APPETITE_SCORE`, residual score, default 9) is accepted by the risk
  officer; above it, the CEO approves (approval kind `risk_acceptance`, `risk.approve`).
* **Loss events and near misses**: most managers can report one (`risk.report_event`, menu "Report a loss event");
  someone other than the reporter reviews it, gives the root cause and links it to a risk.
* **Key risk indicators** read live from the system: till differences, failed staff sign-ins, access denied, stale
  approvals, AML backlog, non-performing loans, FX limit usage, overdue risk actions, loss events. Thresholds in
  `RISK_KRI_THRESHOLDS`.

## FRS coverage (Marov Bank Functional Requirements Specification)

| FRS area | Status |
|---|---|
| Roles, least privilege, SoD (21, 22) | Built – permission matrix, server-side enforcement, hidden navigation |
| Maker / checker approvals (15) | Built – generic engine with thresholds, branch scope, no self-approval |
| Customer onboarding & KYC (4) | Built – customer record (CIF), mandatory ID/passport and signature pictures, duplicate detection, analyst review, risk/PEP/EDD, compliance approval, review dates |
| Sanctions / AML monitoring (5) | Partly – alerts from suspicious-activity rules, investigation, escalation, MLRO decision. Screening result is entered manually; no external list feed |
| Teller, tills, vault (8) | Built – tills (open/close, counted vs expected, variance) and branch vault: cash issued to and returned from tills, cash in/out with approval, dual-control counts, GL 1010 tills / 1011 vault |
| General ledger (12) | Built – chart of accounts, journals, manual journal with approval, reversal, trial balance |
| Audit (17) | Built – hash chain, verify, export |
| Payments / ISO 20022 | Built – pacs.008, pacs.009 (core and COV), pacs.002, pacs.004, camt.056/029, camt.052/053/054/057, nostro reconciliation and vostro statements, sanctions screening, cut-offs. No live SWIFT link (outbox files), no local clearing (ACH/RTGS) |
| Lending and credit | Built – products, applications with affordability check, tiered approval, disbursement with approval, schedules, repayments, arrears classification, write-off |
| FX and treasury | Built – rate sheet with approval of large moves, customer exchange (counter and mobile), interbank deals, positions, limits, revaluation |
| End of day | Built – blocking checks, loan collection and arrears, deposit interest accrual and payment with tax, FX revaluation, trial balance snapshot, nightly command |
| Corporate accounts and mandates | Built – company customers, versioned mandates with signatory groups and amount bands, approval, enforced at counter, SWIFT and mobile |
| Regulatory reporting | Built – financial statements, prudential ratios, loan classification, deposits, FIU cash and STR returns, maker/checker, CSV/XML export, submission tracking. Regulator-specific templates to map |
| Risk register | Built – risks with inherent and residual scores, history, heat map, actions, acceptance above appetite by the CEO, loss events, live key risk indicators |
| Mobile banking | Built – banker-linked accounts, full history incl. teller operations, transfers, cards. No cash in or out |

**Not built** (outside this delivery): local clearing (ACH / RTGS), a live SWIFT connection, money-market and securities treasury. Treat this as a secure base to extend, not a complete bank.

## Layout

`core_apps/portal` (RBAC, layout, users, audit) · `approvals` · `customers` (KYC) · `aml` · `ledger` · `teller` ·
plus `users`, `accounts`, `transactions`, `cards`, `security` for the mobile banking API.

Production notes: set the environment variables `DEBUG=False` and a real `SECRET_KEY`, serve over HTTPS,
and move to PostgreSQL before real money – SQLite is for development and evaluation.
