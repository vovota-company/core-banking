"""Risk register: risks scored likelihood x impact (1-5 each) before and after controls, mitigation actions,
loss events, and the history of every assessment."""

import uuid

from django.conf import settings
from django.db import models

from core_apps.common.models import TimeStampedModel

SCALE = [(i, str(i)) for i in range(1, 6)]
LIKELIHOOD_HELP = "1 rare · 2 unlikely · 3 possible · 4 likely · 5 almost certain"
IMPACT_HELP = "1 minor · 2 moderate · 3 major · 4 severe · 5 critical"


def rating(score: int) -> str:
    if score >= 16:
        return "critical"
    if score >= 10:
        return "high"
    if score >= 5:
        return "medium"
    return "low"



def new_risk_ref():
    return "RSK" + uuid.uuid4().hex[:8].upper()


def new_event_ref():
    return "LOSS" + uuid.uuid4().hex[:8].upper()


class Risk(TimeStampedModel):
    class Category(models.TextChoices):
        OPERATIONAL = "operational", "Operational (process, people)"
        CREDIT = "credit", "Credit"
        MARKET = "market", "Market and FX"
        LIQUIDITY = "liquidity", "Liquidity"
        COMPLIANCE = "compliance", "Compliance, AML and sanctions"
        IT = "it", "IT and cyber security"
        FRAUD = "fraud", "Fraud"
        LEGAL = "legal", "Legal"
        STRATEGIC = "strategic", "Strategic and business"
        REPUTATION = "reputation", "Reputation"

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        MITIGATING = "mitigating", "Being mitigated"
        ACCEPTANCE_PENDING = "accept_pending", "Acceptance waiting for approval"
        ACCEPTED = "accepted", "Accepted"
        CLOSED = "closed", "Closed"

    reference = models.CharField(max_length=12, unique=True, default=new_risk_ref, editable=False)
    title = models.CharField(max_length=160)
    category = models.CharField(max_length=12, choices=Category.choices)
    department = models.CharField(max_length=80, help_text="Department or process where the risk sits")
    description = models.TextField(help_text="What could happen")
    cause = models.TextField(blank=True)
    consequence = models.TextField(blank=True)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="risks_owned")
    inherent_likelihood = models.PositiveSmallIntegerField(choices=SCALE, help_text=LIKELIHOOD_HELP)
    inherent_impact = models.PositiveSmallIntegerField(choices=SCALE, help_text=IMPACT_HELP)
    controls = models.TextField(help_text="Controls in place today")
    residual_likelihood = models.PositiveSmallIntegerField(choices=SCALE, help_text=LIKELIHOOD_HELP)
    residual_impact = models.PositiveSmallIntegerField(choices=SCALE, help_text=IMPACT_HELP)
    status = models.CharField(max_length=14, choices=Status.choices, default=Status.OPEN, db_index=True)
    next_review = models.DateField()
    acceptance_reason = models.TextField(blank=True)
    approval_reference = models.CharField(max_length=15, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["-residual_likelihood", "-residual_impact", "reference"]

    def __str__(self) -> str:
        return f"{self.reference} {self.title}"

    @property
    def inherent_score(self) -> int:
        return self.inherent_likelihood * self.inherent_impact

    @property
    def residual_score(self) -> int:
        return self.residual_likelihood * self.residual_impact

    @property
    def inherent_rating(self) -> str:
        return rating(self.inherent_score)

    @property
    def residual_rating(self) -> str:
        return rating(self.residual_score)

    @property
    def above_appetite(self) -> bool:
        return self.residual_score > settings.RISK_APPETITE_SCORE


class RiskAssessment(models.Model):
    """History: one row each time a risk is created or re-scored."""

    risk = models.ForeignKey(Risk, on_delete=models.CASCADE, related_name="assessments")
    assessed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    assessed_at = models.DateTimeField(auto_now_add=True)
    inherent_likelihood = models.PositiveSmallIntegerField()
    inherent_impact = models.PositiveSmallIntegerField()
    residual_likelihood = models.PositiveSmallIntegerField()
    residual_impact = models.PositiveSmallIntegerField()
    note = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["-assessed_at", "-id"]


class RiskAction(TimeStampedModel):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        DONE = "done", "Done"
        CANCELLED = "cancelled", "Cancelled"

    risk = models.ForeignKey(Risk, on_delete=models.CASCADE, related_name="actions")
    description = models.CharField(max_length=300)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="risk_actions")
    due_date = models.DateField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    completed_at = models.DateTimeField(null=True, blank=True)
    completion_note = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["status", "due_date"]

    @property
    def overdue(self) -> bool:
        from django.utils import timezone

        return self.status == self.Status.OPEN and self.due_date < timezone.localdate()


class LossEvent(TimeStampedModel):
    """An incident that caused (or nearly caused) a loss: fraud, error, outage, fine..."""

    class Status(models.TextChoices):
        REPORTED = "reported", "Reported"
        REVIEWED = "reviewed", "Reviewed by risk"
        CLOSED = "closed", "Closed"

    reference = models.CharField(max_length=12, unique=True, default=new_event_ref, editable=False)
    risk = models.ForeignKey(Risk, null=True, blank=True, on_delete=models.PROTECT, related_name="events")
    category = models.CharField(max_length=12, choices=Risk.Category.choices)
    occurred_on = models.DateField()
    discovered_on = models.DateField()
    description = models.TextField()
    gross_loss = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    recovered = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    currency = models.CharField(max_length=3)
    near_miss = models.BooleanField(default=False, help_text="Nothing was lost this time")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.REPORTED)
    reported_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    branch = models.ForeignKey("users.Branch", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    root_cause = models.TextField(blank=True)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="+")

    class Meta:
        ordering = ["-occurred_on", "-created_at"]

    @property
    def net_loss(self):
        return self.gross_loss - self.recovered
