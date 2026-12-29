"""Browser sign-in. Only the desktop that initiated a request can redeem it."""

import hashlib
import re
import secrets
from datetime import timedelta

import requests
from authlib.integrations.django_client import OAuth
from authlib.integrations.base_client.errors import OAuthError
from authlib.oauth2.base import OAuth2Error
from django.conf import settings
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.exceptions import Throttled
from rest_framework.response import Response
from rest_framework.views import APIView

from .api import issue_session
from .models import YANDEX_GROUP, User, YandexLogin
from .operations import audit
from .security import reserve_attempt, verified_peer
from .serializers import validate_body

LIFETIME = 300
UNAVAILABLE = "Вход через Яндекс на сервере не настроен. Можно войти по паролю."
EXPIRED = "Запрос отклонён или истёк. Начните вход заново в Dictator."
DENIED = "Не удалось подтвердить доступ. Проверьте рабочую почту и привязку Яндекс ID у администратора."


def enabled():
    return bool(settings.YANDEX_CLIENT_ID and settings.YANDEX_CLIENT_SECRET)


def provider():
    return OAuth().register(
        "yandex", client_id=settings.YANDEX_CLIENT_ID, client_secret=settings.YANDEX_CLIENT_SECRET,
        authorize_url="https://oauth.yandex.ru/authorize", access_token_url="https://oauth.yandex.ru/token",
        client_kwargs={"scope": "login:email", "code_challenge_method": "S256",
                       "token_endpoint_auth_method": "client_secret_basic"},
    )


class StartRequest(serializers.Serializer):
    device = serializers.CharField(max_length=100)


class PollRequest(serializers.Serializer):
    secret = serializers.RegexField(r"\A[A-Za-z0-9_-]{43}\Z", write_only=True)
    cancel = serializers.BooleanField(default=False)


class BrowserAPI(APIView):
    authentication_classes = []
    permission_classes = []

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "no-store"
        return response


class Start(BrowserAPI):
    @extend_schema(request=StartRequest, responses={201: inline_serializer("YandexStart", fields={
        "browser": serializers.UUIDField(), "secret": serializers.CharField(), "code": serializers.CharField(),
        "expires_in": serializers.IntegerField(),
    })})
    def post(self, request):
        if not enabled():
            return Response({"detail": UNAVAILABLE}, status=503)
        data = validate_body(StartRequest, request.data)
        reserve_attempt(request, "yandex:" + verified_peer(request))
        YandexLogin.objects.filter(expires__lte=timezone.now()).delete()
        secret = secrets.token_urlsafe(32)
        login = YandexLogin.objects.create(
            secret_hash=hashlib.sha256(secret.encode()).hexdigest(), device=data["device"],
            code=f"{secrets.randbelow(1000000):06d}", expires=timezone.now() + timedelta(seconds=LIFETIME),
        )
        return Response({"browser": str(login.pk), "secret": secret, "code": login.code,
                         "expires_in": LIFETIME}, status=201)


def allowed(user):
    return (user.is_active and not user.must_change_password and user.email
            and user.groups.filter(name=YANDEX_GROUP).exists()
            and not User.objects.filter(email__iexact=user.email).exclude(pk=user.pk).exists())


class Poll(BrowserAPI):
    @extend_schema(request=PollRequest, responses={
        200: inline_serializer("YandexPending", fields={"pending": serializers.BooleanField()}),
        201: inline_serializer("YandexSession", fields={"token": serializers.CharField(),
                                                        "expiry": serializers.DateTimeField()}),
        204: None,
    })
    def post(self, request):
        data = validate_body(PollRequest, request.data)
        digest = hashlib.sha256(data["secret"].encode()).hexdigest()
        query = YandexLogin.objects.filter(secret_hash=digest)
        if data["cancel"]:
            query.delete()
            return Response(status=204)
        login = query.filter(expires__gt=timezone.now()).first()
        if not enabled() or not login:
            return Response({"detail": EXPIRED}, status=410)
        if not login.user_id:
            return Response({"pending": True})
        with transaction.atomic():
            # Always lock the account before the exchange, as on revocation.
            user = User.objects.select_for_update().filter(pk=login.user_id).first()
            grant = query.select_for_update().filter(user_id=login.user_id, expires__gt=timezone.now()).first()
            if not grant or not user or not user.yandex_id or not allowed(user) or user.auth_revision != grant.auth_revision:
                return Response({"detail": EXPIRED}, status=410)
            grant.delete()
            return issue_session(user, login.device, yandex=True)


