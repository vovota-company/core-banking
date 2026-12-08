from django.shortcuts import redirect


class ForcePasswordChangeMiddleware:
    """Staff with a temporary password may only change it (or log out) until they have done so."""

    ALLOWED = ("/staff/password/", "/staff/logout/", "/static/")

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = request.user
        if (user.is_authenticated and getattr(user, "must_change_password", False)
                and request.path.startswith(("/staff/", "/teller/"))
                and not request.path.startswith(self.ALLOWED)):
            return redirect("portal:password_change")
        return self.get_response(request)
