import logging
import math
import secrets
import string
from urllib.parse import quote, urlencode, urlsplit

from django.contrib.auth import authenticate, login, logout
from django.http import JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.decorators import method_decorator
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.utils import timezone
from django.views import View
from django.contrib import messages
from urllib.parse import unquote
from urllib.parse import urlsplit

from django.contrib.auth import get_user_model
from django.core import signing
from django.core.signing import BadSignature, SignatureExpired
from django.core.cache import cache
#   TEMPORARY IP DIAGNOSTIC -- import disabled with the helper; see
#   SERVICE_INTERNAL.abstract.log_forwarded_headers.
# from SERVICE_INTERNAL.abstract import _response, is_rate_limited, log_forwarded_headers
from SERVICE_INTERNAL.abstract import _response, is_rate_limited
from SERVICE_INTERNAL.config import About
from SERVICE_INTERNAL.email_single import (
    _build_email_html,
    _dispatch_email,
    _try_send_login_email,
    _try_send_password_reset_email,
    _try_send_password_reset_success_email,
)
from SERVICE_INTERNAL.passwords import first_password_error
from SERVICE_INTERNAL.permissions import is_authenticated

logger = logging.getLogger(__name__)

#   THE TWO RANDOM HALVES OF THE PASSWORD RESET LINK: a 6 digit numeric key
#   and a 10 character alphanumeric sign. Both are stored in the db against
#   the account and both must still be there for a password change to pass.
RESET_KEY_LENGTH = 6
RESET_SIGN_LENGTH = 10

#   RATE LIMIT FOR "SEND ME A RESET LINK": 3 attempts per 5 minutes per IP.
#   It has its own scope so login attempts from the same IP never use it up.
RESET_REQUEST_MAX = 3
RESET_REQUEST_WINDOW = 300
RESET_SENT_SESSION_KEY = "password_reset_sent_email"


def _wait_text(seconds):
    """429 message helper: '45 seconds' / '3 minutes'."""
    seconds = max(int(seconds or 1), 1)
    if seconds < 60:
        return f"{seconds} second{'s' if seconds != 1 else ''}"
    minutes = math.ceil(seconds / 60)
    return f"{minutes} minute{'s' if minutes != 1 else ''}"


def _return_to(request):
    """Return a safe, local path supplied by the guest auth flow."""

    target = (request.POST.get("to") or request.GET.get("to") or "").strip()
    if not target:
        return "/"
    if target.lower() in ("null", "undefined", "none"):
        return "/"
    if target.startswith(("//", "/\\")):
        return "/"
    if len(target) > 512:
        return "/"
    # Decode recursively to prevent deeply encoded auth loops
    for _ in range(10):
        try:
            decoded = unquote(target)
            if decoded == target:
                break
            target = decoded.strip()
            if not target:
                return "/"
            if target.lower() in ("null", "undefined", "none"):
                return "/"
            if len(target) > 512:
                return "/"
        except Exception:
            break
    target = target.strip()
    if not target or target.lower() in ("null", "undefined", "none"):
        return "/"
    if target.startswith(("//", "/\\")) or len(target) > 512:
        return "/"
    # Never redirect back into auth flows
    bad_prefixes = ("/auth/", "/auth/login", "/auth/register")
    low = target.lower()
    for bp in bad_prefixes:
        if low.startswith(bp):
            return "/"
    parsed = urlsplit(target)
    if (
        not target.startswith("/")
        or parsed.scheme
        or parsed.netloc
        or not url_has_allowed_host_and_scheme(
            target,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        )
    ):
        return "/"
    return target


def _auth_context(request, **context):
    return {"return_to": _return_to(request), **context}


