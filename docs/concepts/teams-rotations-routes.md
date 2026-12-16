---
title: Teams, Rotations, Layers and Routes
description: How teams, layered rotations and alert routes work together
---

# Teams, Rotations, Layers and Routes

IncidentRelay routes alerts through teams, rotations, layers and notification channels.

```text
Incoming alert
  -> Route
  -> Service
  -> Team
  -> Rotation / Escalation policy
  -> Final schedule
  -> On-call user
  -> Channels
```

## Team

A team is an on-call ownership unit inside a group.

Example:

```text
Group: Production
Team: Infrastructure
Team slug: infra
```

The team slug is commonly used in alert labels, for example with Alertmanager:

```yaml
team: infra
```

Teams define ownership and escalation behavior. Users must be active team members before they can be added to rotation layers.

## Incident coordinator

In **Groups**, open the group and select a team and on-call role under **Incident coordinator**. The team can be different from the one responding to the alert. In the service editor, keep **Use CMDB or group coordinator** or select another duty from the same group.

When declaring an incident from an alert group, the last explicit `set_coordinator` action takes precedence. Next come the service setting, the team imported from Jira CMDB and the group default, in that order. Manual declarations use the same order starting with the service setting. If a duty is unavailable, IncidentRelay tries the next setting. An incident can also be declared without a coordinator. The incident records the selected team and role at declaration. Subsequent changes apply to future declarations.

API clients can list team duties with `GET /api/groups/{group_id}/coordinator-roles`. Send the chosen `id` as `coordinator_role_id` when updating a group or creating or updating a service. On update, omit the field to keep its value or send `null` to clear it.

## Service

A service is a logical affected system owned by a team.

Example:

```text
Team: Infrastructure
Service: RabbitMQ Cloud
Service slug: rabbitmq-cloud
Type: queue
Environment: production
Criticality: critical
```

Services help group alerts by the system that is broken, not only by the route that received the alert.

A service can have:

links to dashboards, logs, traces and repositories;
runbooks;
dependencies;
status and impact analytics;
optional default rotation or escalation policy.

## Rotation

A rotation is the route-facing schedule object. Routes point to rotations, and rotations produce the final on-call user.

A rotation belongs to one team and can contain one or more layers.

Each rotation has one on-call role. Several rotations in the same team can cover the same role.
In **Rotations**, open the create or edit form, choose the team and select **On-call role**.
Every team starts with `primary`, `secondary`, `incident_responder`, `incident_commander`,
`customer_communications` and `ticket_responder`. A team manager can use **Add team role**
to create a duty with its own name and stable identifier.

Upgrading to 2.7 assigns `primary` to existing rotations, including imported and archived schedules.
New rotations also default to `primary`. Directory sync preserves locally assigned roles.
API clients can list roles with `GET /api/on-call-roles?team_id=<id>` and send the slug in
`on_call_role` when creating or updating a rotation. Omitting it during an edit preserves
the current role within the same team. When moving a rotation, choose a role from the
destination team or omit it to use `primary`.

To rename or remove a custom role, select it in the rotation form and open **Edit team role**.
The change applies to the whole team immediately. The identifier stays the same when you rename a role.
Built-in roles are protected. Remove references in schedules (including archived ones), escalation
policies, coordinator settings, alert groups, orchestration rules and directory mappings before deletion.

| Request | Result |
|---|---|
| `GET /api/on-call-roles/17` | Read a duty, including the `builtin` flag. |
| `PATCH /api/on-call-roles/17` with `{"name":"Database support"}` | Rename a custom duty. |
| `DELETE /api/on-call-roles/17` | Delete an unused custom duty. A protected or referenced duty returns `409`. |
| `GET /api/on-call/current?team_id=5&role=primary` | See everyone on duty now. |
| `GET /api/on-call/next?team_id=5&role=primary&at=2026-12-01T02:00:00Z&lookahead_days=7` | Find the next effective shift and its start time. |

Use `rotations:read` for lookups and `rotations:write` for changes. Team permissions still apply.
For both coverage endpoints, supply a team and a role slug or `rotation_id`. When given together
they must match. The optional ISO timestamp `at` defaults to now. Times without an offset use UTC.
Each person appears once in `users` with their matching `rotations`. An empty list means no eligible user.

