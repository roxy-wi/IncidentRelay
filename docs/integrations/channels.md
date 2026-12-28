---
title: Notification channels
description: Common behavior for IncidentRelay outgoing notification channels
---

# Notification channels

A channel is an outgoing notification target. Channels do not receive alerts directly and do not have intake tokens.

```text
Incoming alert -> Route -> Notification channels
```

A route can have one or more channels. When an alert is created or updated, IncidentRelay checks every channel attached to the matched route.

!!! note "Browser push is profile-level"
    Browser push is not a channel type. Users enable browser/PWA push in Profile, and alerts are sent to active browser push devices of the assigned user.

    Browser push does not need a route-channel binding. Read more: [Browser Push](../usage/browser-push.md).

## Shared notification templates

Open **Channels → Notification templates** to see templates from the teams you can access.
Choose **New template** or select a template by name to edit it. Choose the owning team and
output format. The editor includes examples for message and JSON templates.
Use **Preview** with sample data or enter an AlertGroup ID from the owning team. You can
choose an event and a channel to preview. After saving the template, edit a channel,
select it in **Notification template** and save the channel.

For a message subject, try `[{{ priority }}] {{ title }}`. This body adds a host and two labeled links.

```text
{{ annotations.description | default('No description') }}
Host {{ labels.instance | default('unknown') }}
[Runbook]({{ annotations.runbook_url | default('') }}) · [Panel]({{ labels.panel_url | default('') }})
```

| Reference | Value at delivery |
| --- | --- |
| `title`, `message`, `priority`, `severity`, `status`, `source` | AlertGroup fields. `event.type` is the notification reason, such as `reminder` or `resolved`. |
| `group.id`, `group.url`, `group.event_url`, `group.common_labels.*`, `group.alert_count` | Group identity, links and aggregate metadata. `group.first_seen_at`, `last_seen_at`, `acknowledged_at` and `resolved_at` use ISO 8601 UTC. |
| `alert.*`, `labels.*`, `annotations.*` | The most recently seen child in the group's current team. Equal timestamps use the largest child ID. Both metadata maps come from this child. Use `group.common_labels` for shared labels. |
| `team.*`, `route.*`, `service.*`, `incident.*` | IDs and names for routing and service ownership. `incident.id`, `incident.title` and `incident.workflow_status` refer to the active linked Incident in the same team. |
| `assignee.*`, `recipient.*` | The group's assignee has an ID, username and display name. A route channel has no individual recipient. Email also provides the recipient source in `recipient.kind` and the user ID and username when delivering to the assignee. |

The restricted filters are `default`, `upper`, `lower`, `trim`, `replace` and `truncate`.
Filter arguments are literals. An absent key needs an explicit default. Known empty fields render
as empty text. The preview reports errors. During delivery an invalid message falls back to the
built-in message and records a warning. Chat controls remain provider-managed. Email uses
the subject and body separately. Existing Email channel HTML settings apply to the built-in format.

