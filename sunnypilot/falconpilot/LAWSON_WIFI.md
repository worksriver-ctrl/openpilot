# LAWSON Free Wi-Fi auto-connect (FalconPilot)

Owner's purpose (2026-12-27): Lawson is rolling out reservation-only
"RV Park" overnight parking nationwide. Parked there overnight, the
device joins LAWSON_Free_Wi-Fi by itself so updates can be shown/done
on the device display and Tailscale remote work can reach it.
Home SSH = Buddy, Tailscale operation = Sapo.

## What the code does

`lawson_wifi.py`, registered `only_offroad` in process_config.

- NM profile `falcon-lawson`: open SSID `LAWSON_Free_Wi-Fi`,
  `autoconnect=no` (only this daemon connects, parked only),
  priority -10, metered, permanent MAC (registration is MAC-tied).
- Never connects while another Wi-Fi is active (home/tethering win).
- Disconnects on SIGTERM (going onroad).
- Captive portal: submits the consent form only if the portal host
  is in `/data/lawson_wifi/portal_hosts.txt` (captured at field
  verification). No allowlist = submits nothing. BSSID allowlisting
  is not used: every store AP differs, it cannot work nationwide.
- Never sends an email address. If the portal asks for one (first
  registration), it aborts. First registration is manual: owner
  registers the device MAC once with a cloned-MAC PC/Android at a
  real store, device Wi-Fi off, owner agrees to the terms.
- Portal passes capped at 5/day (Lawson: 60 min x 5/day), counted in
  `/data/lawson_wifi/state.json`.

## Enable (after field verification)

Smartphone app: 接続 tab, "ローソンWi-Fi" toggle (default OFF).
It syncs as `lawsonWifi` -> param `FalconLawsonWifiEnabled`; the
daemon re-checks every poll, so toggling takes effect without a
restart and turning it off disconnects Lawson.  The file switch
also works:

```
mkdir -p /data/lawson_wifi
echo <portal-host-from-field-capture> > /data/lawson_wifi/portal_hosts.txt
touch /data/lawson_wifi/enabled
```

## Field verification still required (DESK-PASS only until then)

1. Parking-area signal strength at a real store (officially the
   signal is aimed indoors; parking may only get reflections).
2. Device Wi-Fi MAC is fixed across reboots.
3. Portal form shape (JS/Cookie requirements, real portal host).
4. Second store: registered MAC is treated as returning, not first
   time. If every store is first-time, the nationwide premise fails.
5. Overnight: 60-min session expiry/reconnect, device power offroad,
   update download fits in a session.
