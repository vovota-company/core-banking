from django import forms
from django.conf import settings
from django.contrib.auth.forms import AuthenticationForm
from django.core.cache import cache
from django.core.exceptions import ValidationError

from core_apps.users.models import Branch, User

from .audit import audit
from .rbac import PRIVILEGED_ROLES, STAFF_ROLES, is_staff_member


class StaffLoginForm(AuthenticationForm):
    """Email + password for bank employees only, with lockout after repeated failures (FRS 20)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].label = "Work email"
        self.fields["username"].widget.attrs.update({"autocomplete": "username", "autofocus": True})
        self.fields["password"].widget.attrs.update({"autocomplete": "current-password"})

    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        if not is_staff_member(user):
            audit(self.request, "login_denied", actor=None, success=False, actor_email=user.email,
                  failure_reason="Not a staff account")
            raise ValidationError("This account is not authorised for the staff portal.", code="not_staff")

    def clean(self):
        email = (self.data.get("username") or "").strip().lower()
        key = f"staff_login_fail:{email}"
        failures = cache.get(key, 0)
        if failures >= settings.LOGIN_MAX_ATTEMPTS:
            audit(self.request, "login_locked", actor=None, success=False, actor_email=email,
                  failure_reason="Account temporarily locked")
            raise ValidationError("Too many failed attempts. Try again in 15 minutes.", code="locked")
        self.data = self.data.copy()
        self.data["username"] = email
        try:
            cleaned = super().clean()
        except ValidationError:
            cache.set(key, failures + 1, timeout=settings.LOGIN_LOCKOUT_SECONDS)
            raise
        cache.delete(key)
        return cleaned


class StaffUserForm(forms.Form):
    email = forms.EmailField()
    first_name = forms.CharField(max_length=60)
    last_name = forms.CharField(max_length=60)
    role = forms.ChoiceField(choices=[])
    branch = forms.ModelChoiceField(queryset=Branch.objects.filter(is_active=True), required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        labels = dict(User.Role.choices)
        # a System Administrator may not hand out privileged roles (needs the CLI / IT security)
        self.fields["role"].choices = [(r, labels[r]) for r in STAFF_ROLES if r not in PRIVILEGED_ROLES]

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise ValidationError("A user with this email already exists.")
        return email

    def clean(self):
        d = super().clean()
        if d.get("role") and not d.get("branch"):
            self.add_error("branch", "Staff must belong to a branch or head office.")
        return d


class RoleChangeForm(forms.Form):
    role = forms.ChoiceField(choices=[])
    branch = forms.ModelChoiceField(queryset=Branch.objects.filter(is_active=True))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        labels = dict(User.Role.choices)
        self.fields["role"].choices = [(r, labels[r]) for r in STAFF_ROLES if r not in PRIVILEGED_ROLES]


class AuditFilterForm(forms.Form):
    q = forms.CharField(required=False, label="Search", max_length=100)
    action = forms.CharField(required=False, max_length=40)
    outcome = forms.ChoiceField(required=False, choices=[("", "Any outcome"), ("ok", "Successful"), ("failed", "Failed")])
    date_from = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    date_to = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
