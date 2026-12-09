"""Loans: products, applications that become loans, repayment schedules and repayments.

Ledger: 1500 loans and advances (principal), 1510 interest receivable (interest that has fallen due),
4020 interest income, 4010 fee income, 5030 loan losses.
"""

import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q

from core_apps.common.models import TimeStampedModel

ZERO = Decimal("0.00")


def new_loan_ref() -> str:
    return "LN" + uuid.uuid4().hex[:10].upper()


class LoanProduct(TimeStampedModel):
    class Method(models.TextChoices):
        ANNUITY = "annuity", "Equal instalments (annuity)"
        DECLINING = "declining", "Equal principal, interest on the balance"

    code = models.CharField(max_length=12, unique=True)
    name = models.CharField(max_length=80)
    currency = models.CharField(max_length=3)
    annual_rate = models.DecimalField(max_digits=6, decimal_places=3, help_text="Nominal yearly interest rate, %")
    method = models.CharField(max_length=10, choices=Method.choices, default=Method.ANNUITY)
    min_amount = models.DecimalField(max_digits=18, decimal_places=2)
    max_amount = models.DecimalField(max_digits=18, decimal_places=2)
    min_term = models.PositiveSmallIntegerField(help_text="Months")
    max_term = models.PositiveSmallIntegerField(help_text="Months")
    fee_percent = models.DecimalField(max_digits=5, decimal_places=2, default=0,
                                      help_text="Arrangement fee, % of the amount, charged at disbursement")
    penalty_rate = models.DecimalField(max_digits=6, decimal_places=3, default=0,
                                       help_text="Yearly penalty rate on overdue amounts, %")
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["code"]
        constraints = [
            models.CheckConstraint(condition=Q(min_amount__gt=0) & Q(max_amount__gte=models.F("min_amount")),
                                   name="loanproduct_amounts"),
            models.CheckConstraint(condition=Q(min_term__gt=0) & Q(max_term__gte=models.F("min_term")),
                                   name="loanproduct_terms"),
        ]

    def __str__(self) -> str:
        return f"{self.code} {self.name} ({self.currency}, {self.annual_rate}%)"


class Loan(TimeStampedModel):
    class Status(models.TextChoices):
        PENDING_APPROVAL = "pending_approval", "Waiting for credit approval"
        APPROVED = "approved", "Approved, not yet disbursed"
        PENDING_DISBURSEMENT = "pending_disb", "Waiting for disbursement approval"
        ACTIVE = "active", "Active"
        CLOSED = "closed", "Repaid and closed"
        REJECTED = "rejected", "Declined"
        WRITE_OFF_PENDING = "wo_pending", "Write-off waiting for approval"
        WRITTEN_OFF = "written_off", "Written off"

    class Classification(models.TextChoices):
        STANDARD = "standard", "Standard (0-30 days past due)"
        WATCH = "watch", "Watch (31-90 days)"
        SUBSTANDARD = "substandard", "Substandard (91-180 days)"
        DOUBTFUL = "doubtful", "Doubtful (181-360 days)"
        LOSS = "loss", "Loss (over 360 days)"

    reference = models.CharField(max_length=12, unique=True, default=new_loan_ref, editable=False)
    customer = models.ForeignKey("customers.Customer", on_delete=models.PROTECT, related_name="loans")
    account = models.ForeignKey("accounts.BankAccount", on_delete=models.PROTECT, related_name="loans",
                                help_text="Disbursement and repayment account")
    product = models.ForeignKey(LoanProduct, on_delete=models.PROTECT, related_name="loans")
    currency = models.CharField(max_length=3)
    principal = models.DecimalField(max_digits=18, decimal_places=2)
    term_months = models.PositiveSmallIntegerField()
    annual_rate = models.DecimalField(max_digits=6, decimal_places=3)
    method = models.CharField(max_length=10, choices=LoanProduct.Method.choices)
    fee_amount = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    instalment = models.DecimalField(max_digits=18, decimal_places=2, default=0, help_text="First instalment")
    purpose = models.CharField(max_length=255)
    monthly_income = models.DecimalField(max_digits=18, decimal_places=2)
    monthly_obligations = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    debt_to_income = models.DecimalField(max_digits=6, decimal_places=2, default=0, help_text="%")
    dti_justification = models.CharField(max_length=500, blank=True)
    collateral = models.CharField(max_length=500, blank=True)
    guarantor = models.CharField(max_length=255, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, db_index=True)
    classification = models.CharField(max_length=12, choices=Classification.choices, default=Classification.STANDARD)
    days_past_due = models.PositiveIntegerField(default=0)
    officer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="loans_originated")
    branch = models.ForeignKey("users.Branch", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    approval_reference = models.CharField(max_length=15, blank=True)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.CharField(max_length=500, blank=True)
    disbursement_conditions = models.CharField(max_length=500, blank=True)
    disbursed_at = models.DateTimeField(null=True, blank=True)
    disbursed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                     related_name="+")
    disbursement_txn = models.CharField(max_length=19, blank=True)
    first_due_date = models.DateField(null=True, blank=True)
    maturity_date = models.DateField(null=True, blank=True)
    outstanding_principal = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    closed_at = models.DateTimeField(null=True, blank=True)
    written_off_amount = models.DecimalField(max_digits=18, decimal_places=2, default=0)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.reference} {self.customer} {self.principal} {self.currency}"


class Instalment(models.Model):
    loan = models.ForeignKey(Loan, on_delete=models.CASCADE, related_name="instalments")
    number = models.PositiveSmallIntegerField()
    due_date = models.DateField(db_index=True)
    principal_due = models.DecimalField(max_digits=18, decimal_places=2)
    interest_due = models.DecimalField(max_digits=18, decimal_places=2)
    principal_paid = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    interest_paid = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    penalty_due = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    penalty_paid = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    interest_recognised = models.BooleanField(default=False, help_text="Interest booked to 1510/4020 at due date")
    paid_at = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["loan", "number"]
        constraints = [models.UniqueConstraint(fields=["loan", "number"], name="instalment_unique_number")]

    @property
    def total_due(self) -> Decimal:
        return self.principal_due + self.interest_due + self.penalty_due

    @property
    def unpaid_principal(self) -> Decimal:
        return self.principal_due - self.principal_paid

    @property
    def unpaid_interest(self) -> Decimal:
        return self.interest_due - self.interest_paid

    @property
    def unpaid_penalty(self) -> Decimal:
        return self.penalty_due - self.penalty_paid

    @property
    def unpaid(self) -> Decimal:
        return self.unpaid_principal + self.unpaid_interest + self.unpaid_penalty

    @property
    def is_paid(self) -> bool:
        return self.unpaid <= 0


class Repayment(TimeStampedModel):
    class Kind(models.TextChoices):
        SCHEDULED = "scheduled", "Instalment"
        PREPAYMENT = "prepayment", "Early repayment"
        SETTLEMENT = "settlement", "Full settlement"

    loan = models.ForeignKey(Loan, on_delete=models.PROTECT, related_name="repayments")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    amount = models.DecimalField(max_digits=18, decimal_places=2)
    principal = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    interest = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    penalty = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    transaction_reference = models.CharField(max_length=19)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["-created_at"]
