---
title: Incident Management
description: Incident collaboration, team duties, automated response and technical AlertGroup boundaries.
---

# Incident management

IncidentRelay separates technical signals from operational response:

```text
Alert -> AlertGroup -> optional Incident
```

An AlertGroup owns grouping, source state, ACK/resolve, escalation, technical
assignment and technical comments. An Incident owns its workflow, operational
assignee, commander/responders, stakeholders, comments, affected services,
root cause and resolution summary.

An AlertGroup can exist without an Incident. An Incident can exist without an
AlertGroup and can link several groups without merging their technical history.
Resolving a technical group does not automatically resolve or close the Incident.
A linked group reopening can move a `resolved` or `monitoring` Incident back to
`investigating`; explicit closure remains an operational decision.

## Hand over an incident

Open **Incidents**, choose the incident by ID and confirm its team and service in **Incident details**. Check the workflow status next to the title before handing over.

![Journal in dark mode showing the timeline, incident owner and two open linked P1 groups](../images/ui-2.7.1/incident.png)

1. Compare **Open P1** with **Linked P1**. The [team-wide count](../usage/alerts.md) is 3 in the example. Two open P1 groups are linked to this incident. **Alerts** lists all four visible linked groups, including other priorities or states. If the links fail to load, refresh before drawing conclusions.
2. Confirm the **Incident owner** in **Incident details**. Irene Reed coordinates the incident. Alex Parker is the **Alert recipient** for group #1, `HighErrorRate`. Reassigning the incident leaves that technical assignment in place.
3. Review **Timeline** for events and **Comments** for the operational discussion. Record the next action and who will take it. Use **Alerts** to follow a group ID for technical work. Check affected services and participants before changing the workflow status or closing the incident.

### Recover from an interrupted update

If a comment submission loses its connection, the text stays in the editor. The draft lives only in this page, so do not reload the browser tab. Use the workspace to refresh the **comments**, not just the incident details. If the comment already appears in the discussion, do not send it again. Otherwise review the text and retry.

If another responder edited the incident and the server returned `409`, compare the refreshed fields with your edits before saving. If a status change lost its response, check the current status and timeline first.

## Workspace and APIs

The workspace at `/incidents/<id>` brings together the workflow, assignments,
stakeholders, comments, affected services and activity. Read access and response
permissions are checked on the server. Linked groups and service resources are
also filtered by their owning team's access rules.

- `/api/alert-groups` manages technical AlertGroups.
- `/api/incidents` manages operational Incidents. These IDs are not interchangeable.
- `/api/incidents/<id>/activity` combines operational records with readable,
  currently linked technical records. Entries retain their source and author;
  comments appear once. `limit` is 1–500, default 200, newest first, without paging.
- `/api/incidents/<id>/comments` contains only operational comments.
- `/api/incidents/<id>/affected-services` exposes service links, runbooks,
  readable dependencies and aggregate impact. Hidden dependency details stay hidden.

The Incident detail response supplies `row_version`. Send it when changing Incident
fields, status or assignee. On `409`, reload the current record and reconcile your
edit before retrying. Collaboration actions have their own conflict rules.
Workspace and collaboration timestamps use explicit UTC; the UI formats local time.

## AlertGroup link types

On the **Alerts** tab, a responder can choose the link type when adding a group
or change it using the selector next to an existing group. Use `primary` for the
main signal, `related` for additional context, `symptom` for an observed effect
and `duplicate` for a group that reports the same problem. Only one active link
per Incident can be primary. An AlertGroup can belong to at most one open Incident.

Choosing **Link** or **Unlink** opens a preview with the Incident, the AlertGroup and the link type.
Confirm to apply the change. Unlinking keeps the group's technical history and records the removal
in the Incident activity. If another operator changes the link while the preview is open, reload
the Incident and review the current association.

API clients can send the observed Incident `row_version` in the link POST body. For DELETE, pass
`link_id` and `row_version` as query parameters to guard against removing a replacement link.

To edit an active link, send `PATCH /api/incidents/{incident_id}/alert-groups/{group_id}`
with the link's `id` as `link_id`, its `incident_row_version` as `row_version`, and
the new `relation_type`. A successful edit keeps the link ID and original creator
and records both types in the Incident activity and audit log. The response
contains the updated link and Incident version. On `409`, reload the Incident and
links before retrying. Closed and cancelled Incidents cannot be edited this way.

### Merging linked alert groups

When you merge groups from **Alerts**, their open Incident link follows the target group.
If several groups belong to the same Incident, the target keeps a single link. A `primary`
link takes precedence. Otherwise the target keeps its own type, or inherits the oldest
source link’s type if it had no link. Former links stay in the history.

