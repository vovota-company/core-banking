from drf_spectacular.utils import extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from core_apps.common.permissions import IsMobileCustomer

from . import services
from .models import Card
from .serializers import CardCreateSerializer, CardLimitSerializer, CardSerializer


class CardViewSet(
    mixins.CreateModelMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    serializer_class = CardSerializer
    permission_classes = [IsMobileCustomer]
    filterset_fields = ["status", "card_type", "account"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Card.objects.none()
        return Card.objects.select_related("account", "account__customer").filter(
            account__mobile_user=self.request.user)

    def get_serializer_class(self):
        return CardCreateSerializer if self.action == "create" else CardSerializer

    @extend_schema(request=CardCreateSerializer, responses={201: CardSerializer})
    def create(self, request, *args, **kwargs):
        """Issue a card. The full number and CVV are returned **once**, in this response only."""
        serializer = CardCreateSerializer(data=request.data, context=self.get_serializer_context())
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        card, number, cvv = services.issue_card(
            account=data["account"], card_type=data["card_type"], daily_limit=data.get("daily_limit")
        )
        payload = CardSerializer(card, context=self.get_serializer_context()).data
        payload = {**payload, "card_number": number, "cvv": cvv}
        return Response(payload, status=status.HTTP_201_CREATED)

    @extend_schema(request=None, responses=CardSerializer)
    @action(detail=True, methods=["post"])
    def activate(self, request, pk=None):
        card = self.get_object()
        if card.status == Card.Status.BLOCKED:
            raise ValidationError("Blocked cards cannot be reactivated. Please request a new card.")
        if not card.account.is_active:
            raise ValidationError("The linked account is not active.")
        card.status = Card.Status.ACTIVE
        card.save(update_fields=["status", "updated_at"])
        return Response(CardSerializer(card).data)

    @extend_schema(request=None, responses=CardSerializer)
    @action(detail=True, methods=["post"])
    def block(self, request, pk=None):
        card = self.get_object()
        card.status = Card.Status.BLOCKED
        card.save(update_fields=["status", "updated_at"])
        return Response(CardSerializer(card).data)

    @extend_schema(request=CardLimitSerializer, responses=CardSerializer)
    @action(detail=True, methods=["patch"], url_path="limit")
    def set_limit(self, request, pk=None):
        card = self.get_object()
        serializer = CardLimitSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        card.daily_limit = serializer.validated_data["daily_limit"]
        card.save(update_fields=["daily_limit", "updated_at"])
        return Response(CardSerializer(card).data)
