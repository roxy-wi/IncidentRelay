---
title: Alerts and Alert Groups
description: Alert group lifecycle, grouping, comments and API examples.
---

# Alerts and alert groups

IncidentRelay stores every incoming monitoring signal as an **alert** and shows operators an **alert group** in the Alerts page.

An alert group is the incident-level object. It is the object that users acknowledge, resolve, temporarily shelve, notify, remind, escalate, and merge.

A child alert is the concrete signal inside the group. For example, three `DiskFull` alerts from three hosts can be shown as one alert group with three child alerts.

## Start a shift on Overview

Check the team selector before reading the counters. In this example **12** groups are firing and **3** open groups have priority P1. The counts measure different things. Of those three P1 groups, one is firing, one is acknowledged and one is silenced. Use **My alerts** to narrow the table, then **View all** to continue in Alerts.

![Overview in Console showing group counts, recent activity and services for the selected scope](../images/ui-2.7.1/dashboard.png)

### Check open P1 groups

**Open P1** on Overview, Alerts and the [incident workspace](../incidents/index.md) counts groups in the selected team or all accessible teams. It includes `firing`, `acknowledged` and `silenced` groups. [Shelving](shelving.md) alone does not remove a group from the count. Search, personal filters and pagination only narrow the table. **P1 disabled** means the priority is unavailable.

Select the count to open the filtered list in another tab. **Preview** shows up to 25 groups. It can flag a rising total or a previously visible group moving to P1 between comparable successful checks. Changes between checks or outside the observed rows can go unseen. **Mark changes viewed** clears the changes shown in the preview without acknowledging or assigning any group.

## Personal filters on the dashboard

The active alerts card has **My alerts / All alerts** buttons. **My alerts** shows alert groups assigned to you, or linked to an Incident where you are a responder or an active stakeholder. **Filters** opens the involvement selector and the existing service filter. Select several services to include any of them; service, involvement and the global Team selector are combined using AND.

These personal filters affect only the active alerts table. Dashboard totals, charts, system status and service health keep the global team scope. **View all** opens Alerts with the same team, services, involvement and active statuses (`firing` and `acknowledged`). **Reset** clears personal filters without changing the global Team selector. Changing team or active group refreshes the service options and removes incompatible selections.

Involvement and selected services are shared between Dashboard and Alerts, including navigation through the sidebar. They survive a reload and are stored in this browser separately for each user and active group. Alerts keeps its own status, severity, priority, search and pagination settings. Links containing explicit filters take precedence over saved preferences; Back/Forward restores the selection recorded in that history entry. Resetting Dashboard clears the shared filters on both pages.

The Alerts page also exposes **Involvement**. The API accepts `GET /api/alert-groups?involvement=any` (choose one value):

- `assigned`: the alert group's assignee is the current user.
- `responder`: a linked Incident has a responder request targeting the user or accepted by them, with status `requested`, `accepted` or `resolved`. An unaccepted team request does not include every team member.
- `stakeholder`: the user has an active stakeholder subscription to a linked Incident.
- `any`: any of the above, without duplicate alert groups.

Removed Incident links do not count. Closed Incidents can still provide membership when searching historical alert groups. Personal filters never expand team access; without a user identity they return no groups. Existing `assigned_to_me=true` requests still work; if both parameters are supplied, their conditions are combined using AND.

## Work through the inbox

Open **Alerts → Inbox** for the queue. **Analytics** contains the charts. Use **Filters** to narrow the list. On wide screens, **Mine** is a shortcut. Sort by a column heading. Use the arrow beside a title to expand the row, or the ID to open the group and its actions.

On a phone or narrow window, open **…** (**Alert actions**) beside the refresh button for **Auto refresh**, **Explain trace** and **Create incident**, subject to your permissions. The circular arrow still refreshes the inbox directly.

![Classic inbox sorted by priority with silenced, acknowledged and firing P1 groups](../images/ui-2.7.1/alerts.png)

Read the status text and icon separately from the red P1 badge. **Firing** is amber, **Acknowledged** blue, **Resolved** green and **Silenced** gray. The clock marks **Shelved**. Check the ID and team again before acting, especially after filtering or selecting multiple groups.

