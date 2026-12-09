import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q

from core_apps.common.models import TimeStampedModel


def new_ref() -> str:
    return "PAY" + uuid.uuid4().hex[:12].upper()


class CorrespondentAccount(TimeStampedModel):
    """An account between us and another bank, and the GL account that mirrors it.

    * nostro: our account held at the other bank (asset). Money we send through them leaves it.
    * vostro: the other bank's account held with us (liability "due to banks").
    """

    class Kind(models.TextChoices):
        NOSTRO = "nostro", "Nostro (our account at the other bank)"
        VOSTRO = "vostro", "Vostro (their account with us)"

    kind = models.CharField(max_length=6, choices=Kind.choices)
    bic = models.CharField(max_length=11, help_text="The other bank's BIC")
    bank_name = models.CharField(max_length=140)
    currency = models.CharField(max_length=3)
    account_number = models.CharField(max_length=34, help_text="Account number as the account-holding bank knows it")
    gl_code = models.CharField(max_length=10, help_text="Chart of accounts code that mirrors this account")
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["kind", "currency", "bic"]
        constraints = [models.UniqueConstraint(fields=["kind", "bic", "currency"], name="correspondent_unique")]

    def __str__(self) -> str:
        return f"{self.get_kind_display().split(' ')[0]} {self.bic} {self.currency} ({self.gl_code})"