Groups linked to different open Incidents return a conflict (HTTP 409). Review their
links and unlink the incorrect association before retrying. A resolved Incident counts
as open until it is closed. Links to closed or cancelled Incidents remain on the original
groups. Before reopening a closed Incident, unlink any groups that have since been merged.

### Merge two Incidents

Open the Incident you want to close. Under **Operations**, expand **Merge incidents**,
find the Incident to keep by title or ID, and preview the merge. Both must be open
and owned by the same team. Review the AlertGroups, affected services and pending
help requests. If both have a primary AlertGroup, confirm that the target keeps its
primary and the source group becomes related. If the preview expires, refresh it.

Confirmation transfers the links and expires pending requests on the source.
The source remains available at its original URL with its comments, participants,
history and a link to the current canonical Incident. Both timelines record the merge.

### Split an Incident

When two problems need separate investigation, open **Operations → Split incident**.
Enter a title and select at least one linked AlertGroup or affected service.
Choose **Preview transfer** and check the names, links and relation types.
Choose **Create incident and move links** to open the new Incident on the same team.

The original Incident keeps its status, primary service, participants and comments.
Only the selected links move. Each AlertGroup keeps its relation type, alerts,
history, routing, notifications and escalation. Both timelines link to the other Incident.
The action requires responder access to the Incident and selected resources.

For the API, send `title`, `alert_group_ids` and/or `service_ids` to
`POST /api/incidents/{incident_id}/split/preview`. Use the IDs of the groups and services.
Send the same fields and the returned `preview_token` to
`POST /api/incidents/{incident_id}/split`. Success returns HTTP 201 and both
Incident IDs. On HTTP 409, reload the Incident and check its activity before
previewing again. A repeated confirmation cannot create another Incident.

## Classifying an AlertGroup

Open the AlertGroup and choose **Classify**. Select an outcome and optionally add a note.
For **Duplicate**, select the canonical AlertGroup or Incident. For **Incident**,
link an existing open Incident in the same team or explicitly choose to create one.
Clearing the assessment keeps the Incident and its operational link. The technical status,
acknowledgement and escalation continue independently.

If the selected group is already a duplicate, open its classification and select the original
group or Incident it references. If someone changes the assessment while you edit, your draft
stays in the form until you choose **Reload current assessment**. Compare the saved assessment
with your intended change before submitting again.

Read `GET /api/alert-groups/{id}/classification` for the current assessment and its
`version` (initially 0). Send that version with `PUT`, for example
`{"version":0,"classification":"false_positive","note":"Threshold corrected"}`.
Use `DELETE /api/alert-groups/{id}/classification?version=N` to clear it. A conflicting edit
returns 409 with `reason: version_changed`. The technical timeline and audit record each change.

Personal API tokens need `alerts:write` to change a classification. Creating an Incident
from an AlertGroup or linking it to an existing Incident during classification also requires `incidents:write` and
responder access to the owning team. Selecting an existing target requires read access
to its team and the corresponding scope (`alerts:read` or `incidents:read`).
To fetch the active Incident via `GET /api/alert-groups/{id}/incident`, grant both read scopes.

The Alerts list shows the outcome next to the group title. Use the **Classification** filter
to select one or more outcomes. **Unclassified** includes groups whose assessment was cleared.
The API applies the same filter before pagination, for example
`GET /api/alert-groups?classification=false_positive&classification=none`.

In **Teams**, edit the owning team and set **Alert classification**. **Optional** is the
default. **Off** makes existing assessments read-only. **Required before manual resolution**
requires an assessment when resolving a group in the UI, via the API or from a notification.
A manual resolve without an assessment returns HTTP 409 with code `classification_required`.
Classify the group and retry the action.

Recovery from the alert source still resolves the group. In **Alerts → Classification → Needs review**,
you can find resolved groups without an assessment whose team currently requires classification.
This includes older groups when a team first enables the policy. Saving an assessment removes
the group from this view. The corresponding API filter is `classification=review_required`.

The 2.6 migration creates the `alert_group_review` table. Existing groups start unclassified.
Downgrade of this migration is supported while the table is empty.

## Reading

1. [2.5 release notes and release gates](release-notes-2.5.md)
2. [2.4 → 2.5 collaboration migration](collaboration-migration-2.5.md)
3. [Responders and participants](responders.md)
4. [Stakeholders and delivery](stakeholders.md)
5. [Service default stakeholders](../services/default-stakeholders.md)
6. [Technical alert comments](../usage/alert-comments.md)
7. [2.3 API migration](api-migration-2.3.md) and [long-term roadmap](../architecture/incident-management-v2.md)
