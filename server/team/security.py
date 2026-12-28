from ipaddress import ip_address

from django.conf import settings
from django.shortcuts import redirect
from django.urls import reverse


class RequirePasswordChange:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path.startswith("/admin/") and request.user.is_authenticated and request.user.must_change_password:
            url = reverse("admin:password_change")
            if request.path not in {url, reverse("admin:logout")}:
                return redirect(url)
        return self.get_response(request)


def verified_peer(request):
    peer = str(request.META.get("REMOTE_ADDR", ""))
    if settings.TRUST_PROXY and peer in {"127.0.0.1", "::1"}:
        forwarded = request.META.get("HTTP_X_DICTATOR_CLIENT_IP", "")
        try:
            return str(ip_address(forwarded))
        except ValueError:
            pass
    return peer[:80]


def reserve_attempt(request, username):
    import hashlib
    from datetime import timedelta

    from django.db import transaction
    from django.utils import timezone
    from rest_framework.exceptions import Throttled

    from .models import LoginAttempts

    now = timezone.now()
    period = timedelta(minutes=10)
    keys = sorted({
        "user:" + hashlib.sha256(username.casefold().encode()).hexdigest(): 12,
        "ip:" + verified_peer(request): 90,
    }.items())
    with transaction.atomic():
        for key, limit in keys:
            counter, _ = LoginAttempts.objects.select_for_update().get_or_create(key=key)
            if now - counter.since >= period:
                counter.count = 0
                counter.since = now
            if counter.count >= limit:
                raise Throttled(wait=max(1, (counter.since + period - now).total_seconds()))
            counter.count += 1
            counter.save(update_fields=["count", "since"])
    LoginAttempts.objects.filter(since__lt=now - timedelta(days=1)).delete()