The next lookup considers effective shifts starting strictly after `at` and before `until`.
The search covers 7 days by default, configurable from 1 to 31. Contiguous coverage by the
same person on the same layer counts as one shift. The response includes all people starting
at the earliest matching time, or `starts_at: null` for a gap across the entire search window.
Looking up a shift never assigns an alert or sends a notification.

Example:

```text
Team: infra
Rotation: infra-primary
Timezone: Europe/Berlin
Reminder interval: 300 seconds
```

When a rotation is created, IncidentRelay creates a default layer. If `Add all active team members to this rotation` is enabled, active team members are added to that default layer in order.

## Layer

A layer is a schedule rule inside a rotation.

Each layer has:

- name;
- priority;
- enabled flag;
- start time;
- rotation type;
- handoff time;
- optional weekly handoff day;
- timezone;
- ordered members;
- optional active time restrictions.

A rotation may have multiple layers. This is useful for different coverage patterns, for example:

```text
Layer: Business hours
Members: Ivan -> Petr -> Anna
Active: Monday-Friday 09:00-18:00

Layer: Nights
Members: Petr -> Anna -> Ivan
Active: Monday-Friday 18:00-09:00

Layer: Weekend
Members: Anna -> Ivan -> Petr
Active: Saturday-Sunday 00:00-00:00
```

## Layer priority

When more than one layer is active at the same time, the layer with the higher priority wins.

```text
priority 10: Business hours
priority 20: Nights
priority 30: Weekend
```

A higher priority layer overrides a lower priority layer for overlapping time windows.

## Layer restrictions

Restrictions define when a layer is active.

If a layer has no restrictions, it is active 24/7.

Restriction examples:

```text
Monday-Friday 09:00-18:00
Monday-Friday 18:00-09:00
Saturday-Sunday 00:00-00:00
```

`00:00-00:00` means the whole day.

Times are interpreted in the layer timezone. Store absolute timestamps in UTC, but define recurring weekly/daily restrictions in local layer time.

## Final schedule

The final schedule is the effective schedule used by the calendar and alert routing.

Order of precedence:

```text
rotation override > highest-priority active layer > no assignee
```

If no layer is active, IncidentRelay returns no scheduled on-call user for that rotation. Routing and escalation logic can then decide how to handle the alert.

## Overrides

An override temporarily replaces the final scheduled user for a rotation.

Overrides apply on top of all layers.

Example:

```text
Rotation: infra-primary
Override: Anna replaces current on-call user
Window: 2026-05-25 12:00 -> 2026-05-26 12:00
```

## Route

A route can have a default service. This is useful when all alerts entering the route belong to the same logical system.

If one route receives alerts for multiple systems, configure service match rules. A service match rule can use alert labels, annotations or payload fields to attach the alert to the right service.

Unless a service was explicitly selected, IncidentRelay checks the route's rules first, then the team's rules, and uses the route's default service if none match. Within each scope, the first matching rule in position order wins. To make a rule handle all remaining alerts in its scope, select **Match all** and place it after the specific rules.

Example:

```text
Source: alertmanager
Team: infra
Rotation: infra-primary
Channels: infra-mattermost, infra-voice-critical
Matchers: {"labels": {"team": "infra"}}
```

A route may exist without a rotation. This can happen if a rotation is deleted. The route remains, but `rotation_id` is cleared. In that state, the route still exists as configuration, but it does not assign a scheduled on-call user from that rotation.

## Multiple routes for one team

One team can have multiple independent intake routes:

```text
infra-alertmanager -> source alertmanager -> Alertmanager token
infra-webhook      -> source webhook      -> Generic webhook token
infra-zabbix       -> source zabbix       -> Zabbix token
```

Routes can point to the same team, rotation and channels, or they can use different rotations and channels.

## Multiple rotations for one team

One team can have multiple rotations.

Example:

```text
Team: Cloud
Rotation: Cloud primary
Rotation: Cloud secondary
Rotation: Cloud weekend
```

In the calendar UI, a rotation is treated as a separate calendar. This prevents multiple rotations for the same team from being mixed into one schedule.