- The refresh button checks both the inbox and P1. Auto refresh runs every 30 seconds when enabled. Each area shows its own last successful check. If a refresh fails, the previous value may be stale. A dash means no value is available. Retry in the same team before relying on the count.
- **Order held** means that moving rows would interrupt your work. Existing rows can still change status. Finish scrolling, close expanded details or the preview, and move the pointer and keyboard focus away from the table to let pending changes settle.
- The **Alert recipient** handles the technical group. The **Incident owner** coordinates the response. Confirm which record you are editing before changing an assignment.

### Alert drawer and bulk actions

Open a group by ID. Its drawer opens on the right on wide screens and fills the screen on phones. Read-only users do not see response buttons or bulk selection checkboxes.

For example, select three groups and choose **Acknowledge**. If two requests conflict, check the IDs in the result. The successful group is no longer selected. Refresh and retry only the groups that still need action. Recheck the selection if permissions or statuses change before confirmation. Switching filters mid-operation stops the remaining requests without undoing completed ones.

### Cross-check open P1 groups via the API

```http
GET /api/alert-groups?priority=p1&status=firing&status=acknowledged&status=silenced&team_id=5&page=1&page_size=25&sort=activity&order=desc
```

Replace 5 with the selected team ID. Omit `team_id` for all accessible teams. Compare `summary.total` with the open count, not the length of `items` on the first page.

## Searching alerts

The search field matches text in group and child alert fields, including label values.
For example, `rack7` finds that value even when it appears only in labels.

Use `label=value` for an exact, case-sensitive match on a label in the group's common
labels or any child alert. For example, `alertgroup=NET_GOBGPD_GROUP` matches that
label only; the same text in a title, payload or grouping key does not count.
Dots and slashes in label names are literal, so `app.kubernetes.io/name=api` looks
for that complete key, not a nested JSON path.

Spaces around `=` are ignored. Use double quotes for values containing leading or
trailing spaces: `team="Platform Ops"`, `rack=" padded "`. Quoted values use JSON
escaping, for example `note="rack \"seven\""`. `rack=""` (or `rack=`) matches an
empty string, not a missing or null label. Numeric and boolean label values can be
searched as text, for example `priority=2` and `enabled=true`.

### Combine labels in Alerts

Select **Labels**, type `alertgroup=NET_GOBGPD_GROUP AND priority=2` and press **Enter**
or **Search**. To match either alert name, try `alertname=HighCPU OR alertname=HighMemory`.
If you already pasted the expression into regular search, select **Labels** and press **Enter**.

In **Labels** mode, start typing a key or type `key=` for values. Suggestions match
the prefix exactly, including case. They show up to 20 examples from the latest 200
alerts you can read for the selected team and services. You can always type other values.

Tap a suggestion or select it with **↑** or **↓** and press **Enter**. Choosing a key
adds `=`. Choosing a value adds quotes when needed. After a condition, type a space
to see `AND` and `OR`. Press **Enter** without a highlighted suggestion or use **Search**
to run the query. **Esc** closes the suggestions. With the list closed, **Esc** cancels edits.

The applied filter appears below the search bar. Editing a draft leaves the current results
in place during refresh. If the expression is invalid, correct
the indicated character or cancel. A successful search starts on the first page, keeps your
other filters and sorting, and updates the link. **Reset** clears all inbox filters.

On `GET /api/alert-groups`, set `search_mode=labels` and pass the expression in `search`.
For example, `env=prod AND (alertname=HighCPU OR alertname=HighMemory)` finds groups where
one child alert has both the production label and one of the two names. Resolved children
also count. Each matching group appears once. The status filter applies to the group.

`AND` takes precedence over `OR`. Operators are case-insensitive. Keys and values are
case-sensitive. Quote empty values, spaces, parentheses, quotes and backslashes using
JSON strings, for example `rack=""` and `note="failover AND zone=eu"`.
The limits are 300 characters, 20 conditions and five levels of parentheses.
Syntax errors return HTTP 400 with a one-based character position after trimming
outer whitespace. Omit `search_mode` to keep the original search behavior.

### Search from an alert group

Select a common label on **Summary**. For a child alert, open **Alerts** and expand
**Labels** for that alert. You can do this with Viewer access.

- **Search** opens the first page of matching groups with your other filters and sorting.
  Confirm before replacing a text search. Apply or cancel unfinished edits first.
- With a label search applied, **Add with AND** and **Add with OR** extend that search.
  For example, adding `region=eu` with AND to `env=prod OR env=stage` produces
  `(env=prod OR env=stage) AND region=eu`. Both conditions must match the same child.
