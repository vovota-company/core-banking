from decimal import Decimal

from rest_framework import serializers

from .models import Transaction

AMOUNT_KWARGS = dict(max_digits=18, decimal_places=2, min_value=Decimal("0.01"))


class TransactionSerializer(serializers.ModelSerializer):
    """A transaction as the mobile customer sees it.

    `direction` is from the customer's side (debit = money left their account). Counter operations show
    the branch where a teller posted them, so the customer can trace every movement on their account.
    """

    account_number = serializers.CharField(source="account.account_number", read_only=True)
    counterparty_account_number = serializers.CharField(
        source="counterparty_account.account_number", read_only=True, default=None
    )
    channel_display = serializers.CharField(source="get_channel_display", read_only=True)
    branch = serializers.CharField(source="branch.name", read_only=True, default=None)
    direction = serializers.SerializerMethodField()
    performed_by = serializers.SerializerMethodField()

    class Meta:
        model = Transaction
        fields = [
            "id", "reference", "transaction_type", "direction", "channel", "channel_display", "performed_by",
            "branch", "status", "amount", "currency", "account_number", "counterparty_account_number",
            "balance_after", "description", "created_at",
        ]
        read_only_fields = fields

    def _user(self):
        request = self.context.get("request")
        return getattr(request, "user", None)

    def _is_source_side(self, obj) -> bool:
        account = self.context.get("perspective_account")
        if account is not None:
            return obj.account_id == account.pk
        user = self._user()
        return user is not None and obj.account.mobile_user_id == user.pk

    def get_direction(self, obj) -> str:
        if obj.transaction_type in Transaction.CREDIT_TYPES:
            return "credit"
        if obj.transaction_type in Transaction.DEBIT_TYPES:
            return "debit"
        return "debit" if self._is_source_side(obj) else "credit"

    def get_performed_by(self, obj) -> str:
        if obj.channel == Transaction.Channel.TELLER:
            return f"Teller at {obj.branch.name}" if obj.branch_id else "Teller at a branch"
        if obj.channel == Transaction.Channel.SWIFT:
            return "Bank payments department (SWIFT)"
        if obj.channel == Transaction.Channel.BANK:
            return "Bank"
        return "Mobile banking"

    def to_representation(self, instance):
        data = super().to_representation(instance)
        # balance_after is the balance of `account`; hide it from the receiving side of a transfer.
        if not self._is_source_side(instance):
            data["balance_after"] = None
        return data


class TransferSerializer(serializers.Serializer):
    from_account = serializers.CharField(max_length=10)
    to_account = serializers.CharField(max_length=10)
    amount = serializers.DecimalField(**AMOUNT_KWARGS)
    description = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")

    def validate(self, attrs):
        if attrs["from_account"] == attrs["to_account"]:
            raise serializers.ValidationError("Source and destination accounts must differ.")
        return attrs


class RecipientSerializer(serializers.Serializer):
    account_number = serializers.CharField()
    holder_name = serializers.CharField()
    currency = serializers.CharField()