class LoginView(View):
    def _hibernation_hold_message(self):
        # Site support contact details; prefer configured values where available.
        support_email = getattr(About, "support_email", None) or getattr(About, "contact_email", "") or "support@abureport.com.ng"
        whatsapp = getattr(About, "whatsapp_dm", None) or getattr(About, "customer_support_mobile", "") or getattr(About, "whatsapp", "")
        contact_bits = [f"Email: {support_email}"]
        if whatsapp:
            contact_bits.append(f"WhatsApp: {whatsapp}")
        return (
            "Your account is currently on hold (deactivated). "
            "If you need help restoring access, please contact support. "
            + " | ".join(contact_bits)
        )

    def get(self, request):
        # TEMPORARY IP DIAGNOSTIC -- disabled; logged masked proxy/IP headers.
        # log_forwarded_headers(request, "login:get")
        raw_to = (request.GET.get("to") or request.POST.get("to") or "").strip()
        if raw_to.lower() in ("null", "undefined", "none"):
            return redirect(reverse("auth:login"))
        cleaned = _return_to(request)
        if raw_to and cleaned == "/":
            low_raw = raw_to.lower()
            if low_raw.startswith("/auth/") or low_raw in ("null", "undefined", "none") or len(raw_to) > 512 or "%" in raw_to:
                return redirect(reverse("auth:login"))

        if request.user.is_authenticated:
            return redirect(_return_to(request))
        return render(request, "auth/login.html", _auth_context(request))
    
    def post(self, request):
        # TEMPORARY IP DIAGNOSTIC -- disabled; logged masked proxy/IP headers.
        # log_forwarded_headers(request, "login:post")
        is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"
        # rate limting here
        remaining_time, _rate_limit = is_rate_limited(request, timeout_window=15, max_requests=3)
        if _rate_limit:
            error = f"Too Frequent Request, try again in {remaining_time} seconds"
            if is_ajax:
                return _response({"detail": error}, status=429)
            return render(request, 'auth/login.html', _auth_context(request, error=error), status=429)

        email = (request.POST.get("email") or "").strip()
        password = (request.POST.get("password") or "").strip()
        if not email or not password:
            if is_ajax:
                return _response({"detail": "Email and password are required."}, status=400)
            return render(request, "auth/login.html", _auth_context(request, error="Email and password are required."), status=400)

        User = get_user_model()
        # Include hibernated accounts (default manager excludes deleted_at) so we can
        # detect a valid login attempt and show the hold message.
        user = User.everyone.filter(email__iexact=email).first()
        if user is None or not user.check_password(password):
            if is_ajax:
                return _response({"detail": "Invalid Email Or Password!"}, status=401)
            return render(request, "auth/login.html", _auth_context(request, error="Invalid email or password."), status=401)

        # Hibernated/deactivated accounts: account is on hold (not suspended).
        if getattr(user, "deleted_at", None) is not None:
            detail = self._hibernation_hold_message()
            if is_ajax:
                return _response({"detail": detail, "toast_duration_ms": 10000}, status=403)
            messages.error(request, detail)
            return render(request, "auth/login.html", _auth_context(request, error=detail), status=403)

        if user.is_active:
            login(request, user)
            return_to = _return_to(request)
            if is_ajax:
                return _response({"detail": "Signed in.", "redirect_to": return_to}, status=200)
            return redirect(return_to)

        # Suspended (not hibernated)
        if is_ajax:
            return _response({"detail": "Account Have Been Suspended."}, status=403)
        return render(request, "auth/login.html", _auth_context(request, error="Account Have Been Suspended."), status=403)


@method_decorator(xframe_options_sameorigin, name="dispatch")
class GateView(View):
    """The create account / sign in card shown inside the guest popup
    (static/home/js/auth-gate.js). It is framed by our own pages only, hence the
    same-origin frame permission, and it posts to the normal register and login
    endpoints, which already answer JSON for ajax requests."""

    def get(self, request):
        return render(
            request,
            "auth/gate.html",
            _auth_context(
                request,
                already_signed_in=request.user.is_authenticated,
            ),
        )


class LogoutView(View):
    def post(self, request):
        logout(request)
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return _response({"detail": "success"}, status=200)
        return redirect("/")


