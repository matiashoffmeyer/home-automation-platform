# Folketinget for people outside the house

User-spec 2026-11-26: the user's mother's partner gets the same Folketing
questions as the user (`packages/folketing.yaml`). He is never on the tailnet or
the home wifi and his phone is unknown, so he gets:

- **a personal link** (`https://<node>/t/<token>/`). The user sends it to him.
  Opening it shows the questions, his answers and a results tab (parties and
  politicians he agrees with most). It is a web app (PWA): on Android it works in
  Chrome straight away; on iPhone it is added to the home screen from Safari
  (iOS 16.4+), which the page explains.
- **Web Push notifications**, one per proposal. A tap opens the proposal on
  ft.dk; he answers on the page ("✍️ Svar" on Android goes straight there). The
  notification stays until he has answered: Android puts it back when it is
  swiped away, and Home Assistant re-sends the open ones once a day.

## Who decides what

Home Assistant owns every Folketing decision (`scripts/folketing.py ude`, run at
the end of each hourly scan and on this add-on's webhook):

- what to ask: the same queue as the user's (`koe`), with his own answered and
  pushed lists;
- when to push: at most `input_number.folketing_pr_dag` new questions a day and
  never more open at once, 08-21 Danish time, only with a signed-up device; a
  reminder when questions have been open for 24 h;
- his figures: `status_doc` on his answers.

HA sends the finished page data to `/int/sync` and fetches the answers from
`/int/status`. His answers are stored in
`ai_feedback/folketing_<person>_feedback.jsonl`, apart from the user's.

The add-on is a thin relay. It holds the page data, the answers given since the
last sync, the push subscriptions and its VAPID key, and no HA token.

## Ports

| Port | Who | What |
|---|---|---|
| 8080 | the internet, via Funnel | the page, under `/t/<token>/` only; `/health` |
| 8081 | Home Assistant, Docker network | `/int/status`, `/int/sync`, `/int/push` (header `X-Noegle`) |

No host ports. Funnel publishes 8080 only.

## Setup

1. `python3 scripts/secret_set.py generate folketing_ude_noegle` and
   `python3 scripts/secret_set.py generate folketing_ude_token_second_user --chars alnum`.
2. Tailscale admin console (below), then
   `python3 scripts/secret_set.py ask folketing_tailscale_authkey "…"`.
3. Install and start the add-on, then `python3 scripts/folketing_ude_keys.py`
   (writes `intern_noegle` and `tailscale_authkey` into the options and restarts).
4. `python3 scripts/folketing.py ude` syncs, and `python3 scripts/folketing.py
   ude-link` pushes the share page to the user's phone (never in AirBnB mode).
   It offers Del / SMS / Kopiér for the clean link: do not open the link itself
   on your own phone, or your phone signs up as his.

## Tailscale admin console (one time)

1. **Access controls:** a tag that may use Funnel:
   ```jsonc
   "tagOwners": { "tag:folketing": ["autogroup:admin"] },
   "nodeAttrs": [ { "target": ["tag:folketing"], "attr": ["funnel"] } ],
   ```
   The policy already limits tagged nodes so they cannot reach members (see
   `addons/trailbuddy/README.md`).
2. **Settings → Keys → Generate auth key:** not reusable, not ephemeral,
   **pre-approved**, **tags: `tag:folketing`**. Tagged nodes do not expire, so
   the key is used once.

   A key made without a tag gives an untagged node (owned by the user, key
   expiry on, no Funnel; the log says "the list of allowed nodes … does not
   include"). Fix it without a new key: **Machines → folketing → Edit ACL
   tags**. The add-on's watchdog turns Funnel on within 30 min.

## Security

- The token in the link is the only credential: 32 random characters, compared
  in constant time; an unknown token gets 404 everywhere. Requests are never
  logged, and every response has `Referrer-Policy: no-referrer` (ft.dk never
  sees the token).
- Push endpoints must be the browsers' push services (FCM, Apple, Mozilla,
  Windows) over https; redirects are not followed. A push carries no payload, so
  nothing about the questions passes through the push services.
- Abuse brakes per person: 120 answers per 10 min, 20 sign-ups per hour, 3 test
  pushes per 2 min.
- A new link: generate a new token with `secret_set.py`, run `folketing.py ude`
  (the old link stops working), then `ude-link`.

## Tests

```sh
cd addons/folketing && python3 -m unittest test_webpush.py test_server.py
```
