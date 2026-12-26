---
title: Channels
description: Notification channel concepts
---

# Channels

A channel is an outgoing notification destination.

Supported channel types:

```text
mattermost
telegram
slack
webhook
discord
teams
email
max
lark
```

Browser push is intentionally not listed here. It is profile-level: users enable it in Profile, and IncidentRelay sends push notifications to active browser/PWA devices of the assigned user.

Read more: [Browser Push](../usage/browser-push.md).

Channels do not have alert intake tokens. A route receives alerts through its route intake token and then sends notifications to one or more channels.

```text
Incoming alert -> Route -> Notification channels
```

## Channel severity filter

A channel can limit which alert severities it receives using `notify_on_severities`:

```json
{
  "notify_on_severities": ["critical", "high"]
}
```

If the key is missing or empty, the channel receives all severities attached to its route.

Use canonical severity names:

```text
critical
high
medium
warning
low
info
```

## Notification recipients

[Email](../integrations/email.md) supports assignee, fallback and fixed recipients. [Voice calls](../integrations/voice-call.md) use the profile `phone` and a personal `voice_call` rule, not a route channel.

## Channels that support actions

Some channels can support ACK/Resolve/Shelve actions from the message itself.

| Channel | Action support |
|---|---|
| Mattermost Bot API | ACK/Resolve/Shelve buttons and message updates |
| Slack Bot API | ACK/Resolve/Shelve buttons and message updates through HTTP actions or Socket Mode |
| Telegram | Inline actions and message updates |
| MAX | ACK/Resolve/Shelve/Unshelve with a linked account and a running MAX worker |
| Email | No interactive actions |
| Feishu/Lark, Slack incoming webhook, Discord, Teams, generic webhook | One-way notification only |

Browser push notifications can also include ACK/Resolve/Shelve actions, but browser push is profile-level and is not configured as a channel.

Read more in [Notification channels](../integrations/channels.md).