- **Copy condition** copies a single expression with quoting and escaping.
  **Copy JSON** copies the entire set of common or child labels, including values
  such as arrays and objects that cannot be searched as individual conditions.

### Sharing searches and switching versions

Links with `search_mode=labels` require IncidentRelay 2.7.2 or later. Update all API
instances before serving the new interface. During a rollback, clear the label search
before switching versions. If an older client restores the expression as plain text,
open `/alerts` without the query string, clear the search field and reload. **Reset**
also clears the other filters. A saved link still contains the original expression.

### Label suggestions API

Use `GET /api/alert-groups/label-suggestions?prefix=app.` for label names or
`GET /api/alert-groups/label-suggestions?key=env&prefix=pr` for values of one label.
The response contains strings, for example `{"items":["prod","preprod"]}`. Prefix matching
is case-sensitive and preserves spaces. The endpoint requires alert read access
(`alerts:read` for API tokens). It returns HTTP 403 for an inaccessible team.

Use `team_id` and repeat `service_id` to narrow the sample before selecting the 200 most
recently seen child alerts in readable, unmerged groups within the active group.
The API returns up to 20 suggestions ordered by frequency, then text. A busy service
can fill the entire sample. You can still search for other labels or enter an expression
manually if suggestions are unavailable.

## Main terms

| Term | Meaning |
| --- | --- |
| Alert group | Incident-level object shown on the Alerts page. |
| Child alert | Concrete incoming signal inside an alert group. |
| `dedup_key` | Identifies one concrete alert and is used to update the same child alert. |
| `group_key` | Identifies which child alerts belong to the same alert group. |
| `group_by` | Route setting that controls which fields are used to build `group_key`. |
| Merge | Manual operation that moves child alerts from one group into another group. |

## Deduplication vs grouping

Deduplication and grouping solve different problems.

`dedup_key` updates the same concrete alert. If the same alert is received again with the same `dedup_key`, IncidentRelay updates the existing child alert instead of creating a new child alert.

`group_key` joins several related child alerts into one alert group. If two alerts have different `dedup_key` values but the same `group_key`, they become different child alerts inside the same alert group.

Example:

```json
{
  "labels": {
    "alertname": "DiskFull",
    "severity": "critical",
    "instance": "host1"
  },
  "fingerprint": "disk-full-host1-var"
}
```

and:

```json
{
  "labels": {
    "alertname": "DiskFull",
    "severity": "critical",
    "instance": "host2"
  },
  "fingerprint": "disk-full-host2-var"
}
```

With route `group_by = ["alertname", "severity"]`, both alerts are placed into the same group because they share `alertname=DiskFull` and `severity=critical`.

With route `group_by = ["alertname", "severity", "instance"]`, they are placed into different groups because `instance` differs.

## Default grouping

If a route does not define `group_by`, IncidentRelay uses the default grouping:

```text
alertname
severity
```

The group key is also scoped by source, team, route, and service. This prevents unrelated routes or services from accidentally merging into the same group even when labels look similar.

## Configuring route `group_by`

Route `group_by` accepts a list of field names.

Recommended examples:

```json
["alertname", "severity"]
```

Group by alert name and severity. This is useful for host fan-out alerts where many hosts report the same problem.

```json
["alertname", "severity", "instance"]
```

Group by alert name, severity, and instance. This keeps each host in a separate group.

```json
["alertname", "severity", "mountpoint"]
```

Group disk alerts by mountpoint while still allowing several instances to be combined if that is expected by the team.

Supported field forms:

| Form | Example | Meaning |
| --- | --- | --- |
| Plain label name | `alertname` | Reads from labels first, then annotations, then top-level alert data. |
| Explicit label path | `labels.instance` | Reads from alert labels. |
| Explicit annotation path | `annotations.summary` | Reads from alert annotations. |
| Explicit payload path | `payload.trigger.id` | Reads from normalized payload. |
| Built-in scope | `source`, `team`, `route`, `service` | Uses routed IncidentRelay metadata. |

## Alert group lifecycle

### Firing

A new group starts as `firing` when at least one child alert is firing.

If another child alert is added to the same group, counters are recalculated and the group remains `firing`.

### Acknowledged

Acknowledging an alert group marks the group as `acknowledged`.

Child alerts are not individually acknowledged. This is intentional: the operator acknowledges the incident-level group, not every raw monitoring signal.

