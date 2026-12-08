"""Mobile banking: the accounts a banker has linked to the signed-in customer.

Customers cannot open, close, freeze or fund accounts here. Accounts are opened at a branch
(KYC + maker/checker), linked to a mobile login by a banker, and cash moves only through a teller.
"""

from django.db.models import Q
from django.http import HttpResponse
from django.utils.dateparse import parse_date
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError

from core_apps.common.permissions import IsMobileCustomer

from .models import BankAccount
from .serializers import BankAccountSerializer


class BankAccountViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = BankAccountSerializer
    permission_classes = [IsMobileCustomer]
    filterset_fields = ["status", "currency", "account_type"]
    ordering_fields = ["created_at", "balance"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return BankAccount.objects.none()
        return BankAccount.objects.select_related("customer").filter(mobile_user=self.request.user)

    def _history(self, account):
        from core_apps.transactions.models import Transaction

        return Transaction.objects.filter(Q(account=account) | Q(counterparty_account=account)).select_related(
            "account", "counterparty_account", "branch")

    @extend_schema(responses=OpenApiTypes.OBJECT)
    @action(detail=True, methods=["get"])
    def transactions(self, request, pk=None):
        """Every transaction touching this account: mobile transfers and counter (teller) operations."""
        from core_apps.transactions.serializers import TransactionSerializer

        account = self.get_object()
        page = self.paginate_queryset(self._history(account).order_by("-created_at"))
        context = {**self.get_serializer_context(), "perspective_account": account}
        return self.get_paginated_response(TransactionSerializer(page, many=True, context=context).data)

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
        from core_apps.transactions.statements import build_statement_pdf

        account = self.get_object()
        date_from = self._parse_date(request.query_params.get("date_from"), "date_from")
        date_to = self._parse_date(request.query_params.get("date_to"), "date_to")
        qs = self._history(account)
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
