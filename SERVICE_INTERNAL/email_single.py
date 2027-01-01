"""
------------------------------------------------------------
#   SEND SINGLE EMAIL ONLY SECTION
------------------------------------------------------------
Layout rule: `_build_email_html` is the ONLY place that builds HEAD, BODY or
FOOTER markup. No other function in this file (or elsewhere) should hand-roll
part of the template -- every "prefilled" sender below just supplies content
to that one method.
"""

import re
from urllib.parse import quote
from django.utils import timezone
import resend

from SERVICE_INTERNAL.abstract import info_logger, error_logger
from SERVICE_INTERNAL.config import About

from django.conf import settings
from django.utils.html import escape, linebreaks

from concurrent.futures import ThreadPoolExecutor
#FOR THE ASYNC LIKE IN PROD SINCE USING NORMAL THREADING IS HEAVY AND I CANNOT AFFORD A 8MB
_EMAIL_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="email-send")


resend.api_key = getattr(settings, 'RESEND_API_KEY', 'abcdef')

def _build_email_html(title, main_content, end_note="", header_extra="", unsubscribe_query="", preference_note=""):
    """
    NB: SETTING unsubscribe_query AS NONE MEAN THERE WILL NO BE UNSUSCRIBE URL IN THE EMAIL
    THE single source of truth for every outgoing email's markup: HEADING,
    BODY and FOOTER all come from this one method, so no email in the
    project ever drifts from this layout.

    title              : formal-letter style heading for the body, e.g. "Login Alert"
    main_content       : the actual message. Small HTML (<p>, <br>, <a>) is fine.
    end_note           : closing line of the body, e.g. "Stay safe, AbuReport Team"
    header_extra       : optional line under the project name in the heading
                         (defaults to the project catchphrase)
    unsubscribe_query  : query string appended to the unsubscribe link so the
                         receiving view knows what to switch off, e.g.
                         "type=login_alert&email=jane%40mail.com"
    preference_note    : optional extra footer line (e.g. a link to manage
                         preferences generally, not just unsubscribe)

    Mobile vs desktop: the layout is a single fluid table capped at 600px, so
    desktop clients get the boxed card while the @media block below drops the
    side padding and shrinks type once the viewport goes under 600px -- same
    html, no separate render path.
    """
    unsubscribe_url = f"{About.domain}/unsubscribe/?{unsubscribe_query}" if unsubscribe_query else f"{About.domain}/unsubscribe/"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{About.project_name}</title>
    <style>
        body {{ margin:0; padding:0; background-color:#f4f4f5; font-family: Arial, Helvetica, sans-serif; color:#222222; }}
        .email-wrapper {{ width:100%; background-color:#f4f4f5; padding:24px 0; }}
        .email-container {{ max-width:600px; margin:0 auto; background-color:#ffffff; border-radius:8px; overflow:hidden; }}
        .email-heading {{ background-color:#111827; padding:24px 32px; text-align:center; }}
        .email-heading h1 {{ margin:0; color:#ffffff; font-size:20px; letter-spacing:0.5px; }}
        .email-heading p {{ margin:4px 0 0; color:#9ca3af; font-size:12px; }}
        .email-body {{ padding:32px; }}
        .email-title {{ margin:0 0 16px; font-size:18px; color:#111827; }}
        .email-main {{ font-size:15px; line-height:1.6; color:#374151; }}
        .email-end-note {{ margin-top:24px; font-size:14px; color:#374151; }}
        .email-footer {{ padding:20px 32px; background-color:#f9fafb; text-align:center; font-size:12px; color:#6b7280; }}
        .email-footer p {{ margin:4px 0; }}
        .email-footer a {{ color:#6b7280; text-decoration:underline; }}
        @media only screen and (max-width:600px) {{
            .email-container {{ width:100% !important; border-radius:0 !important; }}
            .email-heading, .email-body, .email-footer {{ padding-left:20px !important; padding-right:20px !important; }}
            .email-title {{ font-size:16px !important; }}
            .email-main {{ font-size:14px !important; }}
        }}
    </style>
</head>
<body>
    <div class="email-wrapper">
        <table role="presentation" class="email-container" width="100%" cellpadding="0" cellspacing="0">
            <tr><td class="email-heading">
                <h1>{About.project_name}</h1>
                <p>{header_extra or About.project_cachphrase}</p>
            </td></tr>
            <tr><td class="email-body">
                <h2 class="email-title">{title}</h2>
                <div class="email-main">{main_content}</div>
                {f'<p class="email-end-note">{end_note}</p>' if end_note else ''}
            </td></tr>
            <tr><td class="email-footer">
                {f'<p>No longer want this kind of email? <a href="{unsubscribe_url}">Unsubscribe</a></p>' if unsubscribe_query else ''}
                {f'<p>{preference_note}</p>' if preference_note else ''}
                <p>Questions? Reach us at <a href="mailto:support@abureport.com.ng">support@abureport.com.ng</a></p>
            </td></tr>
        </table>
    </div>
</body>
</html>"""


def _dispatch_email(receiver, subject, html_message, no_async=None, from_name=None):
    """
    Never raises: any failure here is caught and logged, so an undecided or
    broken mail step can never break the request that triggered it.
    from_name : display name on the From header, the project name when omitted.
    Returns True / False (sent / failed) when no_async is set, because the
    caller is then waiting for the result; None on the fire and forget path.
    TODO: divide email into two version, one for async and one for normal. THE ASYN SHOULD FIRE ALWAYS UNLESS A PARAM SAYING no_async=True is passed in the function 
    """
    def _send():
        try:
            if getattr(settings, 'DEBUG'):from_email = "noreply@resend.dev" 
            else:from_email = "noreply@abureport.com.ng" 
            
            
            params = {
                "from": f"{from_name or About.project_name} <{from_email}>",
                # 'to':"lastissa11@gmail.com", # change this is in for @resend.dev email domain as resedn no go colllect normal emailm except this
                "to": [receiver],
                "subject": subject,
                "html": html_message,
            }
            resend.Emails.send(params)
            info_logger(msg=f"EMAIL: dispatched to {receiver} subject={subject}")
            return True
        except Exception as exc:
            error_logger(msg=f"EMAIL SEND FAILED: to={receiver} subject={subject} error={exc}")
            return False
    if no_async:return _send()
    else:_EMAIL_EXECUTOR.submit(_send)

"""
------------------------------------------------------------
#   PREFILLED SENDERS -- each just supplies content to _build_email_html
#   and hands the result to _dispatch_email. No template markup here.
------------------------------------------------------------
"""


def _try_send_login_email(user: object):
    """
    Receives the user queryset and looks for the login alert preference.
    If enabled, prepares and "sends" the login success email; else logs why
    nothing was sent.
    """
    if not getattr(user, "receive_email_login_alert", False):
        info_logger(msg=f"LOGIN ALERT: {user.email} logged in but no login alert was sent as they have it disabled")
        return

    subject = f"New login to your {About.project_name} account"
    main_content = (
        "<p>Hi,</p>"
        f"<p>We noticed a new login to your {About.project_name} account ({user.email}). "
        "If this was you, no action is needed.</p>"
        "<p>If you don't recognise this activity, reset your password as soon as possible.</p>"
        
    )
    html_message = _build_email_html(
        title="Login Alert",
        main_content=main_content,
        end_note=f"You receive this mail becAUSE you have 'receive alert' toggeled on in your profile. Stay safe,<br>{About.project_name} Team",
        unsubscribe_query=f"type=login_alert&email={quote(user.email)}",
    )
    _dispatch_email(user.email, subject, html_message)


def _try_send_account_deactivation_code_email(user: object, code: str, expiry_minutes: int = 20):
    """Send the one-time 5-digit code that authorizes self-service hibernation.

    No unsubscribe link: this is a security/transactional message, not a
    newsletter. The code itself never reaches a log or a third party.
    """
    subject = f"Your {About.project_name} account deactivation code"
    main_content = (
        "<p>Hi,</p>"
        "<p>We received a request to deactivate (hibernate) your account. "
        f"Use this one-time code to confirm it: <strong>{code}</strong></p>"
        f"<p>The code expires in {expiry_minutes} minutes and can only be used once.</p>"
        "<p>If you did not request this, you can ignore this email and your "
        "account will stay active.</p>"
    )
    html_message = _build_email_html(
        title="Account deactivation code",
        main_content=main_content,
        end_note=f"{About.project_name} Team",
        unsubscribe_query=None,
    )
    _dispatch_email(user.email, subject, html_message)
    info_logger(msg=f"DEACTIVATION CODE: sent to account {user.email}")


def _try_send_password_reset_email(user: object, reset_link: str):
    """
    Receives the user and the freshly generated reset link and prepares the
    password-reset-request email.
    """
    subject = f"Reset your {About.project_name} password"
    main_content = (
        "<p>Hi,</p>"
        f"<p>We received a request to reset the password on your account ({user.email}).</p>"
        f'<p><a href="{reset_link}">Click here to reset your password</a></p>'
        "<p>If you didn't request this, you can safely ignore this email.</p>"
    )
    html_message = _build_email_html(
        title="Password Reset Requested",
        main_content=main_content,
        end_note=f"{About.project_name} Team",
        unsubscribe_query=f"",
    )
    _dispatch_email(user.email, subject, html_message)


def _try_send_password_reset_success_email(user: object):
    """
    Confirms a password was just changed through the reset flow. Sent right
    after the new password is saved, so the account owner has a record even
    if they didn't make the change themselves.
    """
    subject = f"Your {About.project_name} password was changed"
    main_content = (
        "<p>Hi,</p>"
        f"<p>This confirms the password on your account ({user.email}) was just changed.</p>"
        "<p>If you made this change, no action is needed. If you didn't, contact us immediately.</p>"
    )
    html_message = _build_email_html(
        title="Password Changed",
        main_content=main_content,
        end_note=f"{About.project_name} Team",
        unsubscribe_query=f"",
    )
    _dispatch_email(user.email, subject, html_message)
    info_logger(msg=f"EMAIL: password reset success notice sent to {user.email}")


def _try_send_story_views_alert_email(user: object, blog: object):
    """
    Notifies a staff author that one of their stories just crossed another
    STORY_VIEWS_ALERT_INTERVAL views. The caller (BLOG.views.StoryDetailView)
    is responsible for checking the StaffProfile 'get_blog_notification'
    preference and the interval before calling this -- this function only
    builds and sends.

    The story heading is the email's headline so it is the first thing the
    author reads; the view count sits right under it.
    """
    subject = f"Your story just crossed {blog.views} views"
    main_content = (
        f"<p>Your story on {About.project_name} just reached "
        f"<strong>{blog.views}</strong> views.</p>"
        f'<p><a href="{About.domain}/story/{blog.slug}/">View the story</a></p>'
    )
    html_message = _build_email_html(
        title=escape(blog.heading),
        main_content=main_content,
        end_note=f"Keep up the great work,<br>{About.project_name} Team",
        unsubscribe_query=None,
        preference_note="You can turn these alerts off from your profile settings at any time.",
    )
    _dispatch_email(user.email, subject, html_message)
    info_logger(msg=f"EMAIL: story views alert sent to {user.email} for blog={blog.pk} views={blog.views}")


def _try_send_story_like_email(author: object, blog: object, liker_label: str):
    """
    Tells a story's author that a signed in reader just liked it. The caller
    (BLOG.views.BlogLikeView) checks the author's `receive_like_alert`
    preference and skips self-likes before calling this. `liker_label` is the
    reader's full name when they have a staff profile, otherwise a masked
    email, so no reader address is handed out in full.

    The headline is a plain action ("New like on your story") so the mail
    reads as a notification, not as the story itself; the heading is named in
    the body instead.
    """
    safe_heading = " ".join(blog.heading.splitlines())
    subject = f"New like on your story: {safe_heading}"
    main_content = (
        f"<p><strong>{escape(liker_label)}</strong> liked your story "
        f"<strong>{escape(blog.heading)}</strong>. It now has "
        f"<strong>{blog.likes}</strong> like{'' if blog.likes == 1 else 's'}.</p>"
        f'<p><a href="{About.domain}/story/{blog.slug}/">Open the story</a></p>'
    )
    html_message = _build_email_html(
        title="New like on your story",
        main_content=main_content,
        end_note=f"{About.project_name} Team",
        unsubscribe_query=None,
        preference_note=f'You can turn like alerts off in your <a href="{About.domain}/profile/">profile</a>.',
    )
    _dispatch_email(author.email, subject, html_message)
    info_logger(msg=f"EMAIL: story like alert sent to {author.email} for blog={blog.pk}")


def _try_send_comment_like_email(comment_author: object, blog: object, comment: object, liker_label: str):
    """
    Tells a reader that their comment was liked. The caller
    (BLOG.views.CommentLikeView) checks the comment author's
    `receive_like_alert` preference and skips self-likes. `liker_label` is the
    reader's full name or a masked email.
    """
    safe_heading = " ".join(blog.heading.splitlines())
    subject = f"Your comment on {safe_heading} was liked"
    main_content = (
        f"<p><strong>{escape(liker_label)}</strong> liked your comment on "
        f"<strong>{escape(blog.heading)}</strong>. It now has "
        f"<strong>{comment.likes}</strong> like{'' if comment.likes == 1 else 's'}.</p>"
        f'<p><a href="{About.domain}/story/{blog.slug}/">Open the story</a></p>'
    )
    html_message = _build_email_html(
        title="Your comment was liked",
        main_content=main_content,
        end_note=f"{About.project_name} Team",
        unsubscribe_query=None,
        preference_note="You can turn like alerts off from your profile settings at any time.",
    )
    _dispatch_email(comment_author.email, subject, html_message)
    info_logger(msg=f"EMAIL: comment like alert sent to {comment_author.email} for comment={comment.pk}")


def _try_send_new_comment_email(author: object, blog: object, comment: object, commenter_label: str):
    """
    Tells a story's author that a reader just commented. The caller
    (BLOG.views.CommentCreateView) checks the author's StaffProfile
    'get_comment_notification' preference and skips self-comments.

    The headline is a plain action ("New comment on your story") and the body
    names the story plus the comment itself, so the author knows at a glance
    which story got the comment.
    """
    safe_heading = " ".join(blog.heading.splitlines())
    subject = f"New comment on your story: {safe_heading}"
    excerpt = comment.content if len(comment.content) <= 240 else comment.content[:237] + "..."
    main_content = (
        f"<p><strong>{escape(commenter_label)}</strong> commented on "
        f"<strong>{escape(blog.heading)}</strong>:</p>"
        f"<blockquote>{escape(excerpt)}</blockquote>"
        f'<p><a href="{About.domain}/story/{blog.slug}/">Open the story</a></p>'
    )
    html_message = _build_email_html(
        title="New comment on your story",
        main_content=main_content,
        end_note=f"{About.project_name} Team",
        unsubscribe_query=None,
        preference_note=f'You can turn comment alerts off in your <a href="{About.domain}/profile/">profile</a>.',
    )
    _dispatch_email(author.email, subject, html_message)
    info_logger(msg=f"EMAIL: new comment alert sent to {author.email} for blog={blog.pk}")


def _try_send_newsletter_subscribe_email(email: str):
    """
    Confirms a newsletter subscription for an anonymous visitor who used the
    footer signup on the base page. `email` is a plain string here since no
    user object is guaranteed to exist yet at the call site.
    """
    subject = f"You're subscribed to {About.project_name}"
    main_content = (
        "<p>Hi,</p>"
        f"<p>You're now subscribed to news updates from {About.project_name}.</p>"
        f"<p>We'll only email you when new stories are publisehd. Please Follow Authors so we can further tailor the kind of stories you get or click <a href='{About.domain}/profile/'>here</a> to personalize the kind of category of stories you want to be receiving</p>"
    )
    html_message = _build_email_html(
        title="Subscription Confirmed",
        main_content=main_content,
        end_note=f"Welcome aboard,You received this mail because you just signed up for our newsletter. If it was a mistake, click the unsuscribe button below so we wont send you any new story email. We do nt like spamming people. <br>{About.project_name} Team",
        unsubscribe_query=f"type=author_post&email={quote(email)}",
    )
    _dispatch_email(email, subject, html_message)
    info_logger(msg=f"EMAIL: newsletter subscribe confirmation sent to {email}")

def _try_send_staff_welcome_email(user: object, password: str, full_name: str = ""):
    """
    Sent once, right after an admin creates a staff account (ADMIN.views.StaffCreateView),
    carrying the login email + the plaintext password the admin just set so the
    new hire can sign in. `password` is only ever known at this one moment --
    it is hashed immediately on save and never stored or logged in the clear
    again after this call.
    """
    greeting = f"Hi {full_name}," if full_name else "Hi,"
    subject = f"Your {About.project_name} staff account is ready"
    main_content = (
        f"<p>{greeting}</p>"
        f"<p>An account has been created for you on {About.project_name}. Here are your login details:</p>"
        f"<p>Email: <strong>{user.email}</strong><br>Password: <strong>{password}</strong></p>"
        f'<p><a href="{About.domain}/login/">Log in here</a> and change your password once you\'re in to ehnace security</p>'
    )
    html_message = _build_email_html(
        title="Welcome to the Team",
        main_content=main_content,
        end_note=f"Welcome aboard,<br>{About.project_name} Team",
        unsubscribe_query=None,
    )
    _dispatch_email(user.email, subject, html_message)
    info_logger(msg=f"EMAIL: staff welcome credentials sent to {user.email}")


def _try_send_staff_direct_email(sender_full_name, recipient_email, subject, body):
    """
    ADMIN "send mail" box on the staff detail page (ADMIN.views.StaffMailSendView):
    one admin writing to ONE staff member.

    `subject` and `body` are PLAIN TEXT typed by an admin. They are escaped
    here, at the one place the markup is built, so no caller can forget to and
    nothing typed can ever become HTML inside the email.

    The From display name is the sending admin's own full name (like the
    PANEL mass email), so the staff member knows a real person wrote it.
    Sent inline, not on the background pool, because the admin is waiting to
    be told whether it went out. Returns True / False.
    """
    #   A name containing < > " or a line break would corrupt the From header
    display_name = re.sub(r'[<>"\r\n]', "", sender_full_name).strip() or About.project_name
    html_message = _build_email_html(
        title=escape(subject),
        main_content=linebreaks(body, autoescape=True),
        end_note=escape(f"{display_name}, {About.project_name}"),
        unsubscribe_query="",   #   a personal message, nothing to unsubscribe from
    )
    sent = _dispatch_email(recipient_email, subject, html_message, no_async=True, from_name=display_name)
    if sent:
        info_logger(msg=f"EMAIL: direct staff message from {sender_full_name} sent to {recipient_email}")
    return sent


def _try_send_new_follower_email(author: object, follower_label: str, follower_count: int):
    """
    Tells an author someone just started following them. The caller
    (STAFF.views.AuthorFollowToggleView) checks the StaffProfile
    'get_follower_notification' preference before calling this, so this
    function only builds and sends. `follower_label` is the follower's full
    name when they have a staff profile, otherwise a masked email, so a
    reader's address is never handed out in full.
    """
    subject = f"You have a new follower on {About.project_name}"
    main_content = (
        f"<p><strong>{escape(follower_label)}</strong> started following you. "
        f"You now have <strong>{follower_count}</strong> follower{'' if follower_count == 1 else 's'}.</p>"
        f'<p><a href="{About.domain}/profile/">Open your profile</a></p>'
    )
    html_message = _build_email_html(
        title="You have a new follower",
        main_content=main_content,
        end_note=f"{About.project_name} Team",
        unsubscribe_query=f"type=new_follower_alert&email={quote(author.email)}",
        preference_note=f'You can turn new follower alerts off in your <a href="{About.domain}/profile/">profile</a>.',
    )
    _dispatch_email(author.email, subject, html_message)
    info_logger(msg=f"EMAIL: new follower alert sent to {author.email} (followers={follower_count})")


def _try_send_archive_upload_alert_email(uploader, item, recipient=None):
    """Tells the site owner that a new item just landed in the archive gallery.

    The caller (ARCHIVE.views.ArchiveUploadView) only calls this when the
    superuser has switched `SiteSettings.archive_upload_alerts` on. `uploader`
    is the signed in Auth who added the item and `item` is the saved
    ArchiveImage row, so the mail names both the person and the kind of file
    that was uploaded. Sent to ARCHIVE_UPLOAD_ALERT_EMAIL.
    """
    recipient = recipient or getattr(settings, "ARCHIVE_UPLOAD_ALERT_EMAIL", "")
    if not recipient:
        return

    #   A reverse OneToOne that does not exist raises an AttributeError
    #   subclass, so getattr with a default is safe for a plain member.
    staff_profile = getattr(uploader, "staffprofile", None)
    full_name = (getattr(staff_profile, "full_name", "") or "").strip() if staff_profile else ""
    uploader_email = getattr(uploader, "email", "") or "unknown"
    uploader_label = f"{full_name} ({uploader_email})" if full_name else uploader_email

    kind = (getattr(item, "kind", "") or "item").lower()
    filename = getattr(item, "original_filename", "") or ""
    alt = getattr(item, "alt", "") or ""
    size_bytes = getattr(item, "file_size", 0) or 0
    size_text = f"{size_bytes / (1024 * 1024):.2f} MB" if size_bytes else ""
    width = getattr(item, "width", 0) or 0
    height = getattr(item, "height", 0) or 0
    dimensions = f"{width}x{height}" if width and height else ""

    details = [
        f"<li><strong>Uploaded by:</strong> {escape(uploader_label)}</li>",
        f"<li><strong>Type:</strong> {escape(kind)}</li>",
    ]
    if filename:
        details.append(f"<li><strong>File:</strong> {escape(filename)}</li>")
    if dimensions:
        details.append(f"<li><strong>Dimensions:</strong> {escape(dimensions)}</li>")
    if size_text:
        details.append(f"<li><strong>File size:</strong> {escape(size_text)}</li>")
    if alt:
        details.append(f"<li><strong>Description:</strong> {escape(alt)}</li>")

    main_content = (
        f"<p>Someone just added a new item to the {About.project_name} archive gallery.</p>"
        f"<ul>{''.join(details)}</ul>"
        f'<p><a href="{About.domain}/archive/">Open the archive</a></p>'
    )
    html_message = _build_email_html(
        title="New archive upload",
        main_content=main_content,
        end_note=f"{About.project_name} Team",
        unsubscribe_query=None,
        preference_note="You can turn these alerts off from your profile settings at any time.",
    )
    _dispatch_email(recipient, subject=f"New {kind} in the {About.project_name} archive", html_message=html_message)
    info_logger(
        msg=f"EMAIL: archive upload alert sent to {recipient} for item={getattr(item, 'pk', '?')} by {uploader_email}"
    )


def _try_send_csp_report_email(report, recipient=None):
    """Email one normalized CSP violation report to the configured owner.

    Called by ``_.views.CSPReportView`` after deduplication and rate limiting,
    so this function only builds and sends. ``recipient`` defaults to
    ``settings.CSP_REPORT_EMAIL``.
    """
    recipient = recipient or getattr(settings, "CSP_REPORT_EMAIL", "")
    if not recipient:
        return

    labels = (
        ("document_uri", "Document"),
        ("violated_directive", "Directive"),
        ("blocked_uri", "Blocked URL"),
        ("source_file", "Source file"),
        ("line_number", "Line"),
        ("column_number", "Column"),
        ("script_sample", "Script sample"),
        ("disposition", "Disposition"),
        ("status_code", "Status"),
    )
    rows = "".join(
        f"<li><strong>{escape(label)}:</strong> <code>{escape(str(report.get(key) or ''))}</code></li>"
        for key, label in labels
        if report.get(key)
    )
    directive = report.get("violated_directive") or "unknown directive"
    directive = str(directive).replace("\r", " ").replace("\n", " ")[:120]
    main_content = (
        f"<p>A browser reported a Content Security Policy violation on "
        f"{escape(About.domain)}.</p>"
        f"<ul>{rows}</ul>"
        "<p>These reports are deduplicated for a few hours and capped per hour, "
        "so this message is the first time this violation was seen recently.</p>"
    )
    html_message = _build_email_html(
        title="CSP violation report",
        main_content=main_content,
        end_note=f"{About.project_name} security",
        unsubscribe_query=None,
    )
    _dispatch_email(
        recipient,
        subject=f"CSP violation on {About.project_name}: {directive}",
        html_message=html_message,
    )