class Payment(TimeStampedModel):
    """One ISO 20022 pacs.008 credit transfer, outgoing (we pay out) or incoming (we credit a customer).

    `xml` keeps the exact message: the one we released to SWIFT, or the file that arrived. It is what
    staff download, and the readable "translation" is always produced from it.
    """

    class Direction(models.TextChoices):
        OUTGOING = "out", "Outgoing"
        INCOMING = "in", "Incoming"

    class Status(models.TextChoices):
        # outgoing
        PENDING_RELEASE = "pending_release", "Waiting for release approval"
        ON_HOLD = "on_hold", "Held for sanctions review"
        RELEASED = "released", "Released: in SWIFT outbox"
        TRANSMITTED = "transmitted", "Sent through SWIFT"
        COMPLETED = "completed", "Confirmed credited by the beneficiary bank"
        REJECTED_REMOTE = "rejected_remote", "Rejected by the receiving bank"
        REFUND_PENDING = "refund_pending", "Refund to customer waiting for approval"
        REFUNDED = "refunded", "Refunded to the customer"
        RETURNED_REMOTE = "returned_remote", "Returned by the receiving bank (pacs.004)"
        # incoming
        RECEIVED = "received", "Received: not yet credited"
        PENDING_CREDIT = "pending_credit", "Waiting for credit approval"
        CREDITED = "credited", "Credited to customer"
        DECLINED = "declined", "Declined: rejection (pacs.002) sent"
        RETURN_PENDING = "return_pending", "Return waiting for approval"
        RETURNED = "returned", "Returned to the sending bank (pacs.004)"
        # either
        REJECTED = "rejected", "Rejected by approver"
        FAILED = "failed", "Approved but could not be posted"

    class Kind(models.TextChoices):
        CUSTOMER = "customer", "Customer payment (pacs.008)"
        BANK = "bank", "Bank-to-bank transfer (pacs.009)"
        COVER = "cover", "Cover for a customer payment (pacs.009 COV)"

    reference = models.CharField(max_length=15, unique=True, default=new_ref, editable=False)
    direction = models.CharField(max_length=3, choices=Direction.choices, db_index=True)
    kind = models.CharField(max_length=8, choices=Kind.choices, default=Kind.CUSTOMER, db_index=True)
    status = models.CharField(max_length=16, choices=Status.choices, db_index=True)
    settlement_method = models.CharField(max_length=4, blank=True, help_text="INDA, INGA, COVE or CLRG")
    correspondent = models.ForeignKey(CorrespondentAccount, null=True, blank=True, on_delete=models.PROTECT,
                                      related_name="payments", help_text="Nostro/vostro the money moves through")
    gl_account = models.CharField(max_length=10, blank=True,
                                  help_text="Bank-to-bank transfers: GL account booked against the nostro")
    cover_received = models.BooleanField(default=False, help_text="COVE payments: the pacs.009 cover arrived")

    # Identification (GrpHdr / PmtId)
    message_id = models.CharField(max_length=35)
    end_to_end_id = models.CharField(max_length=35, blank=True)
    instruction_id = models.CharField(max_length=35, blank=True)
    uetr = models.CharField(max_length=36, blank=True, db_index=True)

    amount = models.DecimalField(max_digits=18, decimal_places=2)
    currency = models.CharField(max_length=3)
    settlement_date = models.DateField(null=True, blank=True)
    charge_bearer = models.CharField(max_length=4, blank=True)

    debtor_name = models.CharField(max_length=140, blank=True)
    debtor_account = models.CharField(max_length=34, blank=True)
    debtor_agent_bic = models.CharField(max_length=11, blank=True)
    creditor_name = models.CharField(max_length=140, blank=True)
    creditor_account = models.CharField(max_length=34, blank=True)
    creditor_agent_bic = models.CharField(max_length=11, blank=True)
    instructed_agent_bic = models.CharField(max_length=11, blank=True, help_text="Bank the message goes to")
    instructing_agent_bic = models.CharField(max_length=11, blank=True, help_text="Bank that sent the message")
    last_status_code = models.CharField(max_length=4, blank=True, help_text="Latest pacs.002 status, e.g. ACSP")
    last_status_reason = models.CharField(max_length=140, blank=True)

    class Cancellation(models.TextChoices):
        NONE = "", "—"
        REQUESTED = "requested", "We asked the other bank to cancel (camt.056 sent)"
        RECEIVED = "received", "The sending bank asks us to cancel (camt.056 received)"
        PENDING = "pending", "Cancellation pending at the other bank"
        ACCEPTED = "accepted", "Cancellation accepted"
        REFUSED = "refused", "Cancellation refused"

    class Screening(models.TextChoices):
        NONE = "", "Not screened"
        CLEAR = "clear", "No match"
        HIT = "hit", "Possible match: waiting for compliance"
        CLEARED = "cleared", "Cleared by compliance (false positive)"
        BLOCKED = "blocked", "Blocked by compliance (true match)"

    screening_status = models.CharField(max_length=8, choices=Screening.choices, blank=True, db_index=True)
    screening_hits = models.JSONField(default=list, blank=True)
    screening_note = models.CharField(max_length=255, blank=True)
    screening_decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                             on_delete=models.PROTECT, related_name="+")
    screening_decided_at = models.DateTimeField(null=True, blank=True)
    creditor_country = models.CharField(max_length=2, blank=True)
    debtor_country = models.CharField(max_length=2, blank=True)
    details = models.JSONField(default=dict, blank=True, help_text="Extra message data kept for the release step")

    cancellation_status = models.CharField(max_length=10, choices=Cancellation.choices, blank=True)
    cancellation_reason = models.CharField(max_length=140, blank=True)
    cancellation_case_id = models.CharField(max_length=35, blank=True)
    return_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True,
                                        help_text="Amount sent back by the other bank (may be net of charges)")
    return_reason = models.CharField(max_length=140, blank=True)
    remittance_info = models.CharField(max_length=140, blank=True)

    # Our customer's side: debited account (outgoing) or credited account (incoming)
    account = models.ForeignKey("accounts.BankAccount", null=True, blank=True, on_delete=models.PROTECT,
                                related_name="swift_payments")
    transaction = models.OneToOneField("transactions.Transaction", null=True, blank=True, on_delete=models.PROTECT,
                                       related_name="swift_payment")
    customer_instruction_ref = models.CharField(max_length=60, blank=True,
                                                help_text="Signed payment order / customer request reference")

    xml = models.TextField()
    xml_sha256 = models.CharField(max_length=64)
    source_filename = models.CharField(max_length=120, blank=True)
    received_in = models.ForeignKey("payments.SwiftMessage", null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="received_payments", help_text="Incoming file it arrived in")

    approval_reference = models.CharField(max_length=15, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    transmitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                       related_name="+")
    transmitted_at = models.DateTimeField(null=True, blank=True)
    swift_ack_ref = models.CharField(max_length=60, blank=True, help_text="Reference given by the SWIFT interface")
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["direction", "status"])]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="payment_amount_positive"),
            # the same incoming payment can never be imported (and so credited) twice
            models.UniqueConstraint(fields=["debtor_agent_bic", "message_id", "end_to_end_id", "uetr"],
                                    condition=Q(direction="in"), name="payment_incoming_unique"),
        ]

    def __str__(self) -> str:
        return f"{self.reference} {self.get_direction_display()} {self.amount} {self.currency}"

    @property
    def counterparty_name(self) -> str:
        return self.creditor_name if self.direction == self.Direction.OUTGOING else self.debtor_name

    @property
    def outbox_filename(self) -> str:
        return f"pacs008_{self.reference}.xml"

    @property
    def sender_bic(self) -> str:
        """For an incoming payment: the bank to answer (status report, return)."""
        return self.instructing_agent_bic or self.debtor_agent_bic


def new_msg_ref() -> str:
    return "MSG" + uuid.uuid4().hex[:12].upper()


