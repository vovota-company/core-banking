from decimal import Decimal

from django import forms

from core_apps.accounts.models import BankAccount

from .models import LoanProduct


class ApplicationForm(forms.Form):
    account_number = forms.CharField(max_length=10, label="Customer's account (disbursement and repayments)")
    product = forms.ModelChoiceField(queryset=LoanProduct.objects.filter(is_active=True))
    amount = forms.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("1"))
    term_months = forms.IntegerField(min_value=1, max_value=480, label="Term (months)")
    purpose = forms.CharField(max_length=255)
    monthly_income = forms.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("0.01"),
                                        label="Verified monthly income")
    monthly_obligations = forms.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("0"), initial=0,
                                             label="Existing monthly debt repayments")
    collateral = forms.CharField(max_length=500, required=False, widget=forms.Textarea(attrs={"rows": 2}))
    guarantor = forms.CharField(max_length=255, required=False)
    dti_justification = forms.CharField(max_length=500, required=False, widget=forms.Textarea(attrs={"rows": 2}),
                                        label="Justification if repayments exceed the policy share of income")

    def clean_account_number(self):
        acct = BankAccount.objects.select_related("customer").filter(
            account_number=self.cleaned_data["account_number"].strip()).first()
        if acct is None:
            raise forms.ValidationError("No account with that number.")
        return acct


class ProductForm(forms.ModelForm):
    class Meta:
        model = LoanProduct
        fields = ["code", "name", "currency", "annual_rate", "method", "min_amount", "max_amount", "min_term",
                  "max_term", "fee_percent", "penalty_rate", "is_active"]
        widgets = {"currency": forms.Select(choices=BankAccount.Currency.choices)}


class ConditionsForm(forms.Form):
    conditions = forms.CharField(max_length=500, widget=forms.Textarea(attrs={"rows": 2}),
                                 label="Conditions met (contract number, collateral registration, insurance)")


class PrepayForm(forms.Form):
    amount = forms.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("0.01"))
    customer_request = forms.CharField(max_length=60, label="Customer's signed request (reference)")


class WriteOffForm(forms.Form):
    reason = forms.CharField(max_length=500, widget=forms.Textarea(attrs={"rows": 3}),
                             label="Reason and recovery steps taken")
