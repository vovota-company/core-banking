"""Mobile banking transactions.

Customers see every transaction on the accounts a banker linked to them, including deposits and
withdrawals a teller posted at a branch. They can move money only by transfer from a linked account.
There is no deposit or withdrawal endpoint: cash enters and leaves the bank only through a teller.
"""

from django.db.models import Q
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound
from rest_framework.response import Response

from core_apps.accounts.models import BankAccount
from core_apps.common.permissions import IsMobileCustomer
from core_apps.common.utils import get_client_ip

from core_apps.mandates import services as mandates

from . import services
from .filters import TransactionFilter
from .models import Transaction
from .serializers import RecipientSerializer, TransactionSerializer, TransferSerializer


def mask_name(first: str, last: str) -> str:
    def m(word):
        return (word[:1] + "*" * max(len(word) - 1, 2)) if word else ""

    return f"{first} {m(last)}".strip() if first else m(last)


class TransactionViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = TransactionSerializer
    permission_classes = [IsMobileCustomer]
    filterset_class = TransactionFilter
    ordering_fields = ["created_at", "amount"]
    ordering = ["-created_at"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Transaction.objects.none()
        user = self.request.user
        return Transaction.objects.select_related("account", "counterparty_account", "branch").filter(
            Q(account__mobile_user=user) | Q(counterparty_account__mobile_user=user))

    @extend_schema(request=TransferSerializer, responses={201: TransactionSerializer})
    @action(detail=False, methods=["post"], serializer_class=TransferSerializer)
    def transfer(self, request):
        serializer = TransferSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        source = BankAccount.objects.filter(account_number=data["from_account"], mobile_user=request.user).first()
        if source is None:
            raise NotFound(f"Account {data['from_account']} not found.")
        destination = BankAccount.objects.filter(account_number=data["to_account"]).first()
        if destination is None:
            raise NotFound(f"Account {data['to_account']} not found.")
        mandates.check_mobile(source, data["amount"], request.user)
        txn = services.transfer(
            source_id=source.pk, destination_id=destination.pk, amount=data["amount"],
            actor=request.user, description=data["description"], ip=get_client_ip(request),
            channel=Transaction.Channel.ONLINE,
        )
        out = TransactionSerializer(txn, context={**self.get_serializer_context(), "perspective_account": source})
        return Response(out.data, status=status.HTTP_201_CREATED)

    @extend_schema(parameters=[OpenApiParameter("account_number", str, required=True)],
                   responses={200: RecipientSerializer, 404: OpenApiTypes.OBJECT})
    @action(detail=False, methods=["get"], url_path="recipient")
    def recipient(self, request):
        """Confirm a beneficiary before transferring: returns the masked holder name and currency."""
        number = (request.query_params.get("account_number") or "").strip()
        account = (BankAccount.objects.select_related("customer")
                   .filter(account_number=number, status=BankAccount.Status.ACTIVE).first()
                   if number.isdigit() and len(number) == 10 else None)
        if account is None:
            raise NotFound("No active account with this number.")
        return Response({"account_number": account.account_number, "currency": account.currency,
                         "holder_name": mask_name(account.customer.first_name, account.customer.last_name)})