class RegisterView(View):
    template_name = "auth/register.html"
    register_route = "auth:register"
    makes_advertiser = False
    default_redirect = ""

    def _render(self, request, status=200, **context):
        return render(request, self.template_name, _auth_context(request, **context), status=status)

    def get(self, request):
        raw_to = (request.GET.get("to") or request.POST.get("to") or "").strip()
        if raw_to.lower() in ("null", "undefined", "none"):
            return redirect(reverse(self.register_route))
        cleaned = _return_to(request)
        if raw_to and cleaned == "/":
            low_raw = raw_to.lower()
            if low_raw.startswith("/auth/") or low_raw in ("null", "undefined", "none") or len(raw_to) > 512 or "%" in raw_to:
                return redirect(reverse(self.register_route))
        if request.user.is_authenticated:
            return redirect(_return_to(request))
        return self._render(request)

    def post(self, request):
        is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"
        email = (request.POST.get("email") or "").strip()
        password = (request.POST.get("password") or "").strip()
        #   The confirm box only exists on the full register page (auth/register.html);
        #   the guest popup (auth/gate.html) has no confirm field. The match is only
        #   enforced when a confirm value was actually sent, so both forms stay safe.
        confirm = (request.POST.get("password_confirm") or "").strip()

        #I want to ban email that include yahoo or aol as their domain name - in the future i might use dnspython but i do not want to wrap around my project adtional latency issue
        invalid_email = ['yahoo.com', 'aol.com']
        
        if not email or not password:
            error = "Email and password are required."
        elif "@" not in email:
            error = "Enter a valid email address."
        elif email.split("@")[1] in invalid_email:
            error = "Email domain banned because of bot."
        elif confirm and password != confirm:
            error = "Passwords do not match."
        elif len(password) < 6:
            error = "Password must be at least 6 characters long."
        elif (password_error := first_password_error(password, user=get_user_model()(email=email))):
            error = password_error
        else:
            error = None

        if error is not None:
            if is_ajax:
                return _response({"detail": error}, status=400)
            return self._render(request, error=error, status=400)

        extra_fields = {"is_advertiser": True} if self.makes_advertiser else {}
        try:
            user = get_user_model().objects.create_user(
                email=email,
                password=password,
                **extra_fields,
            )
        except Exception as e:
            info_logger(msg=f"AUTH REGISTER: failed attempt to create account for {email} with error {e}")
            if is_ajax:
                return _response({"detail": "Email Taken OR Email Not Allowed"}, status=400)
            return self._render(request, error="Email Taken OR Email Not Allowed", status=400)
        login(request, user)
        return_to = _return_to(request)
        if self.default_redirect and not (request.POST.get("to") or request.GET.get("to") or "").strip():
            return_to = reverse(self.default_redirect)
        if is_ajax:
            return _response({"detail": "Account created successfully.", "redirect_to": return_to}, status=200)
        return redirect(return_to)


class AdvertiserRegisterView(RegisterView):
    """The advertising sign-up page.

    It is the normal register flow with advertiser copy and one extra step:
    the new account carries ``is_advertiser=True`` so the profile opens the
    advertiser dashboard by default. The reader features stay on the same
    account, so nobody needs a second login.
    """

    template_name = "auth/advertiser_register.html"
    register_route = "auth:advertiser_register"
    makes_advertiser = True
    default_redirect = "home:advertise_dashboard"

    def _render(self, request, status=200, **context):
        #   Keep the shared navbar/footer sign-up links inside the advertising
        #   flow while this page is open, just like the partner page does.
        context.setdefault("auth_signup_path", reverse(self.register_route))
        return super()._render(request, status=status, **context)


def _generate_reset_key():
    """The 6 digit numeric half of the reset link."""
    return "".join(secrets.choice(string.digits) for _ in range(RESET_KEY_LENGTH))


def _generate_reset_sign():
    """The 10 character alphanumeric half of the reset link."""
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(RESET_SIGN_LENGTH))


def _build_reset_link(user, key, sign):
    """domain/auth/password-reset/?email=...&key=...&sign=..."""
    return (
        f"{About.domain}/auth/password-reset/"
        f"?email={quote(user.email)}&key={quote(key)}&sign={quote(sign)}"
    )


def _reset_link_payload(request):
    """Pull email, key and sign off the link (query string or posted hidden
    fields). Returns them stripped, empty strings when absent."""
    source = request.POST if request.method == "POST" else request.GET
    return (
        (source.get("email") or "").strip(),
        (source.get("key") or "").strip(),
        (source.get("sign") or "").strip(),
    )


def _match_reset_row(email, key, sign):
    """The stateless link is only trusted when its email, key and sign trio
    is still stored in the db. Returns the row or None."""
    from AUTHENTICATION.models import PasswordResetKey

    if not email or not key or not sign:
        return None
    return (
        PasswordResetKey.objects.select_related("user")
        .filter(user__email__iexact=email, key=key, sign=sign)
        .first()
    )


