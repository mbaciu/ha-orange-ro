"""Reads My Orange with a session the user opened; otherwise shows the saved history.

While the borrowed session lives, a light call every 10 min keeps it alive and a full read
runs every 3 h. When Orange ends it, Home Assistant goes quiet (no Orange traffic, saved data stays)
and only asks the user to log in again once a read is due (schedule.py).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.components.http.auth import async_sign_path
from homeassistant.helpers.network import NoURLAvailableError, get_url
from homeassistant.util import dt as dt_util

from .api import Invoice, Payment, PpcClient, PpcData, PpcError, PpcSessionExpired, Reading
from .session_keeper import SessionKeeper
from .schedule import next_invoice_expected, next_read_due
from .fill import signed_fill_url
from .const import (
    CONF_COOKIES,
    CONF_BASE_URL, INVOICE_VIEW_URL,DOMAIN, EVENT_NEW_INVOICE, EVENT_NEW_PAYMENT, EVENT_SESSION_EXPIRED, FULL_REFRESH,
                    KEEPALIVE_INTERVAL, PAY_URL)

_LOGGER = logging.getLogger(__name__)


def _d(v: str | None) -> date | None:
    return date.fromisoformat(v) if v else None


class PpcCoordinator(DataUpdateCoordinator[PpcData | None]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: PpcClient) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN, update_interval=KEEPALIVE_INTERVAL)
        self.client = client
        self.keeper = SessionKeeper(hass, DOMAIN, entry, CONF_COOKIES, "www.orange.ro", "My Orange")
        self.session_ok = False
        self.last_full: datetime | None = None
        self.expired_at: datetime | None = None
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}")
        self._history: dict[str, Any] | None = None
        self.session_dead = False
        self.last_read: datetime | None = None
        self._asked_for: str | None = None

    async def async_load_history(self) -> PpcData | None:
        """Last saved data, shown until the first portal read (and while the session is gone)."""
        await self.keeper.restore(self.client._session.cookie_jar, self.client.set_cookies)
        self._history = await self._store.async_load()
        h = self._history
        if h:
            self._asked_for = h.get("asked_for")
            if h.get("last_read"):
                self.last_read = dt_util.parse_datetime(h["last_read"])
        if not h or "invoices" not in h:
            return None
        return PpcData(
            payment_code=h.get("payment_code", ""), location=h.get("location", {}), balance=h.get("balance", 0.0),
            invoices=[Invoice(id=i["id"], number=i["number"], issued=_d(i["date"]), due=_d(i["due_date"]),
                              amount=i["amount"], amount_at_issue=i.get("amount_at_issue", i["amount"]),
                              remaining=i["remaining"]) for i in h["invoices"]],
            payments=[Payment(date=_d(p["date"]), amount=p["amount"], method=p["method"]) for p in h["payments"]],
            monthly=h.get("monthly", []), meter=h.get("meter"),
            due=_d(h.get("due")), next_bill=_d(h.get("next_bill")), resources=h.get("resources", []),
            readings=[Reading(start=_d(r["start"]), end=_d(r["end"]), old=r["index_old"], new=r["index_new"],
                              kwh=r["consumption"], kind=r.get("type", ""), meter=h.get("meter") or "")
                      for r in h.get("readings", [])],
        )

    @property
    def invoice_expected(self):
        d = self.data
        return next_invoice_expected([i.issued for i in d.invoices if i.issued]) if d else None

    @property
    def read_due(self) -> date:
        d = self.data
        today = dt_util.now().date()
        if d is None:
            return today
        last = dt_util.as_local(self.last_read).date() if self.last_read else None
        return next_read_due([i.issued for i in d.invoices if i.issued], [i.due for i in d.unpaid if i.due],
                             last, today)

    async def _async_update_data(self) -> PpcData | None:
        now = dt_util.utcnow()
        if self.session_dead:  # quiet: no Orange traffic until a new session arrives
            await self._maybe_ask_for_login()
            return self.data
        try:
            if self.last_full is None or self.data is None or now - self.last_full >= FULL_REFRESH:
                data = await self.client.fetch()
                self.last_full = self.last_read = now
                await self._merge_and_fire(data)
            else:
                data = self.data
                data.balance = await self.client.balance()  # keep-alive + live balance
        except PpcSessionExpired as err:
            await self.keeper.ended(str(err))
            _LOGGER.info("My Orange session ended (%s); showing saved data", err)
            self.session_ok, self.session_dead, self.expired_at = False, True, now
            self.update_interval = timedelta(hours=1)
            await self._maybe_ask_for_login()
            return self.data
        except PpcError as err:
            raise UpdateFailed(str(err)) from err
        await self.keeper.alive()
        await self.keeper.save(self.client._session.cookie_jar)
        self.session_ok, self.session_dead, self.expired_at = True, False, None
        return data

    # ---- invoice PDFs (signed links, served by http.py) ----------------------------------------
    def pdf_url(self, invoice) -> str | None:
        if invoice is None or not getattr(invoice, "id", None):
            return None
        if not hasattr(self, "_signed"):
            self._signed, self._pdf_cache = {}, {}
        key, now = str(invoice.id), dt_util.utcnow()
        cached = self._signed.get(key)
        if cached and now - cached[1] < timedelta(days=7):
            return cached[0]
        base = self.config_entry.options.get(CONF_BASE_URL)
        if not base:
            try:
                base = get_url(self.hass, prefer_external=True, allow_cloud=False)
            except NoURLAvailableError:
                base = ""
        url = base + async_sign_path(self.hass, INVOICE_VIEW_URL.format(entry_id=self.config_entry.entry_id,
                                                                         invoice_id=key),
                                     timedelta(days=30), use_content_user=True)
        self._signed[key] = (url, now)
        return url

    async def async_get_pdf(self, invoice_id: str) -> bytes:
        if not hasattr(self, "_signed"):
            self._signed, self._pdf_cache = {}, {}
        if invoice_id not in self._pdf_cache:
            if not self.data or not any(i.id == invoice_id for i in self.data.invoices):
                raise KeyError(invoice_id)
            self._pdf_cache[invoice_id] = await self.client.download_invoice(invoice_id)
        return self._pdf_cache[invoice_id]

    def fill_url(self) -> str:
        """Signed ABSOLUTE link to the phone fill page. (A relative /api/... link does not work in
        the Android app: it is routed inside the frontend instead of loading the page.)"""
        from homeassistant.helpers.network import NoURLAvailableError, get_url

        base = self.config_entry.options.get("link_base_url")
        if not base:
            try:
                base = get_url(self.hass, prefer_external=True, allow_cloud=False)
            except NoURLAvailableError:
                base = ""
        return signed_fill_url(self.hass, DOMAIN, self.config_entry.entry_id, base)

    async def _maybe_ask_for_login(self) -> None:
        due = self.read_due
        if dt_util.now().date() < due or self._asked_for == due.isoformat():
            return
        self._asked_for = due.isoformat()
        if self._history is not None:
            self._history["asked_for"] = self._asked_for
            await self._store.async_save(self._history)
        _LOGGER.warning("My Orange: a read is due (%s) - asking the user to log in", due)
        self.hass.bus.async_fire(EVENT_SESSION_EXPIRED, {"entry_id": self.config_entry.entry_id,
                                                         "read_due": due.isoformat(),
                                                         "fill_url": self.fill_url()})
        self.config_entry.async_start_reauth(self.hass)

    async def _merge_and_fire(self, data: PpcData) -> None:
        """The portal shows a limited window: keep older invoices/payments we saw before."""
        h = self._history if self._history is not None else (await self._store.async_load() or {})
        first_run = "invoices" not in h
        old_inv = {i["id"]: i for i in h.get("invoices", [])}
        old_pay = {f'{p["date"]}|{p["amount"]}|{p["method"]}' for p in h.get("payments", [])}
        if not first_run:
            for inv in data.invoices:
                if inv.id not in old_inv:
                    self.hass.bus.async_fire(EVENT_NEW_INVOICE, {"entry_id": self.config_entry.entry_id,
                                                                 **inv.as_dict(), "pay_url": PAY_URL,
                                                                 "pdf_url": self.pdf_url(inv)})
                elif (old_inv[inv.id].get("remaining") or 0) > 0.005 and not inv.unpaid:
                    # Orange lists no payments: an invoice whose balance went to 0 was paid
                    self.hass.bus.async_fire(EVENT_NEW_PAYMENT, {"entry_id": self.config_entry.entry_id,
                                                                 "number": inv.number, "amount": inv.amount,
                                                                 "date": dt_util.now().date().isoformat()})
            for pay in data.payments:
                if pay.key not in old_pay:
                    self.hass.bus.async_fire(EVENT_NEW_PAYMENT, {"entry_id": self.config_entry.entry_id,
                                                                 **pay.as_dict()})
        current = {i.id for i in data.invoices}
        for iid, i in old_inv.items():
            if iid not in current:
                data.invoices.append(Invoice(id=iid, number=i["number"], issued=_d(i["date"]), due=_d(i["due_date"]),
                                             amount=i["amount"], amount_at_issue=i.get("amount_at_issue", i["amount"]),
                                             remaining=0.0))
        cur_pay = {p.key for p in data.payments}
        for p in h.get("payments", []):
            if f'{p["date"]}|{p["amount"]}|{p["method"]}' not in cur_pay:
                data.payments.append(Payment(date=_d(p["date"]), amount=p["amount"], method=p["method"]))
        self._history = {
            "asked_for": self._asked_for,
            "last_read": self.last_read.isoformat() if self.last_read else None,
            "payment_code": data.payment_code, "location": data.location, "balance": data.balance,
            "invoices": [{"id": i.id, **i.as_dict()} for i in data.invoices],
            "monthly": data.monthly, "meter": data.meter,
            "due": data.due.isoformat() if data.due else None,
            "next_bill": data.next_bill.isoformat() if data.next_bill else None,
            "resources": data.resources,
            "readings": [r.as_dict() for r in data.readings],
            "payments": [p.as_dict() for p in data.payments],
        }
        await self._store.async_save(self._history)
