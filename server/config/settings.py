import os
import sys
from datetime import timedelta
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE_DIR.parent / "desktop"))

LOCAL = os.environ.get("DICTATOR_LOCAL", "") == "1"
SECRET_KEY = os.environ.get("DICTATOR_SECRET_KEY")
if not SECRET_KEY:
    if not LOCAL:
        raise ImproperlyConfigured("Set DICTATOR_SECRET_KEY.")
    SECRET_KEY = "local-development-only-dictator-team"

ALLOWED_HOSTS = os.environ.get("DICTATOR_HOSTS", "localhost,127.0.0.1" if LOCAL else "").split(",")
CSRF_TRUSTED_ORIGINS = list(filter(None, os.environ.get("DICTATOR_ORIGINS", "").split(",")))
INSTALLED_APPS = [
    "django.contrib.admin", "django.contrib.auth", "django.contrib.contenttypes",
    "django.contrib.sessions", "django.contrib.messages", "django.contrib.staticfiles",
    "rest_framework", "knox", "drf_spectacular", "team",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "team.security.RequirePasswordChange",
]
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates", "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
    ]},
}]
AUTH_USER_MODEL = "team.User"
KNOX_TOKEN_MODEL = "knox.AuthToken"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["knox.auth.TokenAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "EXCEPTION_HANDLER": "team.api.api_exception",
}
REST_KNOX = {"TOKEN_TTL": timedelta(hours=int(os.environ.get("DICTATOR_SESSION_HOURS", "10"))),
             "AUTO_REFRESH": False}
SPECTACULAR_SETTINGS = {"TITLE": "Dictator Team API", "VERSION": "1.0"}
SESSION_COOKIE_SECURE = not LOCAL
CSRF_COOKIE_SECURE = not LOCAL
SECURE_SSL_REDIRECT = not LOCAL
TRUST_PROXY = os.getenv("DICTATOR_TRUST_PROXY") == "1"
if TRUST_PROXY:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
DATA_UPLOAD_MAX_MEMORY_SIZE = 3 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 2 * 1024 * 1024
LANGUAGE_CODE = "ru"
TIME_ZONE = "UTC"
USE_TZ = True
ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
STATIC_URL = "/static/"
STATIC_ROOT = Path(os.environ.get("DICTATOR_STATIC_ROOT", BASE_DIR / "staticfiles"))
TEAM_VOICES_MODE = os.environ.get("DICTATOR_VOICES_MODE", "drafts_only")
if TEAM_VOICES_MODE not in {"drafts_only", "test", "approved", "development"}:
    raise ImproperlyConfigured("Unknown DICTATOR_VOICES_MODE.")

postgres_host = os.getenv("DICTATOR_DB_HOST", "")
if postgres_host:
    DATABASES = {"default": {
        "ENGINE": "django.db.backends.postgresql", "HOST": postgres_host,
        "PORT": os.getenv("DICTATOR_DB_PORT", "5432"), "NAME": os.getenv("DICTATOR_DB_NAME", "dictator"),
        "USER": os.getenv("DICTATOR_DB_USER", "dictator"), "PASSWORD": os.getenv("DICTATOR_DB_PASSWORD", ""),
    }}
elif LOCAL:
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3",
                             "NAME": os.getenv("DICTATOR_SQLITE_PATH", str(BASE_DIR / "dev.sqlite3"))}}
else:
    raise ImproperlyConfigured("Set DICTATOR_DB_HOST.")

# Enable the browser flow only when the operator supplies both OAuth credentials.
YANDEX_CLIENT_ID = os.getenv("DICTATOR_YANDEX_CLIENT_ID", "")
YANDEX_CLIENT_SECRET = os.getenv("DICTATOR_YANDEX_CLIENT_SECRET", "")
