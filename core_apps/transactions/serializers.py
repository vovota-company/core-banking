from decimal import Decimal

from rest_framework import serializers

from .models import Transaction

AMOUNT_KWARGS = dict(max_digits=18, decimal_places=2, min_value=Decimal("0.01"))


class TransactionSerializer(serializers.ModelSerializer):
    account_number = serializers.CharField(source="account.account_number", read_only=True)
    counterparty_account_number = serializers.CharField(
        source="counterparty_account.account_number", read_only=True, default=None
    )

    class Meta:
        model = Transaction
        fields = [
            "id", "reference", "transaction_type", "channel", "status", "amount", "currency",
            "account_number", "counterparty_account_number", "balance_after",
            "description", "created_at",
        ]
        read_only_fields = fields

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get("request")
        user = getattr(request, "user", None)
        # The balance belongs to `account`; hide it from the recipient of a transfer.
        if user is not None and not user.is_staff and instance.account.owner_id != user.id:
            data.pop("balance_after", None)
        return data


class DepositWithdrawSerializer(serializers.Serializer):
    account_number = serializers.CharField(max_length=10)
    amount = serializers.DecimalField(**AMOUNT_KWARGS)
    description = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")


class TransferSerializer(serializers.Serializer):
    from_account = serializers.CharField(max_length=10)
    to_account = serializers.CharField(max_length=10)
    amount = serializers.DecimalField(**AMOUNT_KWARGS)
    description = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")

    def validate(self, attrs):
        if attrs["from_account"] == attrs["to_account"]:
            raise serializers.ValidationError("Source and destination accounts must differ.")
        return attrs
