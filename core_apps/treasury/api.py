"""Mobile banking: today's rates, a quote, and an exchange between the customer's own accounts."""

from decimal import Decimal

from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from core_apps.accounts.models import BankAccount
from core_apps.common.exceptions import BankingError
from core_apps.common.permissions import IsMobileCustomer
from core_apps.transactions.models import Transaction

from core_apps.mandates import services as mandates

from . import services


class ExchangeSerializer(serializers.Serializer):
    from_account = serializers.CharField(max_length=10)
    to_account = serializers.CharField(max_length=10)
    amount = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("0.01"))
    expected_amount = serializers.DecimalField(max_digits=18, decimal_places=2, required=False,
                                               help_text="The amount from your quote; refused if the rate changed")


def _own(user, number):
    acct = BankAccount.objects.filter(account_number=number, mobile_user=user).first()
    if acct is None:
        raise serializers.ValidationError({"account": f"Account {number} is not one of yours."})
    return acct


class RatesView(APIView):
    permission_classes = [IsMobileCustomer]

    def get(self, request):
        return Response({"base_currency": services.base(), "rates": [
            {"currency": r.currency, "we_buy": f"{r.buy:.4f}", "we_sell": f"{r.sell:.4f}",
             "published_at": r.created_at} for r in services.rate_sheet()]})


class QuoteView(APIView):
    permission_classes = [IsMobileCustomer]

    def post(self, request):
        s = ExchangeSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        src, dst = _own(request.user, s.validated_data["from_account"]), _own(request.user, s.validated_data["to_account"])
        try:
            qt = services.quote(src.currency, s.validated_data["amount"], dst.currency)
        except BankingError as exc:
            return Response({"detail": str(exc.detail)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({k: str(v) for k, v in qt.items()})


class ConvertView(APIView):
    permission_classes = [IsMobileCustomer]

    def post(self, request):
        s = ExchangeSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        src, dst = _own(request.user, d["from_account"]), _own(request.user, d["to_account"])
        try:
            mandates.check_mobile(src, d["amount"], request.user)
        except BankingError as exc:
            return Response({"detail": str(exc.detail)}, status=status.HTTP_400_BAD_REQUEST)
        deal = services.convert(actor=request.user, from_account=src, to_account=dst, amount=d["amount"],
                                channel=Transaction.Channel.ONLINE, expected_buy_amount=d.get("expected_amount"),
                                request=request)
        return Response({"reference": deal.reference, "sold": f"{deal.sell_amount} {deal.sell_currency}",
                         "bought": f"{deal.buy_amount} {deal.buy_currency}", "rate": deal.rate_text},
                        status=status.HTTP_201_CREATED)
