# Orange Romania (My Orange) for Home Assistant

Amount to pay, due date, invoices (with PDFs), paid this year, next bill date and mobile data left from
**My Orange** (Orange Romania), with one-tap links to pay. Read-only: it never pays.

Not affiliated with Orange Romania. It reads the same JSON the My Orange web app reads, with a session
**you** opened.

## Signing in: you log in, Home Assistant does the rest

My Orange's login needs Google reCAPTCHA Enterprise, client-side encrypted credentials and an SMS/e-mail code, so this integration **never logs in by itself
and never tries to get past the check**. Instead it reuses a session that **you** open:

**Recommended — the Home Assistant browser (works from your phone, nothing to install on it)**

1. Add the add-on repository **https://github.com/alexbelgium/hassio-addons** to Settings →
   Add-ons → Add-on store → ⋮ → Repositories, and install the **chromium** add-on. It runs a
   normal desktop Chromium inside Home Assistant, opened from the sidebar (Ingress).
   Turn its published ports (3000/3001) off in the add-on's Network settings: through
   Ingress it is protected by your Home Assistant login, on those ports it is not.
2. Copy the **HA Session Bridge** extension (`ha-session-bridge-extension` in this project) to
   `/share/ha-session-bridge`, put your bridge addresses in its `config.js` (`PRESET`, see that
   README; use `http://172.30.32.1:8123/api/webhook/<id>` — the add-on cannot resolve
   `homeassistant`), add `http://172.30.32.1:8123/*` to its `host_permissions`, and set the
   add-on option `env_vars`: `CHROME_CLI = --load-extension=/share/ha-session-bridge
   --disable-features=DisableLoadExtensionCommandLineSwitch`. Restart the add-on.
3. When a read is due, the integration fires `orange_ro_session_expired`; the extension sees
   that the integration needs a session and opens the portal's login page in that browser by
   itself. You open **chromium** from the sidebar (or the notification), log in, done: the
   extension hands the session over and closes the tab. On a phone use the fill page below.

**From a phone** (the Home Assistant browser is a picture streamed by Selkies, so the phone's
keyboard, password manager and clipboard don't reach it):

- **Fill page (recommended).** The login notification's **Completează login** button (and the
  event's `fill_url`) opens a small Home Assistant page with two native fields, so your phone's
  password manager autofill or a normal paste works there. **Send** hands the two values to the
  extension (kept only in Home Assistant's memory, 2 minutes, handed out once, never written to
  disk); the extension fills the portal's login form in the Home Assistant browser and opens it if
  needed. It never submits: you open the browser and tap the portal's login button yourself.
  The page is reachable only through that signed link (valid 2 h) (an absolute link: the Android app opens it in the phone's
  browser, where the password manager works; a relative /api link does not load in the app).
  Its "Open the Home Assistant browser" link defaults to `/app/db21ed7f_chromium` (the
  alexbelgium add-on's usual sidebar path); change it under Configure → *Home Assistant browser page*.
- **Paste button.** On the portal login pages the extension shows **📋 Paste**: tap a field, tap
  Paste, and the Home Assistant browser's clipboard is inserted. Note that only text copied *inside*
  Home Assistant (or put in Selkies' side panel → Clipboard) is there - other phone apps don't share
  their clipboard with it, which is why the fill page exists.
- The Home Assistant browser does not save the password (it is filled, not typed, and it is a
  separate Chromium without your Google passwords); your phone's password manager does that job.

**Reconnect now:** action `orange_ro.request_login` asks for a fresh session immediately (sends the
notification with the fill link and makes the extension open the login page).

**Alternatives:** the same extension in your desktop Chrome/Edge/Firefox (Options page instead
of `config.js`), or paste the whole `Cookie` request header into Configure → Reconfigure.

**When does it ask?** Never just because a session ended. Data is cached; while a session works
it is kept alive and read every 3 h; once it ends Home Assistant goes quiet and only asks when a
read is actually useful: the day after the next invoice usually arrives (median of your past
issue days) or the day after the due date of an unpaid invoice.

My Orange logs an idle page out after 10 minutes; the extension closes the tab right after the hand-over.


The fill page also has a **Verification code** box: after the login, type the SMS/e-mail code there and
the extension fills Orange's code field (it never submits anything).

## Entities
Amount to pay, Next due date, Latest invoice (`pdf_url`, `invoices` history), Paid this year
(`invoiced_this_year`), Next invoice, Data remaining (GB, `valid_until`, all `resources`), Customer
number (diagnostic); binary sensors Payment due, Payment overdue, My Orange session (`next_read_due`).
Events: `orange_ro_new_invoice` (with `pdf_url`, `pay_url`), `orange_ro_invoice_paid`,
`orange_ro_session_expired`. Action `orange_ro.request_login` = "reconnect now".

## Data sources (My Orange web API, read-only)
`/myaccount/api/v4/userData`, `profiles`, `profile/<id>/invoiceInfo`, `profiles/<id>/transactions`,
`<msisdn>/cronos`, `invoice/download/signed/<invoice>?ocn=<customer number>`.

## Credits
Structure shared with this author's `ha-ppc-energy` (itself based on McG04/myppc-mcg-home-assistant, MIT).
The idea of reading the My Orange API comes from emanuelbesliu/homeassistant-orange, whose password
login no longer works with Orange's reCAPTCHA Enterprise + 2FA login.

## Dashboard
Ready-made cards (an agenda of due dates and one utility card per provider) are in
[mbaciu/ha-bills-cards](https://github.com/mbaciu/ha-bills-cards).