**Links.** Write `[label](url)` in the message body to show a label instead of the address.
The label and the URL may contain `{{ }}` expressions. A link is recognized only when the URL part
starts with `{{` or `http://`/`https://`, and only in the template text itself: a value that
contains `[x](https://example.org)` or `<https://example.org|x>` is never turned into a link.
The rendered URL must be an `http(s)` address without spaces or `<>"'|\`. If it is empty
or invalid, only the label is shown, so `default('')` hides a missing runbook link. Links are not
allowed in the subject. Slack shows `<url|label>`, Telegram and the HTML part of an email show
`<a href>`, Mattermost, Teams and Discord show Markdown `[label](url)`. Lark, MAX, the plain part
of an email and the preview show `label: url`. Bare URLs in the template are linked. A substituted
value becomes a link only when it is exactly one URL. Other substituted text is escaped.

When a message reaches the channel limit, IncidentRelay keeps links whole. This also applies
to MAX and Slack’s plain-text fallback. If a URL does not fit, IncidentRelay skips it and keeps
the label and any following text that fits. Webhook JSON templates are unchanged.

**Webhook JSON** renders an object or array as the entire request body. An expression occupying
a whole string retains its JSON type. For example, `{"group_id":"{{ group.id }}","labels":"{{ group.common_labels }}"}`
produces a number and an object. An invalid JSON template fails delivery before any HTTP request.
Keep credentials in channel settings. Channel configuration and raw incoming payloads are excluded
from the context, and recognized secret values are redacted.

Editing a shared template affects all assigned channels. Disabling it prevents new assignments
and keeps existing ones working. Unassign it from its channels before deletion. Manage templates
through `/api/channels/templates` or render a draft with `POST /api/channels/templates/preview`.

For a database rollback, first remove assignments and templates. PostgreSQL then removes the
added schema. SQLite keeps the empty table and nullable column so route and delivery history
can remain in place when an older release opens the database.

## Delivery checks

For each channel IncidentRelay checks:

```text
1. Is the channel enabled?
2. Is the channel attached to the matched route?
3. Does notify_on_severities allow this alert severity?
4. Does the notifier have all required channel or global settings?
5. Does the assigned user have the required contact field, if the channel needs one?
```

## Supported channel types

| Type | Required channel config | User profile requirement | Global config requirement |
|---|---|---|---|
| `mattermost` | Webhook URL or Bot API settings | Optional Mattermost user ID for user attribution | `public_base_url` for buttons |
| `telegram` | `bot_token`, `chat_id` | Telegram user ID for actions | Optional Telegram proxy |
| `max` | `bot_token`, numeric `chat_id`; webhook mode also needs `webhook_secret` | Verified MAX profile link for actions | MAX worker, TLS CA bundle if required |
| `email` | Optional `html_template`; `recipient_mode` and `recipient_email` for fallback/fixed | Profile email only for assignee-only mode | SMTP settings |
| `slack` | Webhook mode: `webhook_url`; Bot API: `bot_token`, `channel_id`, and either `signing_secret` or `app_token` | Optional Slack user ID for action attribution | Public HTTPS endpoint for HTTP actions, or Slack worker for Socket Mode |
| `lark` | `webhook_url`, optional `signing_secret` | None | None |
| `discord` | `webhook_url` | None | None |
| `teams` | `webhook_url` | None | None |
| `webhook` | `webhook_url` | None | None |

Configure [voice calls](voice-call.md) using personal notification rules, not route channels.

## Severity filter

Every channel can limit which severities it receives using the canonical `notify_on_severities` key in channel config.

Example:

```json
{
  "notify_on_severities": ["critical", "high"]
}
```

If `notify_on_severities` is missing or empty, the channel receives all alert severities attached to its route.

Use canonical severity names:

```text
critical
high
medium
warning
low
info
```

IncidentRelay normalizes common incoming severity aliases before comparing them with the filter.

| Incoming value | Normalized value |
|---|---|
| `crit`, `error`, `fatal`, `disaster`, `emergency` | `critical` |
| `avg`, `average` | `medium` |
| `warn` | `warning` |
| `information`, `informational`, `not_classified`, `not classified` | `info` |

Do not use old or channel-specific severity fields such as `severities` or `call_on_severities`. Use `notify_on_severities` for every channel type.

## Notification updates

Some channels can update an existing notification after ACK, Resolve, Shelve or Unshelve.

| Channel | Supports updates | Notes |
|---|---:|---|
| Mattermost Bot API | Yes | Requires Bot API mode |
| Slack Bot API | Yes | Requires stored Slack channel/message metadata |
| Telegram | Yes | Requires stored Telegram message metadata and polling for actions |
| Email | No | New email can be sent for notification events |
| MAX | Yes | Actions require the MAX worker, a verified account link and responder access to the team |
| Feishu/Lark, Slack incoming webhook, Discord, Teams, generic webhook | No | Webhook delivery creates new messages and cannot update the original notification |

## Channel-specific pages

- [Mattermost](mattermost.md)
- [Slack](slack.md)
- [Feishu / Lark](lark.md)
- [Telegram](telegram.md)
- [MAX ChatOps](max.md)
- [Email](email.md)
- [Email templates](email-channel-templates.md)
- [Webhook-based channels](webhook-channels.md)

## Troubleshooting

### Channel is not called for a real alert

Check:

1. The alert has a `route_id`.
2. The channel is attached to that route.
3. The channel is enabled.
4. The alert is not silenced.
5. The channel severity filter allows the alert severity.
6. The assigned user has required contact data, such as email or phone.

### Test works but real alert does not

A channel test bypasses some of the real alert routing path.

Real alerts still require:

```text
route match -> route channel binding -> allowed severity -> assignee contact data
```

For browser push, the check is different:

```text
alert assignee -> assignee has active browser push subscription
```

Browser push test sends to the current profile user. Real alert push sends to the assigned user.

### Logs show `notification sent`, but the user did not receive it

`notification sent` means IncidentRelay handed the message to the external provider or SMTP relay without an exception. It does not guarantee final mailbox, chat or phone delivery. Check the downstream provider logs as well.

## MAX

To acknowledge, resolve or shelve alerts and sync comments, start the [MAX worker](max.md) and link your account. Chat membership alone is not enough.

Create a MAX channel with its bot token and chat ID. The bot publishes alert cards and updates earlier posts. A custom message template is sent as plain text. If your deployment needs a private CA bundle for the MAX API, set `[max] ca_bundle` to a mounted PEM file. Only the MAX client uses it.