Acknowledgement also cancels queued `notification`, `reminder`, and `escalation` deliveries that were scheduled before the ACK. Workers re-check persisted group status before sending firing-only notifications, so stale scheduler state does not page an already acknowledged incident.

A new child alert normally reopens an acknowledged group as `firing`. There is one correlation-specific exception: when the route groups **only** by a non-empty `incident_key` (or `labels.incident_key`), a new child with the same key preserves `acknowledged` if it cannot raise the effective incident priority. A genuine priority increase still reopens the group and starts a fresh escalation cycle.

### Resolved

Resolving an alert group resolves all child alerts in the group.

When incoming resolved payloads are received for existing child alerts, the group is resolved only when all child alerts are resolved.

An orphan resolved payload does not create a new group.

## Comments

Alert details include a Comments section for responder notes.

Comments can be used for investigation context, handover notes, mitigation details, links to dashboards or tickets, and post-resolution follow-up.

Read more: [Alert comments](alert-comments.md).

### Merged

A merged source group is marked as `merged` and points to the target group. Child alerts from the source group are moved into the target group.

Merged groups are hidden from the normal alert list unless the API/UI explicitly asks to include them.

## Group notifications

Alert groups support delayed and batched notifications.

The first firing notification can be delayed by `ALERT_GROUP_WAIT_SECONDS`. This gives IncidentRelay time to collect several child alerts into one group before notifying users.

Updates after the first notification are rate-limited by `ALERT_GROUP_INTERVAL_SECONDS`.

If a group resolves before the first notification is sent, IncidentRelay clears the pending firing notification and does not send noisy stale notifications.

If a group was already notified and then resolves, IncidentRelay sends the resolved notification immediately.

Relevant settings:

```ini
[alerts]
alert_group_wait_seconds = 30
alert_group_interval_seconds = 300
alert_group_notification_check_interval_seconds = 10
alert_group_notification_batch_size = 100
```

## Manual AlertGroups

Manual AlertGroups allow responders and editors to create a technical alert episode directly from the UI or API when a problem is known before an external monitoring system sends an alert.

A manual AlertGroup is stored as one technical AlertGroup with one child Alert:

- alert group `source` is `manual`;
- child alert `source` is `manual`;
- status starts as `firing`;
- acknowledge, resolve, shelving, responders, stakeholders, comments, priority and timeline work the same way as for integration-created alert groups.

Manual AlertGroups do not require an intake route. The creator selects the team directly, and may optionally select a service.

If a service is selected, IncidentRelay can use the service ownership, default rotation, escalation policy and notification policy. Route channels are not used for route-less manual AlertGroups.

### Permissions

A user may create a manual AlertGroup for a team when they are one of:

- global admin;
- group editor or group admin for the team group;
- team manager;
- team responder.

Viewers cannot create manual AlertGroups.

### API example

```bash
curl -X POST https://incidentrelay.example.com/api/alert-groups \
  -H "Authorization: Bearer TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "team_id": 12,
    "service_id": 34,
    "title": "Storage API is unavailable",
    "message": "Customers are receiving 5xx from storage-api.",
    "severity": "critical",
    "priority": "p1",
    "notify": true
  }'
```

Notification behavior

When notifying is true, IncidentRelay schedules the normal alert group notification. For route-less manual AlertGroups, delivery is resolved through the selected service notification policy.

If no service is selected, or the selected service has no matching notification policy rule, the AlertGroup is still created but no notification target may be found.

## Manual merge

Manual merge is useful when two groups were created separately but actually describe one incident.

The UI can merge selected alert groups. The target is the group that remains visible. Child alerts from other groups are moved into the target group.

API example:

```bash
curl -X POST https://incidentrelay.example.com/api/alert-groups/101/merge \
  -H "Authorization: Bearer TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "source_group_ids": [102, 103],
    "reason": "Same customer-facing incident"
  }'
```

Response is the target alert group with recalculated counters.

## AlertGroup API

IncidentRelay 2.3 exposes technical AlertGroups only under `/api/alert-groups`. The old `/api/alerts` path is removed as part of the intentional 2.3 breaking API split.

The `id` field is always an AlertGroup id. Details are available at:

```text
GET /api/alert-groups/{id}
```

See [IncidentRelay 2.3 API migration](../incidents/api-migration-2.3.md) for the complete endpoint mapping.

## API examples

### List groups

