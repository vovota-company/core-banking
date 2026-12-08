from django.contrib.auth import get_user_model
from rest_framework import generics, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenObtainPairView

from .models import OneTimePassword
from .serializers import (
    ChangePasswordSerializer,
    EmailCodeSerializer,
    EmailSerializer,
    LoginSerializer,
    LogoutSerializer,
    PasswordResetConfirmSerializer,
    RegisterSerializer,
    UserSerializer,
)
from .services import create_and_send_otp, verify_otp

User = get_user_model()
GENERIC_OK = {"detail": "If the account exists, a code has been sent to the email address."}


class AuthThrottledMixin:
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"


class RegisterView(AuthThrottledMixin, generics.CreateAPIView):
    serializer_class = RegisterSerializer
    permission_classes = [AllowAny]
    authentication_classes: list = []

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        return Response(
            {"detail": "Registered. Enter the code emailed to you to verify your address.",
             "email": user.email},
            status=status.HTTP_201_CREATED,
        )


class VerifyEmailView(AuthThrottledMixin, APIView):
    permission_classes = [AllowAny]
    authentication_classes: list = []
    serializer_class = EmailCodeSerializer

    def post(self, request):
        serializer = EmailCodeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = User.objects.filter(email__iexact=serializer.validated_data["email"]).first()
        ok = user is not None and verify_otp(
            user, OneTimePassword.Purpose.EMAIL_VERIFICATION, serializer.validated_data["code"]
        )
        if not ok:
            return Response({"code": ["Invalid or expired code."]}, status=status.HTTP_400_BAD_REQUEST)
        user.is_email_verified = True
        user.save(update_fields=["is_email_verified", "updated_at"])
        return Response({"detail": "Email verified. You can now log in."})


class ResendOTPView(AuthThrottledMixin, APIView):
    permission_classes = [AllowAny]
    authentication_classes: list = []
    serializer_class = EmailSerializer

    def post(self, request):
        serializer = EmailSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = User.objects.filter(
            email__iexact=serializer.validated_data["email"], is_email_verified=False, is_active=True
        ).first()
        if user:
            create_and_send_otp(user, OneTimePassword.Purpose.EMAIL_VERIFICATION)
        return Response(GENERIC_OK)


class LoginView(AuthThrottledMixin, TokenObtainPairView):
    serializer_class = LoginSerializer
    permission_classes = [AllowAny]
    authentication_classes: list = []


class LogoutView(APIView):
    permission_classes = [IsAuthenticated]
    serializer_class = LogoutSerializer

    def post(self, request):
        serializer = LogoutSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            RefreshToken(serializer.validated_data["refresh"]).blacklist()
        except TokenError:
            return Response({"refresh": ["Invalid or expired token."]}, status=status.HTTP_400_BAD_REQUEST)
        return Response(status=status.HTTP_204_NO_CONTENT)


class MeView(generics.RetrieveUpdateAPIView):
    serializer_class = UserSerializer
    http_method_names = ["get", "patch", "head", "options"]

    def get_object(self):
        return self.request.user


class ChangePasswordView(APIView):
    serializer_class = ChangePasswordSerializer

    def post(self, request):
        serializer = ChangePasswordSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        request.user.set_password(serializer.validated_data["new_password"])
        request.user.save(update_fields=["password", "updated_at"])
        return Response({"detail": "Password changed."})


class PasswordResetRequestView(AuthThrottledMixin, APIView):
    permission_classes = [AllowAny]
    authentication_classes: list = []
    serializer_class = EmailSerializer

    def post(self, request):
        serializer = EmailSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = User.objects.filter(email__iexact=serializer.validated_data["email"], is_active=True).first()
        if user:
            create_and_send_otp(user, OneTimePassword.Purpose.PASSWORD_RESET)
        return Response(GENERIC_OK)


class PasswordResetConfirmView(AuthThrottledMixin, APIView):
    permission_classes = [AllowAny]
    authentication_classes: list = []
    serializer_class = PasswordResetConfirmSerializer

    def post(self, request):
        serializer = PasswordResetConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        user = User.objects.filter(email__iexact=data["email"], is_active=True).first()
        if user is None or not verify_otp(user, OneTimePassword.Purpose.PASSWORD_RESET, data["code"]):
            return Response({"code": ["Invalid or expired code."]}, status=status.HTTP_400_BAD_REQUEST)
        user.set_password(data["new_password"])
        user.is_email_verified = True  # the OTP was delivered to this mailbox
        user.save(update_fields=["password", "is_email_verified", "updated_at"])
        return Response({"detail": "Password updated. You can now log in."})
