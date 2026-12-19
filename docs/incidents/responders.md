---
title: Incident Responders
description: Responder requests, concrete participants and conflict handling in 2.5.
---

# Responders and participants

In 2.5 both responder requests and concrete operational assignments belong to
Incident. The operational assignee is separate from the participant list.

## Request help

In the Incident workspace, open **Participants → Request help from another team**.
Select an active team in the same group, add an optional message and submit.
This section shows the status of each request and who accepted it.

Active responders and managers of the invited team receive the request in the
notification center. Browser push reaches subscribed devices. When SMTP is
configured, members with a profile email address also receive an email.
Both links open the invitation. A team member can accept or decline it without
membership in the owning team. Opening the full Incident requires its usual read permission.

```http
POST /api/incidents/17/responders
Content-Type: application/json

{"target_type":"user","target_user_id":42,"message":"Check database health","expires_after_minutes":30}
```

The other target types are `team`, `rotation` and `escalation_policy`. Supply
exactly one matching `target_*_id`. `message` is at most 2,000 characters;
`expires_after_minutes`, when supplied, is 1–10,080. A successful request returns
`201` and a responder record with its target, status, actors and timestamps.
A second request for a target with a pending or accepted request returns `409`.

`GET /api/incidents/17/responders` lists requests. To act on one:

```http
PUT /api/incidents/17/responders/8
Content-Type: application/json

{"status":"accepted","response_message":"Investigating now"}
```

The request progresses from `requested` to `accepted`, `declined` or `expired`;
an accepted request can become `resolved`. The API checks target eligibility and
Incident access. Accepting a team/rotation/policy request records a concrete user.
Concurrent accept/expire/role operations are serialized. Repeating the same
permitted transition is idempotent; a different actor cannot take over an accepted
request. Expiration or assignment conflicts return `409`; invalid transitions
return `400`. `response_message` is limited to 2,000 characters.

[Notification Center](notification-center.md) exposes actionable pending requests.
Delivery is queued durably; email and browser push retry independently. A `201`
confirms a saved request, not that a recipient has received it. See
[delivery guarantees](stakeholders.md#delivery-and-retries).

## Assign a participant directly

Choose the person's responsibility in the incident first. Use **Find on-call users by role**
to look up a different duty, including a custom team role. For example, choose **Responder**
and look up the team's database duty. The list shows the matching schedules and the time
of the lookup. Changing the duty clears the previous selection. Confirm the people you want
to add. Their responsibility in this incident stays **Responder**.

The assignment options API returns `duties` with current users and their schedules,
`default_duties` with the suggested duty ID for each position, and the evaluation time `at`.

In the Incident workspace, **On call now** lists people working the relevant duty. The assignee uses the owning team's `primary` schedule. Responders and communications contacts use `incident_responder` and `customer_communications`. The commander uses the coordination team and duty saved at declaration. Overlapping schedules list each person once. You can also select a person manually. A shift change updates the suggestions and preserves existing assignments.

If only one person is available for the role, their name appears automatically. Click **Add participant** to confirm. When several people are available, choose one commander or use the checkboxes to add up to 100 responders or communications contacts together.

API clients can read the suggestions from `GET /api/incidents/17/assignment-options` and submit `{"user_ids":[42,43],"role":"responder"}` to `POST /api/incidents/17/participants/batch`. If any assignment conflicts or a person is ineligible, the entire batch is rolled back.

```http
POST /api/incidents/17/participants
Content-Type: application/json

{"user_id":42,"role":"commander"}
```

Roles are `commander`, `responder` and `communications`. The user must be active
and belong to the Incident's group. There can be one active commander and one
active assignment per user/role pair. A user may hold different roles.
Creation returns `201`; a conflicting or
duplicate assignment returns `409`. This does not send a responder invitation.

To fill an incident role automatically, add [`assign_incident_participant`](../usage/event-orchestration.md#assign-on-call-users-to-an-incident)
to an orchestration rule. The system checks coverage at assignment time. A shift change
does not replace the people assigned to an incident.

`GET /api/incidents/17/participants` lists accepted assignments. Remove one with
`DELETE /api/incidents/17/participants/<participant_id>` (`204`). This resolves the
assignment and retains its history; repeating removal returns `404`.

Reads require Incident team read access. Writes require response access and an
authenticated actor. Participant, timeline and audit changes commit together.
Assignment does not grant the target new team access or alter technical ACK state.

## Upgrading integrations

Use Incident IDs and `/api/incidents/...` paths. The current 2.5 code does not
register the former AlertGroup responder routes. See the
[breaking API change](release-notes-2.5.md#compatibility-decision).
