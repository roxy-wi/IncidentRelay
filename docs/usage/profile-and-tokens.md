---
title: Profile and Personal API Tokens
description: User profile settings, contact fields and personal API tokens.
---

# Profile and Personal API Tokens

Open:

```text
Profile
```

The profile page contains user identity, contact fields, active group context and personal API tokens.

## Interface themes

Choose a style in **Profile → Interface → Appearance** and save your profile. The color mode (light, dark or system) is a separate preference. You can also change it in the user menu next to your avatar. This shortcut saves only the color mode and leaves other edits in the form untouched.

Choose **Table density** in the same profile section. **Normal** uses the style’s usual spacing. **Compact** reduces the vertical spacing in tables. The choice follows your account across groups and styles. On a phone, use the bottom bar for Overview, Alerts and Incidents. Open the navigation menu for the full list of pages.

Set **Default group appearance** when creating or editing a group. Members who choose **Use active group’s theme** follow that setting when they switch groups. With no active group or available group style, IncidentRelay uses Classic. Choosing a specific style in the profile applies it across groups.

![Profile interface settings with Classic, system colors and normal table spacing](../images/ui-2.7.1/profile.png)

Classic uses blue accents. Console uses green accents and tighter rows. Journal uses serif headings and expandable alert titles. The same pages and actions are available in all three styles, subject to your permissions. Try [Overview and Alerts](alerts.md) and the [incident workspace](../incidents/index.md) before choosing a style for a group.

For API clients, `GET /api/profile` returns the effective `interface_density`. In `PUT /api/profile`, send `"interface_density": "compact"` for tighter tables, `"normal"` for normal spacing or `null` to reset. Omit the field to keep its value. Set `interface_style` to `null` to follow the group. The separate `theme` field accepts `system`, `light` and `dark`.

### Install a theme

Create `app/static/themes/north-sea/theme.css` on the server. The directory name is the theme's permanent profile ID. Use up to 32 lowercase ASCII letters, digits or hyphens, starting with a letter. The built-in `classic/theme.css` lists the shared CSS variables. Every theme inherits those defaults, so your file can be as small as:

```css
:root {
    --md-primary: #226450;
    --md-primary-hover: #194e3e;
}

:root[data-color-scheme="dark"] {
    --md-primary: #82d4ae;
    --md-primary-hover: #a3e4c5;
}
```

Reload the profile. **North sea** now appears in the selector. For a custom display name, add an optional `names.json` beside the CSS, for example `{"en": "North Sea", "ru": "Северное море"}`. The profile uses the current language, then English, then the directory name.

For layout changes, copy the `journal` directory under a new name. It includes table spacing, navigation and expandable alert titles (`--ir-alert-title-layout: expandable`). Only the selected theme is loaded over Classic. Use relative paths for accompanying assets. Deploy the same directory to each web instance and its static file server. For containers, include it in the image or mount the individual theme directory. Changes take effect on the next page load. If a personal style disappears, IncidentRelay tries the accessible active group’s installed default, then Classic.

After upgrading, check both color modes and densities. Use `--ir-cell-space` for row spacing and `--ir-focus` for keyboard focus. Avoid global overrides of `.ui-pill` or `.ir-handling` that hide the status icon or make it look like the P1 badge. At 320 px and at 200% zoom, check that the group ID, priority, status and actions remain reachable by keyboard.

## User color

Each account has a stable automatic color based on its ID. In **Profile → User color**, choose a different color and save. The color is shared across avatars, comments, incident participants and stakeholders, and on-call shifts. Text uses a contrasting black or white color. Manual color choices may match another user.

The profile API accepts `color` as `#RRGGBB` and returns lowercase hex. Send `null` to restore the automatic color. Existing accounts receive their automatic color without rewriting historical records.

## Contact fields

Fill contact fields used by notification channels.

| Field | Used by |
|---|---|
| Email | Email channel |
| Phone | Personal voice call rule |
| Mattermost user ID | Mattermost action attribution |
| Telegram user ID | Telegram actions |
| Slack user ID | Attribution of Slack ACK/Resolve/Shelve actions; also used by Slack usergroup admin sync |
| MAX user ID | Personal messages, shift reminders and actions in MAX. Set by bot verification. |

An [email channel](../integrations/email.md) in `assignee` mode uses the assignee’s email. `fallback` uses `recipient_email` if no assignee email is available; `fixed` always uses `recipient_email`. For [voice calls](../integrations/voice-call.md), add a phone number and a personal notification rule.

## Browser push notifications

Browser push notifications are configured per user in Profile.

Use:

```text
Enable push on this device
Send test push
Disable
```

Browser push is not a notification channel. When an alert is assigned to the user, IncidentRelay can send push notifications to the user's active browser/PWA devices. ACK, Resolve, Shelve and Unshelve buttons use short-lived one-time action tokens.

Read more: [Browser Push](browser-push.md).

## Active group

The active group controls the current group context in the UI and for group-scoped operations.

A normal user sees groups where they have active membership. A global admin can access all active groups according to global admin behavior.

## Team memberships

The **Teams** section in your profile lists your current team memberships across groups, with each team's group and your role. Disabled teams are marked; deleted teams and inactive memberships are omitted. Selecting an active group does not narrow this personal list. Administrative access alone does not count as team membership.

The user details modal in **Administration → Users** shows the selected user's memberships. Group administrators see teams only within their current user-management scope. These lists are read-only; manage membership from the team page.

## Personal API tokens

