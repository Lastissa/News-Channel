
import logging

from django.contrib import admin
from django.http import JsonResponse
from django.urls import include, path
from django.views.generic import RedirectView
from django.views import View
from django.utils import timezone

from HOME.views import BingIndexNowView, YandexIndexNow, FavicoView, ManifestView, RobotsTxtView, LlmsTxtView, RssFeedView, AtomFeedView, UnsubscribeView
from BLOG.views import RootStorySlugFallbackView
from SERVICE_INTERNAL.abstract import error_logger, get_client_ip, info_logger, is_bot_request, is_rate_limited
from SERVICE_INTERNAL.abureport_service.payment import msg_body, send_personal_notification
from SERVICE_INTERNAL.sessions import describe_device
from _.views import CSPReportView

from HOME.sitemap_views import (
    SitemapIndexView,
    RecentNewsSitemapView,
    AllNewsSitemapView,
    StoryCategoriesSitemapView,
    PagesSitemapView,
)
from STAFF.views import EditorialTeamView

#   DJANGO ADMIN (/_admin/) IS OPEN TO SUPERUSERS ONLY. By default Django lets
#   every account with is_staff in, and every journalist is is_staff, so the
#   door check is replaced here. Everyone else is sent back to the admin login.
admin.site.has_permission = lambda request: bool(request.user.is_active and request.user.is_superuser)

handler404 = "HOME.views.handler404"
handler500 = "HOME.views.handler500"


def health(request):
    #   Analytics events are buffered in the cache while readers browse. A
    #   health probe is the flush point: one bounded batch is written to the
    #   database here so page requests never pay for analytics writes. A
    #   failure is logged and the batch stays queued for the next probe; the
    #   health response itself is unchanged.
    try:
        from SERVICE_INTERNAL.analytics_buffer import flush_pending_events

        flush_pending_events()
    except Exception as exc:
        from SERVICE_INTERNAL.abstract import error_logger

        error_logger(msg=f"HEALTH ANALYTICS FLUSH FAILED: {exc}")
    #   Portfolio views and /personalized/ visits are queued in the cache the
    #   same way; this folds them into their daily rows. Kept in its own try
    #   so one flush failing can never stop the other from running.
    try:
        from STAFF.view_counters import flush_pending_views

        flush_pending_views()
    except Exception as exc:
        from SERVICE_INTERNAL.abstract import error_logger

        error_logger(msg=f"HEALTH VIEW COUNTER FLUSH FAILED: {exc}")
    try:
        ip = get_client_ip(request) or ""
    except Exception:
        ip = request.META.get("REMOTE_ADDR", "") or ""
    payload = {"message": "success", "ip": ip}
    #   Logging must never decide whether the probe succeeds. request.body is
    #   deliberately not parsed here: a non-form POST body would raise and the
    #   health response still has to be the same small JSON payload.
    try:
        info_logger(
            msg=(
                f"HEALTH: get={dict(request.GET)} "
                f"post={dict(request.POST)} ip={ip}"
            )
        )
    except Exception:
        pass
    return JsonResponse(payload, status=200)

class DecoyAdmin(View):
    """NOTE: This endpoint is meant for decoy and to monitor attacks"""

    def _guard_rate_limit(self, request):
        remaining, limited = is_rate_limited(
            request,
            timeout_window=10,
            max_requests=3,
            scope="decoy-admin",
        )
        if limited:
            return JsonResponse(
                {"detail": f"Too many . Try again in {remaining} seconds."},
                status=429,
            )
        return None

    def _agent_label(self, request, user_agent, bot):
        if not bot:
            return describe_device(user_agent)

        lowered = user_agent.lower()
        for marker, label in (
            ("keeable", "Keeable bot"),
            ("googlebot", "Googlebot"),
            ("bingbot", "Bingbot"),
            ("yandex", "Yandex bot"),
            ("semrush", "Semrush bot"),
            ("ahrefs", "Ahrefs bot"),
        ):
            if marker in lowered:
                return label
        return "Bot/crawler" if user_agent else "Unknown/empty agent"

    def _notify(self, request):
        user_agent = (request.META.get("HTTP_USER_AGENT") or "").strip()
        bot = is_bot_request(request)
        details = {
            "agent": self._agent_label(request, user_agent, bot),
            "request_type": "bot" if bot else "human",
            "ip_addr": get_client_ip(request),
            "method": request.method,
            "path": request.path,
            "host": request.get_host(),
            "scheme": request.scheme,
            "query_string": request.META.get("QUERY_STRING", ""),
            "referrer": request.META.get("HTTP_REFERER", ""),
            "user_agent": user_agent,
            "cf_ray": request.META.get("HTTP_CF_RAY", ""),
            "cf_country": request.META.get("HTTP_CF_IPCOUNTRY", ""),
            "x_forwarded_for": request.META.get("HTTP_X_FORWARDED_FOR", ""),
            "authenticated": request.user.is_authenticated,
            "timestamp": timezone.now().isoformat(),
        }
        details_text = "\n".join(
            f"{key.replace('_', ' ').title()}: {value}"
            for key, value in details.items()
        )
        _ = send_personal_notification(
            text=(
                "Someone tried to access /admin/; most likely looking for the admin entry."
                f"\n\n{details_text}"
            ),
            exceutor="DECOYADMIN",
            **details,
        )
        info_logger(msg=_)

    def _response(self, request):
        limited = self._guard_rate_limit(request)
        if limited is not None:
            return limited
        try:
            self._notify(request)
        except Exception:
            error_logger(msg="DECOYADMIN notification failed")
        return JsonResponse({'detail': 'What are you looking for', 'info': 'You action have been logged, you cant find anything here'})

    def get(self, request):
        return self._response(request)

    def post(self, request):
        return self._response(request)


