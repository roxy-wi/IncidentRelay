# MAX ChatOps

MAX is a shared notification channel with interactive **Acknowledge**, **Resolve**,
**Shelve 1h** and **Unshelve** buttons. Alert lifecycle services update previously
delivered messages, cancel paused notification/escalation work and audit the
IncidentRelay responder with `source=max`. Resolved messages no longer have action
buttons. An optional **Open alert** link uses `server.public_base_url`.

## Setup

1. Create a bot at business.max.ru, obtain its token and add it to the operational
   chat with permission to send/edit its messages.
2. Configure TLS trust as described below.
3. Create a **MAX** channel owned by the responsible team. Set the bot token and
   numeric chat ID. Attach it to a Route or service Notification Policy.
4. Start the MAX worker. Both polling and webhook mode require it.
5. In **Profile → Link MAX**, generate a command and send it **privately** to the
   bot within ten minutes. Refresh the profile to see the verified MAX user ID.
   Codes are single-use; generating a new code invalidates the previous one.
6. The linked user must be active and have responder permission for the alert's
   team. Being a member/admin of the MAX chat alone grants no IncidentRelay rights.

Private `/start`, `/help` and `/whoami` show the sender's MAX user/chat IDs and
instructions. `/link CODE` verifies account ownership. Codes sent in shared chats
are ignored. In webhook mode, IncidentRelay reads the original private command
from the MAX API to verify its author. Starting the bot via a link is not enough
in this mode: send `/link CODE` in the private chat.
The profile has one read-only **MAX user ID** (`max_user_id`) for personal
notifications and ChatOps. **Unlink MAX** clears it and revokes pending codes.
A global administrator can also assign or clear it in **Users → Create/Edit user**
or through the admin user API. A verified MAX ID can belong to only one user.
When upgrading from separate fields, the verified ChatOps ID takes precedence.
A previously self-entered delivery address still receives notifications;
link it through the bot to enable actions and comment attribution.

For an existing user, **User details** also provides **Link MAX**, **Refresh link status**
and **Unlink MAX**. A global administrator generates the command for the selected
user and privately passes it to that user. The user sends it to the bot; **Refresh link status**
reloads the saved MAX user ID without modifying other unsaved form fields.
It checks IncidentRelay's saved identity, not the channel's `chat_id` or MAX
delivery availability. Unlinking immediately clears the identity and pending codes.
New users must be saved before using these actions. Administrative linking uses
`POST`/`DELETE /api/admin/users/{user_id}/max-link` and requires `users:write` for
API tokens.

Example channel configuration:

```json
{
  "bot_token": "YOUR_BOT_TOKEN",
  "chat_id": "-123456789",
  "connection_mode": "polling"
}
```

Alert action buttons are enabled by default. To disable them, set
`"actions_enabled": false` in the channel's advanced JSON configuration or in
the `config` field via the API. Comment synchronization is independent.

Messages use a Telegram-style HTML card: bold title and state, metadata, a quoted
message, and clickable links. The 4000-character limit includes markup; text is
shortened with escaping accounted for, without cutting tags, entities or URLs. HTML from
monitoring events is escaped and displayed literally. Both sends and edits use
`format: "html"`. Service
links, runbooks and correlation context are included when space permits; full
details remain available through **Open alert**.

## Transport

### Channel comment synchronization

In the MAX notification channel settings, enable **Synchronize channel comments**
(`config.comments_enabled: true`, disabled by default). This feature is for MAX
**channels**, not group chats. Enable comments on the MAX channel and grant the
bot permission to read and write them. The MAX worker must be running. For an
existing webhook subscription, add `comment_created` to `update_types` as in the
example below; polling requests this event automatically.

- New IncidentRelay alert comments are queued under the alert's stored MAX post.
  Child-alert comments include the child alert ID. The sender is the bot, with
  the IncidentRelay author's name in the text. Text over the MAX limit is split
  into ordered parts rather than discarded. Comment bodies remain plain text.
- New MAX comments appear in the alert comments with the linked user's identity
  and a **MAX** source label. Identified authors must have an active linked MAX account and
  responder access to the alert's team. Bots, unknown posts and unauthorized authors
  are ignored. Personal comments may have `recipient.chat_type: "chat"` even
  under a channel post; both `chat` and `channel` are accepted, with post/chat IDs
  and the dedicated comments API still verified. The worker re-fetches
  each comment through MAX before trusting its text or author.
  If GET omits `sender` but an authenticated polling event includes it, the
  worker preserves that event author and still checks linking and responder
  access. This fallback is not allowed for webhook-supplied actor metadata.
  Polling provenance is stored separately from update JSON; older inbox rows
  default to untrusted provenance.
  If MAX discloses no author, the active global account named `admin` is used as
  the default system author (or the sole active global admin if no such account exists).
  With multiple admins and no `admin` account, import is skipped rather than
  selecting an arbitrary administrator. The UI explicitly marks the real author
  as undisclosed, and `author_is_fallback: true` distinguishes the assigned account
  in the API. Audit/history do not claim that the admin performed the action.
  This authorless-comment policy trusts participants of the configured channel;
  it does not replace an identified unlinked/unauthorized user with an admin.
  `oncall.max` logs `MAX comment import skipped` with
  a reason and sender-presence flags, never the comment body or credentials.
- Imports are idempotent and are not exported back to MAX. Pending outbound
  comments persist across restarts and are cancelled if the destination bot,
  chat, post or team changes, synchronization is disabled, or the comment is deleted.