class PasswordResetView(View):
    """Forgotten password flow.

    GET  /auth/password-reset/                          -> email request form
    GET  /auth/password-reset/?email=&key=&sign=        -> new password form
                                                            (or invalid link page)
    POST stage=request  (email)                         -> "sends" the link
    POST stage=confirm  (email, key, sign, passwords)   -> updates password

    The link carries no identity beyond its three parameters, so before any
    password update the email + key + sign trio is verified against the db
    and the row is deleted on success: one link, one use.
    """

    def get(self, request):
        email, key, sign = _reset_link_payload(request)
        if email or key or sign:
            if _match_reset_row(email, key, sign) is not None:
                return render(
                    request,
                    "auth/password_reset.html",
                    {"stage": "confirm", "email": email, "key": key, "sign": sign},
                )
            return render(request, "auth/password_reset.html", {"stage": "invalid"}, status=400)

        #   "Link sent" page. It is a plain GET (the POST redirects here), so
        #   refreshing it can never submit the form, and never sends a new mail.
        if request.GET.get("sent") == "1":
            sent_email = request.session.get(RESET_SENT_SESSION_KEY)
            if sent_email:
                return render(request, "auth/password_reset.html", {"stage": "sent", "email": sent_email})
        return render(request, "auth/password_reset.html", {"stage": "request"})

    def post(self, request):
        stage = (request.POST.get("stage") or "").strip()
        if stage == "confirm":
            return self._confirm(request)
        return self._request_link(request)

    def _request_link(self, request):
        email = (request.POST.get("email") or "").strip()
        remaining_time, is_limited = is_rate_limited(
            request,
            timeout_window=RESET_REQUEST_WINDOW,
            max_requests=RESET_REQUEST_MAX,
            scope="password-reset-request",
        )
        if is_limited:
            return render(
                request,
                "auth/password_reset.html",
                {
                    "stage": "request",
                    "email": email,
                    "retry_after": max(int(remaining_time or 1), 1),
                    "error": f"Too many reset requests. Try again in {_wait_text(remaining_time)}.",
                },
                status=429,
            )

        if not email or "@" not in email:
            return render(
                request,
                "auth/password_reset.html",
                {"stage": "request", "error": "Enter a valid email address."},
                status=400,
            )

        #   The response text is deliberately the same whether or not the
        #   email has an account, so nobody can probe which emails exist.
        user = get_user_model().objects.filter(email__iexact=email).first()
        if user is not None:
            key, sign = _generate_reset_key(), _generate_reset_sign()
            from AUTHENTICATION.models import PasswordResetKey

            #   One live link per account: an older row is replaced, never
            #   duplicated, so only the newest link can ever work.
            PasswordResetKey.objects.filter(user=user).delete()
            PasswordResetKey.objects.create(user=user, key=key, sign=sign)
            _try_send_password_reset_email(user, _build_reset_link(user, key, sign))
            info_logger(msg=f"PASSWORD RESET: link generated for {user.email}")

        #   POST -> redirect -> GET: the browser's current page is now a plain
        #   GET, so a refresh (or the back button) cannot re-submit the form
        #   and trigger another mail.
        request.session[RESET_SENT_SESSION_KEY] = email
        return redirect(f"{reverse('auth:password_reset')}?sent=1")

    def _confirm(self, request):
        remaining_time, is_limited = is_rate_limited(request, timeout_window=60, max_requests=5)
        if is_limited:
            return render(
                request,
                "auth/password_reset.html",
                {"stage": "invalid", "error": f"Too frequent requests. Try again in {remaining_time} seconds."},
                status=429,
            )

        email, key, sign = _reset_link_payload(request)
        reset_row = _match_reset_row(email, key, sign)
        if reset_row is None:
            #   Forged, stale or already used trio: nothing in the db to
            #   match it, so no password is ever touched.
            return render(request, "auth/password_reset.html", {"stage": "invalid"}, status=400)

        new_password = (request.POST.get("new_password") or "").strip()
        confirm_password = (request.POST.get("confirm_password") or "").strip()
        if not new_password or not confirm_password:
            return render(
                request,
                "auth/password_reset.html",
                {"stage": "confirm", "email": email, "key": key, "sign": sign, "error": "Enter and confirm the new password."},
                status=400,
            )
        if new_password != confirm_password:
            return render(
                request,
                "auth/password_reset.html",
                {"stage": "confirm", "email": email, "key": key, "sign": sign, "error": "Passwords do not match."},
                status=400,
            )
        if len(new_password) < 6:
            return render(
                request,
                "auth/password_reset.html",
                {"stage": "confirm", "email": email, "key": key, "sign": sign, "error": "Password must be at least 6 characters long."},
                status=400,
            )

        password_error = first_password_error(new_password, user=reset_row.user)
        if password_error:
            return render(
                request,
                "auth/password_reset.html",
                {"stage": "confirm", "email": email, "key": key, "sign": sign, "error": password_error},
                status=400,
            )

        user = reset_row.user
        user.set_password(new_password)
        user.save(update_fields=["password"])
        #   Single use: the moment the password is updated the key and sign
        #   are wiped, so this exact link can never reset anything again.
        reset_row.delete()
        info_logger(logger, msg=f"PASSWORD RESET: {user.email} updated their password through a reset link")
        _try_send_password_reset_success_email(user)

        messages.success(request, "Password updated. You can now sign in with your new password.")
        return redirect("auth:login")


