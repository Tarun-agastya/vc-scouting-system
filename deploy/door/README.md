# HubDrive's door — how colleagues reach it

HubDrive runs on one Mac mini and only ever answers that Mac
(`127.0.0.1:8000`). The door is two small programs on the same Mac that let
colleagues in, and nothing else:

```
 colleague's browser (office network or VPN)
        │  https://<hubdrive name>
        ▼
 Caddy  :443  ── the only thing on this Mac that answers the network
        │  "who is this?"
        ├──────────▶ oauth2-proxy 127.0.0.1:4180 ──▶ Microsoft sign-in (Entra ID)
        │  signed in: passes on their email + the door's marker
        ▼
 HubDrive 127.0.0.1:8000 · Postgres · Qdrant · local AI   (this Mac only)
```

- **Not open to the internet.** IT's firewall lets only the office network and
  VPN users reach the Mac, on port 443.
- **Only invited colleagues.** IT's app registration admits the group
  "HubDrive users" and nobody else.
- **Data stays on the Mac.** Colleagues see pages in their browser; the
  database, the AI and the files never leave it.
- **Who did what.** HubDrive records every change with the signed-in email
  (Activity page). Anyone may delete, with a reason; it goes to the Trash for
  30 days and anyone can restore it. Only an admin removes things for good
  (`api/identity.py`, `processing/trash.py`).

## What IT provides

| What | Used in |
|---|---|
| The Mac on the office network (or a VPN-only segment), fixed address | — |
| A name, e.g. `hubdrive.<company domain>` | `door.local.env`, `oauth2-proxy.local.cfg`, HubDrive `.env` |
| Firewall: office network + VPN → Mac, TCP 443 only | — |
| An HTTPS certificate + key for that name that company browsers trust | `door.local.env` |
| Entra ID app registration: tenant ID, client ID, client secret. Redirect URI `https://<name>/oauth2/callback`. "Assignment required" on, group "HubDrive users" assigned. The `email` optional claim in the ID token. | `oauth2-proxy.local.cfg`, `door.local.env` |

## Switching it on (owner, once IT's values are in)

`./preflight.sh` lists what is ready and what is still missing; it changes
nothing. Done on 24 Nov 2026: steps 1 and 2 (programs installed, local files
created with a fresh cookie secret), and a full rehearsal on this Mac with a
test certificate and a stand-in for Microsoft — every check below passed.

1. Install the two programs: `brew install caddy oauth2_proxy`.
2. Fill in the local copies, which git ignores because they hold secrets:
   ```
   cp door.env.example door.local.env
   cp oauth2-proxy.cfg.example oauth2-proxy.local.cfg
   ```
3. Tell HubDrive the name and the door's secret. Make the secret once
   (`python3 -c "import secrets;print(secrets.token_urlsafe(32))"`), put it in
   `door.local.env` as `DOOR_SECRET=…`, and add these to the repo's `.env`:
   ```
   DOOR_HOSTNAMES=hubdrive.<company domain>
   DOOR_SECRET=<the same value>
   ```
   Who may come in is HubDrive's People page (admins add colleagues there);
   a Microsoft sign-in for an email that is not on it is refused.
   Then restart it: `launchctl kickstart -k gui/$(id -u)/com.vcscouting.api`.
4. Check the Caddy config: `set -a; source door.local.env; caddy validate --config Caddyfile`.
5. Start the door:
   ```
   cp com.vcscouting.door.plist com.vcscouting.door-auth.plist ~/Library/LaunchAgents/
   launchctl load ~/Library/LaunchAgents/com.vcscouting.door-auth.plist
   launchctl load ~/Library/LaunchAgents/com.vcscouting.door.plist
   ```
   macOS will ask whether `caddy` may accept incoming connections: allow it.

## Checks before the first colleague

From **another computer** on the office network or VPN:

- **Sign-in and identity.** `https://<name>/whoami` asks you to sign in with
  Microsoft, then shows your email with `"via": "door"`. A colleague's shows
  `"role": "member"`. Someone signed in to Microsoft but not on HubDrive's
  People list gets "Sign in to HubDrive first".
- **Forged headers are thrown away.**
  `curl -sk https://<name>/whoami -H "X-HubDrive-Door: 1" -H "X-Auth-Request-Email: boss@x.de"`
  must send you to the sign-in, not answer as boss@x.de.
- **HubDrive itself is not reachable.** `curl -m 5 http://<mac address>:8000/health`
  must fail. So must ports 5432 (Postgres), 6333 (Qdrant) and 11434 (AI).
- **Deletes need a reason and land in the Trash.** As a colleague, delete a
  test record: it asks why, then shows under Trash with your email; "Delete
  forever" and "Empty Trash" are not offered, and the API refuses them.

On the Mac itself, too, everyone signs in (since Dec 2026): email and
password (plus a phone code, if `signin_phone_code` is on) at
`http://127.0.0.1:8000/dashboard/`.

## Switching it off

```
launchctl unload ~/Library/LaunchAgents/com.vcscouting.door.plist
launchctl unload ~/Library/LaunchAgents/com.vcscouting.door-auth.plist
```

Colleagues are out at once; HubDrive keeps running on the Mac.

## Safety built into HubDrive, not the door

These hold even if the door is set up wrong (`api/identity.py`,
`tests/test_team_access.py`):

- **Everyone signs in.** Coming from the Mac decides nothing: without a
  HubDrive sign-in or the door's secret, a request gets nothing.
- **The door must prove itself.** Its marker must carry `DOOR_SECRET`; a
  forged marker counts as no marker. The email it passes on must be on the
  People list, or the request is refused.
- **No other host names.** HubDrive answers only `127.0.0.1`, `localhost`
  and `DOOR_HOSTNAMES`.
- **No changes from other websites.** A change sent from another website open
  in the same browser is refused.
- **No search words in the logs.** HubDrive's logs, and the door's, never keep
  what someone searched for (`processing/log_privacy.py`).