Personal tokens allow API access as the current user.

Access is the intersection of the token's scopes, its Group/Team bounds and the
owner's current permissions. A global administrator's token still respects its
Group/Team bounds. These bounds also apply to resource lists, alert intake,
maintenance windows and CalDAV; CalDAV additionally requires Team membership.
Tokens belonging to inactive or deleted users are rejected.
Orchestration administration is Group-scoped and requires a token without a
Team bound, even for service orchestrations.

When a personal token creates another token through `/api/profile/tokens`, the
new token cannot gain additional scopes or switch to another Group. Omitted or
`null` Group bounds inherit the parent's Group, and Team bounds are always
inherited. The new token's expiry cannot exceed the parent's expiry. Tokens
remain independently revocable; revoking the parent does not revoke its children.

Legacy intake tokens without a user must have an explicit Group or Team bound.
Route intake tokens remain limited to their route, including when orchestration
selects a destination. Matching fingerprints in other routes do not update or
resolve that route's alerts or pending events.

Recommended practices:

- use short-lived tokens where possible;
- restrict token usage to the needed group when the UI/API supports it;
- rotate tokens after exposure;
- delete unused tokens.

### Token scopes

A token can contain any combination of granular scopes. Use `:read` scopes for
reporting and read-only integrations, and add the corresponding `:write` scope
only when the integration must modify that resource.

| Resource | Read | Write |
|---|---|---|
| Alerts | `alerts:read` | `alerts:write` |
| Incidents | `incidents:read` | `incidents:write` |
| Services, including Business Services | `services:read` | `services:write` |
| Teams | `teams:read` | `teams:write` |
| Groups | `groups:read` | `groups:write` |
| Users | `users:read` | `users:write` |
| Rotations and on-call health | `rotations:read` | `rotations:write` |
| Calendar | `calendar:read` | `calendar:write` |
| Routes | `routes:read` | `routes:write` |
| Channels | `channels:read` | `channels:write` |
| Maintenance windows and silences | `maintenance:read` | `maintenance:write` |
| Heartbeats | `heartbeats:read` | `heartbeats:write` |
| Escalation, notification, priority and matcher policies | `policies:read` | `policies:write` |
| Event orchestrations | `orchestrations:read` | `orchestrations:write` |
| Audit log | `audit:read` | — |
| SSO administration | `sso:read` | `sso:write` |
| Change integration administration | `change-integrations:read` | `change-integrations:write` |
| System settings | `system-settings:read` | `system-settings:write` |
| Current profile and personal notification settings | `profile:read` | `profile:write` |

For example, a read-only reporting token that joins alerts with service,
incident and team metadata can use:

```text
alerts:read
services:read
incidents:read
teams:read
```

`resources:read` and `resources:write` are legacy aggregate scopes. They remain
supported for existing clients and imply the corresponding granular resource
scopes, but new integrations should prefer granular scopes.

`*` grants every configured scope and is available to global admins only.
Write scopes do not automatically imply read scopes; select both when a client
needs both operations.

`/api/admin/change-integrations` accepts a personal API token owned by a global
administrator or an administrator of the integration's owning Group. A
Group-bound token can manage only that Group's integrations. Central integrations
and the root job administration endpoints require an unrestricted global
administrator token. Team-bound tokens cannot administer integrations.

`/api/admin/system-settings` requires a global administrator token without Group
or Team bounds. These administrative endpoints accept their dedicated scopes or
`*`; `resources:*` and `changes:*` do not grant access. Send the token as
`Authorization: Bearer <api-token>`. JWT authentication remains available to the
web UI. Machine `changes:ingest` credentials remain limited to event intake.

For Terraform automation that manages both integration configuration and system
settings, issue an unrestricted global administrator's personal token with:

```text
change-integrations:read
change-integrations:write
system-settings:read
system-settings:write
```

Reading the current state and applying changes require both read and write
scopes. When updating integration configuration, pass the `auth_revision` from
the GET response as `expected_revision`. A `409` response means the configuration
changed concurrently; read the current state and reconcile the intended change
before trying again.

API-token scope enforcement is fail closed. A protected `/api/...` endpoint
must be mapped to a scope before an API token can access it. This prevents new
API endpoints from silently becoming available to existing tokens.

## Personal messages and on-call shifts

In System settings, an administrator selects an existing bot channel per messenger. The legacy `[mattermost]` bot settings are deprecated and used until a channel is selected. Reselect the channel after changing the bot or server address. Its token stays in the channel settings.

Enter your Telegram, Mattermost or Slack user ID in your profile. For [MAX](../integrations/max.md), select **Link MAX** and send the one-time command to the bot in a private message within ten minutes. Refresh your profile to see the verified, read-only ID.

Create a Telegram, Mattermost, Slack or MAX rule and select priorities, events and a delay. Select the responder request event for incident help requests. Private messages use your profile timezone. Shared messages use the installation timezone. After upgrading, move the Telegram priorities you need into profile rules. Start the bot first in Telegram and MAX. Slack bots need `im:write` and `chat:write`.

Under On-call, choose any combination of Telegram, Mattermost, Slack and MAX for shift starts. The same messengers receive advance reminders when you set a lead time. Check that each selected account is linked. Reminders default to off. Shift-end email is independently configurable.

The 2.6 migration transfers each user's existing Mattermost choice into `shift_messengers`. New users start with an empty selection. Clients that used `notify_oncall_shift_start_mattermost` should read and update `shift_messengers` through `/api/profile`.
