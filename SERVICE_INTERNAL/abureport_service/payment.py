from SERVICE_INTERNAL.abstract import info_logger, error_logger
import time
from requests import post, RequestException

from django.conf import settings
def webhookUrl():
    return getattr(settings, 'TELEGRAM_WEBHK_URL', None)


def msg_body(text,exceutor = "DEFAULT", *args, **kwargs):
    """
    `executor` : The service or branch of AbuReport executing the call
    """
    
    kwargs.update({'FROM ABUREPORT': f"{exceutor} EXECUTOR"})
    kwargs.update({'text': text})
    data = {str(arg): str(arg) for arg in args}
    data.update(kwargs)
    return data


def send_personal_notification(text, exceutor = "DEFAULT", *args, **kwargs):
    """Send a Slack notification, retrying transient delivery failures once."""
    url = webhookUrl()
    if not url: 
        error_logger(msg= "WEBHOOK URL NOT PASSED!!!!")
        return 500
    msg = msg_body(text, exceutor, *args, **kwargs)
    last_error = None
    for attempt in range(1, 3):
        try:
            payload = post(url=url, json=msg, timeout=10)
            if 200 <= payload.status_code < 300:
                # This break the loop on 2xx
                return payload.status_code
            last_error = f"webhook returned HTTP {payload.status_code}"
        except RequestException as exc:
            last_error = str(exc)

        info_logger(f"Personal notification attempt {attempt} failed: {last_error}")
        if attempt < 2:
            time.sleep(0.5)
