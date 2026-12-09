from datetime import date

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from core_apps.common.exceptions import BankingError
from core_apps.portal.rbac import has_perm, require_perm

from . import services
from .models import BusinessDay


@require_perm("eod.view", "eod.run")
def home(request):
    can_run = has_perm(request.user, "eod.run")
    day = services.next_day_to_close()
    if request.method == "POST":
        if not can_run:
            return render(request, "portal/forbidden.html", status=403)
        try:
            bd = services.run(day=date.fromisoformat(request.POST["day"]), actor=request.user, request=request)
        except (BankingError, ValueError, KeyError) as exc:
            messages.error(request, str(getattr(exc, "detail", exc)))
        else:
            messages.success(request, f"{bd.date} closed.")
        return redirect("eod:home")
    future = day > timezone.localdate()
    problems, warnings = ([], []) if future else services.checks(day)
    return render(request, "eod/home.html", {"day": day, "can_run": can_run, "problems": problems,
                                             "warnings": warnings, "runs": BusinessDay.objects.all()[:30],
                                             "future": future})


@require_perm("eod.view", "eod.run")
def detail(request, day):
    bd = get_object_or_404(BusinessDay, date=day)
    return render(request, "eod/detail.html", {"bd": bd})
