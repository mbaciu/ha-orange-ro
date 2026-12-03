"""Serves invoice PDFs through Home Assistant (auth or signed link).

When the PDF can't be fetched the link still leads somewhere useful:
  * session ended -> the phone fill page (log in; the HA browser opens the portal login itself),
  * the portal has no file yet / other error -> the portal's own invoices page.
PDFs fetched before are served from memory, also while the session is down.
"""
from __future__ import annotations

from http import HTTPStatus

from aiohttp import web

from homeassistant.components.http import HomeAssistantView

from .api import PpcError, PpcSessionExpired
from .const import DOMAIN, PAY_URL


class OrangeInvoiceView(HomeAssistantView):
    url = "/api/orange_ro/{entry_id}/invoice/{invoice_id}"
    name = "api:orange_ro:invoice"
    requires_auth = True

    async def get(self, request: web.Request, entry_id: str, invoice_id: str) -> web.Response:
        hass = request.app["hass"]
        entry = hass.config_entries.async_get_entry(entry_id)
        coordinator = getattr(entry, "runtime_data", None) if entry and entry.domain == DOMAIN else None
        if coordinator is None:
            return web.Response(status=HTTPStatus.NOT_FOUND)
        cached = getattr(coordinator, "_pdf_cache", {}).get(invoice_id)
        if cached is None and getattr(coordinator, "session_dead", False):
            return self._login(hass, coordinator)
        try:
            pdf = cached or await coordinator.async_get_pdf(invoice_id)
        except KeyError:
            return web.Response(status=HTTPStatus.NOT_FOUND)
        except PpcSessionExpired:
            return self._login(hass, coordinator)
        except PpcError:
            raise web.HTTPFound(PAY_URL)
        number = invoice_id
        return web.Response(
            body=pdf, content_type="application/pdf",
            headers={"Content-Disposition": f'inline; filename="Orange-{number}.pdf"',
                     "Cache-Control": "private, max-age=86400"},
        )

    @staticmethod
    def _login(hass, coordinator) -> web.Response:
        """Session gone: ask the HA browser for a login and send the phone to the fill page."""
        hass.data[f"{DOMAIN}_login_requested"] = True
        raise web.HTTPFound(coordinator.fill_url())
