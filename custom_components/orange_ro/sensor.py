"""Orange Romania sensors."""
from __future__ import annotations

from datetime import date

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import EntityCategory, UnitOfInformation

from .const import CURRENCY, PAY_URL
from .entity import PpcEntity


async def async_setup_entry(hass, entry, async_add_entities):
    c = entry.runtime_data
    if c is None:
        return
    async_add_entities([AmountDue(c), NextDue(c), LatestInvoice(c), PaidThisYear(c), NextInvoice(c),
                        DataRemaining(c), Account(c)])


class _Money(PpcEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = CURRENCY


class AmountDue(_Money):
    _attr_icon = "mdi:cash-clock"
    _attr_state_class = SensorStateClass.TOTAL

    def __init__(self, c):
        super().__init__(c, "amount_due")

    @property
    def native_value(self):
        return self.data.amount_due if self.data else None

    @property
    def extra_state_attributes(self):
        d = self.data
        if not d:
            return {}
        nd = d.next_due
        return {**self._base(), "due_date": nd.isoformat() if nd else None,
                "overdue": bool(nd and nd < date.today()),
                "unpaid_invoices": [{**i.as_dict(), "pdf_url": self.coordinator.pdf_url(i)} for i in d.unpaid]}


class NextDue(PpcEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.DATE
    _attr_icon = "mdi:calendar-alert"

    def __init__(self, c):
        super().__init__(c, "next_due_date")

    @property
    def native_value(self):
        return self.data.next_due if self.data else None

    @property
    def extra_state_attributes(self):
        nd = self.data.next_due if self.data else None
        return {**self._base(), "days_left": (nd - date.today()).days if nd else None}


class LatestInvoice(_Money):
    _attr_icon = "mdi:file-document-outline"

    def __init__(self, c):
        super().__init__(c, "latest_invoice")

    @property
    def native_value(self):
        inv = self.data.latest if self.data else None
        return inv.amount if inv else None

    @property
    def extra_state_attributes(self):
        d = self.data
        if not d:
            return {}
        inv = d.latest
        return {**self._base(), **(inv.as_dict() if inv else {}), "pdf_url": self.coordinator.pdf_url(inv),
                "invoices": [{**i.as_dict(), "pdf_url": self.coordinator.pdf_url(i)} for i in d.sorted_invoices[:24]]}


class PaidThisYear(_Money):
    _attr_icon = "mdi:cash-multiple"
    _attr_state_class = SensorStateClass.TOTAL

    def __init__(self, c):
        super().__init__(c, "paid_this_year")

    @property
    def native_value(self):
        return self.data.paid_in_year(date.today().year) if self.data else None

    @property
    def extra_state_attributes(self):
        d, y = self.data, date.today().year
        return {"year": y, "invoiced_this_year": d.invoiced_in_year(y), "paid_last_year": d.paid_in_year(y - 1)} if d else {}


class NextInvoice(PpcEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.DATE
    _attr_icon = "mdi:calendar-clock"

    def __init__(self, c):
        super().__init__(c, "next_invoice")

    @property
    def native_value(self):
        return self.data.next_bill if self.data else None


class DataRemaining(PpcEntity, SensorEntity):
    """Mobile data left this period (∞ shows as unknown with unlimited=true)."""

    _attr_icon = "mdi:signal-cellular-3"
    _attr_device_class = SensorDeviceClass.DATA_SIZE
    _attr_native_unit_of_measurement = UnitOfInformation.GIGABYTES
    _attr_suggested_display_precision = 2

    def __init__(self, c):
        super().__init__(c, "data_remaining")

    def _pick(self):
        res = (self.data.resources if self.data else []) or []
        gb = [r for r in res if str(r.get("unit") or "").upper() in ("GB", "MB")]
        def val(r):
            try:
                v = float(r.get("remaining"))
            except (TypeError, ValueError):
                return None
            return v / 1024 if str(r.get("unit")).upper() == "MB" else v
        finite = [r for r in gb if (val(r) or -1) >= 0]
        return (max(finite, key=lambda r: float(r.get("total") or 0)) if finite else None), val

    @property
    def native_value(self):
        r, val = self._pick()
        return round(val(r), 2) if r else None

    @property
    def extra_state_attributes(self):
        d = self.data
        if not d:
            return {}
        r, _ = self._pick()
        return {"resource": r.get("name") if r else None, "total": r.get("total") if r else None,
                "valid_until": d.resources_valid_until.isoformat() if d.resources_valid_until else None,
                "resources": d.resources}

    _unrecorded_attributes = frozenset({"resources"})


class Account(PpcEntity, SensorEntity):
    _attr_icon = "mdi:card-account-details-outline"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, c):
        super().__init__(c, "account")

    @property
    def native_value(self):
        return self.data.payment_code if self.data else None

    @property
    def extra_state_attributes(self):
        return dict(self.data.location) if self.data else {}
