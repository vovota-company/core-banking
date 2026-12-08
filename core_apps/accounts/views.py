from django.http import HttpResponse
from django.utils.dateparse import parse_date
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response

from core_apps.common.exceptions import BankingError

from .models import BankAccount
from .serializers import BankAccountCreateSerializer, BankAccountSerializer


class BankAccountViewSet(
    mixins.CreateModelMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    serializer_class = BankAccountSerializer
    filterset_fields = ["status", "currency", "account_type"]
    ordering_fields = ["created_at", "balance"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return BankAccount.objects.none()
        qs = BankAccount.objects.select_related("owner")
        user = self.request.user
        return qs if user.is_staff else qs.filter(owner=user)

    def get_serializer_class(self):
        return BankAccountCreateSerializer if self.action == "create" else BankAccountSerializer

    def get_permissions(self):
        if self.action in {"freeze", "unfreeze"}:
            return [IsAdminUser()]
        return super().get_permissions()

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        account = serializer.save(owner=request.user)
        return Response(BankAccountSerializer(account).data, status=status.HTTP_201_CREATED)

    @extend_schema(request=None, responses=BankAccountSerializer)
    @action(detail=True, methods=["post"])
    def close(self, request, pk=None):
        account = self.get_object()
        if account.status == BankAccount.Status.CLOSED:
            raise BankingError("Account is already closed.")
        if account.balance != 0:
            raise BankingError("Withdraw or transfer the remaining balance before closing the account.")
        account.status = BankAccount.Status.CLOSED
        account.save(update_fields=["status", "updated_at"])
        return Response(BankAccountSerializer(account).data)

    @extend_schema(request=None, responses=BankAccountSerializer)
    @action(detail=True, methods=["post"])
    def freeze(self, request, pk=None):
        account = self.get_object()
        if account.status != BankAccount.Status.ACTIVE:
            raise BankingError("Only active accounts can be frozen.")
        account.status = BankAccount.Status.FROZEN
        account.save(update_fields=["status", "updated_at"])
        return Response(BankAccountSerializer(account).data)

    @extend_schema(request=None, responses=BankAccountSerializer)
    @action(detail=True, methods=["post"])
    def unfreeze(self, request, pk=None):
        account = self.get_object()
        if account.status != BankAccount.Status.FROZEN:
            raise BankingError("Account is not frozen.")
        account.status = BankAccount.Status.ACTIVE
        account.save(update_fields=["status", "updated_at"])
        return Response(BankAccountSerializer(account).data)

    @extend_schema(responses=OpenApiTypes.OBJECT)
    @action(detail=True, methods=["get"])
    def transactions(self, request, pk=None):
        """Paginated history of every transaction touching this account."""
        from django.db.models import Q

        from core_apps.transactions.models import Transaction
        from core_apps.transactions.serializers import TransactionSerializer

        account = self.get_object()
        qs = (
            Transaction.objects.filter(Q(account=account) | Q(counterparty_account=account))
            .select_related("account", "counterparty_account")
            .order_by("-created_at")
        )
        page = self.paginate_queryset(qs)
        data = TransactionSerializer(page, many=True, context=self.get_serializer_context()).data
        return self.get_paginated_response(data)

    @extend_schema(
        parameters=[
            OpenApiParameter("date_from", str, description="YYYY-MM-DD"),
            OpenApiParameter("date_to", str, description="YYYY-MM-DD"),
        ],
        responses={(200, "application/pdf"): OpenApiTypes.BINARY},
    )
    @action(detail=True, methods=["get"])
    def statement(self, request, pk=None):
        """Download a PDF statement for this account."""
        from django.db.models import Q

        from core_apps.transactions.models import Transaction
        from core_apps.transactions.statements import build_statement_pdf

        account = self.get_object()
        date_from = self._parse_date(request.query_params.get("date_from"), "date_from")
        date_to = self._parse_date(request.query_params.get("date_to"), "date_to")

        qs = Transaction.objects.filter(Q(account=account) | Q(counterparty_account=account)).select_related(
            "account", "counterparty_account"
        )
        if date_from:
            qs = qs.filter(created_at__date__gte=date_from)
        if date_to:
            qs = qs.filter(created_at__date__lte=date_to)

        pdf = build_statement_pdf(account, list(qs.order_by("created_at")), date_from, date_to)
        response = HttpResponse(pdf, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="statement-{account.account_number}.pdf"'
        return response

    @staticmethod
    def _parse_date(value, name):
        if not value:
            return None
        try:
            parsed = parse_date(value)
        except ValueError:
            parsed = None
        if parsed is None:
            raise ValidationError({name: "Use the format YYYY-MM-DD."})
        return parsed
