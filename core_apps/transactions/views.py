from django.db.models import Q
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound
from rest_framework.response import Response

from core_apps.accounts.models import BankAccount
from core_apps.common.utils import get_client_ip

from . import services
from .filters import TransactionFilter
from .models import Transaction
from .serializers import DepositWithdrawSerializer, TransactionSerializer, TransferSerializer


class TransactionViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = TransactionSerializer
    filterset_class = TransactionFilter
    ordering_fields = ["created_at", "amount"]
    ordering = ["-created_at"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Transaction.objects.none()
        qs = Transaction.objects.select_related("account", "counterparty_account")
        user = self.request.user
        if user.is_staff:
            return qs
        return qs.filter(Q(account__owner=user) | Q(counterparty_account__owner=user))

    # -- helpers -------------------------------------------------------------
    def _owned_account(self, account_number: str) -> BankAccount:
        qs = BankAccount.objects.filter(account_number=account_number)
        if not self.request.user.is_staff:
            qs = qs.filter(owner=self.request.user)
        account = qs.first()
        if account is None:
            raise NotFound(f"Account {account_number} not found.")
        return account

    def _respond(self, txn: Transaction) -> Response:
        data = TransactionSerializer(txn, context=self.get_serializer_context()).data
        return Response(data, status=status.HTTP_201_CREATED)

    # -- actions -------------------------------------------------------------
    @action(detail=False, methods=["post"], serializer_class=DepositWithdrawSerializer)
    def deposit(self, request):
        serializer = DepositWithdrawSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        account = self._owned_account(data["account_number"])
        txn = services.deposit(
            account_id=account.pk, amount=data["amount"], actor=request.user,
            description=data["description"], ip=get_client_ip(request),
        )
        return self._respond(txn)

    @action(detail=False, methods=["post"], serializer_class=DepositWithdrawSerializer)
    def withdraw(self, request):
        serializer = DepositWithdrawSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        account = self._owned_account(data["account_number"])
        txn = services.withdraw(
            account_id=account.pk, amount=data["amount"], actor=request.user,
            description=data["description"], ip=get_client_ip(request),
        )
        return self._respond(txn)

    @action(detail=False, methods=["post"], serializer_class=TransferSerializer)
    def transfer(self, request):
        serializer = TransferSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        source = self._owned_account(data["from_account"])
        destination = BankAccount.objects.filter(account_number=data["to_account"]).first()
        if destination is None:
            raise NotFound(f"Account {data['to_account']} not found.")
        txn = services.transfer(
            source_id=source.pk, destination_id=destination.pk, amount=data["amount"],
            actor=request.user, description=data["description"], ip=get_client_ip(request),
        )
        return self._respond(txn)
