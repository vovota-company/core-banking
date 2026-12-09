import hashlib
import json
import uuid

from django.conf import settings
from django.db import models, transaction
from django.utils import timezone


def new_ref() -> str:
    return "EVT" + uuid.uuid4().hex[:12].upper()


class AuditEvent(models.Model):
    """Append-only, hash-chained audit trail (FRS 17: tamper-evident).

    Each row stores the hash of the previous row, so editing or removing any historic row breaks
    every hash after it, and `verify_chain()` reports exactly where. SQLite triggers (see the
    migration) additionally refuse UPDATE and DELETE at database level.
    """

    ref = models.CharField(max_length=15, unique=True, default=new_ref, editable=False)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                              related_name="audit_events")
    actor_email = models.CharField(max_length=254, blank=True)
    actor_role = models.CharField(max_length=20, blank=True)
    action = models.CharField(max_length=40, db_index=True)
    success = models.BooleanField(default=True)
    failure_reason = models.CharField(max_length=255, blank=True)
    object_type = models.CharField(max_length=40, blank=True)
    object_id = models.CharField(max_length=64, blank=True, db_index=True)
    reference = models.CharField(max_length=40, blank=True, db_index=True)
    detail = models.CharField(max_length=255, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    prev_hash = models.CharField(max_length=64, editable=False)
    hash = models.CharField(max_length=64, editable=False)

    class Meta:
        ordering = ["-id"]

    def __str__(self) -> str:
        return f"{self.ref} {self.action}"

    GENESIS = "0" * 64

    def compute_hash(self) -> str:
        body = json.dumps([
            self.prev_hash, self.ref, self.created_at.isoformat(), self.actor_email, self.actor_role,
            self.action, self.success, self.failure_reason, self.object_type, self.object_id,
            self.reference, self.detail, self.ip_address or "",
        ], separators=(",", ":"))
        return hashlib.sha256(body.encode()).hexdigest()

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Audit events are append-only.")
        with transaction.atomic():
            last = AuditEvent.objects.order_by("-id").values_list("hash", flat=True).first()
            self.prev_hash = last or self.GENESIS
            self.hash = self.compute_hash()
            super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Audit events cannot be deleted.")

    @classmethod
    def verify_chain(cls):
        """Return (ok, checked_count, first_bad_ref)."""
        prev, count = cls.GENESIS, 0
        for event in cls.objects.order_by("id").iterator(chunk_size=500):
            count += 1
            if event.prev_hash != prev or event.hash != event.compute_hash():
                return False, count, event.ref
            prev = event.hash
        return True, count, ""


class StaffMFA(models.Model):
    """A staff member's authenticator app (TOTP) enrolment. One per user; reset by deleting it."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="staff_mfa")
    secret_encrypted = models.TextField()
    confirmed_at = models.DateTimeField(null=True, blank=True)
    last_step = models.BigIntegerField(null=True, blank=True, help_text="Last accepted time step (no code reuse)")
    last_used_at = models.DateTimeField(null=True, blank=True)
    recovery_codes = models.JSONField(default=list, blank=True, help_text="Hashes of unused recovery codes")
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    def __str__(self) -> str:
        return f"MFA {self.user_id} {'active' if self.confirmed_at else 'pending'}"

    @property
    def is_active(self) -> bool:
        return self.confirmed_at is not None
