"""Constants for Orange Romania (My Orange)."""
from datetime import timedelta

DOMAIN = "orange_ro"
ROOT = "https://www.orange.ro"
API = f"{ROOT}/myaccount/api/v4"
PAY_URL = f"{ROOT}/myaccount/reshape/invoice-cronos/invoices"
PORTAL_URL = f"{ROOT}/myaccount/reshape/"
LOGIN_URL = f"{ROOT}/myaccount/"
CURRENCY = "RON"

CONF_COOKIES = "cookies"
CONF_PAYMENT_CODE = "payment_code"   # Orange customer number (OCN) of the profile to follow
CONF_BASE_URL = "link_base_url"
CONF_WEBHOOK_ID = "webhook_id"

# Orange's web session is short (hours): a light call every 10 min keeps it alive; full read every 3 h.
KEEPALIVE_INTERVAL = timedelta(minutes=10)
FULL_REFRESH = timedelta(hours=3)

INVOICE_VIEW_URL = "/api/orange_ro/{entry_id}/invoice/{invoice_id}"
EVENT_NEW_INVOICE = "orange_ro_new_invoice"
EVENT_NEW_PAYMENT = "orange_ro_invoice_paid"
EVENT_SESSION_EXPIRED = "orange_ro_session_expired"
