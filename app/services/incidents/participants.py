"""Resolve on-call people and record manual or rule-based Incident assignments."""

from peewee import IntegrityError

from app.db import database_proxy as db
from app.modules.common import utc_now
from app.modules.db import incident_core_repo, incidents_repo, rotations_repo, users_repo
from app.modules.db.models import IncidentResponder, OnCallRole, Team, TeamUser, User, UserGroup
from app.services.authorization import authorize_team
from app.services.incidents.coordinator import available_roles
from app.services.incidents.core import (
    IncidentConflictError, IncidentValidationError, _audit, _require_link_responder,
    mutable_incident,
)
from app.services.calendar_service import utc_isoformat
from app.services.oncall import coverage_person, current_coverage, current_users_by_role
from app.services.orchestration.publication import is_current_action


TEAM_DUTIES = {"responder": "incident_responder", "communications": "customer_communications"}


def assignment_options(incident, actor):
    """Suggest eligible people using the Incident's saved coordinator duty."""
    duties = {
        "assignee": (incident.team_id, "primary"),
        **{position: (incident.team_id, slug) for position, slug in TEAM_DUTIES.items()},
    }
    coordinator = incident.coordinator or {}
    duties["commander"] = (coordinator.get("team_id"), coordinator.get("role"))
    now = utc_now()
    result = {
        "on_call": {key: [] for key in duties}, "members": [], "coordinator_members": [],
        "duties": [], "default_duties": {}, "at": utc_isoformat(now),
    }
    if not incident.team_id or not incident.team.group_id:
        return result

    group_id = incident.team.group_id
    teams = Team.select().where(
        Team.id.in_({team_id for team_id, _ in duties.values() if team_id}),
        Team.group == group_id, Team.active, Team.deleted == False,
    ).order_by(Team.id)
    for team in teams:
        if not authorize_team(actor, team.id, "oncall"):
            continue
        team_duties = {
            position: slug for position, (team_id, slug) in duties.items()
            if team_id == team.id and slug
        }
        scheduled = current_coverage(rotations_repo.list_rotations(team_id=team.id, enabled_only=True), now)
        member_ids = set()
        if authorize_team(actor, team.id, "read"):
            memberships = TeamUser.select(TeamUser.user).where(
                TeamUser.team == team.id, TeamUser.active,
            )
            member_ids = {row.user_id for row in memberships}
        eligible_ids = member_ids.union(*scheduled.values())
        users = list(users_repo.build_users_by_group_ids_query([group_id]).where(User.id.in_(eligible_ids)))
        roster = result["members" if team.id == incident.team_id else "coordinator_members"]
        for user in users:
            person = {"id": user.id, "username": user.username, "display_name": user.display_name}
            if user.id in member_ids:
                roster.append(person)
        for duty in OnCallRole.select().where(OnCallRole.team == team.id).order_by(OnCallRole.id):
            matches = scheduled.get(duty.slug, {})
            people = [coverage_person(user, matches[user.id]) for user in users if user.id in matches]
            result["duties"].append({
                "id": duty.id, "slug": duty.slug, "name": duty.name,
                "team_id": team.id, "team_name": team.name, "users": people,
            })
            for key, slug in team_duties.items():
                if duty.slug == slug:
                    result["default_duties"][key] = duty.id
                    result["on_call"][key] = people
    return result


def assign_participants(incident_id, user_ids, role, *, actor, api_token_id):
    """Create all assignments and audit entries together under the Incident lock."""
    with mutable_incident(incident_id) as incident:
        actor = _require_link_responder(actor, incident.team_id)
        active_users = User.select(User.id).where(User.id.in_(user_ids), User.active, User.deleted == False)
        if active_users.count() != len(user_ids):
            raise LookupError("User not found")
        if incident.team_id:
            members = UserGroup.select().where(
                UserGroup.group == incident.team.group_id, UserGroup.active, UserGroup.user.in_(user_ids),
            )
            if members.count() != len(user_ids):
                raise IncidentValidationError("User is outside Incident group")
        return [
            _add_participant(incident, user_id, role, actor_id=actor.id, api_token_id=api_token_id)
            for user_id in user_ids
        ]


