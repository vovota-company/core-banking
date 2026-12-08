from django.conf import settings
from rest_framework import serializers

from .models import BankAccount


class BankAccountSerializer(serializers.ModelSerializer):
    owner_email = serializers.EmailField(source="owner.email", read_only=True)

    class Meta:
        model = BankAccount
        fields = [
            "id", "account_number", "name", "account_type", "currency", "balance",
            "status", "owner_email", "created_at",
        ]
        read_only_fields = fields


class BankAccountCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = BankAccount
        fields = ["name", "account_type", "currency"]

    def validate(self, attrs):
        user = self.context["request"].user
        open_accounts = BankAccount.objects.filter(owner=user).exclude(status=BankAccount.Status.CLOSED).count()
        if open_accounts >= settings.MAX_OPEN_ACCOUNTS_PER_USER:
            raise serializers.ValidationError(
                f"You can have at most {settings.MAX_OPEN_ACCOUNTS_PER_USER} open accounts."
            )
        return attrs
