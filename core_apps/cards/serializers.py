from decimal import Decimal

from rest_framework import serializers

from core_apps.accounts.models import BankAccount

from .models import Card


class CardSerializer(serializers.ModelSerializer):
    masked_number = serializers.CharField(read_only=True)
    account_number = serializers.CharField(source="account.account_number", read_only=True)
    expiry = serializers.SerializerMethodField()

    class Meta:
        model = Card
        fields = [
            "id", "account_number", "card_type", "masked_number", "cardholder_name",
            "expiry", "status", "daily_limit", "created_at",
        ]
        read_only_fields = fields

    def get_expiry(self, obj) -> str:
        return f"{obj.expiry_month:02d}/{obj.expiry_year % 100:02d}"


class CardCreateSerializer(serializers.Serializer):
    account = serializers.PrimaryKeyRelatedField(queryset=BankAccount.objects.all())
    card_type = serializers.ChoiceField(choices=Card.CardType.choices)
    daily_limit = serializers.DecimalField(
        max_digits=18, decimal_places=2, min_value=Decimal("1.00"), required=False
    )

    def validate_account(self, account):
        # A card is reachable only by the single mobile login a banker linked to its account.
        if account.mobile_user_id != self.context["request"].user.id:
            raise serializers.ValidationError("Account not found.")
        return account


class CardLimitSerializer(serializers.Serializer):
    daily_limit = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("1.00"))
