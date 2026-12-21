from django.db import models
from django.contrib.auth.models import AbstractBaseUser, BaseUserManager
from django.utils import timezone

from SERVICE_INTERNAL.abstract import info_logger

import logging

logger = logging.getLogger(__name__)

class AuthManager(BaseUserManager):
    def get_queryset(self):
        #   A soft-deleted account is invisible to every normal lookup: login,
        #   sessions, lists, searches. Use Auth.everyone to reach it.
        return super().get_queryset().filter(deleted_at__isnull=True)

    def _blueprint(self, email, password=None, **extra_fields):
        if not email:raise ValueError('Users must have an email is req')
        user = self.model(email=email.upper(), **extra_fields)
        if password:
            user.set_password(password)
            info_logger(logger=logger, msg=f"ACCOUNT CREATION: user ({email.upper()}) created account with password set")
        else:
            user.set_unusable_password()
            info_logger(logger=logger, msg=f"ACCOUNT CREATION: user ({email.upper()}) created account with NO password set")
        user.save(using=self._db)
        return user
    
    def create_user(self, email, password=None, **extra_fields):
        extra_fields.setdefault('is_active', True)
        return self._blueprint(email=email, password=password, **extra_fields)

    def create_staff(self, email, password=None, **extra_fields):
        extra_fields.setdefault('is_staff', True)
        return self._blueprint(email=email, password=password, **extra_fields)

    def create_admin(self, email, password=None, **extra_fields):
        extra_fields.setdefault('is_admin', True)
        return self.create_staff(email=email, password=password, **extra_fields)

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault('is_superuser', True)
        return self.create_admin(email=email, password=password, **extra_fields)
    
    


class Auth(AbstractBaseUser):
    email = models.EmailField(unique=True, null=False, blank=False)
    verified = models.BooleanField(default=False)
    date_joined = models.DateTimeField(auto_now_add=True)
    is_staff = models.BooleanField(default = False)
    is_superuser = models.BooleanField(default = False)
    is_admin = models.BooleanField(default=False)
    #   Set when the account is created from the advertising sign-up page.
    #   Advertisers are still normal reader accounts; this flag only changes
    #   the default profile destination and unlocks the advertiser dashboard.
    is_advertiser = models.BooleanField(default=False)
    #   Limited staff authority for the advertising desk: issue/renew advert
    #   references, see advert enquiries and advert rows. It never grants the
    #   full PANEL, staff directory, site settings or Django admin.
    is_ads_staff = models.BooleanField(default=False)
    #   Hibernation / legacy soft-delete marker. Hibernated accounts keep their
    #   data for admin restore (no auto-purge): stories/comments/archive stay
    #   public but anonymized. Existing soft-deleted accounts are treated as
    #   hibernated. NULL = live account.
    deleted_at = models.DateTimeField(null=True, blank=True, db_index=True)
    is_active = models.BooleanField(default=True)
    receive_email_login_alert = models.BooleanField(default=True)#  login alert sent every time user login
    send_newsletter = models.BooleanField(default=False)    #   permission to send news alert
    #   Email this user when someone likes their story (authors) or their
    #   comment (any signed in reader). Sits on Auth, not StaffProfile, so
    #   regular members get the same control as staff.
    receive_like_alert = models.BooleanField(default=True)
    wrap_notifications_enabled = models.BooleanField(default=True)
    profile_img = models.URLField(blank=True, null=True)    #   profile picture for each and every users
    
    USERNAME_FIELD = 'email'
    REQUIRED_FIELDS = []
     
    objects = AuthManager()
    everyone = models.Manager()   #   includes soft-deleted accounts (admin screens only)

    #   DJANGO ADMIN (/_admin/) IS FOR SUPERUSERS ONLY. These two answers are what
    #   the admin asks for every model, so staff / admin accounts that are not
    #   superusers get no permission there even if they somehow reach the site.
    #   (The site gate in NoName/urls.py shuts the door; this keeps the rooms locked.)
    def has_perm(self, perm, obj=None):
        return bool(self.is_active and self.is_superuser)

    def has_module_perms(self, app_label):
        return bool(self.is_active and self.is_superuser)

    def has_module_perm(self, app_label):
        return self.has_module_perms(app_label)

    @property
    def is_hibernated(self):
        return bool(self.deleted_at)

    @property
    def public_display_name(self):
        if self.is_hibernated:
            return "Unknown"
        try:
            from STAFF.models import StaffProfile

            profile = StaffProfile.objects.filter(auth=self).first()
            if profile and profile.full_name:
                return profile.full_name
        except Exception:
            pass
        email = self.email or ""
        local = email.split("@")[0] if "@" in email else email
        return local.title() if local else "Unknown"

    @property
    def public_avatar_url(self):
        if self.is_hibernated:
            return "/static/Profile_avatar_placeholder.png"
        return self.profile_img or "/static/Profile_avatar_placeholder.png"

    def __str__(self):
        staff_type = "Member"
        if self.is_staff: staff_type = "Staff"
        if self.is_admin: staff_type = "Admin"
        if self.is_superuser: staff_type = "S-Admin"
        
        return f"{self.email}({staff_type})"