```bash
curl -H "Authorization: Bearer TOKEN" \
  "https://incidentrelay.example.com/api/alert-groups?status=firing&severity=critical"
```

### Get group details

```bash
curl -H "Authorization: Bearer TOKEN" \
  "https://incidentrelay.example.com/api/alert-groups/101"
```

The detail response contains:

```json
{
  "type": "alert_group",
  "id": 101,
  "status": "firing",
  "alert_count": 2,
  "firing_count": 2,
  "alerts": [
    {
      "type": "alert",
      "id": 501,
      "status": "firing",
      "dedup_key": "disk-full-host1-var"
    },
    {
      "type": "alert",
      "id": 502,
      "status": "firing",
      "dedup_key": "disk-full-host2-var"
    }
  ]
}
```

### Acknowledge group

```bash
curl -X POST https://incidentrelay.example.com/api/alert-groups/101/acknowledge \
  -H "Authorization: Bearer TOKEN" \
  -H "Content-Type: application/json" \
  -d '{}'
```

### Resolve group

```bash
curl -X POST https://incidentrelay.example.com/api/alert-groups/101/resolve \
  -H "Authorization: Bearer TOKEN" \
  -H "Content-Type: application/json" \
  -d '{}'
```

## Alert analytics

Open **Alerts → Alert analytics** and select a team and a 7, 30 or 90 day period.

- **Compared with the previous period** compares adjacent windows of equal length. Selecting 7 days compares the last 7 days with the 7 days immediately before them. Values show absolute and percentage changes. ACK rate changes are percentage points. When the previous value is zero, there is no percentage baseline.
- **When alert groups start** shows new groups by weekday and hour. Choose a timezone using the selector. Values are totals over the period. DST is respected: both occurrences of a repeated local hour contribute to the same cell.
- **Largest increases in alert noise** compares saved child-alert occurrences by exact name, ranked by absolute increase. Repeated webhook updates to an existing child alert are not separate occurrences. Zero in the previous window does not necessarily mean a new alert rule.

Click a period value, a non-empty heatmap cell, an alert name or an occurrence count. **Matching alert groups** opens on the same page with the exact period, team, name and local-hour selection, and pagination. Click a group title to open its detail page. Several occurrences can belong to one group; the occurrence column counts only matches within the selected period. A message explains occurrences with no accessible parent group.

MTTA/MTTR use eligible groups created in the window with ACK/resolution before its end. The sample size is shown. Currently maintenance- or orchestration-suppressed groups are excluded from response metrics. Open-now counters are not compared with a historical value.

Windows include their start and exclude their end: `[since, until)`. Calculations use retained records and their currently saved lifecycle timestamps, not historical snapshots. Reopening, merging and retention cleanup can change past results. A short history or small sample limits comparisons. Selection is a fresh read: records may change after a chart was loaded.

`GET /api/alert-groups/analytics?days=7&timezone=Europe%2FMoscow` adds `comparison`, `heatmap` and `noise_growth` to the existing response. `GET /api/alert-groups/analytics/selection` takes the returned `since`/`until`, `metric`, optional `team_id`, exact `alertname` for occurrences, or `weekday` (Monday = 0), `hour` and `timezone` for new groups. It supports `page` and `page_size` (1–100), with a maximum window of 365 days and the same access checks.

## Troubleshooting

### Alerts are not grouped

Check the route `group_by` value. If `instance`, `pod`, `container`, or another high-cardinality label is included, IncidentRelay may create one group per host or per pod.

### Unrelated alerts are grouped

Add more fields to route `group_by`, such as `instance`, `mountpoint`, `service`, or another label that separates incidents for the team.

### The group was acknowledged but became firing again

A new child alert normally reopens the acknowledged group. If the route groups only by `incident_key`, same-key children preserve ACK unless they can raise effective incident priority. If such a group reopened, check whether the incoming child had a higher priority, the key was empty/different, grouping used additional fields, or orchestration overrode the group key.

### A resolved notification was not sent

If the group resolved before the first delayed notification was sent, IncidentRelay intentionally skips both firing and resolved notifications to avoid noise.

### A group disappeared after merge

The source group was marked as `merged`. Open the target group to see moved child alerts.

## Shelving

A responder can temporarily shelve one open AlertGroup without changing `firing`/`acknowledged` technical status. Shelving pauses notification/update/reminder/escalation work, while ingestion and impact calculation continue. See [Alert shelving](shelving.md).
