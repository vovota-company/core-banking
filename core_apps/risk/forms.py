from datetime import timedelta

from django import forms
from django.utils import timezone

from core_apps.users.models import User

from .models import LossEvent, Risk

DATE = forms.DateInput(attrs={"type": "date"})


def staff_users():
    return User.objects.filter(is_active=True).exclude(role=User.Role.CUSTOMER).order_by("email")


class RiskForm(forms.ModelForm):
    class Meta:
        model = Risk
        fields = ["title", "category", "department", "description", "cause", "consequence", "owner",
                  "inherent_likelihood", "inherent_impact", "controls", "residual_likelihood", "residual_impact",
                  "next_review"]
        widgets = {"description": forms.Textarea(attrs={"rows": 3}), "cause": forms.Textarea(attrs={"rows": 2}),
                   "consequence": forms.Textarea(attrs={"rows": 2}), "controls": forms.Textarea(attrs={"rows": 3}),
                   "next_review": DATE}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["owner"].queryset = staff_users()
        self.fields["next_review"].initial = timezone.localdate() + timedelta(days=90)


class ReassessForm(forms.Form):
    inherent_likelihood = forms.TypedChoiceField(choices=[(i, i) for i in range(1, 6)], coerce=int)
    inherent_impact = forms.TypedChoiceField(choices=[(i, i) for i in range(1, 6)], coerce=int)
    residual_likelihood = forms.TypedChoiceField(choices=[(i, i) for i in range(1, 6)], coerce=int)
    residual_impact = forms.TypedChoiceField(choices=[(i, i) for i in range(1, 6)], coerce=int)
    controls = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}))
    next_review = forms.DateField(widget=DATE)
    note = forms.CharField(max_length=500, label="Why the scores changed")


class ActionForm(forms.Form):
    description = forms.CharField(max_length=300, label="Action")
    owner = forms.ModelChoiceField(queryset=None)
    due_date = forms.DateField(widget=DATE)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["owner"].queryset = staff_users()


class EventForm(forms.ModelForm):
    class Meta:
        model = LossEvent
        fields = ["category", "occurred_on", "discovered_on", "description", "gross_loss", "recovered", "currency",
                  "near_miss"]
        widgets = {"occurred_on": DATE, "discovered_on": DATE, "description": forms.Textarea(attrs={"rows": 4}),
                   "currency": forms.Select(choices=[(c, c) for c in ("BIF", "USD", "EUR", "GBP")])}