Only new text comments are synchronized, after an alert has a delivery record.
Existing history, attachments, edits and deletions are not synchronized. Imported
comments belong to the parent alert, even when replying to an exported child
comment. A successful outgoing delivery is never resent. Rate-limit rejections
are retried (up to five attempts); ambiguous network errors/server errors and
worker interruptions during POST are not replayed automatically, because MAX
provides no idempotency key. Check the `oncall.max` logs and
`max_comment_delivery` (`failed`/`sending`) for manual reconciliation in that case.
The database migration adds the durable outbox and comment source attribution.

### Polling

`connection_mode=polling` is the default and needs no inbound internet access.
The worker polls once per bot token, even when several channels share it.
Polling markers and incoming updates persist in the database across restarts.
Set `polling_enabled=false` to suspend polling. All channels sharing a bot token
must use the same connection mode. Existing MAX webhook subscriptions must be
removed explicitly before switching to polling; IncidentRelay never deletes them.

If even a single update exceeds the 1 MiB response limit, the worker logs the
channel ID and pauses only that bot without advancing its marker. The pause
survives restarts. Use `python3 manage.py resume-max-polling CHANNEL_ID` to retry
the saved position. To deliberately skip the unread backlog, add `--latest`;
MAX then returns the latest update for the bot.

### Production webhook

Configure `connection_mode=webhook` and a random `webhook_secret` of 32–256
characters (`A-Z`, `a-z`, digits, `_`, `-`). Expose:

```text
https://incidentrelay.example/api/integrations/max/CHANNEL_ID
```

Register the subscription using the bot's raw token in the Authorization header:

```bash
curl --cacert /path/max-ca-bundle.pem \
  -X POST https://platform-api2.max.ru/subscriptions \
  -H "Authorization: $MAX_BOT_TOKEN" \
  -H 'Content-Type: application/json' \
   --data '{"url":"https://incidentrelay.example/api/integrations/max/CHANNEL_ID","secret":"YOUR_RANDOM_SECRET","update_types":["message_callback","message_created","bot_started","comment_created"]}'
```

MAX requires HTTPS on port 443 with a trusted certificate and full chain.
Subscriptions are managed explicitly through the MAX API, not by the channel test
button. A webhook can authorize buttons only for its own IncidentRelay channel.
Use a separate bot per webhook channel, or polling to handle buttons from
multiple channels with one bot.

Webhook intake compares `X-Max-Bot-Api-Secret` in constant time and writes a durable
inbox entry before returning HTTP 200. It performs no outbound API calls. Retries
are deduplicated by bot and callback/message ID. The worker retries failed updates
up to five times with bounded backoff; processed payloads are erased immediately
and deduplication records are deleted after seven days. Polling uses the same inbox.
Lifecycle operations are idempotent; after a crash, delivery is at least once,
not a distributed exactly-once guarantee. Monitor `oncall.max` failures and the
`max` worker heartbeat. MAX can drop subscriptions after eight hours of failed
deliveries; check subscriptions after prolonged downtime.

## Worker and deployment

Apply migrations before starting the new application/workers:

```bash
python3 app/migrate.py migrate
python3 -m app.max_worker
```

- Docker Compose: set `INCIDENTRELAY_IMAGE` to an image containing the MAX worker
  for all services. From the repository root, run:

  ```bash
  cd docker
  docker compose --profile max up -d
  ```
- For local code, use the development Compose override/build rather than an older
  published image. All application services must use the same newly built image.
- Helm: set `max.enabled=true` (disabled by default), with the same resource, scheduling and custom-CA
  settings as the Telegram worker. Use an image containing this integration.
- systemd: install `etc/systemd/incidentrelay-max-worker.service` alongside the
  existing services, then enable/start it.
- Run one MAX worker per installation; DB leases also prevent overlapping polling
  of a bot and simultaneous processing of the same inbox row.

## TLS and secrets

The fixed API origin is `https://platform-api2.max.ru`. Authentication uses
`Authorization: TOKEN`, **not** `Bearer TOKEN` or query-string tokens.

MAX's API may require the Russian Trusted Root CA. Obtain the root from an
administrator-approved source, verify its SHA-256 fingerprint against the official
publication, and build a PEM bundle containing it **plus** the usual trusted roots.
Set `[max] ca_bundle` to the mounted PEM path to use it only for MAX.
Alternatively, set the shared `REQUESTS_CA_BUNDLE` environment variable in every
process sending MAX notifications (web, scheduler, MAX worker):

```bash
export REQUESTS_CA_BUNDLE=/etc/incidentrelay/ca-bundle.pem
```

Helm's shared `customCA` builds the combined bundle and sets `REQUESTS_CA_BUNDLE`
automatically. Without an override, the standard `requests` CA trust applies.
Mount the bundle into all relevant containers. Never disable certificate
verification. No CA is downloaded or trusted automatically by this integration.

The optional worker log path uses the existing logging configuration:

```ini
[logging]
max_worker_file = /var/log/incidentrelay/incidentrelay-max-worker.log
```

Bot tokens and webhook secrets are masked in channel responses, and masked
placeholders are preserved during updates. Transport errors do not include the
token, response body or Authorization header. HTTP redirects are never followed.
Channel-test errors include sanitized `provider_error` diagnostics: HTTP status
(null if no response), underlying exception type, certificate verification failure
flag and bounded error text. The same details are available in the audit message
and MAX worker error logs; bot tokens and proxy credentials are masked.
Database-backed pacing coordinates API traffic across web, scheduler and worker
processes (20 requests/s per bot, at most two callback answers/s per chat).
