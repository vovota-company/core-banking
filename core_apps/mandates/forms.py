from django import forms
from django.forms import formset_factory

from core_apps.customers.forms import validate_kyc_image

from . import rules as R


class MandateForm(forms.Form):
    rules_text = forms.CharField(
        label="Signing rules", widget=forms.Textarea(attrs={"rows": 4, "class": "mono"}),
        initial="5000: any 1\n50000: A1 + B1\nabove: A2",
        help_text="One line per amount band, ascending, ending with 'above'. 'any 2' = any two signatories; "
                  "'A1 + B1' = one from group A and one from group B.")
    board_resolution = forms.CharField(max_length=120, label="Board resolution / power of attorney reference")

    def clean_rules_text(self):
        try:
            R.parse(self.cleaned_data["rules_text"])
        except R.RuleError as exc:
            raise forms.ValidationError(str(exc))
        return self.cleaned_data["rules_text"]


class SignatoryForm(forms.Form):
    name = forms.CharField(max_length=120)
    title = forms.CharField(max_length=80, required=False, label="Title / position")
    group = forms.ChoiceField(choices=[("A", "A"), ("B", "B"), ("C", "C")], initial="A")
    id_number = forms.CharField(max_length=60, label="ID / passport number")
    email = forms.EmailField(required=False, label="Email (mobile banking)",
                             help_text="Only if this person uses the company's mobile banking login.")
    signature_image = forms.ImageField(label="Specimen signature", validators=[validate_kyc_image])


SignatoryFormSet = formset_factory(SignatoryForm, extra=4, max_num=12, min_num=1, validate_min=True)
