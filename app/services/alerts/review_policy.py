"""Apply a team's classification policy to technical alert groups."""

from app.modules.db.models import AlertGroupReview


class ClassificationRequired(ValueError):
    """The operator must classify this group before resolving it."""

    user_message = "Classify the alert group in IncidentRelay before resolving it."

    def __init__(self):
        super().__init__(self.user_message)


def classification_policy(group):
    """Groups without an owning team use optional classification."""
    return group.team.classification_policy if group.team_id else "optional"


def require_classification_for_resolution(group):
    """Check the current assessment while the caller holds the AlertGroup lock."""
    if classification_policy(group) != "required_before_manual_close":
        return
    has_assessment = (
        AlertGroupReview.select(AlertGroupReview.group)
        .where(AlertGroupReview.group == group.id, AlertGroupReview.classification.is_null(False))
        .exists()
    )
    if not has_assessment:
        raise ClassificationRequired()
