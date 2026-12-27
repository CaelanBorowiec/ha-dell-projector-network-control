# Dell 7609WU Network Protocol

> This protocol is shared across many Dell projector models; the 7609WU was the
> reference device used for reverse engineering.

Reverse-engineered reference for the network control interface of the Dell
7609WU projector (web management "Version: 1.2", firmware `M0R001`). Dell never
published documentation for this API; everything below was captured from a live
unit and from the firmware's own HTML/JS.

The projector runs a minimal HTTP/1.0 server on port 80. There is no JSON API:
state is read by scraping two fixed-format HTML pages, and commands are issued
by replaying the HTML form posts the built-in web UI makes. The 7609WU also
answers [SNMP](#snmp), which is faster but covers fewer settings.

- [Session handling](#session-handling)
- [Authentication](#authentication)
- [Reading state](#reading-state)
- [Sending commands](#sending-commands)
- [SNMP](#snmp)
- [Value enums](#value-enums)
- [RS232 cross-reference](#rs232-cross-reference)

---

## Session handling

Every request must carry the `ATOP` session cookie or the server responds with
the frameset page instead of real content.

1. `GET /` → responds `200` with the frameset and a `Set-Cookie: ATOP=...; path=/`
   header (observed value `Ros.d`).
2. Send `Cookie: ATOP=<value>` on all subsequent requests.

Notes:

- The response page `<title>` is `DELL 7609WU Web Management` — useful as a
  device-identification probe.
- Sessions expire; when a request that previously worked starts returning the
  frameset (or login page), re-fetch `/` (and re-login if needed) and retry.
- aiohttp users: the default `CookieJar` refuses cookies from bare-IP hosts, so
  track the cookie manually (or use `unsafe=True`).

## Authentication

Optional. The projector has a single firmware-fixed account, `administrator`
(the login form's user dropdown contains exactly one option). A password (max 4
characters, set via the Password Setting page) may be enabled or disabled.
`/home.htm` reports `Admin Password: Set` / `Not Set!`.

When enabled, page requests return the login page (a form posting to
`/tgi/login.tgi`) until the session cookie is authenticated:

1. `GET /login.htm` → contains a one-time nonce:
   `<input TYPE="hidden" NAME="Challenge" VALUE="...">`
2. Compute (from the firmware's own `login.js` + `md5.js`):

   ```text
   Response = md5_hex("admin" + password + challenge)
   ```

   The literal string `admin` is prepended — not the username, not
   `administrator`.
3. `POST /tgi/login.tgi` (form-urlencoded, with cookie):

   ```text
   user=0&Username=1&Password=&Challenge=&Response=<md5hex>&Submitbtn=Login
   ```

   `Password` and `Challenge` are submitted *empty* (the browser JS blanks them
   before submit). Success authenticates the `ATOP` cookie; failure returns the
   login page again.

## Reading state

### `GET /home.htm`

Device identity and summary, in label/value table rows
(`<strong>Label:</strong>` followed by the value cell):

| Field | Example | Notes |
|---|---|---|
| Group Name | `7609WU` | |
| Projector Name | `D24005` | |
| Location | | free text, may be empty |
| Contact | | free text, may be empty |
| Status | `Lamp ON` | same text as `PJSTATE2` |
| Lamp Hours | `923 hr` | |
| Firmware Version | `M0R001` | |
| IP Address | `192.168.1.100` | example value |
| MAC Address | `00:1E:C9:BA:5D:C5` | stable unique ID |
| Admin Password | `Not Set!` / `Set` | whether login is required |

### `GET /status.htm`

The "Projector Status and Control" form (`form1`, posts to `/tgi/status.tgi`).
Current state is embedded as form field values:

| Field | Type | Meaning | Values |
|---|---|---|---|
| `PJSTATE` | hidden | power state code | observed `1` while lamp on |
| `PJSTATE2` | text | power state string | `Lamp ON `, `Standby`, `Warm up`, `Cooling`, `Power Saving` |
| `DSP_SOURCE` | hidden | active source | `113`–`120` (see enums); `121` observed when no live source |
| `ERRORSTA` | hidden | error / status text | `0`/`0x55` = good (per page JS). Also observed: `Standby `, `Power Saving`, and a free-text network error. Not a reliable integer. |
| `ERRORSTA2` | text | error state string | empty when OK |
| `FREEZE0` | hidden | freeze state | observed empty |
| `HIDE0` | hidden | blank screen state | `85` = hidden, `170` = visible |
| `LAMPHR` | text | lamp hours | `923 hr.` |
| `PwSave` | select | power-saving timeout | `0` off, `5`,`15`,`30`,`45`,`60`,`120` minutes (`99` = placeholder) |
| `ecoMode` | radio | lamp power | `27` = ECO, `28` = Full Power |
| `PrjMode` | select | projection mode | `0`–`3` (see enums; `99` = placeholder) |
| `PrjSRC` | select | source *to switch to* | `0` placeholder; `113`–`120` |
| `VideoMode` | select | picture preset | `0`–`4` (see enums; `99` = placeholder) |
| `hide` | radio | blank screen control | `85` on, `170` off |
| `Aspect` | radio | aspect ratio | `1` 1:1, `2` 4:3, `3` 16:9 |
| `Bright` | text | brightness | `0`–`100` |
| `Contrast` | text | contrast | `0`–`100` |
| `Volume` | text | volume | `0`–`20` |

## Sending commands

`POST /tgi/status.tgi` with `Content-Type: application/x-www-form-urlencoded`
and the `ATOP` cookie.

**Important:** send the full browser serialization of `form1` (every successful
control, plus the clicked submit button, in document order). On the reference
7609WU only the clicked button's field is applied; other fields in that post
are ignored, so a slightly stale copy of the form does not write those
settings back. A partial post is not safe: `Volume=20&btnVol=Submit` did change
the volume, and it also changed brightness, contrast, and the video mode.

Power commands are the exception that accepts a one-field body. From standby,
`PowerOn=Power+ON+` alone turns the lamp on. Power off was reliable only as a
full-form `PowerOff` post. See [Live checks](#live-checks-7609wu-firmware-m0r001).

Submit buttons and their exact values (trailing spaces are significant — the
firmware string-matches them):

| Button name | Value | Paired value field |
|---|---|---|
| `PowerOn` | `Power ON ` | — |
| `PowerOff` | `Power OFF ` | — |
| `btnPwSave` | `Submit ` | `PwSave` |
| `btnECOMode` | `Submit ` | `ecoMode` |
| `btnPrjMode` | `Submit ` | `PrjMode` |
| `btnSource` | `Submit ` | `PrjSRC` |
| `btnVideo` | `Submit ` | `VideoMode` |
| `btnHide` | `Submit ` | `hide` |
| `btnAspect` | `Submit ` | `Aspect` |
| `btnBright` | `Submit ` | `Bright` |
| `btnContrast` | `Submit ` | `Contrast` |
| `btnVol` | `Submit` (no trailing space) | `Volume` |
| `btnAutoAdj` | `Auto Adjust ` | — |
| `btnReset` | `Factory Reset ` | — (avoid!) |

Captured browser payloads (power off, then power on):

```text
PJSTATE=1&DSP_SOURCE=121&ERRORSTA=&FREEZE0=&HIDE0=170&PJSTATE2=Lamp+ON+&PowerOff=Power+OFF+&PwSave=0&LAMPHR=923+hr.&ERRORSTA2=&ecoMode=27&PrjMode=1&PrjSRC=0&VideoMode=1&hide=170&Aspect=3&Bright=50&Contrast=50&Volume=12

PJSTATE=1&DSP_SOURCE=121&ERRORSTA=&FREEZE0=&HIDE0=170&PJSTATE2=Lamp+ON+&PowerOn=Power+ON+&PwSave=0&LAMPHR=923+hr.&ERRORSTA2=&ecoMode=27&PrjMode=1&PrjSRC=0&VideoMode=1&hide=170&Aspect=3&Bright=50&Contrast=50&Volume=12
```

Note the button is inserted at its DOM position (after `PJSTATE2`); other
buttons appear at their own positions in the form order. Spaces are encoded as
`+` (standard `application/x-www-form-urlencoded`).

Working `curl` example (set volume to 12):

```bash
curl -s -c jar.txt http://PROJECTOR/ > /dev/null   # get ATOP cookie
curl -s -b jar.txt http://PROJECTOR/tgi/status.tgi \
  --data 'PJSTATE=1&DSP_SOURCE=121&ERRORSTA=&FREEZE0=&HIDE0=170&PJSTATE2=Lamp+ON+&PwSave=0&LAMPHR=923+hr.&ERRORSTA2=&ecoMode=27&PrjMode=1&PrjSRC=0&VideoMode=1&hide=170&Aspect=3&Bright=50&Contrast=50&Volume=12&btnVol=Submit'
```

### Other TGI endpoints

| Endpoint | Form | Purpose |
|---|---|---|
| `/tgi/home.tgi` | `home.htm` | OSD language (`D1` 1–15 + `btnLanguage=Submit`) |
| `/tgi/login.tgi` | `login.htm` | session login (see [Authentication](#authentication)) |
| `/tgi/password.tgi` | `password.htm` | enable/disable admin password (`stateadm` 1/0 + `btn_secuadm`), set password (`new_admin`+`verify_admin`+`Submit_admin`), SNMP write community (`snmp_pwdtable`+`Submit_SNMP`) |
| `/tgi/network.tgi` | `network.htm` | network settings |
| `/tgi/email.tgi` | `email.htm` | e-mail alert settings |

Captured browser payloads for `/tgi/password.tgi`:

```text
# Enable admin password + set SNMP write community (one POST)
stateadm=1&new_admin=SECRET&verify_admin=SECRET&Submit_admin=Submit&snmp_pwdtable=private

# Disable admin password
stateadm=0&btn_secuadm=Submit
```

Note: enable uses `Submit_admin`; disable uses `btn_secuadm` — different submit
buttons. When enabling, the browser includes `snmp_pwdtable` in the same POST as
`Submit_admin` (no separate `Submit_SNMP` in that capture).

## Live checks (7609WU, firmware M0R001)

Checked against a standby unit, then one lamp cycle, in December 2026.
`tools/probe.py` saved the pages under `tests/fixtures/`.

| Check | Result |
|---|---|
| Standby `/home.htm` | about 1.7s. Status text and lamp hours are here. |
| Standby `/status.htm` | about 5.6s. No radio is `CHECKED`, no option is `SELECTED`. Brightness, contrast, and volume are `0`. A browser therefore omits `ecoMode`, `hide`, and `Aspect`, and submits the first option of each select (`PwSave=99`, `PrjMode=99`, `PrjSRC=0`, `VideoMode=99`). |
| Lamp-on `/status.htm` | about 2s. Radios are checked and the real brightness, contrast, and volume are present. |
| `PowerOn=Power+ON+` from standby | Accepted. Response is a 1606-byte "Please wait..." page (20s script). `/home.htm` reported `Lamp ON` about 5s after the post. No `Warm up` sample was caught. |
| Full-form `PowerOff` while `Lamp ON` | Accepted. Same "Please wait..." page. `Cooling` within about 2s, then `Standby` after about 2 to 3.5 minutes. `/status.htm` keeps answering during cooling (about 1.6s) and still says `Cooling`. |
| `PowerOff` while the firmware is busy | 1095-byte "System busy, please try again later." The lamp does not change. Retry after the current transition finishes. |
| Full `btnVol` post with brightness raised by 5 and volume unchanged | Response is a fresh status page. Brightness stayed put. Volume and the other picture settings stayed put. |
| `Volume=<n>&btnVol=Submit` only | Volume changed to `<n>`. Brightness, contrast, and video mode also changed (video mode landed on Custom). Do not send partial bodies. |
| `Power Saving` | Separate from standby. Picture fields are real (radios checked). `PwSave` itself can be unselected. A later status post moved the unit to `Lamp ON`. |
| Sessions | `GET /` issues a new `ATOP` cookie without invalidating older ones. A cookie was still accepted after 10 minutes. Occasionally the cookie is only visible to the client after the body is read; retry `GET /` once. |
| Other ports | 23, 4352 (PJLink), 3629, and 10000 were closed. SNMP answers on UDP 161, see [SNMP](#snmp). |

`/home.htm` can go on saying `Cooling` for minutes after the lamp is in standby. It changes to `Standby` once `/status.htm` is read.

Polling implication: read `/status.htm` while the lamp is on, in power saving, or cooling, and the cheaper `/home.htm` otherwise. During cooling, poll about every 10s. An optimistic "warming" / "cooling" label only has to cover the few seconds before the firmware's own text updates, not the whole two-minute cool-down.

## SNMP

The 7609WU has an SNMP agent on UDP 161 that accepts v1 and v2c. The read
community is `public` and the write community is `private`. The write community
can be changed on the Password Setting page. The web admin password does not
protect SNMP. A write with the wrong community gets no reply, not an error.

`sysObjectID` is `1.3.6.1.4.1.674.10901.200.1`. The integration uses SNMP only
when it sees that value, because other models may number their inputs
differently.

The objects below are under `1.3.6.1.4.1.2699.2.4.1`. Each mapping was checked
by writing over SNMP and reading `/status.htm`.

| Setting | Object | SNMP value | Web value |
|---|---|---|---|
| Power state (read) | `.4.2.0` | `7` off, `8` low power, `9` cooling, `11` on | `PJSTATE2` |
| Power command (write) | `.4.3.0` | `7` off, `11` on | `PowerOff`, `PowerOn` |
| Source | `.6.1.1.3.1` | `1`-`8`; `0` when there is no signal | `113`-`120` |
| Brightness | `.6.1.1.4.1` | `0`-`100` | same |
| Contrast | `.6.1.1.6.1` | `0`-`100` | same |
| Blank screen | `.6.2.0` | `1` on, `2` off | `85`, `170` |
| Aspect | `.6.3.0` | `3` 1:1, `7` 4:3, `5` 16:9 | `1`, `2`, `3` |
| Lamp power | `.7.1.1.4.1` | `5` ECO, `4` full | `27`, `28` |
| Lamp hours (read) | `.7.1.1.5.1` | hours | `LAMPHR` |
| Volume | `.16.2.0` | `0`-`1000` in steps of 50 | `0`-`20` |

Dell's 4320 documentation lists power state `10` as warming up. It has not been
seen on the 7609WU. No objects were found for video mode, projection mode, the
power-saving timeout, or auto adjust.

Do not write `.7.1.1.7.1`, `.8.1.1.6.1`, `.10.1.1.6.1`, or `.11.1.1.5.1`. They
are the lamp, fan, and temperature reset objects.

Behavior to allow for:

- After power on, the web page says `Lamp ON` while SNMP still reads `7`, then
  `8`. It reached `11` about 13s later.
- With the lamp off, each object takes about 1.3s and most hold placeholders:
  brightness and contrast read `50`, volume and lamp hours read `0`. Only the
  power state is useful then.
- A request for many objects in standby keeps the agent busy, and the web server
  did not answer until it finished.
- Switching from DisplayPort back to HDMI-A usually took about 3.5s to show in
  the source object.
- A setting written just after a source change can be lost. Twice, brightness
  read back over SNMP as the new value while the web page kept the old one. The
  client now waits until 5s after a source change. That wait has not been
  tested on a projector.

| Request, lamp on | Median |
|---|---|
| Read one object | 0.30s |
| Read five objects | 1.0s |
| Write one object | 0.52s |

`tools/smoke_test.py --roundtrip` changes each setting 20 times and checks the
web page. In the last run 139 of 140 changes were there; the other was the lost
brightness change described above. Times include reading the value back:

| Command | Median |
|---|---|
| ECO mode | 0.73s |
| Aspect | 0.75s |
| Contrast | 0.84s |
| Volume | 0.89s |
| Brightness | 0.95s |
| Blank screen | 1.07s |
| Source | 1.1s to DisplayPort without a signal, 3.5s to HDMI-A |

The web server sometimes never answers a request, with or without SNMP traffic
from the same client. The next request usually works, so the client gives up on a
page after 10s and asks once more. Posts are never repeated this way.

## Value enums

Source (`PrjSRC` write, `DSP_SOURCE` read):

| Code | Source |
|---|---|
| 113 | VGA-A |
| 114 | VGA-B |
| 115 | S-Video |
| 116 | Composite Video |
| 117 | Component |
| 118 | DisplayPort |
| 119 | HDMI-A |
| 120 | HDMI-B |
| 121 | (observed: no active source) |

Video mode (`VideoMode`): `0` Presentation, `1` Bright, `2` Movie, `3` sRGB,
`4` Custom.

Projection mode (`PrjMode`): `0` Front-Desktop, `1` Front-Ceiling,
`2` Rear-Desktop, `3` Rear-Ceiling.

Aspect (`Aspect`): `1` 1:1, `2` 4:3, `3` 16:9 (the RS232 doc calls this
"Wide (16:10)" — the panel is WUXGA).

## RS232 cross-reference

The RS232 protocol document (`Dell 7609WU RS232 Protocol`, Rev. A00, 2008) uses
different code spaces but the same concepts; useful for interpreting values:

- System status (RS232 command `0xff`): `0x01` Standby, `0x02` Warm up,
  `0x03` Power On, `0x04` Cooling, `0x05` Power Saving — matching the
  `PJSTATE2` strings above.
- Current source (RS232 `0x26`): `0x01` VGA-A … `0x08` HDMI-B — same order as
  the HTTP codes `113`–`120` (offset by 112).
- Lamp hour (RS232 `0x2f`), firmware version (RS232 `0x30`) mirror the
  `home.htm` fields.

RS232 serial settings, for reference: 19200 bps, 8N1, no flow control.