class PasswordResetKey(models.Model):
    """One live password reset link per account.

    The reset link carries the account email plus a key and a sign. Both must
    still exist in this table for the password change to be accepted, and the
    row is deleted the moment the password is updated, so a link can never be
    used twice and a forged key/sign pair finds nothing to match.
    """

    user = models.OneToOneField(Auth, on_delete=models.CASCADE, related_name="password_reset_key")
    key = models.CharField(max_length=6)     #   6 DIGIT NUMERIC HALF OF THE LINK
    sign = models.CharField(max_length=10)   #   10 CHARACTER ALPHANUMERIC HALF OF THE LINK
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"PasswordResetKey: {self.user.email} ({self.created_at})"
    
    

class UserSession(models.Model):
    """
    One row per active login session for a user.

    Written on user_logged_in, deleted on user_logged_out.
    Currently Queried by the profile page to list/count a user's active sessions.
    """

    user = models.ForeignKey(Auth,on_delete=models.CASCADE,related_name="user_sessions",db_index=True,)
    session_key = models.CharField(max_length=40,unique=True,db_index=True,help_text="The Django session key (cookie value).",)
    ip = models.GenericIPAddressField(null=True,blank=True)
    user_agent = models.CharField(max_length=255,blank=True,help_text="Browser user agent at login time.",)
    logged_in_at = models.DateTimeField(auto_now_add=True,db_index=True,)
    last_seen = models.DateTimeField(auto_now=True,)
    expires_at = models.DateTimeField(null=True,blank=True,db_index=True,help_text="When this session expires. Mirrors the Django session expiry.",
    )
    #   Set when a login arrives from a device / network the account has never
    #   used before (see AUTHENTICATION.signals.track_login). Surfaced in PANEL
    #   and on the profile so a surprising sign-in stands out. It lives on the
    #   session row, so ending that session removes the flag with it.
    is_suspicious = models.BooleanField(default=False,db_index=True,help_text="Login came from a device the account had not used before.",)

    class Meta:
        ordering = ["-logged_in_at"]


    def __str__(self):
        return f"{self.user_id} · {self.session_key[:8]}… · {self.logged_in_at:%Y-%m-%d %H:%M}"

    @property
    def is_expired(self):
        if self.expires_at is None:
            return False
        return self.expires_at < timezone.now()


class KnownDevice(models.Model):
    """One row per (account, device fingerprint) pair we have seen sign in.

    Written on the first successful login from a given IP + user agent, and
    touched on every later login from the same pair. A login from a pair that
    is NOT already here -- on an account that has signed in from somewhere
    before -- is what flags a session as suspicious. Rows are kept on logout on
    purpose: once a device is known it stays known, so only genuinely new
    devices raise the flag again.
    """

    user = models.ForeignKey(Auth,on_delete=models.CASCADE,related_name="known_devices",db_index=True,)
    fingerprint = models.CharField(max_length=64,db_index=True,help_text="SHA-256 of the login IP + user agent.")
    ip = models.CharField(max_length=45,blank=True,default="",)
    user_agent = models.CharField(max_length=255,blank=True,default="",)
    first_seen = models.DateTimeField(auto_now_add=True,db_index=True,)
    last_seen = models.DateTimeField(auto_now=True,)

    class Meta:
        unique_together = ("user", "fingerprint")
        ordering = ["-last_seen"]

    def __str__(self):
        return f"{self.user_id} · {self.ip or 'unknown ip'}"