import json
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse


class DecoyAdminNotificationTests(TestCase):
    def setUp(self):
        cache.clear()

    @patch("NoName.urls.send_personal_notification")
    def test_human_request_includes_agent_ip_and_debug_context(self, notify):
        response = self.client.get(
            "/admin/?probe=1",
            HTTP_USER_AGENT=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36"
            ),
            HTTP_REFERER="https://example.com/start",
            REMOTE_ADDR="203.0.113.10",
        )

        self.assertEqual(response.status_code, 200)
        notify.assert_called_once()
        payload = notify.call_args.kwargs
        self.assertEqual(payload["exceutor"], "DECOYADMIN")
        self.assertEqual(payload["agent"], "Chrome on Windows")
        self.assertEqual(payload["request_type"], "human")
        self.assertEqual(payload["ip_addr"], "203.0.113.10")
        self.assertEqual(payload["method"], "GET")
        self.assertEqual(payload["path"], "/admin/")
        self.assertEqual(payload["query_string"], "probe=1")
        self.assertEqual(payload["referrer"], "https://example.com/start")

    @patch("NoName.urls.send_personal_notification")
    def test_bot_request_is_classified_and_notified(self, notify):
        response = self.client.get(
            "/admin/",
            HTTP_USER_AGENT="Keeable/1.0",
            REMOTE_ADDR="198.51.100.20",
        )

        self.assertEqual(response.status_code, 200)
        payload = notify.call_args.kwargs
        self.assertEqual(payload["agent"], "Keeable bot")
        self.assertEqual(payload["request_type"], "bot")
        self.assertEqual(payload["ip_addr"], "198.51.100.20")

    @patch("NoName.urls.send_personal_notification")
    def test_admin_probe_is_limited_to_three_requests_per_ten_seconds(self, notify):
        for _ in range(3):
            response = self.client.get("/admin/", REMOTE_ADDR="192.0.2.44")
            self.assertEqual(response.status_code, 200)

        limited = self.client.get("/admin/", REMOTE_ADDR="192.0.2.44")
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(notify.call_count, 3)


LEGACY_REPORT = {
    "csp-report": {
        "document-uri": "https://abureport.com.ng/story/example/",
        "violated-directive": "img-src",
        "blocked-uri": "https://images.example.com/photo.jpg",
        "source-file": "https://abureport.com.ng/static/home/js/app.js",
        "line-number": 12,
        "column-number": 4,
        "script-sample": "",
        "disposition": "report",
        "status-code": 200,
    }
}

REPORTING_REPORT = [
    {
        "type": "csp-violation",
        "body": {
            "documentURL": "https://abureport.com.ng/",
            "effectiveDirective": "script-src",
            "blockedURL": "inline",
            "sourceFile": "https://abureport.com.ng/",
            "lineNumber": 3,
            "columnNumber": 1,
            "sample": "alert(1)",
            "disposition": "report",
            "statusCode": 200,
        },
    }
]


