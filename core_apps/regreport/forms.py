from datetime import date, timedelta

from django import forms

from .models import RegulatoryReport


def _last_month():
    first = date.today().replace(day=1)
    end = first - timedelta(days=1)
    return end.replace(day=1), end


class GenerateForm(forms.Form):
    kind = forms.ChoiceField(label="Return")
    period_start = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}), label="From")
    period_end = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}), label="To",
                                 help_text="Balance-sheet style returns are as at this date.")

    def __init__(self, *args, kinds=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["kind"].choices = [(k, v) for k, v in RegulatoryReport.Kind.choices if k in kinds]
        start, end = _last_month()
        self.fields["period_start"].initial, self.fields["period_end"].initial = start, end


class SubmittedForm(forms.Form):
    acknowledgement = forms.CharField(max_length=60, label="Regulator's acknowledgement / submission reference")