def _add_participant(incident, user_id, role, *, actor_id, api_token_id=None, automation=None):
    """Persist one accepted assignment and its history under the parent's write lock."""
    if incidents_repo.has_participant_conflict(incident.id, user_id, role):
        raise IncidentConflictError("Participant role already assigned")
    try:
        with db.atomic():
            row = IncidentResponder.create(
                incident=incident, target_user=user_id, target_type="user",
                role=role, status="accepted", requested_by=actor_id,
                accepted_by=actor_id, responded_at=utc_now(),
            )
    except IntegrityError as exc:
        if incidents_repo.has_participant_conflict(incident.id, user_id, role):
            raise IncidentConflictError("Participant role already assigned") from exc
        raise
    data = {"participant_id": row.id, "user_id": user_id, "role": role, **(automation or {})}
    incident_core_repo.create_event(incident.id, "participant_added", user_id=actor_id, data=data)
    _audit("incident.participant_add", incident, user_id=actor_id, api_token_id=api_token_id,
           source="orchestration" if automation else "api", data=data)
    return row


def _duty(group_id, team_id, coordinator, position, action):
    roles = available_roles(group_id)
    if action.get("on_call_role_id"):
        return roles.where(OnCallRole.id == action["on_call_role_id"]).first()
    if position == "commander":
        if not coordinator or not coordinator.get("role_id") or not coordinator.get("team_id"):
            return None
        # A coordinator can come from another team. Keep the saved team and role together.
        return roles.where(OnCallRole.id == coordinator["role_id"],
                           OnCallRole.team == coordinator["team_id"]).first()
    return roles.where(OnCallRole.team == team_id, OnCallRole.slug == TEAM_DUTIES[position]).first()


def _candidates(group_id, team_id, coordinator, position, action, at, incident):
    if incident and IncidentResponder.select().where(
        IncidentResponder.incident == incident.id, IncidentResponder.role == position,
    ).exists():
        # A manual removal, a request for help or a previous shift is also a decision.
        return "preserved", None, []
    duty = _duty(group_id, team_id, coordinator, position, action)
    if not duty:
        return "no_duty", None, []
    ids = current_users_by_role(duty.team_id, [duty.slug], at=at)[duty.slug]
    user_ids = []
    if ids:
        eligible = users_repo.build_users_by_group_ids_query([group_id]).where(User.id.in_(ids))
        user_ids = list(eligible.select(User.id).scalars())
    if not user_ids:
        return "no_coverage", duty, []
    if position == "commander" and len(user_ids) > 1:
        return "ambiguous", duty, []
    return "would_assign", duty, user_ids


def preview_assignments(actions, group_id, team_id, coordinator, incident=None):
    """Describe coverage without writing or exposing a private schedule in a trace."""
    at = utc_now()
    result = {}
    for role, action in actions.items():
        outcome, _, users = _candidates(group_id, team_id, coordinator, role, action, at, incident)
        result[role] = {"outcome": outcome, "count": len(users)}
    return result


def assign_on_call(incident, actions, group_id):
    """Apply published roles once to a newly created or already locked Incident."""
    at = utc_now()
    result = {}
    for role, action in actions.items():
        if not is_current_action(action, group_id):
            result[role] = {"outcome": "unavailable"}
            continue
        outcome, duty, users = _candidates(
            group_id, incident.team_id, incident.coordinator, role, action, at, incident,
        )
        if users:
            metadata = {
                **action, "source": "orchestration", "action": "assign_incident_participant",
                "on_call_role_id": duty.id, "on_call_team_id": duty.team_id,
            }
            for user_id in users:
                _add_participant(incident, user_id, role, actor_id=None, automation=metadata)
            outcome = "assigned"
        result[role] = {"outcome": outcome, "count": len(users)}
    return result