@override_settings(
    CSP_REPORT_ENABLED=True,
    CSP_REPORT_EMAIL="lastissa11@gmail.com",
    CSP_REPORT_MAX_BYTES=16 * 1024,
    CSP_REPORT_DEDUPE_SECONDS=60 * 60,
    CSP_REPORT_MAX_EMAILS_PER_HOUR=20,
    MAINTENANCE_MODE="FALSE",
)
class CSPReportTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_security_header_advertises_the_report_endpoint(self):
        response = self.client.get("/robots.txt")

        self.assertEqual(response.status_code, 200)
        policy = response["Content-Security-Policy-Report-Only"]
        self.assertIn("report-uri", policy)
        self.assertIn(reverse("csp_report"), policy)
        self.assertEqual(
            response["Reporting-Endpoints"],
            f'csp-endpoint="http://testserver{reverse("csp_report")}"',
        )

    def test_img_src_does_not_swallow_the_font_src_directive(self):
        policy = self.client.get("/robots.txt")["Content-Security-Policy-Report-Only"]

        self.assertIn("img-src 'self' data: blob: https:;", policy)
        self.assertIn("font-src 'self' data:", policy)

    @patch("SERVICE_INTERNAL.email_single._try_send_csp_report_email")
    def test_legacy_csp_report_sends_one_email(self, send_email):
        response = self.client.post(
            reverse("csp_report"),
            data=json.dumps(LEGACY_REPORT),
            content_type="application/csp-report",
        )

        self.assertEqual(response.status_code, 204)
        send_email.assert_called_once()
        report = send_email.call_args.args[0]
        self.assertEqual(report["violated_directive"], "img-src")
        self.assertEqual(report["blocked_uri"], "https://images.example.com/photo.jpg")

    @patch("SERVICE_INTERNAL.email_single._try_send_csp_report_email")
    def test_reporting_api_payload_sends_one_email(self, send_email):
        response = self.client.post(
            reverse("csp_report"),
            data=json.dumps(REPORTING_REPORT),
            content_type="application/reports+json",
        )

        self.assertEqual(response.status_code, 204)
        send_email.assert_called_once()
        report = send_email.call_args.args[0]
        self.assertEqual(report["violated_directive"], "script-src")
        self.assertEqual(report["script_sample"], "alert(1)")

    @patch("SERVICE_INTERNAL.email_single._try_send_csp_report_email")
    def test_same_site_frame_report_is_ignored(self, send_email):
        payload = {
            "csp-report": {
                **LEGACY_REPORT["csp-report"],
                "document-uri": "https://www.abureport.com.ng/story/example/",
                "violated-directive": "frame-src",
                "blocked-uri": "https://abureport.com.ng/auth/gate/",
            }
        }

        with patch("_.views.logger.warning") as warning:
            response = self.client.post(
                reverse("csp_report"),
                data=json.dumps(payload),
                content_type="application/csp-report",
            )

        self.assertEqual(response.status_code, 204)
        send_email.assert_not_called()
        warning.assert_not_called()

    @patch("SERVICE_INTERNAL.email_single._try_send_csp_report_email")
    def test_cross_site_frame_report_is_emailed(self, send_email):
        payload = {
            "csp-report": {
                **LEGACY_REPORT["csp-report"],
                "document-uri": "https://abureport.com.ng/story/example/",
                "violated-directive": "frame-src",
                "blocked-uri": "https://videos.example.com/embed/",
            }
        }

        response = self.client.post(
            reverse("csp_report"),
            data=json.dumps(payload),
            content_type="application/csp-report",
        )

        self.assertEqual(response.status_code, 204)
        send_email.assert_called_once()

    @patch("SERVICE_INTERNAL.email_single._try_send_csp_report_email")
    def test_duplicate_report_is_deduplicated(self, send_email):
        for _ in range(2):
            response = self.client.post(
                reverse("csp_report"),
                data=json.dumps(LEGACY_REPORT),
                content_type="application/csp-report",
            )
            self.assertEqual(response.status_code, 204)

        send_email.assert_called_once()

    @override_settings(CSP_REPORT_MAX_EMAILS_PER_HOUR=1)
    @patch("SERVICE_INTERNAL.email_single._try_send_csp_report_email")
    def test_hourly_email_cap(self, send_email):
        first = json.loads(json.dumps(LEGACY_REPORT))
        first["csp-report"]["blocked-uri"] = "https://one.example/a.png"
        second = json.loads(json.dumps(LEGACY_REPORT))
        second["csp-report"]["blocked-uri"] = "https://two.example/b.png"

        for payload in (first, second):
            response = self.client.post(
                reverse("csp_report"),
                data=json.dumps(payload),
                content_type="application/csp-report",
            )
            self.assertEqual(response.status_code, 204)

        send_email.assert_called_once()

    @patch("SERVICE_INTERNAL.email_single._try_send_csp_report_email")
    def test_malformed_payload_is_rejected_without_email(self, send_email):
        response = self.client.post(
            reverse("csp_report"),
            data="{not json",
            content_type="application/csp-report",
        )

        self.assertEqual(response.status_code, 400)
        send_email.assert_not_called()

    @patch("SERVICE_INTERNAL.email_single._try_send_csp_report_email")
    def test_oversized_payload_is_rejected(self, send_email):
        with override_settings(CSP_REPORT_MAX_BYTES=10):
            response = self.client.post(
                reverse("csp_report"),
                data=json.dumps(LEGACY_REPORT),
                content_type="application/csp-report",
            )

        self.assertEqual(response.status_code, 413)
        send_email.assert_not_called()

    @override_settings(CSP_REPORT_ENABLED=False)
    def test_report_endpoint_can_be_disabled(self):
        response = self.client.get("/robots.txt")

        policy = response["Content-Security-Policy-Report-Only"]
        self.assertNotIn("report-uri", policy)
        self.assertNotIn("report-to", policy)
        self.assertNotIn("Reporting-Endpoints", response)

    def test_advert_landing_pages_keep_the_policy_but_skip_reports(self):
        response = self.client.get("/ads/1/")

        policy = response["Content-Security-Policy-Report-Only"]
        self.assertIn("default-src 'self'", policy)
        self.assertNotIn("report-uri", policy)
        self.assertNotIn("report-to", policy)
        self.assertNotIn("Reporting-Endpoints", response)

    @override_settings(CSP_REPORT_EMAIL="alerts@example.com")
    @patch("SERVICE_INTERNAL.email_single._dispatch_email")
    def test_email_builder_uses_configured_recipient(self, dispatch_email):
        from SERVICE_INTERNAL.email_single import _try_send_csp_report_email

        _try_send_csp_report_email(
            {
                "document_uri": "https://abureport.com.ng/",
                "violated_directive": "img-src",
                "blocked_uri": "https://images.example.com/photo.jpg",
                "source_file": "https://abureport.com.ng/static/home/js/app.js",
                "line_number": "12",
                "column_number": "4",
                "script_sample": "",
                "disposition": "report",
                "status_code": "200",
            }
        )

        dispatch_email.assert_called_once()
        recipient = dispatch_email.call_args.args[0]
        subject = dispatch_email.call_args.kwargs["subject"]
        html_message = dispatch_email.call_args.kwargs["html_message"]
        self.assertEqual(recipient, "alerts@example.com")
        self.assertIn("CSP violation", subject)
        self.assertIn("img-src", subject)
        self.assertIn("images.example.com", html_message)


class FontReportNoiseTests(TestCase):
    """Google Fonts reports are dropped: no log, no email."""

    def test_gstatic_font_report_sends_no_email(self):
        import json
        from unittest import mock

        body = {
            "csp-report": {
                "document-uri": "https://example.com/",
                "violated-directive": "font-src",
                "blocked-uri": "https://fonts.gstatic.com/s/ibmplexsans/v1/x.woff2",
            }
        }
        with mock.patch("SERVICE_INTERNAL.email_single._try_send_csp_report_email") as send:
            response = self.client.post(
                reverse("csp_report"), data=json.dumps(body), content_type="application/csp-report"
            )
        self.assertEqual(response.status_code, 204)
        send.assert_not_called()
