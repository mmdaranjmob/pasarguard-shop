from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("login/", auth_views.LoginView.as_view(template_name="login.html"), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("password/", views.StorePasswordChangeView.as_view(
        template_name="password.html", success_url="/profile/"), name="password"),
    path("profile/", views.profile, name="profile"),
    path("miniapp/", views.miniapp, name="miniapp"),
    path("miniapp/login/", views.miniapp_login, name="miniapp_login"),
    path("plans/", views.plans, name="plans"),
    path("plans/new/", views.plan_edit, name="plan_create"),
    path("plans/<int:key>/edit/", views.plan_edit, name="plan_edit"),
    path("plans/<int:key>/buy/", views.buy, name="buy"),
    path("services/", views.services, name="services"),
    path("services/<int:key>/", views.service, name="service"),
    path("operations/<int:key>/resolve/", views.resolve, name="resolve"),
    path("wallet/", views.wallet, name="wallet"),
    path("topups/", views.topups, name="topups"),
    path("topups/<int:key>/review/", views.topup_review, name="topup_review"),
    path("topups/<int:key>/receipt/", views.receipt, name="receipt"),
    path("payment/", views.payment, name="payment"),
    path("agents/", views.agents, name="agents"),
    path("agents/new/", views.agent_create, name="agent_create"),
    path("agents/<int:key>/", views.agent, name="agent"),
    path("agents/<int:key>/password/", views.agent_password, name="agent_password"),
    path("agents/<int:key>/link/", views.agent_link, name="agent_link"),
    path("agents/<int:key>/sync-services/", views.agent_services_sync, name="agent_services_sync"),
    path("agents/<int:key>/status/", views.agent_status, name="agent_status"),
]
