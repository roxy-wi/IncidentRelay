from app.modules.db import groups_repo


def get_profile_groups(user):
    """Return selectable groups, including implicit administrator access."""
    memberships = groups_repo.list_user_groups(user.id)
    if not user.is_admin:
        return memberships

    by_group = {membership.group_id: membership for membership in memberships}
    return [
        by_group.get(group.id) or {
            "id": None,
            "group_id": group.id,
            "group_slug": group.slug,
            "group_name": group.name,
            "role": "admin",
            "active": True,
        }
        for group in groups_repo.list_groups(active_only=True)
    ]
