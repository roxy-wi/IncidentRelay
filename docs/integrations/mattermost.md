---
title: Mattermost Channel
description: Mattermost webhook and Bot API notification setup.
---

# Mattermost channel

Mattermost is an outgoing notification channel.

IncidentRelay supports two Mattermost delivery styles:

1. Incoming webhook mode.
2. Bot API mode with interactive buttons and message updates.

Bot API mode is recommended when you want ACK/Resolve/Shelve actions.

## Incoming webhook mode

Use this mode when you only need one-way notifications.

Typical config:

```json
{
  "webhook_url": "https://mattermost.example.com/hooks/..."
}
```

## Bot API mode

Use this mode for:

- Acknowledge button;
- Resolve button;
- Shelve 1h / Unshelve buttons;
- message updates after ACK/Resolve/Shelve;
- better user attribution.

Typical config fields:

```json
{
  "api_url": "https://mattermost.example.com",
  "bot_token": "...",
  "channel_id": "..."
}
```

Each new Bot API channel uses its own `callback_secret` to sign buttons. Enter a secret in the channel settings or leave it blank to generate one automatically.
Existing bot channels without a channel secret still use the deprecated `[mattermost] action_secret`. Editing such a channel preserves that behavior. Setting a new secret invalidates buttons signed with the previous key.

Set `[server] public_base_url` correctly, because buttons need callback URLs that Mattermost can reach.

Use the final Mattermost API URL. Enter a fresh bot token when changing that URL,
including its base path. Other channel edits can keep the masked token.

## Mattermost user ID

A user can have a Mattermost user ID in their profile. This is useful for attribution when the user clicks ACK/Resolve/Shelve buttons.

## Test button

The channel test sends a test notification through the configured Mattermost channel. It does not prove that a real alert route will match or that severity filters will allow the alert.

## Troubleshooting

Check:

1. Channel is enabled.
2. Channel is attached to the matched route.
3. Severity filter allows the alert severity.
4. Bot token or webhook URL is correct.
5. `public_base_url` is reachable from Mattermost for buttons.

## Shelving

Mattermost Bot API messages support signed **Shelve 1h** and **Unshelve** actions. Incoming webhook mode remains one-way. The Mattermost user ID must resolve to an IncidentRelay user with responder access to the AlertGroup team. See [Alert shelving](../usage/shelving.md).