def page(request, message="", **kwargs):
    response = render(request, "team/yandex.html", {"message": message, **kwargs})
    # A browser sends Origin: null on form POSTs under no-referrer.
    # The confirmation URL contains no OAuth code and posts only to this site.
    response["Referrer-Policy"] = "same-origin"
    response["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'"
    return response


@never_cache
@require_GET
def begin(request, pk):
    if not enabled():
        return page(request, UNAVAILABLE)
    if not YandexLogin.objects.filter(pk=pk, started=False, expires__gt=timezone.now()).update(started=True):
        return page(request, EXPIRED)
    request.session.pop("yandex_approval", None)
    state = secrets.token_urlsafe(32)
    request.session["yandex_browser"] = [str(pk), state]
    callback_url = request.build_absolute_uri(reverse("yandex_callback"))
    response = provider().authorize_redirect(request, callback_url, state=state)
    response["Referrer-Policy"] = "no-referrer"
    return response


def profile(request):
    token = provider().authorize_access_token(request, timeout=8)
    response = requests.get("https://login.yandex.ru/info", params={"format": "json"}, timeout=8,
                            headers={"Authorization": "OAuth " + token["access_token"]}, allow_redirects=False)
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict) or data.get("client_id") != settings.YANDEX_CLIENT_ID:
        raise ValueError("Wrong OAuth client")
    uid, email = str(data.get("id", "")), data.get("default_email")
    if not re.fullmatch(r"[0-9]{1,32}", uid) or not isinstance(email, str) or not email or len(email) > 254:
        raise ValueError("Incomplete identity")
    return uid, email


@never_cache
@require_GET
def callback(request):
    browser = request.session.get("yandex_browser")
    if not enabled() or not browser or browser[1] != request.GET.get("state"):
        return page(request, EXPIRED)
    pk, _ = request.session.pop("yandex_browser")
    if not YandexLogin.objects.filter(pk=pk, expires__gt=timezone.now()).exists():
        return page(request, EXPIRED)
    try:
        uid, email = profile(request)
    except (OAuthError, OAuth2Error, requests.RequestException, KeyError, TypeError, ValueError):
        YandexLogin.objects.filter(pk=pk).delete()
        return page(request, "Вход через Яндекс отменён или не удался. Вернитесь в Dictator и повторите попытку.")
    user = User.objects.filter(email__iexact=email).first()
    if (not user or not allowed(user) or (user.yandex_id and user.yandex_id != uid)
            or (not user.yandex_id and not user.has_usable_password())
            or User.objects.filter(yandex_id=uid).exclude(pk=user.pk).exists()):
        YandexLogin.objects.filter(pk=pk).delete()
        return page(request, DENIED)
    request.session["yandex_approval"] = {
        "pk": pk, "uid": uid, "email": user.email, "user": user.pk,
        "revision": user.auth_revision, "previous": user.yandex_id,
    }
    # Keep the OAuth code out of the confirmation form and subsequent requests.
    return redirect("yandex_confirmation")


@never_cache
@require_GET
def confirmation(request):
    flow = request.session.get("yandex_approval")
    login = flow and YandexLogin.objects.filter(pk=flow["pk"], expires__gt=timezone.now(), user=None).first()
    if not enabled() or not login:
        return page(request, EXPIRED)
    return page(request, login=login, email=flow["email"], link=not flow["previous"])


@transaction.atomic
def approve(flow, password):
    user = User.objects.select_for_update().filter(pk=flow["user"]).first()
    login = YandexLogin.objects.select_for_update().filter(pk=flow["pk"], user=None, expires__gt=timezone.now()).first()
    if (not user or not login or not allowed(user) or user.email != flow["email"]
            or user.auth_revision != flow["revision"] or user.yandex_id != flow["previous"]):
        return False
    if not user.yandex_id:
        if not password or len(password) > 1024 or not user.check_password(password):
            return False
        user.yandex_id = flow["uid"]
        user.save(update_fields=["yandex_id"])
        audit(user, "yandex_linked", user.pk)
    login.user, login.auth_revision = user, user.auth_revision
    login.save(update_fields=["user", "auth_revision"])
    return True


@never_cache
@require_POST
def confirm(request):
    flow = request.session.get("yandex_approval")
    if not enabled() or not flow or request.POST.get("browser") != flow["pk"]:
        return page(request, EXPIRED)
    del request.session["yandex_approval"]
    if request.POST.get("action") == "allow":
        try:
            if not flow["previous"]:
                reserve_attempt(request, User.objects.get(pk=flow["user"]).username)
            if approve(flow, request.POST.get("password")):
                return page(request, "Вход подтверждён. Вернитесь в Dictator.", success=True)
        except (IntegrityError, Throttled, User.DoesNotExist):
            pass
    YandexLogin.objects.filter(pk=flow["pk"], user=None).delete()
    return page(request, DENIED if request.POST.get("action") == "allow" else "Вход отменён.")
