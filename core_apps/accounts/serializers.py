from rest_framework import serializers

from .models import BankAccount


class BankAccountSerializer(serializers.ModelSerializer):
    holder_name = serializers.CharField(source="customer.full_name", read_only=True)
    cif_number = serializers.CharField(source="customer.cif_number", read_only=True)

    class Meta:
        model = BankAccount
        fields = [
            "id", "account_number", "name", "account_type", "currency", "balance",
            "status", "holder_name", "cif_number", "mobile_linked_at", "created_at",
        ]
        read_only_fields = fields
