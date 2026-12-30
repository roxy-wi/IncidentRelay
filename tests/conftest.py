import os
from pathlib import Path

import pytest


ROOT_DIR = Path(__file__).resolve().parents[1]
TEST_DB = ROOT_DIR / "tests" / ".tmp" / "incidentrelay-ci.db"
TEST_CONFIG = ROOT_DIR / "tests" / "incidentrelay.test.conf"

# Must be set before importing app.settings/app.db/app models.
os.environ.setdefault("INCEDENTRELAY_CONFIG_FILE", str(TEST_CONFIG))
os.environ.setdefault("PYTHONPATH", str(ROOT_DIR))

(ROOT_DIR / "tests" / ".tmp").mkdir(parents=True, exist_ok=True)
(ROOT_DIR / "logs").mkdir(parents=True, exist_ok=True)


from peewee import SqliteDatabase  # noqa: E402

from app import create_app  # noqa: E402
from app.db import init_database  # noqa: E402
from app.login import create_access_token  # noqa: E402
from app.services.alerts.review_policy import ClassificationRequired  # noqa: E402
from tests.factories import create_user  # noqa: E402
from app.modules.db.migrations import migrate  # noqa: E402
from app.modules.db.models import (  # noqa: E402
    DirectorySyncBinding,
    DirectorySyncCurrent,
    DirectorySyncShift,
    DirectorySyncSource,
    AlertGroupEpisode,
    OrchestrationHook,
    AlertGroupReview,
    ClosedGoogleMonitoringIncident,
    SystemSettings,
    ChangeImpact,
    ChangeAlertGroupCorrelation,
    ChangeIncidentLink,
    ChangeIntegration,
    ChangeSource,
    ChangeGrant,
    Change,
    ChangeEvent,
    ChangeServiceReference,
    ChangeService,
    ChangeJob,
    Alert,
    AlertEvent,
    AlertNotification,
    AlertNotificationEvent,
    AlertRoute,
    AlertRouteChannel,
    AlertGroup,
    AlertGroupShelve,
    AlertGroupMerge,
    AlertComment,
    ApiToken,
    AppLock,
    LoginThrottle,
    AuditLog,
    Group,
    NotificationChannel,
    NotificationTemplate,
    MaxBotCursor,
    MaxBotUpdate,
    MaxCommentDelivery,
    Role,
    AlertGroupCoordinator,
    CoordinatorSetting,
    OnCallRole,
    Rotation,
    RotationMember,
    RotationOverride,
    Silence,
    SilenceAlertApplication,
    Team,
    TeamUser,
    User,
    UserGroup,
    UserRole,
    RotationLayerRestriction,
    RotationLayerMember,
    RotationLayer,
    SamlLoginReceipt,
    SsoProvider,
    SsoIdentity,
    SsoGroupMapping,
    EscalationPolicy,
    EscalationPolicyRule,
    Service,
    ServiceChannel,
    ServiceImpactCaptureHead,
    ServiceImpactObservation,
    ServiceImpactSnapshot,
    ServiceImpactSnapshotItem,
    ServiceDependency,
    ServiceLink,
    ServiceRunbook,
    ServiceMatchRule,
    ServiceSlo,
    MaintenanceWindow,
    MaintenanceWindowAlertApplication,
    MaintenanceWindowService,
    OnCallShiftEmailNotification,
    BrowserPushActionToken,
    BrowserPushSubscription,
    UserNotificationDelivery,
    RecoveryNotificationDelivery,
    UserNotificationRule,
    IncidentPriority,
    Incident,
    IncidentAlertGroupLink,
    IncidentDraft,
    IncidentMerge,
    IncidentEvent,
    IncidentNotificationDelivery,
    IncidentResponder,
    IncidentStakeholder,
    MaintenanceWindowScope,
    CalendarFeed,
    NotificationPolicy,
    NotificationPolicyRule,
    NotificationPolicyRuleChannel,
    PriorityPolicy,
    PriorityPolicyRule,
    MatcherPreset,
    ServiceEvent,
    ServiceReadinessCheckResult,
    ServiceReadinessEvaluation,
    ServiceReadinessState,
    ServiceStandard,
    ServiceStandardCheck,
    BusinessService,
    BusinessServiceComponent,
    BusinessServiceIncidentImpact,
    BusinessServiceStatusHistory,
    Heartbeat,
    HeartbeatPing,
    EventOrchestration,
    EventOrchestrationVersion,
    EventOrchestrationRule,
    OrchestrationIntakeToken,
    OrchestrationExecution,
    PendingOrchestratedEvent,
    OrchestrationWebhookAction,
    AutomationExecution,
)