EMAIL_VERIFICATION_SALT = "AUTHENTICATION.email-verification"


class EmailVerificationRequestView(View):
    def post(self, request):
        if not is_authenticated(request.user):
            return JsonResponse({"detail": "Please sign in to request email verification.", "valid": False}, status=401)
        user = request.user
        if user.verified:
            return JsonResponse({"detail": "Your email is already verified.", "valid": True, "verified": True})

        dedupe_key = f"email-verification-dedupe:{user.pk}"
        dedupe_remaining = cache.get(dedupe_key)
        if dedupe_remaining:
            wait = max(1, int(dedupe_remaining))
            return JsonResponse(
                {
                    "detail": f"That verification email was just requested. Please wait {wait} second(s) before requesting it again.",
                    "valid": False,
                    "retry_after": wait,
                    "deduplicated": True,
                },
                status=429,
            )

        remaining_time, is_limited = is_rate_limited(
            request,
            timeout_window=30,
            max_requests=2,
            scope=f"email-verification-request:{user.pk}",
        )
        if is_limited:
            wait = max(1, int(remaining_time or 1))
            return JsonResponse(
                {
                    "detail": f"Too many verification emails. Please wait {wait} second(s) and try again.",
                    "valid": False,
                    "retry_after": wait,
                },
                status=429,
            )

        # Short de-dupe window for accidental double taps/concurrent submits.
        # The 10-second account limit above remains the longer resend cap.
        cache.set(dedupe_key, 1, timeout=1)

        token = signing.dumps({"user_id": user.pk}, salt=EMAIL_VERIFICATION_SALT)
        verify_url = request.build_absolute_uri(
            f"{reverse('auth:verify_email')}?{urlencode({'token': token})}"
        )
        html_message = _build_email_html(
            "Verify your email",
            f"<p>Verify your email address to enable archive uploads.</p>"
            f"<p><a href=\"{verify_url}\">Verify my email</a></p>"
            f"<p>This one-time link expires 5 minutes after it is sent.</p>",
        )
        _dispatch_email(user.email, "Verify your email", html_message)
        return JsonResponse(
            {
                "detail": "Verification email is on its way. Please check your inbox.",
                "valid": True,
                "retry_after": 10,
            }
        )


class EmailVerificationView(View):
    def get(self, request):
        token = request.GET.get("token", "")
        if not token:
            return redirect(f"{reverse('archive:gallery')}?verification=invalid")
        try:
            payload = signing.loads(token, salt=EMAIL_VERIFICATION_SALT, max_age=300)
        except (BadSignature, SignatureExpired):
            return redirect(f"{reverse('archive:gallery')}?verification=invalid")

        user = get_user_model().objects.filter(pk=payload.get("user_id")).first()
        if not user:
            return redirect(f"{reverse('archive:gallery')}?verification=invalid")
        if user.verified:
            return redirect(f"{reverse('archive:gallery')}?verification=used")

        user.verified = True
        user.save(update_fields=["verified"])
        return redirect(f"{reverse('archive:gallery')}?verification=success")


from SERVICE_INTERNAL.abstract import info_logger
def csrf_failure(request, exception=None, **args):
    info_logger(msg=f"CSRF_ERROR: user={request.user or 'Anonymous user'} {request.method} {request.path} reason={exception} cookie={'csrftoken' in request.COOKIES} header={'HTTP_X_CSRFTOKEN' in request.META} referer={request.headers.get('Referer', '')}")
    #   fetch/htmx callers need a parseable reason: the HTML security page used
    #   to be swallowed by their JSON parsers and became a generic "could not"
    #   toast. Normal page navigation still gets the full CSRF explanation.
    ajax = (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or request.headers.get("HX-Request") == "true"
        or "application/json" in request.headers.get("Accept", "")
    )
    if ajax:
        response = JsonResponse(
            {"detail": "Your session expired or the page is stale. Refresh the page and try again."},
            status=419,
        )
        response["X-CSRF-Token"] = get_token(request)
        return response
    return render(request, "csrf_fail.html", status=419)
