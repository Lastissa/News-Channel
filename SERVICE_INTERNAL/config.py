"""
PROJECT CUSTOM CONFIGURATION FILE
"""
from django.conf import settings

from SERVICE_INTERNAL.abstract import cache_or_run
from SERVICE_INTERNAL.schema import organization_id, site_graph_json, website_id

class About:
    project_name = "AbuReport"
    project_cachphrase = "Reliable Source, Trusted News."
    version = "1.0.0"

    #   CANONICAL DOMAIN FOR SEO / SOCIAL PREVIEWS / STRUCTURED DATA / EMAIL LINKS.
    #   Pulled from the first entry in ALLOWED_HOSTS  instead of
    #   the literal request host, so a canonical tag, share preview, sitemap entry
    #   or JSON-LD url always points at the real .com.ng domain and never at
    #   whatever host/IP/tunnel actually served the request.
    domain = (
        f"{'http' if settings.DEBUG else 'https'}://{settings.ALLOWED_HOSTS[0]}"
        if settings.ALLOWED_HOSTS else ""
    )
    
    #   SOCIALS     -   public / group / hanNDLES
    facebook = "https://web.facebook.com/profile.php?id=61584712490692"
    instagram = ""
    linkedin = ""
    whatsapp = "https://www.whatsapp.com/channel/0029Vb6h94AHVvTUfxoSvS2p"
    tweeter = "https://x.com/ABUSUAD01/"
    contact_email = "@shaefalaap.resend.app"

    #   CONTACTS - personal / one to one /consultancy
    email = "@lastissa11@gmail.com"
    whatsapp_dm = "https://wa.me/2349031394284"
    mobile = "+2348113577875"
    
    
class StaffConfig:
    """Single source of truth for staff-facing choice lists.

    Templates never hard code these. Views pull them from here and drop them
    into context, so editing STAFF.models.STAFF_ROLE updates every dropdown
    across the whole project at once.
    """

    #   ROLES THAT CAN NEVER BE HANDED OUT FROM THE ADMIN PANEL
    PROTECTED_ROLES = {"FOUNDER", "CO-FOUNDER"}

    @staticmethod
    def role_choices(include_protected=False):
        from STAFF.models import STAFF_ROLE

        if include_protected:
            return list(STAFF_ROLE)
        return [(value, label) for value, label in STAFF_ROLE if value not in StaffConfig.PROTECTED_ROLES]

    @staticmethod
    def gender_choices():
        from STAFF.models import GENDER_CHOICES

        return list(GENDER_CHOICES)

    @staticmethod
    def role_label(value):
        for role_value, role_label in StaffConfig.role_choices(include_protected=True):
            if role_value == value:
                return role_label
        return value or "Staff"


def custom_context_processors(request):
    from BLOG.models import get_category_choices
    from SERVICE_INTERNAL.hosts import is_canonical_request
    default_social = "https://www.abureport.com.ng/404/" # so to raise a friednly error if not set
    theme = "light"
    if request and request.COOKIES.get("abureport-theme") in {"dark", "light"}:
        theme = request.COOKIES.get("abureport-theme")

    #   SITE SETTINGS: twitter/x, facebook and the three contact addresses are
    #   editable from PANEL (ADMIN.models.SiteSettings) instead of hardcoded
    #   here. Deferred import avoids an app-loading-order issue, and a blank
    #   field on the settings row falls back to the About defaults below so a
    #   fresh install with no row saved yet never shows an empty link.
    try:
        from ADMIN.models import SiteSettings

        site_settings = cache_or_run(
            "site_settings_socials",
            SiteSettings.get_solo,
            timeout=None,
        )
    except Exception:
        site_settings = None

    facebook = (site_settings.facebook_handle if site_settings else default_social) #or About.facebook
    #   The panel value wins; otherwise fall back to the project-level handle.
    #   Without this, a blank SiteSettings row rendered the 404 placeholder
    #   instead of the real X account.
    tweeter = (site_settings.twitter_handle if site_settings else "") or About.tweeter
    partnership_email = (site_settings.promotion_email if site_settings else default_social) #or About.email
    tech_expert_email = (site_settings.tech_expert_email if site_settings else default_social)
    support_email = (site_settings.support_email if site_settings else default_social)
    whatsapp = (site_settings.whatsapp_channel if site_settings else default_social) #or About.whatsapp
    customer_support_mobile = (site_settings.customer_support_mobile if site_settings else default_social) #or About.mobile
    wrap_enabled = bool(site_settings and site_settings.wrap_enabled)
    auth_page = bool(request and request.path.startswith("/auth/"))
    wrap_page = bool(request and request.path.rstrip("/") == "/wrap")
    show_year_wrap = wrap_enabled and not auth_page and not wrap_page
    show_year_wrap_prompt = show_year_wrap and (
        not request.user.is_authenticated
        or bool(getattr(request.user, "wrap_notifications_enabled", True))
    )

    #   SEO: every social link that actually has a value, used for the sitewide
    #   JSON-LD "sameAs" list so an empty handle never renders as a blank entry.
    social_links = [url for url in (facebook, tweeter, whatsapp, About.instagram, About.linkedin) if url]
    #   Normalise a profile URL (or a bare / @handle) to just the username,
    #   which is what twitter:site and twitter:creator expect.
    twitter_username = ""
    if tweeter and tweeter != default_social:
        twitter_username = tweeter.rstrip("/").split("/")[-1].lstrip("@")

    context = {
        "project_name": About.project_name,
        "version": About.version,
        'project_cachphrase': About.project_cachphrase,
        'site_domain': About.domain,
        'facebook': facebook,
        'instagram': About.instagram,
        'linkedin': About.linkedin,
        'whatsapp': whatsapp,
        'tweeter': tweeter,
        'twitter_username': twitter_username,
        'social_links': social_links,
        'contact_email': About.contact_email,
        'nav_categories': get_category_choices(),
        'partnership_email': partnership_email,
        'tech_expert_email': tech_expert_email,
        'support_email': support_email,
        'whatsapp_dm': About.whatsapp_dm,
        'mobile': About.mobile,
        'customer_support_mobile': customer_support_mobile,
        'theme_preference': theme,
        'year_wrap_enabled': wrap_enabled,
        'show_year_wrap': show_year_wrap,
        'show_year_wrap_prompt': show_year_wrap_prompt,
        #   Exposed so templates can gate production-only third-party tags
        #   (e.g. Google AdSense in base.html) off localhost/dev entirely.
        'debug': settings.DEBUG,
        # Only the exact canonical host may advertise/serve the web manifest.
        'manifest_url': '/site.webmanifest' if is_canonical_request(request) else '',
    }

    #   SITEWIDE JSON-LD ENTITY GRAPH (NewsMediaOrganization + WebSite with a
    #   SearchAction), built once from the values above and rendered in
    #   base.html. The two @id values are exposed too so a page's own nodes
    #   (NewsArticle, Person, ...) can point at the shared entity instead of
    #   repeating it. A page that needs a different graph overrides the
    #   `structured_data` block in base.html.
    context['site_schema_json'] = site_graph_json(context)
    context['schema_organization_id'] = organization_id()
    context['schema_website_id'] = website_id()
    return context