CLEANUP_MODELS = [
    IncidentMerge,
    MaxCommentDelivery,
    MaxBotUpdate,
    MaxBotCursor,
    DirectorySyncCurrent,
    DirectorySyncShift,
    DirectorySyncBinding,
    DirectorySyncSource,
    ServiceEvent,
    ChangeIncidentLink,
    ChangeAlertGroupCorrelation,
    ClosedGoogleMonitoringIncident,
    ChangeImpact,
    ChangeJob,
    ChangeService,
    ChangeServiceReference,
    ChangeEvent,
    Change,
    ChangeGrant,
    ChangeSource,
    OrchestrationHook,
    AlertGroupEpisode,
    AlertGroupReview,
    AutomationExecution,
    OrchestrationWebhookAction,
    PendingOrchestratedEvent,
    OrchestrationExecution,
    EventOrchestrationRule,
    OrchestrationIntakeToken,
    EventOrchestrationVersion,
    EventOrchestration,
    HeartbeatPing,
    AlertNotificationEvent,
    AlertNotification,
    AlertEvent,
    AlertComment,
    AlertGroupShelve,
    AlertGroupMerge,
    BrowserPushActionToken,
    BrowserPushSubscription,
    UserNotificationDelivery,
    RecoveryNotificationDelivery,
    UserNotificationRule,
    IncidentNotificationDelivery,
    IncidentEvent,
    IncidentDraft,
    IncidentAlertGroupLink,
    IncidentResponder,
    IncidentStakeholder,
    SilenceAlertApplication,
    Silence,
    AlertRouteChannel,
    Heartbeat,
    Alert,
    Incident,
    AlertGroup,
    NotificationPolicyRuleChannel,
    NotificationPolicyRule,
    PriorityPolicyRule,
    PriorityPolicy,
    ServiceReadinessCheckResult,
    ServiceReadinessEvaluation,
    ServiceReadinessState,
    ServiceStandardCheck,
    ServiceStandard,
    ServiceMatchRule,
    ServiceImpactCaptureHead,
    ServiceImpactObservation,
    ServiceImpactSnapshotItem,
    ServiceImpactSnapshot,
    ServiceChannel,
    ServiceDependency,
    ServiceLink,
    ServiceRunbook,
    ServiceSlo,
    BusinessService,
    BusinessServiceComponent,
    BusinessServiceIncidentImpact,
    BusinessServiceStatusHistory,
    MaintenanceWindowAlertApplication,
    MaintenanceWindowScope,
    MaintenanceWindowService,
    MaintenanceWindow,
    AlertRoute,
    ServiceRunbook,
    MatcherPreset,
    Service,
    NotificationPolicy,
    NotificationChannel,
    NotificationTemplate,
    OnCallShiftEmailNotification,
    RotationLayerRestriction,
    RotationLayerMember,
    RotationLayer,
    RotationOverride,
    RotationMember,
    Rotation,
    AlertGroupCoordinator,
    CoordinatorSetting,
    OnCallRole,
    TeamUser,
    CalendarFeed,
    UserGroup,
    UserRole,
    AuditLog,
    ApiToken,
    ChangeIntegration,
    LoginThrottle,
    AppLock,
    Role,
    User,
    SsoIdentity,
    SsoGroupMapping,
    SamlLoginReceipt,
    SsoProvider,
    EscalationPolicyRule,
    EscalationPolicy,
    Team,
    Group,
    IncidentPriority,
]


@pytest.fixture(scope="session", autouse=True)
def migrated_database():
    TEST_DB.parent.mkdir(parents=True, exist_ok=True)

    db = init_database()
    # Server-backed runs must not remove a concurrent SQLite run's database.
    if isinstance(db, SqliteDatabase) and Path(db.database).resolve() == TEST_DB:
        TEST_DB.unlink(missing_ok=True)

    db.connect(reuse_if_open=True)
    migrate()
    db.close()

    yield

    db = init_database()
    if not db.is_closed():
        db.close()


@pytest.fixture(autouse=True)
def clean_database(migrated_database):
    db = init_database()
    db.connect(reuse_if_open=True)

    for model in CLEANUP_MODELS:
        if db.table_exists(model._meta.table_name):
            model.delete().execute()

    SystemSettings.update({
        field: field.default for field in SystemSettings._meta.sorted_fields if not field.primary_key
    }).execute()
    yield

    if db.is_closed():
        db.connect(reuse_if_open=True)

    for model in CLEANUP_MODELS:
        if db.table_exists(model._meta.table_name):
            model.delete().execute()

    if not db.is_closed():
        db.close()


@pytest.fixture
def db(migrated_database):
    db = init_database()
    db.connect(reuse_if_open=True)
    yield db
    if not db.is_closed():
        db.close()


@pytest.fixture
def app(migrated_database):
    flask_app = create_app()
    flask_app.config.update(TESTING=True)
    return flask_app


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def classification_prompt(monkeypatch):
    """Keep the public instruction distinct from the exception during response tests."""
    monkeypatch.setattr(ClassificationRequired, "__str__", lambda self: "Internal classification diagnostic")
    return "Classify the alert group in IncidentRelay before resolving it."


@pytest.fixture
def admin_user(db):
    return create_user(
        username="admin",
        email="admin@example.com",
        is_admin=True,
    )


@pytest.fixture
def admin_headers(admin_user):
    token, _ = create_access_token(admin_user)

    return {
        "Authorization": f"Bearer {token}",
    }


@pytest.fixture
def auth_headers(admin_headers):
    return admin_headers
