from django.urls import path
from team import api, yandex
from team.admin import team_admin

urlpatterns = [
    path("admin/", team_admin.urls),
    path("health/ready", api.HealthView.as_view()),
    path("api/v1/sessions", api.SessionView.as_view()),
    path("api/v1/sessions/yandex", yandex.Start.as_view()),
    path("api/v1/sessions/yandex/poll", yandex.Poll.as_view()),
    path("auth/yandex/callback/", yandex.callback, name="yandex_callback"),
    path("auth/yandex/approve/", yandex.confirmation, name="yandex_confirmation"),
    path("auth/yandex/confirm/", yandex.confirm, name="yandex_confirm"),
    path("auth/yandex/<uuid:pk>/", yandex.begin, name="yandex_begin"),
    path("api/v1/sessions/current", api.CurrentSession.as_view()),
    path("api/v1/password/change", api.ChangePassword.as_view()),
    path("api/v1/state", api.StateView.as_view()),
    path("api/v1/glossary", api.GlossaryView.as_view()),
    path("api/v1/glossaries", api.GlossaryCatalogView.as_view()),
    path("api/v1/glossaries/<slug:glossary>/<int:revision>", api.GlossaryVersionView.as_view()),
    path("api/v1/directory", api.DirectoryView.as_view()),
    path("api/v1/directory/companies/<uuid:pk>", api.CompanyCreateView.as_view()),
    path("api/v1/directory/contacts/<uuid:pk>", api.ContactCreateView.as_view()),
    path("api/v1/proposals", api.ProposalsView.as_view()),
    path("api/v1/proposals/<uuid:pk>", api.ProposalView.as_view()),
    path("api/v1/proposals/<uuid:pk>/resubmit", api.ProposalEdit.as_view(), {"action": "resubmit"}),
    path("api/v1/proposals/<uuid:pk>/withdraw", api.ProposalEdit.as_view(), {"action": "withdraw"}),
    path("api/v1/voices/access", api.VoicesView.as_view(), {"operation": "access"}),
    path("api/v1/voices/fetch", api.VoicesView.as_view(), {"operation": "fetch"}),
    path("api/v1/voices/publishing", api.VoicePublishingView.as_view()),
    path("api/v1/voices/samples/<uuid:pk>", api.VoiceSampleView.as_view()),
]
