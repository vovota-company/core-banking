import django_filters
from django.db.models import Q

from .models import Transaction


class TransactionFilter(django_filters.FilterSet):
    min_amount = django_filters.NumberFilter(field_name="amount", lookup_expr="gte")
    max_amount = django_filters.NumberFilter(field_name="amount", lookup_expr="lte")
    date_from = django_filters.DateFilter(field_name="created_at", lookup_expr="date__gte")
    date_to = django_filters.DateFilter(field_name="created_at", lookup_expr="date__lte")
    account_number = django_filters.CharFilter(method="filter_account_number")

    class Meta:
        model = Transaction
        fields = ["transaction_type", "status", "currency"]

    def filter_account_number(self, queryset, name, value):
        return queryset.filter(Q(account__account_number=value) | Q(counterparty_account__account_number=value))
