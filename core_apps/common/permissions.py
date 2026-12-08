from rest_framework.permissions import BasePermission


class IsMobileCustomer(BasePermission):
    """The mobile banking API is for customer logins only. Staff work in the staff portal."""

    message = "Mobile banking is for customers. Staff use the staff portal."

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and user.is_active and user.role == "customer")
