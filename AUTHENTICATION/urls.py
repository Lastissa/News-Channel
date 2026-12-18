from django.urls import path
from django.shortcuts import redirect
from django.urls import reverse
from . import views

app_name = 'auth'


def _auth_root_null(request, *args, **kwargs):
    return redirect(reverse('auth:login'))


urlpatterns = [
    path('login/', views.LoginView.as_view(), name='login'),
    path('login/null/', _auth_root_null),
    path('register/null/', _auth_root_null),
    path('login/null', _auth_root_null),
    path('login/undefined', _auth_root_null),
    path('logout/', views.LogoutView.as_view(), name='logout'),
    path('register/', views.RegisterView.as_view(), name='register'),
    #   Advertising sign-up: same account system, but the new account is
    #   tagged is_advertiser so its profile opens the advertiser dashboard.
    path('advertise/signup/', views.AdvertiserRegisterView.as_view(), name='advertiser_register'),
    path('register/null', _auth_root_null),
    path('register/undefined', _auth_root_null),
    path('gate/', views.GateView.as_view(), name='gate'),
    path('password-reset/', views.PasswordResetView.as_view(), name='password_reset'),
    path('verify-email/request/', views.EmailVerificationRequestView.as_view(), name='email_verification_request'),
    path('verify-email/', views.EmailVerificationView.as_view(), name='verify_email'),
    path('', _auth_root_null),
    path('<path:subpath>', _auth_root_null),
]


