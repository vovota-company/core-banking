from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.cache import cache
from rest_framework import serializers
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

from core_apps.common.utils import get_client_ip
from core_apps.security.models import SuspiciousActivity
from core_apps.security.services import record_activity

from .models import OneTimePassword, phone_validator
from .services import create_and_send_otp

User = get_user_model()


class UserSerializer(serializers.ModelSerializer):
    full_name = serializers.CharField(read_only=True)

    class Meta:
        model = User
        fields = [
            "id", "email", "first_name", "last_name", "full_name", "phone_number",
            "country", "date_of_birth", "role", "is_email_verified", "created_at",
        ]
        read_only_fields = ["id", "email", "role", "is_email_verified", "created_at"]


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, style={"input_type": "password"})
    password_confirm = serializers.CharField(write_only=True, style={"input_type": "password"})

    class Meta:
        model = User
        fields = [
            "email", "first_name", "last_name", "phone_number", "country",
            "date_of_birth", "password", "password_confirm",
        ]
        extra_kwargs = {"email": {"validators": []}}

    def validate_email(self, value):
        value = value.strip().lower()
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError("A user with this email already exists.")
        return value

    def validate_country(self, value):
        value = value.strip().upper()
        if value and len(value) != 2:
            raise serializers.ValidationError("Use a 2-letter ISO country code.")
        return value

    def validate(self, attrs):
        if attrs["password"] != attrs.pop("password_confirm"):
            raise serializers.ValidationError({"password_confirm": "Passwords do not match."})
        candidate = User(**{k: v for k, v in attrs.items() if k != "password"})
        validate_password(attrs["password"], user=candidate)
        return attrs

    def create(self, validated_data):
        user = User.objects.create_user(**validated_data)
        create_and_send_otp(user, OneTimePassword.Purpose.EMAIL_VERIFICATION)
        return user


class EmailSerializer(serializers.Serializer):
    email = serializers.EmailField()


class EmailCodeSerializer(serializers.Serializer):
    email = serializers.EmailField()
    code = serializers.RegexField(r"^\d{6}$", error_messages={"invalid": "Code must be 6 digits."})


class PasswordResetConfirmSerializer(EmailCodeSerializer):
    new_password = serializers.CharField(write_only=True, style={"input_type": "password"})

    def validate_new_password(self, value):
        validate_password(value)
        return value


class ChangePasswordSerializer(serializers.Serializer):
    old_password = serializers.CharField(write_only=True)
    new_password = serializers.CharField(write_only=True)

    def validate_old_password(self, value):
        if not self.context["request"].user.check_password(value):
            raise serializers.ValidationError("Old password is incorrect.")
        return value

    def validate_new_password(self, value):
        validate_password(value, user=self.context["request"].user)
        return value


class LogoutSerializer(serializers.Serializer):
    refresh = serializers.CharField()


class LoginSerializer(TokenObtainPairSerializer):
    """JWT login with lockout after repeated failures and a verified-email gate."""

    @staticmethod
    def _key(email: str) -> str:
        return f"login_fail:{email}"

    def validate(self, attrs):
        email = (attrs.get(self.username_field) or "").strip().lower()
        attrs[self.username_field] = email
        request = self.context.get("request")
        key = self._key(email)

        failures = cache.get(key, 0)
        if failures >= settings.LOGIN_MAX_ATTEMPTS:
            raise AuthenticationFailed("Too many failed attempts. Try again later.", "account_locked")

        try:
            data = super().validate(attrs)
        except AuthenticationFailed:
            failures += 1
            cache.set(key, failures, timeout=settings.LOGIN_LOCKOUT_SECONDS)
            if failures >= settings.LOGIN_MAX_ATTEMPTS:
                record_activity(
                    SuspiciousActivity.ActivityType.REPEATED_FAILED_LOGIN,
                    ip_address=get_client_ip(request),
                    details={"email": email, "failures": failures},
                )
            raise

        if self.user.role != User.Role.CUSTOMER:
            raise AuthenticationFailed("Mobile banking is for customers. Staff sign in to the staff portal.",
                                       "not_a_customer")
        if not self.user.is_email_verified:
            raise AuthenticationFailed("Email address is not verified.", "email_not_verified")

        cache.delete(key)
        data["user"] = UserSerializer(self.user).data
        return data