class SwiftMessage(TimeStampedModel):
    """Every ISO 20022 file exchanged with SWIFT: what we queued for sending and what we received.

    Outgoing files wait in the outbox until a Payments Officer loads them into the SWIFT interface and
    records the reference it returns. An incoming file can be processed only once.
    """

    class Direction(models.TextChoices):
        OUTGOING = "out", "Outgoing"
        INCOMING = "in", "Incoming"

    class Status(models.TextChoices):
        QUEUED = "queued", "In outbox: to be sent"
        TRANSMITTED = "transmitted", "Sent through SWIFT"
        PROCESSED = "processed", "Processed"
        NEEDS_ACTION = "needs_action", "Needs action"

    reference = models.CharField(max_length=15, unique=True, default=new_msg_ref, editable=False)
    direction = models.CharField(max_length=3, choices=Direction.choices, db_index=True)
    msg_type = models.CharField(max_length=8, db_index=True, help_text="e.g. pacs.008")
    msg_definition = models.CharField(max_length=20, help_text="e.g. pacs.008.001.08")
    message_id = models.CharField(max_length=35)
    counterparty_bic = models.CharField(max_length=11, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, db_index=True)
    summary = models.CharField(max_length=255, blank=True)
    payment = models.ForeignKey(Payment, null=True, blank=True, on_delete=models.PROTECT, related_name="messages")
    xml = models.TextField()
    xml_sha256 = models.CharField(max_length=64)
    source_filename = models.CharField(max_length=120, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    transmitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                       related_name="+")
    transmitted_at = models.DateTimeField(null=True, blank=True)
    swift_ack_ref = models.CharField(max_length=60, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["msg_type", "message_id", "counterparty_bic"],
                                    condition=Q(direction="in"), name="swiftmessage_incoming_once"),
        ]

    def __str__(self) -> str:
        return f"{self.reference} {self.direction} {self.msg_type}"

    @property
    def filename(self) -> str:
        return f"{self.msg_type.replace('.', '')}_{self.reference}.xml"


class NostroStatement(TimeStampedModel):
    """A camt.053 statement or camt.054 notification a correspondent sent for one of our accounts."""

    message = models.OneToOneField(SwiftMessage, on_delete=models.PROTECT, related_name="statement")
    kind = models.CharField(max_length=8)  # camt.053 / camt.054
    correspondent = models.ForeignKey(CorrespondentAccount, on_delete=models.PROTECT, related_name="statements")
    statement_id = models.CharField(max_length=35, blank=True)
    from_date = models.DateField(null=True, blank=True)
    to_date = models.DateField(null=True, blank=True)
    opening_balance = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    closing_balance = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.kind} {self.statement_id} {self.correspondent}"


class StatementEntry(models.Model):
    """One booking on a nostro statement, and what it was reconciled with."""

    class Match(models.TextChoices):
        UNMATCHED = "unmatched", "Not reconciled"
        AUTO = "auto", "Matched automatically"
        MANUAL = "manual", "Matched by hand"
        EXPLAINED = "explained", "Explained (no payment)"

    statement = models.ForeignKey(NostroStatement, on_delete=models.PROTECT, related_name="entries")
    amount = models.DecimalField(max_digits=18, decimal_places=2)
    currency = models.CharField(max_length=3)
    is_credit = models.BooleanField()
    booking_date = models.DateField(null=True, blank=True)
    value_date = models.DateField(null=True, blank=True)
    servicer_ref = models.CharField(max_length=35, blank=True)
    uetr = models.CharField(max_length=36, blank=True, db_index=True)
    end_to_end_id = models.CharField(max_length=35, blank=True)
    instruction_id = models.CharField(max_length=35, blank=True)
    info = models.CharField(max_length=255, blank=True)
    match_status = models.CharField(max_length=10, choices=Match.choices, default=Match.UNMATCHED, db_index=True)
    payment = models.ForeignKey(Payment, null=True, blank=True, on_delete=models.PROTECT, related_name="statement_entries")
    explanation = models.CharField(max_length=255, blank=True)
    matched_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                   related_name="+")
    matched_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["booking_date", "pk"]

    @property
    def signed(self):
        return self.amount if self.is_credit else -self.amount


class SanctionsEntry(TimeStampedModel):
    """A name on a sanctions list the bank screens payments against (UN, OFAC, EU, national lists...)."""

    name = models.CharField(max_length=200)
    aliases = models.TextField(blank=True, help_text="Other names, separated by ;")
    country = models.CharField(max_length=2, blank=True)
    source = models.CharField(max_length=60, help_text="List name, e.g. UN Security Council")
    list_ref = models.CharField(max_length=60, blank=True, help_text="Reference on that list")
    is_active = models.BooleanField(default=True)
    added_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "sanctions entries"

    def __str__(self) -> str:
        return f"{self.name} ({self.source})"
