"""Mobile banking: a customer sees their own loans and schedules (read-only)."""

from rest_framework import generics, serializers

from core_apps.common.permissions import IsMobileCustomer

from .models import Instalment, Loan


class InstalmentSerializer(serializers.ModelSerializer):
    total_due = serializers.DecimalField(max_digits=18, decimal_places=2, read_only=True)
    unpaid = serializers.DecimalField(max_digits=18, decimal_places=2, read_only=True)

    class Meta:
        model = Instalment
        fields = ["number", "due_date", "principal_due", "interest_due", "penalty_due", "total_due", "unpaid", "paid_at"]


class LoanSerializer(serializers.ModelSerializer):
    product = serializers.CharField(source="product.name")
    account_number = serializers.CharField(source="account.account_number")
    status_display = serializers.CharField(source="get_status_display")

    class Meta:
        model = Loan
        fields = ["reference", "product", "currency", "principal", "annual_rate", "term_months", "instalment",
                  "status", "status_display", "outstanding_principal", "days_past_due", "first_due_date",
                  "maturity_date", "account_number"]


class LoanDetailSerializer(LoanSerializer):
    schedule = InstalmentSerializer(source="instalments", many=True)

    class Meta(LoanSerializer.Meta):
        fields = LoanSerializer.Meta.fields + ["schedule"]


def _mine(user):
    return Loan.objects.filter(account__mobile_user=user).exclude(
        status__in=[Loan.Status.REJECTED]).select_related("product", "account")


class MyLoansView(generics.ListAPIView):
    serializer_class = LoanSerializer
    permission_classes = [IsMobileCustomer]

    def get_queryset(self):
        return _mine(self.request.user)


class MyLoanDetailView(generics.RetrieveAPIView):
    serializer_class = LoanDetailSerializer
    permission_classes = [IsMobileCustomer]
    lookup_field = "reference"

    def get_queryset(self):
        return _mine(self.request.user).prefetch_related("instalments")