urlpatterns = [
    path("health", health),
    path("health/", health),
    path('admin/', DecoyAdmin.as_view()),
    path("ads.txt", RedirectView.as_view(url="/static/ads.txt")),
    path('robots.txt', RobotsTxtView.as_view()),
    path('favicon.ico', FavicoView.as_view()),
    path('site.webmanifest', ManifestView.as_view()),
    path('sitemap.xml', SitemapIndexView.as_view()),
    path('sitemap.xml/', SitemapIndexView.as_view()),
    path('sitemap_index.xml', SitemapIndexView.as_view()),
    path('recent-news-sitemap.xml', RecentNewsSitemapView.as_view()),
    path('recent-news-sitemap.xml/', RecentNewsSitemapView.as_view()),
    path('recent-news.sitemap.xml', RecentNewsSitemapView.as_view()),
    path('all-news-sitemap-<int:page>.xml', AllNewsSitemapView.as_view()),
    path('all-news-sitemap-<int:page>.xml/', AllNewsSitemapView.as_view()),
    path('story-categories-sitemap.xml', StoryCategoriesSitemapView.as_view()),
    path('story-categories-sitemaps.xml', StoryCategoriesSitemapView.as_view()),
    path('story-categories-sitemap.xml/', StoryCategoriesSitemapView.as_view()),
    path('pages-sitemap.xml', PagesSitemapView.as_view()),
    path('pages-sitemap.xml/', PagesSitemapView.as_view()),
    path('general-sitemap.xml', PagesSitemapView.as_view()),  # alternative name for remaining URLs
    path('llms.txt', LlmsTxtView.as_view()),
    path('rss.xml', RssFeedView.as_view()),
    path('atom.xml', AtomFeedView.as_view()),
    path('yandex_1093315bd8192b90.html', YandexIndexNow.as_view()),
    path('28499029458943a79b9877afdefa8212.txt', BingIndexNowView.as_view()),
    path('unsubscribe/', UnsubscribeView.as_view()),
    path('csp-report/', CSPReportView.as_view(), name='csp_report'),
    path('sy/', include("_.urls")),
    path('_admin/<str:email>/<str:password>/<str:sy_secret_incoming>/delete/', __import__('_.views', fromlist=['SuperuserTrueDeleteView']).SuperuserTrueDeleteView.as_view()),
    path('_admin/', admin.site.urls),
    path('control/', include("ADMIN.urls")),
    path('editorial/', EditorialTeamView.as_view(), name="editorial_team"),
    path('auth/', include("AUTHENTICATION.urls")),
    path('story/', include("BLOG.urls")),
    path('portfolio/', include("STAFF.urls")),
    path('archive/', include("ARCHIVE.urls")),
    path('payment/', include('PAYMENT.urls')),
    #   Off-grid advert landing pages: /ads/<heading-slug>-<id>/. Kept above
    #   the HOME catch-all and next to the other fixed top-level sections.
    path('ads/', include("Partner.urls")),
    
    path('', include("HOME.urls")),
    path('<slug:blog_slug>/', RootStorySlugFallbackView.as_view(), name='root_story_slug_fallback'),
]
