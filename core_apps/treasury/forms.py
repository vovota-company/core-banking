from decimal import Decimal

from django import forms

from core_apps.accounts.models import BankAccount


def _account(number):
    acct = BankAccount.objects.select_related("customer").filter(account_number=(number or "").strip()).first()
    if acct is None:
        raise forms.ValidationError("No account with that number.")
    return acct


class ConvertForm(forms.Form):
    from_account = forms.CharField(max_length=10, label="From account (customer sells)")
    to_account = forms.CharField(max_length=10, label="To account (customer receives)")
    amount = forms.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("0.01"),
                                help_text="In the currency of the 'from' account")
    customer_id_ref = forms.CharField(max_length=60, label="ID document shown by the customer")

    def clean_from_account(self):
        return _account(self.cleaned_data["from_account"])

    def clean_to_account(self):
        return _account(self.cleaned_data["to_account"])


class RateForm(forms.Form):
    currency = forms.ChoiceField(choices=[])
    mid = forms.DecimalField(max_digits=18, decimal_places=6, min_value=Decimal("0.000001"),
                             label="Mid rate (base currency per 1 unit)")
    spread_percent = forms.DecimalField(max_digits=5, decimal_places=3, min_value=0, max_value=Decimal("19.999"),
                                        initial=Decimal("1.0"), label="Spread each side, %")

    def __init__(self, *args, base="BIF", **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["currency"].choices = [(c, l) for c, l in BankAccount.Currency.choices if c != base]


class InterbankForm(forms.Form):
    counterparty_bic = forms.CharField(max_length=11, label="Counterparty bank (BIC)")
    we_buy_currency = forms.ChoiceField(choices=BankAccount.Currency.choices, label="We buy")
    we_buy_amount = forms.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("0.01"))
    receive_nostro = forms.ModelChoiceField(queryset=None, required=False, label="Received on our nostro")
    we_sell_currency = forms.ChoiceField(choices=BankAccount.Currency.choices, label="We sell")
    we_sell_amount = forms.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("0.01"))
    pay_nostro = forms.ModelChoiceField(queryset=None, required=False, label="Paid from our nostro")
    value_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    note = forms.CharField(max_length=200, required=False, label="Deal ticket / note")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from core_apps.payments.models import CorrespondentAccount

        qs = CorrespondentAccount.objects.filter(kind="nostro", is_active=True)
        self.fields["receive_nostro"].queryset = qs
        self.fields["pay_nostro"].queryset = qs
