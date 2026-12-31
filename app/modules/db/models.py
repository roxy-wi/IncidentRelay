import json
import uuid

from peewee import (
    AutoField,
    BigIntegerField,
    BooleanField,
    CharField,
    Check,
    DateTimeField,
    ForeignKeyField,
    Expression,
    Field,
    IntegerField,
    Model,
    MySQLDatabase,
    SchemaManager,
    Node,
    OP,
    TextField,
    SQL,
    DeferredForeignKey,
    UUIDField,
)

from app.db import database_proxy
from app.modules.common import utc_now
from app.modules.on_call_roles import PRIMARY
from app.modules.db.compiled_lookup import get_by_primary_key
from app.modules.db import compiled_save


class _DialectSQL(Node):
    """Render static DDL using the active Peewee compiler's quoting dialect."""

    def __init__(self, standard, mysql):
        self.standard = standard
        self.mysql = mysql

    def __sql__(self, ctx):
        return ctx.sql(self.mysql if ctx.state.quote == "``" else self.standard)


class JSONTextField(TextField):
    """Store JSON-compatible values in a portable text field."""

    def db_value(self, value):
        if value is None:
            return None
        return json.dumps(value, ensure_ascii=False)

    def python_value(self, value):
        if value is None:
            return None
        if isinstance(value, (dict, list)):
            return value
        try:
            return json.loads(value)
        except Exception:
            return value


class EncryptedJSONTextField(TextField):
    """Portable encrypted JSON for short-lived inbox secrets."""

    def db_value(self, value):
        from app.modules.crypto import encrypt_json
        return encrypt_json(value)

    def python_value(self, value):
        from app.modules.crypto import decrypt_json
        return decrypt_json(value)


class BaseModel(Model):
    """Base model for all tables."""
    _compiled_write_sql = False

    def save(self, force_insert=False, only=None):
        if self._compiled_write_sql and type(self).save is BaseModel.save:
            result = compiled_save.save(self, force_insert=force_insert, only=only)
            if result is not compiled_save.NOT_SUPPORTED:
                return result
        return super().save(force_insert=force_insert, only=only)

    @classmethod
    def get(cls, *query, **filters):
        # This includes Peewee's lazy FK lookups. Only optimize the standard
        # scalar primary-key case: custom SELECTs and compound/security filters
        # continue through Peewee unchanged. Every lookup still queries the DB.
        if (not filters and len(query) == 1 and isinstance(cls._meta.primary_key, Field)
            and type(cls._meta.primary_key).__module__ == "peewee"):
            predicate = query[0]
            value = None
            if isinstance(predicate, int):
                value = predicate
            elif (isinstance(predicate, Expression) and predicate.op == OP.EQ
                  and predicate.lhs is cls._meta.primary_key
                  and not isinstance(predicate.rhs, (Node, list, tuple, dict, set, frozenset, range))):
                value = predicate.rhs
            database = getattr(cls._meta.database, "obj", cls._meta.database)
            if (value is not None and database is not None
                and getattr(cls.select, "__func__", None) is Model.select.__func__
                and (cls._meta.schema is None or isinstance(cls._meta.schema, str))):
                return get_by_primary_key(cls, value, database)
        return super().get(*query, **filters)

    class Meta:
        database = database_proxy


class SoftDeleteModel(BaseModel):
    """Base model for soft-deletable resources."""

    deleted = BooleanField(default=False, index=True)
    deleted_at = DateTimeField(null=True)


class Migration(BaseModel):
    """Applied migration record."""

    id = AutoField()
    name = CharField(unique=True)
    applied_at = DateTimeField(default=utc_now)


class MigrationState(BaseModel):
    """Legacy migration state record kept for backward compatibility."""

    id = AutoField()
    version = IntegerField(unique=True)
    name = CharField()
    service_version = CharField(null=True)
    applied_at = DateTimeField(default=utc_now)


class EncryptionKeyVerification(BaseModel):
    """Installation-wide verifier; never stores the plaintext encryption key."""

    id = IntegerField(primary_key=True, constraints=[Check("id = 1")])
    key_check = TextField(null=True)
    initialized_at = DateTimeField(null=True)

    class Meta:
        table_name = "encryption_key_verification"


class Group(SoftDeleteModel):
    """Access boundary for all resources."""

    id = AutoField()
    slug = CharField(unique=True)
    name = CharField()
    description = TextField(null=True)
    default_interface_style = CharField(null=True, max_length=32)
    active = BooleanField(default=True)
    created_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "oncall_group"


class Team(SoftDeleteModel):
    """Independent on-call team inside a group."""

    id = AutoField()
    group = ForeignKeyField(Group, null=True, backref="teams", on_delete="CASCADE")
    slug = CharField(unique=True)
    name = CharField()
    description = TextField(null=True)
    escalation_enabled = BooleanField(default=True)
    escalation_after_reminders = IntegerField(default=2)
    classification_policy = CharField(max_length=32, default="optional", constraints=[SQL("DEFAULT 'optional'")])
    active = BooleanField(default=True)
    created_at = DateTimeField(default=utc_now)

    class Meta:
        indexes = ((("group", "name"), False),)


class MatcherPreset(SoftDeleteModel):
    """Reusable alert matcher owned by a team."""

    id = AutoField()

    team = ForeignKeyField(
        Team,
        backref="matcher",
        on_delete="CASCADE",
    )

    name = CharField()
    description = TextField(null=True)
    matchers = JSONTextField(default=dict)

    enabled = BooleanField(default=True, index=True)
    version = IntegerField(default=1)

    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "matcher_preset"
        indexes = (
            (("team", "name"), True),
            (("team", "enabled"), False),
        )


class User(SoftDeleteModel):
    """On-call user."""

    id = AutoField()
    username = CharField(unique=True)
    display_name = CharField(null=True)
    color = CharField(null=True, max_length=7)
    email = CharField(null=True)
    phone = CharField(null=True)
    timezone = CharField(null=True)
    locale = CharField(null=True)
    theme = CharField(default="system")
    interface_style = CharField(null=True, max_length=32)
    interface_density = CharField(null=True, max_length=16)
    telegram_user_id = CharField(null=True)
    # NULL for an unverified delivery address; only verified identities must be unique.
    max_user_verified = BooleanField(null=True)
    max_link_token_hash = CharField(null=True)
    max_link_expires_at = DateTimeField(null=True)
    slack_user_id = CharField(null=True)
    mattermost_user_id = CharField(null=True)
    max_user_id = CharField(null=True)
    shift_messengers = JSONTextField(default=list, null=True)
    shift_reminder_minutes = IntegerField(default=0)
    notify_oncall_shift_start_email = BooleanField(default=True)
    notify_oncall_shift_end_email = BooleanField(default=True)
    password_hash = CharField(null=True)
    active = BooleanField(default=True)
    is_admin = BooleanField(default=False)
    active_group = ForeignKeyField(Group, null=True, backref="active_users", on_delete="SET NULL")
    created_at = DateTimeField(default=utc_now)

    class Meta:
        indexes = ((("max_user_id", "max_user_verified"), True),)


class UserGroup(BaseModel):
    """User membership in a group.

    Role values:
    - viewer: can see group-scoped data;
    - editor: can create/edit group-level operational resources;
    - user_admin: can create and manage users only inside this group boundary.
    """

    id = AutoField()
    user = ForeignKeyField(User, backref="group_memberships", on_delete="CASCADE")
    group = ForeignKeyField(Group, backref="user_memberships", on_delete="CASCADE")
    role = CharField(default="viewer")
    active = BooleanField(default=True)
    created_at = DateTimeField(default=utc_now)

    class Meta:
        indexes = (
            (("user", "group"), True),
        )


class Role(BaseModel):
    """RBAC role placeholder."""

    id = AutoField()
    name = CharField(unique=True)
    description = TextField(null=True)
    permissions = JSONTextField(null=True)
    created_at = DateTimeField(default=utc_now)


class UserRole(BaseModel):
    """RBAC user role assignment placeholder."""

    id = AutoField()
    user = ForeignKeyField(User, backref="role_assignments", on_delete="CASCADE")
    role = ForeignKeyField(Role, backref="user_assignments", on_delete="CASCADE")
    team = ForeignKeyField(Team, null=True, backref="role_assignments", on_delete="CASCADE")
    created_at = DateTimeField(default=utc_now)

    class Meta:
        indexes = (
            (("user", "role", "team"), True),
        )


class TeamUser(BaseModel):
    """Membership between teams and users.

    Role values:
    - viewer: can see team resources;
    - responder: can see team resources and ack/resolve alerts;
    - manager: can manage team resources and team membership.
    """

    id = AutoField()
    team = ForeignKeyField(Team, backref="memberships", on_delete="CASCADE")
    user = ForeignKeyField(User, backref="team_memberships", on_delete="CASCADE")
    role = CharField(default="viewer")
    active = BooleanField(default=True)
    created_at = DateTimeField(default=utc_now)

    class Meta:
        indexes = (
            (("team", "user"), True),
        )


class OnCallRole(BaseModel):
    """Named duty identified by a stable slug within its team."""

    team = ForeignKeyField(Team, backref="on_call_roles", on_delete="CASCADE")
    slug = CharField(max_length=64)
    name = CharField(max_length=120)

    class Meta:
        table_name = "on_call_role"
        indexes = ((("team", "slug"), True),)


class Rotation(SoftDeleteModel):
    """On-call rotation for a specific team."""

    id = AutoField()
    team = ForeignKeyField(Team, backref="rotations", on_delete="CASCADE")
    on_call_role = CharField(max_length=64, default=PRIMARY, constraints=[SQL("DEFAULT 'primary'")])
    name = CharField()
    description = TextField(null=True)
    start_at = DateTimeField()
    duration_seconds = IntegerField(default=86400)
    reminder_interval_seconds = IntegerField(default=300)
    rotation_type = CharField(default="daily")
    interval_value = IntegerField(default=1)
    interval_unit = CharField(default="days")
    handoff_time = CharField(default="09:00")
    handoff_weekday = IntegerField(null=True)
    timezone = CharField(default="UTC")
    enabled = BooleanField(default=True)
    created_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "rotation"


class RotationMember(BaseModel):
    """User position inside a rotation."""

    id = AutoField()
    rotation = ForeignKeyField(Rotation, backref="members", on_delete="CASCADE")
    user = ForeignKeyField(User, backref="rotation_memberships", on_delete="CASCADE")
    position = IntegerField()
    active = BooleanField(default=True)

    class Meta:
        indexes = (
            (("rotation", "position"), True),
            (("rotation", "user"), True),
        )


class RotationOverride(BaseModel):
    """Temporary override for a rotation."""

    id = AutoField()
    rotation = ForeignKeyField(Rotation, backref="overrides", on_delete="CASCADE")
    user = ForeignKeyField(User, backref="rotation_overrides", on_delete="CASCADE")
    starts_at = DateTimeField()
    ends_at = DateTimeField()
    reason = TextField(null=True)
    created_at = DateTimeField(default=utc_now)


class DirectorySyncSource(SoftDeleteModel):
    """Group-owned API configuration and fenced synchronization state."""

    id = AutoField()
    group = ForeignKeyField(Group, backref="directory_sources", on_delete="CASCADE")
    name = CharField()
    config = JSONTextField(default=dict)
    headers_encrypted = TextField(null=True)
    revision = IntegerField(default=1)
    approved_revision = IntegerField(null=True)
    enabled = BooleanField(default=False)
    lease = CharField(null=True)
    lease_until = DateTimeField(null=True)
    current_lease = CharField(null=True)
    current_lease_until = DateTimeField(null=True)
    next_run_at = DateTimeField(default=utc_now)
    next_current_at = DateTimeField(default=utc_now)
    last_success_at = DateTimeField(null=True)
    last_current_at = DateTimeField(null=True)
    last_error = TextField(null=True)
    current_error = TextField(null=True)
    last_result = JSONTextField(default=dict)
    preview_encrypted = TextField(null=True)
    preview_token = CharField(null=True)
    preview_until = DateTimeField(null=True)
    preview_result = JSONTextField(null=True)
    pending_mode = CharField(null=True)
    pending_preview_token = CharField(null=True)
    created_by = ForeignKeyField(User, null=True, on_delete="SET NULL")
    created_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "directory_sync_source"


class DirectorySyncBinding(BaseModel):
    """Stable external identities; only owned bindings may change local objects."""

    id = AutoField()
    source = ForeignKeyField(DirectorySyncSource, backref="bindings", on_delete="CASCADE")
    kind = CharField()
    external_id = CharField(max_length=255)
    local_id = IntegerField(index=True)
    owned = BooleanField(default=True)
    created = BooleanField(default=False)
    present = BooleanField(default=True)

    class Meta:
        table_name = "directory_sync_binding"
        indexes = ((("source", "kind", "external_id"), True),)


class DirectorySyncShift(BaseModel):
    """Concrete imported intervals; recurrence is never recalculated locally."""

    id = AutoField()
    source = ForeignKeyField(DirectorySyncSource, backref="shifts", on_delete="CASCADE")
    rotation = ForeignKeyField(Rotation, backref="imported_shifts", on_delete="CASCADE")
    external_id = CharField(max_length=255)
    user = ForeignKeyField(User, null=True, on_delete="SET NULL")
    starts_at = DateTimeField(index=True)
    ends_at = DateTimeField(index=True)
    unavailable = BooleanField(default=False)
    local_override = BooleanField(default=False)
    local_from = DateTimeField(null=True)
    local_until = DateTimeField(null=True)
    deleted = BooleanField(default=False)
    replacements = JSONTextField(default=list)
    title = CharField(default="")

    class Meta:
        table_name = "directory_sync_shift"
        indexes = ((("source", "external_id"), True),)


class DirectorySyncCurrent(BaseModel):
    """Bounded current-duty cache, independent from the calendar refresh interval."""

    id = AutoField()
    source = ForeignKeyField(DirectorySyncSource, backref="current_duties", on_delete="CASCADE")
    rotation = ForeignKeyField(Rotation, unique=True, on_delete="CASCADE")
    user = ForeignKeyField(User, null=True, on_delete="SET NULL")
    status = CharField()
    observed_at = DateTimeField()
    valid_until = DateTimeField()

    class Meta:
        table_name = "directory_sync_current"


class NotificationTemplate(BaseModel):
    """Team-owned presentation shared by notification channels."""

    team = ForeignKeyField(Team, backref="notification_templates", on_delete="CASCADE")
    name = CharField(max_length=120)
    kind = CharField(max_length=16)
    enabled = BooleanField(default=True)
    subject = TextField(default="")
    body = JSONTextField()
    version = IntegerField(default=1)

    class Meta:
        table_name = "notification_template"
        indexes = ((("team", "name"), True),)


class NotificationChannel(SoftDeleteModel):
    """Notification target."""

    id = AutoField()
    group = ForeignKeyField(Group, null=True, backref="channels", on_delete="CASCADE")
    team = ForeignKeyField(Team, backref="channels", null=True, on_delete="CASCADE")
    name = CharField()
    channel_type = CharField()
    config = JSONTextField(null=True)
    template = ForeignKeyField(NotificationTemplate, null=True, backref="channels", on_delete="RESTRICT", index=False)
    enabled = BooleanField(default=True)
    created_at = DateTimeField(default=utc_now)

    class Meta:
        indexes = (
            (("team", "name"), True),
        )


class MaxBotCursor(BaseModel):
    """Persistent polling position, shared by all channels using one MAX bot."""

    bot_key = CharField(primary_key=True, max_length=64)
    marker = BigIntegerField(null=True)
    paused_oversize = BooleanField(default=False)


class MaxBotUpdate(BaseModel):
    """Durable webhook/polling inbox; event keys deduplicate provider retries."""

    id = AutoField()
    event_key = CharField(unique=True, max_length=64)
    channel = ForeignKeyField(NotificationChannel, on_delete="CASCADE")
    bot_key = CharField(max_length=64)
    ingestion_source = CharField(default="webhook", max_length=16)
    reply_pending = BooleanField(default=False)
    payload = EncryptedJSONTextField()
    created_at = DateTimeField(default=utc_now)
    processed_at = DateTimeField(null=True, index=True)
    attempts = IntegerField(default=0)
    retry_at = DateTimeField(default=utc_now)


class EscalationPolicy(SoftDeleteModel):
    """Escalation policy for a team."""

    id = AutoField()
    team = ForeignKeyField(Team, backref="escalation_policies", on_delete="CASCADE")
    name = CharField()
    description = TextField(null=True)
    enabled = BooleanField(default=True)
    repeat_count = IntegerField(default=0)
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "escalation_policy"
        indexes = (
            (("team", "name"), True),
        )


class EscalationPolicyRule(BaseModel):
    """One escalation policy level."""

    id = AutoField()
    policy = ForeignKeyField(EscalationPolicy, backref="rules", on_delete="CASCADE")
    position = IntegerField()
    delay_seconds = IntegerField(default=300)
    target_type = CharField()
    # Same stable team-scoped slug as Rotation.on_call_role.
    target_on_call_role = CharField(max_length=64, null=True)
    target_rotation = ForeignKeyField(
        Rotation,
        null=True,
        backref="escalation_policy_rules",
        on_delete="SET NULL",
    )
    target_user = ForeignKeyField(
        User,
        null=True,
        backref="escalation_policy_rules",
        on_delete="SET NULL",
    )
    enabled = BooleanField(default=True)
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "escalation_policy_rule"
        indexes = (
            (("policy", "position"), True),
            (("policy", "enabled"), False),
        )


class NotificationPolicy(SoftDeleteModel):
    """Reusable channel selection policy for services."""

    id = AutoField()

    team = ForeignKeyField(
        Team,
        backref="notification_policies",
        on_delete="CASCADE",
    )

    name = CharField()
    description = TextField(null=True)
    enabled = BooleanField(default=True)

    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "notification_policy"
        indexes = (
            (("team", "name"), True),
            (("team", "enabled"), False),
        )


class NotificationPolicyRule(SoftDeleteModel):
    """One ordered notification policy rule."""

    id = AutoField()

    policy = ForeignKeyField(
        NotificationPolicy,
        backref="rules",
        on_delete="CASCADE",
    )

    name = CharField()
    description = TextField(null=True)

    position = IntegerField(default=0)

    event_types = JSONTextField(null=True)
    matchers = JSONTextField(null=True)
    matcher_preset = ForeignKeyField(
        MatcherPreset,
        null=True,
        backref="notification_policy_rules",
        on_delete="RESTRICT",
    )

    continue_matching = BooleanField(default=False)
    enabled = BooleanField(default=True)

    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "notification_policy_rule"
        indexes = (
            (("policy", "position"), False),
            (("policy", "enabled"), False),
        )


class NotificationPolicyRuleChannel(BaseModel):
    """Link a notification policy rule to a channel."""

    id = AutoField()

    rule = ForeignKeyField(
        NotificationPolicyRule,
        backref="rule_channels",
        on_delete="CASCADE",
    )

    channel = ForeignKeyField(
        NotificationChannel,
        backref="notification_policy_rules",
        on_delete="CASCADE",
    )

    created_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "notification_policy_rule_channel"
        indexes = (
            (("rule", "channel"), True),
        )


class Service(SoftDeleteModel):
    """Technical service or system affected by alerts."""

    id = AutoField()
    uid = UUIDField(default=uuid.uuid4, unique=True, index=True)

    kind = CharField(default="technical")
    lifecycle = CharField(default="production")
    group = ForeignKeyField(Group, null=True, backref="services", on_delete="CASCADE")
    team = ForeignKeyField(Team, backref="services", on_delete="CASCADE")

    slug = CharField()
    name = CharField()
    description = TextField(null=True)

    service_type = CharField(default="other")
    environment = CharField(default="production")
    criticality = CharField(default="medium")
    tier = CharField(default="tier_3")

    status = CharField(default="operational")
    status_source = CharField(default="manual")
    status_message = TextField(null=True)
    status_updated_at = DateTimeField(null=True)
    status_updated_by = ForeignKeyField(
        User,
        null=True,
        backref="service_status_updates",
        on_delete="SET NULL",
    )

    default_rotation = ForeignKeyField(
        Rotation,
        null=True,
        backref="default_for_services",
        on_delete="SET NULL",
    )
    default_escalation_policy = ForeignKeyField(
        EscalationPolicy,
        null=True,
        backref="default_for_services",
        on_delete="SET NULL",
    )
    priority_policy = DeferredForeignKey(
        "PriorityPolicy",
        null=True,
        backref="services",
        on_delete="SET NULL",
    )
    notification_policy = ForeignKeyField(
        NotificationPolicy,
        null=True,
        backref="services",
        on_delete="SET NULL",
    )

    labels = JSONTextField(null=True)
    tags = JSONTextField(null=True)
    metadata = JSONTextField(null=True)

    enabled = BooleanField(default=True)
    public = BooleanField(default=False)
    public_name = CharField(null=True)
    public_description = TextField(null=True)
    public_order = IntegerField(default=100)
    change_correlation_enabled = BooleanField(default=False)
    change_correlation_exclusions = JSONTextField(default=list)

    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "service"
        indexes = (
            (("team", "slug"), True),
            (("team", "status"), False),
            (("group", "enabled"), False),
        )


class CoordinatorSetting(BaseModel):
    """Default coordinator duty for one group or one service."""

    group = ForeignKeyField(Group, null=True, unique=True, on_delete="CASCADE")
    service = ForeignKeyField(Service, null=True, unique=True, on_delete="CASCADE")
    role = ForeignKeyField(OnCallRole, on_delete="CASCADE")

    class Meta:
        table_name = "coordinator_setting"
        constraints = [Check("(group_id IS NULL) <> (service_id IS NULL)")]


class CmdbCoordinatorTeam(BaseModel):
    """Team supplied by CMDB independently of the service's manual coordinator."""

    service = ForeignKeyField(Service, primary_key=True, on_delete="CASCADE")
    team = ForeignKeyField(Team, on_delete="CASCADE")

    class Meta:
        table_name = "cmdb_coordinator_team"


class ServiceChannel(BaseModel):
    """Default notification channel for a service."""

    id = AutoField()
    service = ForeignKeyField(Service, backref="service_channels", on_delete="CASCADE")
    channel = ForeignKeyField(
        NotificationChannel,
        backref="service_channels",
        on_delete="CASCADE",
    )
    purpose = CharField(default="default")
    enabled = BooleanField(default=True)
    created_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "service_channel"
        indexes = (
            (("service", "channel", "purpose"), True),
        )


class ServiceDependency(SoftDeleteModel):
    """Dependency between two services."""

    id = AutoField()
    service = ForeignKeyField(Service, backref="dependencies", on_delete="CASCADE")
    depends_on_service = ForeignKeyField(Service, backref="dependent_services", on_delete="CASCADE")
    dependency_type = CharField(default="hard")
    criticality = CharField(default="important")
    correlation_enabled = BooleanField(default=True)
    propagation_delay_seconds = IntegerField(default=300)
    description = TextField(null=True)
    metadata = JSONTextField(default=dict)
    enabled = BooleanField(default=True)
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "service_dependency"
        indexes = (
            (("service", "depends_on_service"), True),
            (("service", "correlation_enabled", "enabled"), False),
        )


class BusinessService(SoftDeleteModel):
    """Business-facing service shown in impact views and status pages."""

    id = AutoField()
    group = ForeignKeyField(Group, backref="business_services", on_delete="CASCADE")
    owner_team = ForeignKeyField(Team, null=True, backref="owned_business_services", on_delete="SET NULL")

    slug = CharField()
    name = CharField()
    description = TextField(null=True)

    status = CharField(default="unknown", index=True)
    status_source = CharField(default="calculated")
    status_message = TextField(null=True)
    status_updated_at = DateTimeField(null=True)

    manual_status = CharField(max_length=32, null=True, index=True)
    manual_status_message = TextField(null=True)
    manual_status_until = DateTimeField(null=True, index=True)
    manual_status_set_by = ForeignKeyField(User, null=True, backref="business_service_status_overrides", on_delete="SET NULL")
    manual_status_set_at = DateTimeField(null=True)

    criticality = CharField(default="important", index=True)
    tier = CharField(default="tier_2", index=True)

    public = BooleanField(default=True, index=True)
    public_name = CharField(null=True)
    public_description = TextField(null=True)
    public_order = IntegerField(default=100)

    labels = JSONTextField(default=dict)
    metadata = JSONTextField(default=dict)

    enabled = BooleanField(default=True, index=True)
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "business_service"
        indexes = (
            (("group", "slug"), True),
            (("group", "enabled"), False),
            (("group", "public"), False),
            (("status", "enabled"), False),
            (("criticality", "enabled"), False),
        )


class BusinessServiceComponent(SoftDeleteModel):
    """Technical service component of a business service."""

    id = AutoField()
    business_service = ForeignKeyField(BusinessService, backref="components", on_delete="CASCADE")
    service = ForeignKeyField(Service, backref="business_components", on_delete="CASCADE")

    component_type = CharField(default="technical_service", index=True)
    criticality = CharField(default="required", index=True)
    impact_weight = IntegerField(default=100)
    position = IntegerField(default=0)

    status_rule = CharField(default="inherit")
    description = TextField(null=True)

    enabled = BooleanField(default=True, index=True)
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "business_service_component"
        indexes = (
            (("business_service", "service"), True),
            (("business_service", "enabled"), False),
            (("service", "enabled"), False),
            (("criticality", "enabled"), False),
        )


class BusinessServiceStatusHistory(BaseModel):
    """Historical calculated or manual status changes for a business service."""

    id = AutoField()
    business_service = ForeignKeyField(BusinessService, backref="status_history", on_delete="CASCADE")
    old_status = CharField(null=True)
    new_status = CharField(index=True)
    status_source = CharField(default="calculated", index=True)
    message = TextField(null=True)
    impact_score = IntegerField(default=0)
    component_snapshot = JSONTextField(default=list)
    created_at = DateTimeField(default=utc_now, index=True)

    class Meta:
        table_name = "business_service_status_history"
        indexes = (
            (("business_service", "created_at"), False),
            (("business_service", "new_status"), False),
        )


class BusinessServiceIncidentImpact(BaseModel):
    """Persisted business impact snapshot for an alert group."""

    id = AutoField()
    business_service = ForeignKeyField(BusinessService, backref="incident_impacts", on_delete="CASCADE")
    group = DeferredForeignKey("AlertGroup", backref="business_impacts", on_delete="CASCADE")
    service = ForeignKeyField(Service, null=True, backref="business_incident_impacts", on_delete="SET NULL")

    impact_status = CharField(index=True)
    impact_score = IntegerField(default=0, index=True)
    relation = CharField(default="component_alert", index=True)
    reason = TextField(null=True)
    active = BooleanField(default=True, index=True)

    component_snapshot = JSONTextField(default=list)

    first_seen_at = DateTimeField(default=utc_now, index=True)
    last_seen_at = DateTimeField(default=utc_now, index=True)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "business_service_incident_impact"
        indexes = (
            (("business_service", "group", "relation"), True),
            (("business_service", "active"), False),
            (("group", "active"), False),
            (("impact_status", "active"), False),
        )


class AlertGroupCorrelation(BaseModel):
    """Persisted dependency-aware correlation between alert groups."""

    id = AutoField()

    root_group = DeferredForeignKey(
        "AlertGroup",
        backref="root_correlations",
        on_delete="CASCADE",
    )

    related_group = DeferredForeignKey(
        "AlertGroup",
        backref="related_correlations",
        on_delete="CASCADE",
    )

    team = ForeignKeyField(
        Team,
        null=True,
        backref="alert_group_correlations",
        on_delete="SET NULL",
    )

    root_service = ForeignKeyField(
        Service,
        null=True,
        backref="root_alert_correlations",
        on_delete="SET NULL",
    )

    related_service = ForeignKeyField(
        Service,
        null=True,
        backref="related_alert_correlations",
        on_delete="SET NULL",
    )

    dependency = ForeignKeyField(
        ServiceDependency,
        null=True,
        backref="alert_group_correlations",
        on_delete="SET NULL",
    )

    relation_type = CharField(max_length=64, index=True)
    direction = CharField(max_length=32, index=True)

    score = IntegerField(default=0, index=True)
    depth = IntegerField(default=1)

    dependency_type = CharField(max_length=32, null=True)
    criticality = CharField(max_length=32, null=True)

    reason = TextField(null=True)
    active = BooleanField(default=True, index=True)

    first_seen_at = DateTimeField(default=utc_now, index=True)
    last_seen_at = DateTimeField(default=utc_now, index=True)
    updated_at = DateTimeField(default=utc_now)
    created_at = DateTimeField(default=utc_now)

    context = JSONTextField(default=dict)

    class Meta:
        table_name = "alert_group_correlation"
        indexes = (
            (("root_group", "related_group", "relation_type"), True),
            (("root_group", "active"), False),
            (("related_group", "active"), False),
            (("team", "active"), False),
            (("relation_type", "active"), False),
            (("last_seen_at", "active"), False),
        )


class ServiceEvent(BaseModel):
    """Immutable event displayed in a service timeline."""

    id = AutoField()
    uid = UUIDField(default=uuid.uuid4, unique=True, index=True)
    service = ForeignKeyField(Service, backref="events", on_delete="CASCADE")
    group = ForeignKeyField(Group, null=True, backref="service_events", on_delete="SET NULL")
    team = ForeignKeyField(Team, null=True, backref="service_events", on_delete="SET NULL")
    category = CharField(max_length=64, index=True)
    event_type = CharField(max_length=128, index=True)
    title = CharField()
    summary = TextField(null=True)
    source = CharField(max_length=64, default="incidentrelay", index=True)
    source_ref = CharField(max_length=191, null=True)
    dedup_key = CharField(max_length=191, null=True)
    external_url = TextField(null=True)
    actor_type = CharField(max_length=32, default="system")
    actor_user = ForeignKeyField(User, null=True, backref="service_events", on_delete="SET NULL")
    actor_label = CharField(null=True)
    severity = CharField(max_length=32, null=True)
    status = CharField(max_length=32, null=True)
    occurred_at = DateTimeField(default=utc_now, index=True)
    recorded_at = DateTimeField(default=utc_now)
    schema_version = IntegerField(default=1)
    payload = JSONTextField(default=dict)
    change_event = DeferredForeignKey(
        "ChangeEvent",
        null=True,
        backref="service_events",
        on_delete="RESTRICT",
        index=True,
    )
    change_relation_type = CharField(
        max_length=32,
        null=True,
        constraints=[Check(
            "change_relation_type IN ('changed', 'reported_affected', 'inferred_impact')"
        )],
    )

    class Meta:
        table_name = "service_event"
        indexes = (
            (("service", "occurred_at"), False),
            (("group", "occurred_at"), False),
            (("team", "occurred_at"), False),
            (("service", "category", "occurred_at"), False),
            (("service", "event_type", "occurred_at"), False),
            (("source", "source_ref"), False),
            (("service", "source", "dedup_key"), True),
            (("service", "change_event", "change_relation_type"), True),
        )


class ServiceImpactSnapshot(BaseModel):
    """Point-in-time Service Impact v2 computation snapshot."""

    id = AutoField()
    uid = UUIDField(default=uuid.uuid4, unique=True, index=True)

    group = ForeignKeyField(Group, null=True, backref="service_impact_snapshots", on_delete="SET NULL")
    team = ForeignKeyField(Team, null=True, backref="service_impact_snapshots", on_delete="SET NULL")
    service = ForeignKeyField(Service, null=True, backref="impact_snapshots", on_delete="SET NULL")

    source = CharField(default="manual", index=True)
    scope = CharField(default="all", index=True)
    captured_at = DateTimeField(default=utc_now, index=True)

    max_depth = IntegerField(default=5)
    include_disabled = BooleanField(default=False)
    include_operational = BooleanField(default=True)

    services_count = IntegerField(default=0)
    affected_services = IntegerField(default=0)
    critical_services = IntegerField(default=0)
    major_outage_services = IntegerField(default=0)
    partial_outage_services = IntegerField(default=0)
    degraded_services = IntegerField(default=0)
    maintenance_services = IntegerField(default=0)
    unknown_services = IntegerField(default=0)

    alert_group_impacted_services = IntegerField(default=0)
    dependency_impacted_services = IntegerField(default=0)
    own_status_impacted_services = IntegerField(default=0)

    open_alert_groups_total = IntegerField(default=0)
    critical_open_alert_groups_total = IntegerField(default=0)
    upstream_issues_total = IntegerField(default=0)
    cycle_detected_count = IntegerField(default=0)
    depth_limited_count = IntegerField(default=0)

    summary = JSONTextField(default=dict)
    filters = JSONTextField(default=dict)
    payload = JSONTextField(default=dict)

    created_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "service_impact_snapshot"
        indexes = (
            (("team", "captured_at"), False),
            (("service", "captured_at"), False),
            (("source", "captured_at"), False),
        )


class ServiceImpactSnapshotItem(BaseModel):
    """One service row inside a Service Impact snapshot."""

    id = AutoField()
    snapshot = ForeignKeyField(ServiceImpactSnapshot, backref="items", on_delete="CASCADE")

    group = ForeignKeyField(Group, null=True, backref="service_impact_snapshot_items", on_delete="SET NULL")
    team = ForeignKeyField(Team, null=True, backref="service_impact_snapshot_items", on_delete="SET NULL")
    service = ForeignKeyField(Service, null=True, backref="impact_snapshot_items", on_delete="SET NULL")

    captured_at = DateTimeField(index=True)

    service_slug = CharField(null=True)
    service_name = CharField(null=True)
    team_slug = CharField(null=True)
    team_name = CharField(null=True)
    criticality = CharField(null=True)
    tier = CharField(null=True)

    own_status = CharField(default="operational", index=True)
    alert_impact_status = CharField(default="operational", index=True)
    dependency_impact_status = CharField(default="operational", index=True)
    effective_status = CharField(default="operational", index=True)
    primary_reason = CharField(default="none", index=True)

    open_alert_groups = IntegerField(default=0)
    critical_open_alert_groups = IntegerField(default=0)
    upstream_issues_count = IntegerField(default=0)

    blast_radius_direct = IntegerField(default=0)
    blast_radius_total = IntegerField(default=0)
    blast_radius_critical = IntegerField(default=0)
    blast_radius_tier_1 = IntegerField(default=0)

    cycle_detected = BooleanField(default=False, index=True)
    depth_limited = BooleanField(default=False, index=True)

    root_causes = JSONTextField(default=list)
    explanation = JSONTextField(null=True)
    blast_radius = JSONTextField(null=True)
    payload = JSONTextField(default=dict)

    created_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "service_impact_snapshot_item"
        indexes = (
            (("snapshot", "service"), True),
            (("captured_at", "effective_status"), False),
            (("team", "captured_at"), False),
            (("service", "captured_at"), False),
            (("primary_reason", "captured_at"), False),
        )


class ServiceImpactCaptureHead(BaseModel):
    """Last distinct state for one source, visibility scope and filter set."""

    scope_key = CharField(primary_key=True, max_length=64)
    digest = CharField(null=True, max_length=64)
    snapshot = ForeignKeyField(ServiceImpactSnapshot, null=True, on_delete="CASCADE")

    class Meta:
        table_name = "service_impact_capture_head"


class ServiceImpactObservation(BaseModel):
    """Confirmation of a previously captured state at an actual sampling time."""

    snapshot = ForeignKeyField(ServiceImpactSnapshot, on_delete="CASCADE")
    observed_at = DateTimeField(index=True)

    class Meta:
        table_name = "service_impact_observation"
        indexes = ((("snapshot", "observed_at"), True),)


class ServiceStandard(SoftDeleteModel):
    """Readiness standard applied to services within a group."""

    id = AutoField()
    uid = UUIDField(default=uuid.uuid4, unique=True, index=True)
    group = ForeignKeyField(Group, backref="service_standards", on_delete="CASCADE")
    slug = CharField()
    name = CharField()
    description = TextField(null=True)
    applies_to = JSONTextField(default=dict)
    enabled = BooleanField(default=True)
    created_by = ForeignKeyField(User, null=True, backref="created_service_standards", on_delete="SET NULL")
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "service_standard"
        indexes = (
            (("group", "slug"), True),
            (("group", "enabled"), False),
        )


class ServiceStandardCheck(SoftDeleteModel):
    """One readiness check belonging to a service standard."""

    id = AutoField()
    uid = UUIDField(default=uuid.uuid4, unique=True, index=True)
    standard = ForeignKeyField(ServiceStandard, backref="checks", on_delete="CASCADE")
    slug = CharField()
    name = CharField()
    description = TextField(null=True)
    check_type = CharField(index=True)
    configuration = JSONTextField(default=dict)
    weight = IntegerField(default=1)
    severity = CharField(default="warning")
    required = BooleanField(default=True)
    enabled = BooleanField(default=True)
    position = IntegerField(default=0)
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "service_standard_check"
        indexes = (
            (("standard", "slug"), True),
            (("standard", "position"), False),
            (("check_type", "enabled"), False),
        )


class ServiceReadinessEvaluation(BaseModel):
    """Immutable evaluation of one standard against one service."""

    id = AutoField()
    uid = UUIDField(default=uuid.uuid4, unique=True, index=True)
    batch_uid = UUIDField(index=True)
    service = ForeignKeyField(Service, backref="readiness_evaluations", on_delete="CASCADE")
    standard = ForeignKeyField(ServiceStandard, backref="evaluations", on_delete="CASCADE")
    status = CharField(index=True)
    score = IntegerField(default=0)
    passed_weight = IntegerField(default=0)
    total_weight = IntegerField(default=0)
    checks_count = IntegerField(default=0)
    failed_count = IntegerField(default=0)
    failed_required_count = IntegerField(default=0)
    failed_critical_count = IntegerField(default=0)
    trigger = CharField(default="system")
    actor_user = ForeignKeyField(User, null=True, backref="service_readiness_evaluations", on_delete="SET NULL")
    content_hash = CharField(null=True, index=True)
    evaluated_at = DateTimeField(default=utc_now, index=True)

    class Meta:
        table_name = "service_readiness_evaluation"
        indexes = (
            (("service", "evaluated_at"), False),
            (("standard", "evaluated_at"), False),
            (("service", "standard", "evaluated_at"), False),
            (("batch_uid", "service"), False),
        )


class ServiceReadinessCheckResult(BaseModel):
    """Immutable result of one readiness check."""

    id = AutoField()
    evaluation = ForeignKeyField(ServiceReadinessEvaluation, backref="results", on_delete="CASCADE")
    check = ForeignKeyField(ServiceStandardCheck, null=True, backref="evaluation_results", on_delete="SET NULL")
    check_uid = UUIDField(null=True)
    check_slug = CharField()
    check_name = CharField()
    check_type = CharField()
    status = CharField(index=True)
    weight = IntegerField(default=1)
    severity = CharField(default="warning")
    required = BooleanField(default=True)
    message = TextField(null=True)
    details = JSONTextField(default=dict)
    evaluated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "service_readiness_check_result"
        indexes = (
            (("evaluation", "status"), False),
            (("check_slug", "status"), False),
        )


class ServiceReadinessState(BaseModel):
    """Current aggregated readiness state for a service."""

    id = AutoField()
    service = ForeignKeyField(Service, unique=True, backref="readiness_state", on_delete="CASCADE")
    batch_uid = UUIDField(index=True)
    status = CharField(index=True)
    score = IntegerField(default=0, index=True)
    standards_count = IntegerField(default=0)
    checks_count = IntegerField(default=0)
    failed_count = IntegerField(default=0)
    failed_required_count = IntegerField(default=0)
    failed_critical_count = IntegerField(default=0)
    content_hash = CharField(null=True, index=True)
    evaluated_at = DateTimeField(default=utc_now, index=True)

    class Meta:
        table_name = "service_readiness_state"
        indexes = (
            (("status", "score"), False),
            (("evaluated_at", "status"), False),
        )


class ServiceRunbook(SoftDeleteModel):
    """Runbook attached to a service."""

    id = AutoField()
    service = ForeignKeyField(Service, backref="runbooks", on_delete="CASCADE")

    title = CharField()
    description = TextField(null=True)
    url = TextField()

    severity = CharField(null=True)
    matcher_preset = ForeignKeyField(
        MatcherPreset,
        null=True,
        backref="service_runbooks",
        on_delete="RESTRICT",
    )
    matchers = JSONTextField(null=True)
    priority = IntegerField(default=100)

    enabled = BooleanField(default=True)
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "service_runbook"
        indexes = (
            (("service", "priority"), False),
            (("service", "enabled"), False),
        )


class ServiceLink(SoftDeleteModel):
    """Useful service link such as dashboard, logs, repository or docs."""

    id = AutoField()
    service = ForeignKeyField(Service, backref="links", on_delete="CASCADE")

    link_type = CharField(default="other")
    label = CharField()
    url = TextField()
    description = TextField(null=True)
    priority = IntegerField(default=100)

    enabled = BooleanField(default=True)
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "service_link"
        indexes = (
            (("service", "link_type"), False),
            (("service", "priority"), False),
        )


class IncidentPriority(BaseModel):
    """Configurable incident priority."""

    id = AutoField()

    slug = CharField(unique=True, index=True)
    name = CharField()
    description = TextField(null=True)

    level = IntegerField(index=True)
    color = CharField(null=True)

    enabled = BooleanField(default=True, index=True)
    default = BooleanField(default=False, index=True)

    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "incident_priority"
        indexes = (
            (("level", "enabled"), False),
        )


class PriorityPolicy(SoftDeleteModel):
    """Automatic incident priority policy owned by a team."""

    id = AutoField()

    team = ForeignKeyField(
        Team,
        backref="priority_policies",
        on_delete="CASCADE",
    )

    name = CharField()
    description = TextField(null=True)

    enabled = BooleanField(default=True, index=True)
    default_for_team = BooleanField(default=False, index=True)

    update_mode = CharField(default="raise_only")
    source_priority_mode = CharField(default="ignore")
    fallback_mode = CharField(default="severity_mapping")

    fallback_priority = ForeignKeyField(
        IncidentPriority,
        null=True,
        backref="fallback_for_priority_policies",
        on_delete="SET NULL",
    )

    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "priority_policy"
        indexes = (
            (("team", "name"), True),
            (("team", "enabled"), False),
            (("team", "default_for_team"), False),
        )


class PriorityPolicyRule(SoftDeleteModel):
    """One ordered priority resolution rule."""

    id = AutoField()

    policy = ForeignKeyField(
        PriorityPolicy,
        backref="rules",
        on_delete="CASCADE",
    )

    name = CharField()
    description = TextField(null=True)
    position = IntegerField()

    matchers = JSONTextField(default=dict)
    matcher_preset = ForeignKeyField(
        MatcherPreset,
        null=True,
        backref="priority_policy_rules",
        on_delete="RESTRICT",
    )

    priority = ForeignKeyField(
        IncidentPriority,
        backref="priority_policy_rules",
        on_delete="RESTRICT",
    )

    enabled = BooleanField(default=True, index=True)

    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "priority_policy_rule"
        indexes = (
            (("policy", "position"), False),
            (("policy", "enabled"), False),
        )


class ServiceOwner(BaseModel):
    """Additional service owner or stakeholder."""

    id = AutoField()
    service = ForeignKeyField(Service, backref="owners", on_delete="CASCADE")
    user = ForeignKeyField(User, backref="service_ownerships", on_delete="CASCADE")
    role = CharField(default="owner")
    active = BooleanField(default=True)
    notify_on_created = BooleanField(default=True)
    notify_on_priority_change = BooleanField(default=True)
    notify_on_status_change = BooleanField(default=True)
    notify_on_resolved = BooleanField(default=True)
    notify_on_comment = BooleanField(default=True)
    created_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "service_owner"
        indexes = (
            (("service", "user", "role"), True),
        )


class ServiceSli(SoftDeleteModel):
    """Service Level Indicator definition for a service."""

    id = AutoField()
    service = ForeignKeyField(Service, backref="slis", on_delete="CASCADE")

    slug = CharField()
    name = CharField()
    description = TextField(null=True)

    sli_type = CharField(index=True)
    source = CharField(default="incidentrelay_alert_groups", index=True)
    configuration = JSONTextField(default=dict)

    severity = CharField(null=True, index=True)
    priority = CharField(null=True, index=True)

    enabled = BooleanField(default=True, index=True)
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "service_sli"
        indexes = (
            (("service", "slug"), True),
            (("service", "enabled"), False),
            (("sli_type", "source"), False),
        )


class ServiceSlo(SoftDeleteModel):
    """Service Level Objective attached to one SLI."""

    id = AutoField()
    service = ForeignKeyField(Service, backref="slos", on_delete="CASCADE")
    sli = ForeignKeyField(ServiceSli, backref="slos", on_delete="CASCADE")

    name = CharField()
    description = TextField(null=True)

    comparison = CharField(default="percent_good_gte")
    target_percent_basis_points = IntegerField(null=True)
    threshold_seconds = IntegerField(null=True)
    threshold_count = IntegerField(null=True)
    window_days = IntegerField(default=30)

    exclude_maintenance = BooleanField(default=True)
    include_open_alerts = BooleanField(default=True)

    enabled = BooleanField(default=True, index=True)
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "service_slo"
        indexes = (
            (("service", "name"), True),
            (("service", "enabled"), False),
            (("sli", "enabled"), False),
        )


class ServiceSloMeasurement(BaseModel):
    """Point-in-time SLO calculation result."""

    id = AutoField()
    service = ForeignKeyField(Service, backref="slo_measurements", on_delete="CASCADE")
    sli = ForeignKeyField(ServiceSli, backref="measurements", on_delete="CASCADE")
    slo = ForeignKeyField(ServiceSlo, backref="measurements", on_delete="CASCADE")

    window_start = DateTimeField(index=True)
    window_end = DateTimeField(index=True)
    status = CharField(index=True)

    value_basis_points = IntegerField(null=True)
    value_count = IntegerField(null=True)
    target_basis_points = IntegerField(null=True)
    threshold_seconds = IntegerField(null=True)
    threshold_count = IntegerField(null=True)

    good_count = IntegerField(default=0)
    total_count = IntegerField(default=0)
    bad_count = IntegerField(default=0)
    pending_count = IntegerField(default=0)

    downtime_seconds = IntegerField(null=True)
    budget_seconds = IntegerField(null=True)
    budget_consumed_seconds = IntegerField(null=True)
    budget_remaining_seconds = IntegerField(null=True)

    calculated_at = DateTimeField(default=utc_now, index=True)
    details = JSONTextField(default=dict)

    class Meta:
        table_name = "service_slo_measurement"
        indexes = (
            (("slo", "calculated_at"), False),
            (("service", "calculated_at"), False),
            (("status", "calculated_at"), False),
        )


class Heartbeat(SoftDeleteModel):
    """Dead-man-switch check expecting recurring success pings."""

    id = AutoField()
    uid = UUIDField(default=uuid.uuid4, unique=True, index=True)

    group = ForeignKeyField(Group, null=True, backref="heartbeats", on_delete="CASCADE")
    team = ForeignKeyField(Team, backref="heartbeats", on_delete="CASCADE")
    service = ForeignKeyField(Service, null=True, backref="heartbeats", on_delete="SET NULL")
    route = DeferredForeignKey("AlertRoute", backref="heartbeats", on_delete="CASCADE")

    name = CharField()
    slug = CharField()
    description = TextField(null=True)

    mode = CharField(default="interval", index=True)
    expected_interval_seconds = IntegerField(null=True)
    grace_period_seconds = IntegerField(default=300)

    schedule_kind = CharField(null=True)
    schedule_time = CharField(null=True)
    schedule_weekday = IntegerField(null=True)
    schedule_monthday = IntegerField(null=True)
    timezone = CharField(default="UTC")

    status = CharField(default="new", index=True)
    enabled = BooleanField(default=True, index=True)
    auto_resolve = BooleanField(default=True)

    instance_tracking_enabled = BooleanField(default=False, index=True)
    instance_key = CharField(default="instance")
    expected_instances_mode = CharField(default="none", index=True)
    auto_discovery_ttl_days = IntegerField(null=True)

    severity = CharField(default="critical", index=True)
    priority_slug = CharField(default="p2", index=True)

    token_prefix = CharField(null=True, index=True)
    token_hash = CharField(unique=True, index=True)

    last_seen_at = DateTimeField(null=True, index=True)
    last_payload = JSONTextField(null=True)
    last_remote_addr = CharField(null=True)
    last_user_agent = TextField(null=True)

    next_expected_at = DateTimeField(null=True, index=True)
    overdue_since = DateTimeField(null=True, index=True)
    last_overdue_at = DateTimeField(null=True)
    last_recovered_at = DateTimeField(null=True)

    current_alert_group = DeferredForeignKey(
        "AlertGroup",
        null=True,
        backref="heartbeat_overdue_checks",
        on_delete="SET NULL",
    )

    labels = JSONTextField(default=dict)
    metadata = JSONTextField(default=dict)

    created_by = ForeignKeyField(User, null=True, backref="created_heartbeats", on_delete="SET NULL")
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "heartbeat"
        indexes = (
            (("team", "slug"), True),
            (("team", "status"), False),
            (("group", "enabled"), False),
            (("route", "enabled"), False),
            (("status", "next_expected_at"), False),
            (("team", "instance_tracking_enabled"), False),
        )


class HeartbeatInstance(BaseModel):
    """Per-producer state for multi-instance heartbeats."""

    id = AutoField()
    heartbeat = ForeignKeyField(Heartbeat, backref="instances", on_delete="CASCADE")
    instance_key = CharField()

    status = CharField(default="new", index=True)
    enabled = BooleanField(default=True, index=True)
    auto_discovered = BooleanField(default=True, index=True)

    first_seen_at = DateTimeField(null=True)
    last_seen_at = DateTimeField(null=True, index=True)
    last_payload = JSONTextField(null=True)
    last_remote_addr = CharField(null=True)
    last_user_agent = TextField(null=True)

    next_expected_at = DateTimeField(null=True, index=True)
    overdue_since = DateTimeField(null=True, index=True)
    last_overdue_at = DateTimeField(null=True)
    last_recovered_at = DateTimeField(null=True)

    current_alert_group = DeferredForeignKey(
        "AlertGroup",
        null=True,
        backref="heartbeat_instance_overdue_checks",
        on_delete="SET NULL",
    )

    metadata = JSONTextField(default=dict)
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "heartbeat_instance"
        indexes = (
            (("heartbeat", "instance_key"), True),
            (("heartbeat", "status"), False),
            (("enabled", "next_expected_at"), False),
            (("heartbeat", "auto_discovered"), False),
        )


class HeartbeatPing(BaseModel):
    """History of heartbeat pings and state transitions."""

    id = AutoField()
    heartbeat = ForeignKeyField(Heartbeat, backref="pings", on_delete="CASCADE")
    received_at = DateTimeField(default=utc_now, index=True)
    event_type = CharField(default="ping", index=True)
    instance_key = CharField(null=True, index=True)
    status_before = CharField(null=True)
    status_after = CharField(null=True)
    message = TextField(null=True)
    payload = JSONTextField(null=True)
    remote_addr = CharField(null=True)
    user_agent = TextField(null=True)
    alert_group = DeferredForeignKey("AlertGroup", null=True, backref="heartbeat_events", on_delete="SET NULL")

    class Meta:
        table_name = "heartbeat_ping"
        indexes = (
            (("heartbeat", "received_at"), False),
            (("heartbeat", "event_type"), False),
        )


class AlertRoute(SoftDeleteModel):
    """Route incoming alerts to a team, rotation and channels."""

    id = AutoField()
    team = ForeignKeyField(Team, backref="alert_routes", on_delete="CASCADE")
    name = CharField()
    source = CharField()
    rotation = ForeignKeyField(Rotation, backref="alert_routes", null=True, on_delete="SET NULL")
    escalation_policy = ForeignKeyField(
        EscalationPolicy,
        backref="alert_routes",
        null=True,
        on_delete="SET NULL",
    )
    matcher_preset = ForeignKeyField(
        MatcherPreset,
        null=True,
        backref="alert_routes",
        on_delete="RESTRICT",
    )
    matchers = JSONTextField(null=True)
    group_by = JSONTextField(null=True)
    integration_config = JSONTextField(null=True)
    notification_channel_mode = CharField(
        default="route_only",
        index=True,
    )
    intake_token_prefix = CharField(null=True, index=True)
    intake_token_hash = CharField(null=True)
    enabled = BooleanField(default=True)
    created_at = DateTimeField(default=utc_now)
    service = ForeignKeyField(
        Service,
        null=True,
        backref="alert_routes",
        on_delete="SET NULL",
    )

    class Meta:
        indexes = (
            (("team", "name"), True),
        )


class MaintenanceWindow(SoftDeleteModel):
    """Planned maintenance window."""

    id = AutoField()

    group = ForeignKeyField(
        Group,
        null=True,
        backref="maintenance_windows",
        on_delete="CASCADE",
    )
    team = ForeignKeyField(
        Team,
        null=True,
        backref="maintenance_windows",
        on_delete="CASCADE",
    )

    name = CharField()
    description = TextField(null=True)

    starts_at = DateTimeField()
    ends_at = DateTimeField()

    timezone = CharField(default="UTC")
    rrule = TextField(null=True)

    behavior = CharField(default="suppress_notifications", index=True)
    status = CharField(default="scheduled", index=True)

    enabled = BooleanField(default=True, index=True)
    apply_to_existing = BooleanField(default=False)
    reactivate_on_end = BooleanField(default=True)
    reconciled_at = DateTimeField(null=True)

    created_by = ForeignKeyField(
        User,
        null=True,
        backref="created_maintenance_windows",
        on_delete="SET NULL",
    )

    cancelled_by = ForeignKeyField(
        User,
        null=True,
        backref="cancelled_maintenance_windows",
        on_delete="SET NULL",
    )
    cancelled_at = DateTimeField(null=True)
    cancel_reason = TextField(null=True)

    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "maintenance_window"
        indexes = (
            (("team", "starts_at"), False),
            (("group", "starts_at"), False),
            (("status", "enabled"), False),
            (("starts_at", "ends_at"), False),
        )


class MaintenanceWindowService(BaseModel):
    """Legacy link maintenance window to affected services."""

    id = AutoField()

    maintenance_window = ForeignKeyField(
        MaintenanceWindow,
        backref="service_links",
        on_delete="CASCADE",
    )
    service = ForeignKeyField(
        Service,
        backref="maintenance_windows",
        on_delete="CASCADE",
    )

    created_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "maintenance_window_service"
        indexes = (
            (("maintenance_window", "service"), True),
        )


class MaintenanceWindowScope(BaseModel):
    """Target scope for a maintenance window."""

    id = AutoField()

    maintenance_window = ForeignKeyField(
        MaintenanceWindow,
        backref="scopes",
        on_delete="CASCADE",
    )

    scope_type = CharField(index=True)
    group = ForeignKeyField(
        Group,
        null=True,
        backref="maintenance_window_scopes",
        on_delete="CASCADE",
    )
    team = ForeignKeyField(
        Team,
        null=True,
        backref="maintenance_window_scopes",
        on_delete="CASCADE",
    )
    service = ForeignKeyField(
        Service,
        null=True,
        backref="maintenance_window_scopes",
        on_delete="CASCADE",
    )
    route = ForeignKeyField(
        AlertRoute,
        null=True,
        backref="maintenance_window_scopes",
        on_delete="CASCADE",
    )

    created_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "maintenance_window_scope"
        indexes = (
            (("maintenance_window", "scope_type"), False),
            (("group", "scope_type"), False),
            (("team", "scope_type"), False),
            (("service", "scope_type"), False),
            (("route", "scope_type"), False),
        )


class ServiceMatchRule(SoftDeleteModel):
    """Map alerts to affected services after an alert route has matched."""

    id = AutoField()
    team = ForeignKeyField(Team, backref="service_match_rules", on_delete="CASCADE")
    route = ForeignKeyField(
        AlertRoute,
        null=True,
        backref="service_match_rules",
        on_delete="CASCADE",
    )
    service = ForeignKeyField(Service, backref="match_rules", on_delete="CASCADE")

    position = IntegerField(default=0)
    name = CharField()
    description = TextField(null=True)
    matcher_preset = ForeignKeyField(
        MatcherPreset,
        null=True,
        backref="service_match_rules",
        on_delete="RESTRICT",
    )
    matchers = JSONTextField(null=True)

    enabled = BooleanField(default=True)
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "service_match_rule"
        indexes = (
            (("route", "position"), False),
            (("team", "position"), False),
            (("service", "enabled"), False),
        )


class MaintenanceWindowAlertApplication(BaseModel):
    """One maintenance effect applied to an unresolved alert group."""

    id = AutoField()
    maintenance_window = ForeignKeyField(
        MaintenanceWindow,
        backref="alert_applications",
        on_delete="CASCADE",
    )
    alert_group = DeferredForeignKey(
        "AlertGroup",
        backref="maintenance_applications",
        on_delete="CASCADE",
    )
    behavior = CharField(index=True)
    application_source = CharField(default="new")
    previous_status = CharField(null=True)
    occurrence_started_at = DateTimeField(null=True)
    active = BooleanField(default=True, index=True)
    applied_at = DateTimeField(default=utc_now)
    retained_at = DateTimeField(null=True)
    released_at = DateTimeField(null=True)
    release_reason = CharField(null=True)

    class Meta:
        table_name = "maintenance_window_alert_application"
        indexes = (
            (("maintenance_window", "alert_group"), True),
            (("alert_group", "active"), False),
            (("maintenance_window", "active"), False),
        )


class AlertRouteChannel(BaseModel):
    """Link an alert route to notification channels."""

    id = AutoField()
    route = ForeignKeyField(AlertRoute, backref="route_channels", on_delete="CASCADE")
    channel = ForeignKeyField(NotificationChannel, backref="channel_routes", on_delete="CASCADE")

    class Meta:
        indexes = (
            (("route", "channel"), True),
        )


class Incident(BaseModel):
    """First-class operational incident, independent from AlertGroup lifecycle."""

    coordinator = JSONTextField(null=True)

    id = AutoField()
    team = ForeignKeyField(
        Team,
        null=True,
        backref="incidents",
        on_delete="SET NULL",
    )
    service = ForeignKeyField(
        Service,
        null=True,
        backref="incidents",
        on_delete="SET NULL",
    )
    priority = ForeignKeyField(
        IncidentPriority,
        null=True,
        backref="incidents",
        on_delete="SET NULL",
    )
    assignee = ForeignKeyField(
        User,
        null=True,
        backref="assigned_incidents",
        on_delete="SET NULL",
    )

    workflow_status = CharField(default="declared", index=True)
    title = CharField()
    description = TextField(null=True)
    summary = TextField(null=True)
    root_cause = TextField(null=True)
    resolution_summary = TextField(null=True)

    declared_by = ForeignKeyField(
        User,
        null=True,
        backref="declared_incidents",
        on_delete="SET NULL",
    )
    declared_at = DateTimeField(default=utc_now, index=True)
    investigation_started_at = DateTimeField(null=True)
    identified_at = DateTimeField(null=True)
    monitoring_at = DateTimeField(null=True)
    resolved_at = DateTimeField(null=True, index=True)
    closed_by = ForeignKeyField(
        User,
        null=True,
        backref="closed_incidents",
        on_delete="SET NULL",
    )
    closed_at = DateTimeField(null=True, index=True)

    # Incremented by service-layer compare-and-swap updates.
    row_version = IntegerField(default=1)
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now, index=True)

    class Meta:
        table_name = "incident"
        indexes = (
            (("team", "workflow_status"), False),
            (("service", "workflow_status"), False),
            (("assignee", "workflow_status"), False),
            (("priority", "workflow_status"), False),
            (("workflow_status", "updated_at"), False),
        )


class IncidentMerge(BaseModel):
    """Canonical destination for a historical Incident."""

    source = ForeignKeyField(Incident, primary_key=True, backref="merge_record", on_delete="CASCADE")
    merged_into = ForeignKeyField(Incident, backref="merged_incidents", on_delete="RESTRICT")
    merged_by = ForeignKeyField(User, null=True, on_delete="SET NULL")
    merged_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "incident_merge"
        constraints = [Check("source_id <> merged_into_id")]


class IncidentComment(BaseModel):
    """Operational comment attached to a first-class Incident."""

    id = AutoField()
    incident = ForeignKeyField(Incident, backref="comments", on_delete="CASCADE")
    author = ForeignKeyField(User, null=True, backref="incident_comments", on_delete="SET NULL")
    body = TextField()
    created_at = DateTimeField(default=utc_now, index=True)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "incident_comment"
        indexes = ((('incident', 'created_at'), False),)


class IncidentService(BaseModel):
    """Affected service associated with an Incident independent of its owning team."""

    id = AutoField()
    incident = ForeignKeyField(Incident, backref="affected_services", on_delete="CASCADE")
    service = ForeignKeyField(Service, backref="affected_incidents", on_delete="CASCADE")
    added_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "incident_service"
        indexes = ((('incident', 'service'), True),)


class IncidentEvent(BaseModel):
    """Immutable operational timeline event for a first-class Incident."""

    id = AutoField()
    incident = ForeignKeyField(Incident, backref="events", on_delete="CASCADE")
    event_type = CharField(index=True)
    user = ForeignKeyField(User, null=True, backref="incident_events", on_delete="SET NULL")
    message = TextField(null=True)
    data = JSONTextField(default=dict)
    created_at = DateTimeField(default=utc_now, index=True)

    class Meta:
        table_name = "incident_event"
        indexes = (
            (("incident", "created_at"), False),
            (("incident", "event_type"), False),
        )


class AlertGroup(BaseModel):
    """Logical incident/group containing one or more concrete alerts."""
    _compiled_write_sql = True

    id = AutoField()

    current_episode = DeferredForeignKey(
        "AlertGroupEpisode", null=True, backref="current_for_groups",
        on_delete="SET NULL",
    )

    team = ForeignKeyField(Team, null=True, backref="alert_groups", on_delete="SET NULL")
    route = ForeignKeyField(AlertRoute, null=True, backref="alert_groups", on_delete="SET NULL")
    service = ForeignKeyField(Service, null=True, backref="alert_groups", on_delete="SET NULL")
    rotation = ForeignKeyField(Rotation, null=True, backref="alert_groups", on_delete="SET NULL")

    escalation_policy = ForeignKeyField(
        EscalationPolicy,
        null=True,
        backref="alert_groups",
        on_delete="SET NULL",
    )
    escalation_rule = ForeignKeyField(
        EscalationPolicyRule,
        null=True,
        backref="alert_groups",
        on_delete="SET NULL",
    )
    notification_policy = ForeignKeyField(
        NotificationPolicy,
        null=True,
        backref="alert_groups",
        on_delete="SET NULL",
        index=True,
    )

    next_escalation_at = DateTimeField(null=True, index=True)
    last_escalated_at = DateTimeField(null=True)
    escalation_repeat_count = IntegerField(default=0)
    escalation_level = IntegerField(default=0)

    # Snapshot for this policy step. NULL means ordinary single-assignee delivery.
    escalation_recipient_ids = JSONTextField(null=True)
    assignee = ForeignKeyField(User, null=True, backref="assigned_alert_groups", on_delete="SET NULL")

    source = CharField()
    group_key_hash = CharField(index=True)
    group_key = TextField()

    title = TextField()
    message = TextField(null=True)
    severity = CharField(null=True)

    common_labels = JSONTextField(null=True)
    label_values = JSONTextField(null=True)
    payload_summary = JSONTextField(null=True)

    status = CharField(default="firing", index=True)
    previous_status = CharField(null=True)

    acknowledged_by = ForeignKeyField(
        User,
        null=True,
        backref="acknowledged_alert_groups",
        on_delete="SET NULL",
    )
    acknowledged_at = DateTimeField(null=True)

    resolved_by = ForeignKeyField(
        User,
        null=True,
        backref="resolved_alert_groups",
        on_delete="SET NULL",
    )
    resolved_at = DateTimeField(null=True)

    first_seen_at = DateTimeField(default=utc_now)
    last_seen_at = DateTimeField(default=utc_now)
    last_notification_at = DateTimeField(null=True)
    notification_due_at = DateTimeField(null=True, index=True)
    notification_pending = BooleanField(default=False, index=True)
    notification_reason = CharField(null=True)

    alert_count = IntegerField(default=0)
    firing_count = IntegerField(default=0)
    acknowledged_count = IntegerField(default=0)
    resolved_count = IntegerField(default=0)
    silenced_count = IntegerField(default=0)

    reminder_count = IntegerField(default=0)
    silenced = BooleanField(default=False)

    merged_into = ForeignKeyField(
        "self",
        null=True,
        backref="merged_groups",
        on_delete="SET NULL",
    )
    merged_by = ForeignKeyField(
        User,
        null=True,
        backref="merged_alert_groups",
        on_delete="SET NULL",
    )
    merged_at = DateTimeField(null=True)
    merge_reason = TextField(null=True)

    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    priority = ForeignKeyField(
        IncidentPriority,
        null=True,
        backref="alert_groups",
        on_delete="SET NULL",
    )

    priority_slug = CharField(default="p3", index=True)
    priority_order = IntegerField(default=3, index=True)
    priority_set_manually = BooleanField(default=False, index=True)

    priority_set_by = ForeignKeyField(
        User,
        null=True,
        backref="priority_changes",
        on_delete="SET NULL",
    )

    priority_set_at = DateTimeField(null=True)

    maintenance_window = ForeignKeyField(
        MaintenanceWindow,
        null=True,
        backref="alert_groups",
        on_delete="SET NULL",
    )

    maintenance_behavior = CharField(null=True)
    maintenance_suppressed = BooleanField(default=False, index=True)
    orchestration_suppressed = BooleanField(default=False, index=True)
    orchestration_suppress_reason = TextField(null=True)

    class Meta:
        table_name = "alert_group"
        indexes = (
            (("team", "status"), False),
            (("source", "group_key_hash", "status"), False),
            (("route", "status"), False),
            (("service", "status"), False),
            (("status", "resolved_at"), False),
        )


class AlertGroupCoordinator(BaseModel):
    """Last explicit coordination duty selected by orchestration for an alert group."""

    alert_group = ForeignKeyField(AlertGroup, primary_key=True, on_delete="CASCADE")
    role = ForeignKeyField(OnCallRole, on_delete="CASCADE")

    class Meta:
        table_name = "alert_group_coordinator"


class IncidentDraft(BaseModel):
    """A proposal for one AlertGroup episode, separate from declared Incidents."""

    id = UUIDField(primary_key=True, default=uuid.uuid4)
    alert_group = ForeignKeyField(AlertGroup, backref="incident_drafts", on_delete="CASCADE")
    # Zero represents legacy groups without an episode. Keep the snapshot even after recovery.
    episode_id = IntegerField(default=0)
    owner_group = ForeignKeyField(Group, on_delete="CASCADE")
    team = ForeignKeyField(Team, on_delete="CASCADE")
    service = ForeignKeyField(Service, null=True, on_delete="CASCADE")
    title = CharField()
    priority_slug = CharField(null=True)
    origin = JSONTextField()
    created_at = DateTimeField(default=utc_now)
    state = CharField(default="pending")
    decided_at = DateTimeField(null=True)
    decided_by = ForeignKeyField(User, null=True, on_delete="SET NULL")
    incident = ForeignKeyField(Incident, null=True, on_delete="SET NULL")

    class Meta:
        table_name = "incident_draft"
        indexes = (
            (("alert_group", "episode_id"), True),
            (("team", "state"), False),
        )


class AlertGroupReview(BaseModel):
    """Latest operator assessment, versioned independently of the signal lifecycle."""

    group = ForeignKeyField(AlertGroup, primary_key=True, on_delete="CASCADE")
    classification = CharField(null=True, index=True)
    note = TextField(null=True)
    canonical_group = ForeignKeyField(AlertGroup, null=True, on_delete="SET NULL", backref="duplicate_reviews")
    incident = ForeignKeyField(Incident, null=True, on_delete="SET NULL")
    classified_by = ForeignKeyField(User, null=True, on_delete="SET NULL")
    classified_at = DateTimeField(null=True)
    version = IntegerField(default=0)

    class Meta:
        table_name = "alert_group_review"


class IncidentAlertGroupLink(BaseModel):
    """Historical, non-destructive link between Incident and AlertGroup."""

    id = AutoField()
    incident = ForeignKeyField(
        Incident,
        backref="alert_group_links",
        on_delete="CASCADE",
    )
    alert_group = ForeignKeyField(
        AlertGroup,
        backref="incident_links",
        on_delete="CASCADE",
    )
    relation_type = CharField(default="related", index=True)
    linked_by = ForeignKeyField(
        User,
        null=True,
        backref="created_incident_alert_group_links",
        on_delete="SET NULL",
    )
    linked_at = DateTimeField(default=utc_now, index=True)
    removed_by = ForeignKeyField(
        User,
        null=True,
        backref="removed_incident_alert_group_links",
        on_delete="SET NULL",
    )
    removed_at = DateTimeField(null=True, index=True)

    class Meta:
        table_name = "incident_alert_group_link"
        indexes = (
            (("incident", "alert_group"), False),
            (("incident", "removed_at"), False),
            (("alert_group", "removed_at"), False),
        )


class AlertGroupShelve(BaseModel):
    """Operator-controlled temporary suppression for one alert group."""

    id = AutoField()
    alert_group = ForeignKeyField(
        AlertGroup,
        backref="shelves",
        on_delete="CASCADE",
        index=True,
    )
    shelved_by = ForeignKeyField(
        User,
        null=True,
        backref="alert_group_shelves",
        on_delete="SET NULL",
    )
    reason = TextField(null=True)
    source = CharField(default="ui")
    shelved_at = DateTimeField(default=utc_now, index=True)
    ends_at = DateTimeField(null=True, index=True)
    active = BooleanField(default=True, index=True)
    unshelved_at = DateTimeField(null=True)
    unshelved_by = ForeignKeyField(
        User,
        null=True,
        backref="alert_group_unshelves",
        on_delete="SET NULL",
    )
    unshelve_reason = TextField(null=True)
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "alert_group_shelve"
        indexes = (
            (("alert_group", "active"), False),
            (("active", "ends_at"), False),
        )


class Alert(BaseModel):
    """Alert stored after normalization and routing."""
    _compiled_write_sql = True

    id = AutoField()
    team = ForeignKeyField(Team, null=True, backref="alerts", on_delete="SET NULL")
    route = ForeignKeyField(AlertRoute, null=True, backref="alerts", on_delete="SET NULL")
    rotation = ForeignKeyField(Rotation, null=True, backref="alerts", on_delete="SET NULL")
    escalation_policy = ForeignKeyField(
        EscalationPolicy,
        null=True,
        backref="alerts",
        on_delete="SET NULL",
    )
    escalation_rule = ForeignKeyField(
        EscalationPolicyRule,
        null=True,
        backref="alerts",
        on_delete="SET NULL",
    )
    notification_policy = ForeignKeyField(
        NotificationPolicy,
        null=True,
        backref="alerts",
        on_delete="SET NULL",
        index=True,
    )
    next_escalation_at = DateTimeField(null=True, index=True)
    last_escalated_at = DateTimeField(null=True)
    escalation_repeat_count = IntegerField(default=0)
    assignee = ForeignKeyField(User, null=True, backref="assigned_alerts", on_delete="SET NULL")
    source = CharField()
    external_id = TextField(null=True)
    dedup_key = CharField(index=True)
    group_key = TextField()
    title = TextField()
    message = TextField(null=True)
    severity = CharField(null=True)
    priority = ForeignKeyField(
        IncidentPriority,
        null=True,
        backref="alerts",
        on_delete="SET NULL",
    )

    priority_slug = CharField(default="p3", index=True)
    priority_order = IntegerField(default=3, index=True)

    maintenance_window = ForeignKeyField(
        MaintenanceWindow,
        null=True,
        backref="alerts",
        on_delete="SET NULL",
    )

    maintenance_behavior = CharField(null=True)
    maintenance_suppressed = BooleanField(default=False, index=True)
    orchestration_suppressed = BooleanField(default=False, index=True)
    orchestration_suppress_reason = TextField(null=True)
    labels = JSONTextField(null=True)
    payload = JSONTextField(null=True)
    status = CharField(default="firing")
    previous_status = CharField(null=True)
    acknowledged_by = ForeignKeyField(User, null=True, backref="acknowledged_alerts", on_delete="SET NULL")
    acknowledged_at = DateTimeField(null=True)
    first_seen_at = DateTimeField(default=utc_now)
    last_seen_at = DateTimeField(default=utc_now)
    last_notification_at = DateTimeField(null=True)
    reminder_count = IntegerField(default=0)
    escalation_level = IntegerField(default=0)
    silenced = BooleanField(default=False)
    resolved_at = DateTimeField(null=True)
    service = ForeignKeyField(Service, null=True, backref="alerts", on_delete="SET NULL")
    group = ForeignKeyField(
        AlertGroup,
        null=True,
        backref="alerts",
        on_delete="SET NULL",
    )

    class Meta:
        indexes = (
            (("team", "status"), False),
            (("source", "dedup_key"), False),
            (("status", "resolved_at"), False),
        )


class ClosedGoogleMonitoringIncident(BaseModel):
    """A provider close is final, even if its opening webhook has not arrived."""

    dedup_key = CharField(primary_key=True, max_length=64)
    route = ForeignKeyField(AlertRoute, on_delete="CASCADE")

    class Meta:
        table_name = "closed_google_monitoring_incident"


class AlertComment(BaseModel):
    """Human comment attached to an alert group or concrete alert."""

    id = AutoField()

    group = ForeignKeyField(
        AlertGroup,
        null=True,
        backref="comments",
        on_delete="CASCADE",
    )
    alert = ForeignKeyField(
        Alert,
        null=True,
        backref="comments",
        on_delete="CASCADE",
    )

    user = ForeignKeyField(
        User,
        null=True,
        backref="alert_comments",
        on_delete="SET NULL",
    )

    body = TextField()
    source = CharField(default="web", max_length=16)
    author_is_fallback = BooleanField(default=False)

    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    deleted = BooleanField(default=False, index=True)
    deleted_at = DateTimeField(null=True)

    class Meta:
        table_name = "alert_comment"
        indexes = (
            (("group", "created_at"), False),
            (("alert", "created_at"), False),
            (("user", "created_at"), False),
        )


class IncidentResponder(BaseModel):
    """Canonical operational responder request and assignment for Incident."""

    id = AutoField()

    incident = ForeignKeyField(Incident, backref="responders", on_delete="CASCADE")
    role = CharField(default="responder", index=True)

    target_type = CharField(index=True)

    target_user = ForeignKeyField(
        User,
        null=True,
        backref="incident_responder_requests",
        on_delete="SET NULL",
    )
    target_team = ForeignKeyField(
        Team,
        null=True,
        backref="incident_responder_requests",
        on_delete="SET NULL",
    )
    target_rotation = ForeignKeyField(
        Rotation,
        null=True,
        backref="incident_responder_requests",
        on_delete="SET NULL",
    )
    target_escalation_policy = ForeignKeyField(
        EscalationPolicy,
        null=True,
        backref="incident_responder_requests",
        on_delete="SET NULL",
    )

    requested_by = ForeignKeyField(
        User,
        null=True,
        backref="requested_incident_responders",
        on_delete="SET NULL",
    )

    accepted_by = ForeignKeyField(
        User,
        null=True,
        backref="accepted_incident_responder_requests",
        on_delete="SET NULL",
    )

    declined_by = ForeignKeyField(
        User,
        null=True,
        backref="declined_incident_responder_requests",
        on_delete="SET NULL",
    )

    status = CharField(default="requested", index=True)

    message = TextField(null=True)
    response_message = TextField(null=True)

    notification_status = CharField(default="pending", index=True)
    notification_error = TextField(null=True)

    requested_at = DateTimeField(default=utc_now)
    responded_at = DateTimeField(null=True)
    expires_at = DateTimeField(null=True)

    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "incident_responder"
        indexes = (
            (("incident", "status"), False),
            (("target_user", "status"), False),
            (("target_team", "status"), False),
            (("target_rotation", "status"), False),
            (("target_escalation_policy", "status"), False),
        )


class IncidentStakeholder(BaseModel):
    """Stakeholder subscribed to incident updates."""

    id = AutoField()

    incident = ForeignKeyField(Incident, backref="stakeholders", on_delete="CASCADE")

    user = ForeignKeyField(
        User,
        null=True,
        backref="incident_stakeholder_subscriptions",
        on_delete="SET NULL",
    )

    email = CharField(null=True)
    display_name = CharField(null=True)

    role = CharField(default="stakeholder", index=True)
    source = CharField(default="manual", index=True)

    notify_on_created = BooleanField(default=True)
    notify_on_priority_change = BooleanField(default=True)
    notify_on_status_change = BooleanField(default=True)
    notify_on_resolved = BooleanField(default=True)
    notify_on_comment = BooleanField(default=True)

    active = BooleanField(default=True, index=True)

    created_by = ForeignKeyField(
        User,
        null=True,
        backref="created_incident_stakeholders",
        on_delete="SET NULL",
    )

    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "incident_stakeholder"
        indexes = (
            (("incident", "user"), False),
            (("incident", "email"), False),
            (("incident", "role"), False),
            (("incident", "active"), False),
        )


class IncidentNotificationDelivery(BaseModel):
    """One event/recipient/transport, with durable per-device push progress.

    Successful targets are not retried. A provider success followed by a
    process crash before persistence can still cause an at-least-once retry.
    """

    id = AutoField()
    incident = ForeignKeyField(Incident, on_delete="CASCADE")
    event = ForeignKeyField(IncidentEvent, on_delete="CASCADE")
    # Request identity is historical metadata; Incident owns the lifecycle.
    responder_id = IntegerField(null=True, index=True)
    user = ForeignKeyField(User, null=True, on_delete="SET NULL")
    method = CharField(max_length=32)
    target_key = CharField(max_length=255)
    recipient = TextField(null=True)
    payload = JSONTextField()
    subscription_ids = JSONTextField(null=True)
    sent_subscription_ids = JSONTextField(default=list)
    status = CharField(max_length=16, default="pending", index=True)
    attempts = IntegerField(default=0)
    next_attempt_at = DateTimeField(default=utc_now, index=True)
    claim_token = CharField(null=True)
    claim_expires_at = DateTimeField(null=True)
    delivered_count = IntegerField(default=0)
    delivered_at = DateTimeField(null=True)
    last_error = TextField(null=True)
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "incident_notification_delivery"
        indexes = (
            (("event", "method", "target_key"), True),
            (("status", "next_attempt_at"), False),
        )


class AlertEvent(BaseModel):
    """Alert/group history event."""
    _compiled_write_sql = True

    id = AutoField()
    group = ForeignKeyField(AlertGroup, null=True, backref="events", on_delete="CASCADE")
    alert = ForeignKeyField(Alert, null=True, backref="events", on_delete="CASCADE")
    event_type = CharField()
    message = TextField(null=True)
    user = ForeignKeyField(User, null=True, backref="alert_events", on_delete="SET NULL")
    created_at = DateTimeField(default=utc_now)


class AlertExplainTrace(BaseModel):
    """One alert routing/execution explain trace."""
    _compiled_write_sql = True

    id = AutoField()
    trace_id = CharField(unique=True, index=True)

    group = ForeignKeyField(
        AlertGroup,
        null=True,
        backref="explain_traces",
        on_delete="CASCADE",
    )
    alert = ForeignKeyField(
        Alert,
        null=True,
        backref="explain_traces",
        on_delete="CASCADE",
    )

    mode = CharField(default="live", index=True)  # live, dry_run
    trace_level = CharField(default="full")  # full, compact
    source = CharField(null=True, index=True)
    dedup_key = CharField(null=True, index=True)

    status = CharField(default="running", index=True)  # running, completed, stopped, failed
    outcome = CharField(null=True, index=True)  # created, updated, suppressed, ignored, routing_failed
    reason = TextField(null=True)

    input_summary = JSONTextField(null=True)
    result = JSONTextField(null=True)

    started_at = DateTimeField(default=utc_now, index=True)
    finished_at = DateTimeField(null=True, index=True)


class AlertExplainStep(BaseModel):
    """One ordered step inside alert explain trace."""

    id = AutoField()

    trace = ForeignKeyField(
        AlertExplainTrace,
        backref="steps",
        on_delete="CASCADE",
    )

    position = IntegerField(default=0, index=True)

    stage = CharField(index=True)
    code = CharField(index=True)
    status = CharField(default="info", index=True)

    title = CharField()
    message = TextField(null=True)

    data = JSONTextField(null=True)
    created_at = DateTimeField(default=utc_now, index=True)


class AlertGroupMerge(BaseModel):
    """Manual alert group merge history."""

    id = AutoField()
    source_group = ForeignKeyField(AlertGroup, backref="source_merges", on_delete="CASCADE")
    target_group = ForeignKeyField(AlertGroup, backref="target_merges", on_delete="CASCADE")
    merged_by = ForeignKeyField(User, null=True, backref="alert_group_merges", on_delete="SET NULL")
    reason = TextField(null=True)
    created_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "alert_group_merge"
        indexes = (
            (("source_group", "target_group"), False),
        )


class RecoveryNotificationDelivery(BaseModel):
    """One recipient/transport for one resolved AlertGroup occurrence.

    Delivery is at-least-once: remote providers cannot make a network send and
    our DB commit atomic. A committed successful target is never retried.
    """

    id = AutoField()
    group = ForeignKeyField(AlertGroup, backref="recovery_deliveries", on_delete="CASCADE")
    resolved_at = DateTimeField(index=True)
    target_kind = CharField(max_length=32)  # channel, stakeholder_email, stakeholder_push, user_rules
    target_id = IntegerField(default=0)
    status = CharField(max_length=16, default="pending", index=True)
    attempts = IntegerField(default=0)
    next_attempt_at = DateTimeField(index=True)
    delivered_count = IntegerField(default=0)
    delivered_at = DateTimeField(null=True)
    last_error = TextField(null=True)
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "recovery_notification_delivery"
        indexes = (
            (("group", "resolved_at", "target_kind", "target_id"), True),
            (("group", "resolved_at", "status"), False),
            (("status", "next_attempt_at"), False),
        )


class AlertNotification(BaseModel):
    """Delivery record for a notification sent to an external channel."""

    id = AutoField()
    group = ForeignKeyField(AlertGroup, null=True, backref="notifications", on_delete="CASCADE")
    alert = ForeignKeyField(Alert, null=True, backref="notifications", on_delete="CASCADE")
    channel = ForeignKeyField(NotificationChannel, backref="notifications", on_delete="CASCADE")
    provider = CharField()
    external_message_id = CharField(null=True)
    external_channel_id = CharField(null=True)
    last_event_type = CharField(null=True)
    last_error = TextField(null=True)
    provider_status = CharField(null=True)
    provider_payload = JSONTextField(null=True)
    last_callback_at = DateTimeField(null=True)
    callback_count = IntegerField(default=0)
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        indexes = (
            (("group", "channel"), True),
            (("channel", "external_message_id"), False),
        )


class MaxCommentDelivery(BaseModel):
    """Durable channel-comment outbox and inbound idempotency mapping."""

    id = AutoField()
    comment = ForeignKeyField(AlertComment, on_delete="CASCADE")
    notification = ForeignKeyField(AlertNotification, on_delete="CASCADE")
    direction = CharField(max_length=8)  # inbound / outbound
    part = IntegerField(default=0)
    bot_key = CharField(max_length=64)
    post_id = CharField()
    chat_id = CharField()
    external_comment_id = CharField(null=True)
    payload = EncryptedJSONTextField(null=True)
    status = CharField(default="pending", index=True)
    attempts = IntegerField(default=0)
    retry_at = DateTimeField(default=utc_now, index=True)
    created_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "max_comment_delivery"
        indexes = (
            (("comment", "notification", "part"), True),
            (("bot_key", "post_id", "external_comment_id"), True),
        )


class AlertNotificationEvent(BaseModel):
    """Provider callback history for a notification delivery."""

    id = AutoField()
    notification = ForeignKeyField(
        AlertNotification,
        backref="callback_events",
        on_delete="CASCADE",
    )
    event_type = CharField()
    provider_status = CharField(null=True)
    digit = CharField(null=True)
    action = CharField(null=True)
    message = TextField(null=True)
    payload = JSONTextField(null=True)
    created_at = DateTimeField(default=utc_now)

    class Meta:
        indexes = (
            (("notification", "created_at"), False),
        )


class OnCallShiftEmailNotification(BaseModel):
    """Shift deliveries. Keep the historical table name and fingerprints."""

    method = CharField(default="email")

    id = AutoField()

    user = ForeignKeyField(User, backref="oncall_shift_email_notifications", on_delete="CASCADE")
    rotation = ForeignKeyField(Rotation, backref="oncall_shift_email_notifications", on_delete="CASCADE")

    event_type = CharField(index=True)  # shift_start | shift_end

    slot_start_at = DateTimeField(index=True)
    slot_end_at = DateTimeField(index=True)

    layer_id = IntegerField(null=True)
    override_id = IntegerField(null=True)

    fingerprint = CharField(unique=True, index=True)

    status = CharField(default="pending", index=True)  # pending | sent | failed | skipped
    last_error = TextField(null=True)

    created_at = DateTimeField(default=utc_now)
    sent_at = DateTimeField(null=True)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "oncall_shift_email_notification"
        indexes = (
            (("user", "event_type", "slot_start_at", "slot_end_at"), False),
            (("rotation", "event_type", "slot_start_at"), False),
        )


class OnCallShiftMattermostNotification(BaseModel):
    """Deduplication log for personal Mattermost on-call shift notifications."""

    id = AutoField()

    user = ForeignKeyField(User, backref="oncall_shift_mattermost_notifications", on_delete="CASCADE")
    rotation = ForeignKeyField(Rotation, backref="oncall_shift_mattermost_notifications", on_delete="CASCADE")

    event_type = CharField(index=True)  # shift_start

    slot_start_at = DateTimeField(index=True)
    slot_end_at = DateTimeField(index=True)

    layer_id = IntegerField(null=True)
    override_id = IntegerField(null=True)

    mattermost_user_id = CharField(index=True)
    fingerprint = CharField(unique=True, index=True)

    status = CharField(default="pending", index=True)  # pending | sent | failed | skipped
    last_error = TextField(null=True)

    created_at = DateTimeField(default=utc_now)
    sent_at = DateTimeField(null=True)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "oncall_shift_mattermost_notification"
        indexes = (
            (("user", "event_type", "slot_start_at", "slot_end_at"), False),
            (("rotation", "event_type", "slot_start_at"), False),
            (("mattermost_user_id", "event_type", "slot_start_at"), False),
        )


class Silence(SoftDeleteModel):
    """Alert silence rule for a team."""

    id = AutoField()
    team = ForeignKeyField(Team, backref="silences", on_delete="CASCADE")
    name = CharField()
    reason = TextField(null=True)
    matcher_preset = ForeignKeyField(
        MatcherPreset,
        null=True,
        backref="silences",
        on_delete="RESTRICT",
    )
    matchers = JSONTextField(null=True)
    starts_at = DateTimeField()
    ends_at = DateTimeField()
    apply_to_existing = BooleanField(default=False)
    reactivate_on_end = BooleanField(default=True)
    reconciled_at = DateTimeField(null=True, index=True)
    created_by = ForeignKeyField(User, null=True, backref="created_silences", on_delete="SET NULL")
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)
    enabled = BooleanField(default=True)


class SilenceAlertApplication(BaseModel):
    """Track which Silence currently suppresses a concrete alert."""

    id = AutoField()
    silence = ForeignKeyField(
        Silence,
        backref="alert_applications",
        on_delete="CASCADE",
    )
    alert = ForeignKeyField(
        Alert,
        backref="silence_applications",
        on_delete="CASCADE",
    )
    group = ForeignKeyField(
        AlertGroup,
        backref="silence_applications",
        on_delete="CASCADE",
    )
    previous_status = CharField(default="firing")
    source = CharField(default="new_alert")
    active = BooleanField(default=True, index=True)
    applied_at = DateTimeField(default=utc_now)
    released_at = DateTimeField(null=True)
    release_reason = CharField(null=True)

    class Meta:
        table_name = "silence_alert_application"
        indexes = (
            (("silence", "alert"), True),
            (("alert", "active"), False),
            (("group", "active"), False),
        )


class SystemSettings(BaseModel):
    """Installation-wide operational settings."""

    id = IntegerField(primary_key=True, default=1, constraints=[Check("id = 1")])
    personal_channels = JSONTextField(null=True)
    personal_channel_keys = JSONTextField(null=True)
    change_intake_enabled = BooleanField(default=False)
    change_worker_enabled = BooleanField(default=True)
    change_max_future_seconds = IntegerField(
        default=300, constraints=[Check("change_max_future_seconds BETWEEN 0 AND 2147483647")]
    )
    change_events_per_minute = IntegerField(
        default=600, constraints=[Check("change_events_per_minute BETWEEN 1 AND 2147483647")]
    )
    change_events_per_change = IntegerField(
        default=1000, constraints=[Check("change_events_per_change BETWEEN 1 AND 10000")]
    )
    change_worker_interval_seconds = IntegerField(
        default=5, constraints=[Check("change_worker_interval_seconds BETWEEN 1 AND 2147483647")]
    )
    change_worker_jobs_per_tick = IntegerField(
        default=20, constraints=[Check("change_worker_jobs_per_tick BETWEEN 1 AND 100")]
    )
    change_worker_batch_size = IntegerField(
        default=100, constraints=[Check("change_worker_batch_size BETWEEN 1 AND 1000")]
    )
    change_worker_lease_seconds = IntegerField(
        default=60, constraints=[Check("change_worker_lease_seconds BETWEEN 10 AND 2147483647")]
    )
    change_worker_max_attempts = IntegerField(
        default=8, constraints=[Check("change_worker_max_attempts BETWEEN 1 AND 2147483647")]
    )
    change_worker_retry_base_seconds = IntegerField(
        default=5, constraints=[Check("change_worker_retry_base_seconds BETWEEN 1 AND 2147483647")]
    )
    change_worker_retry_max_seconds = IntegerField(
        default=300, constraints=[Check("change_worker_retry_max_seconds BETWEEN 1 AND 2147483647")]
    )
    change_pending_ttl_seconds = IntegerField(
        default=604800, constraints=[Check("change_pending_ttl_seconds BETWEEN 60 AND 2147483647")]
    )
    change_pending_poll_seconds = IntegerField(
        default=60, constraints=[Check("change_pending_poll_seconds BETWEEN 5 AND 2147483647")]
    )

    class Meta:
        table_name = "system_settings"
        constraints = [Check("change_worker_retry_base_seconds <= change_worker_retry_max_seconds")]


class ChangeIntegration(BaseModel):
    """Stable machine identity, independent of its rotating credentials."""

    id = AutoField()
    owner_group = ForeignKeyField(
        Group, null=True, backref="change_integrations", on_delete="RESTRICT"
    )
    uid = UUIDField(default=uuid.uuid4, unique=True)
    name = CharField(max_length=255)
    active = BooleanField(default=True)
    auth_revision = BigIntegerField(default=1, constraints=[Check("auth_revision > 0")])
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "change_integration"


_TOKEN_OWNER_CHECK = Check(
    "change_integration_id IS NULL OR "
    "(user_id IS NULL AND group_id IS NULL AND team_id IS NULL)"
)


class _ApiTokenSchema(SchemaManager):
    """MySQL requires checks referencing multiple columns at table level."""

    def _create_table_option_sql(self, options):
        clauses = super()._create_table_option_sql(options)
        if isinstance(getattr(self.database, "obj", self.database), MySQLDatabase):
            clauses.append(_TOKEN_OWNER_CHECK)
        return clauses


class ApiToken(SoftDeleteModel):
    """Hashed API token."""

    id = AutoField()
    user = ForeignKeyField(User, null=True, backref="api_tokens", on_delete="CASCADE")
    group = ForeignKeyField(Group, null=True, backref="api_tokens", on_delete="CASCADE")
    team = ForeignKeyField(Team, null=True, backref="api_tokens", on_delete="CASCADE")
    change_integration = ForeignKeyField(
        ChangeIntegration,
        null=True,
        backref="tokens",
        on_delete="RESTRICT",
        # Keep the inline check for SQLite column rebuilds and legacy ADD COLUMN.
        constraints=[_DialectSQL(_TOKEN_OWNER_CHECK, SQL(""))],
    )
    name = CharField()
    token_prefix = CharField(index=True)
    token_hash = CharField(unique=True)
    scopes = JSONTextField(null=True)
    expires_at = DateTimeField(null=True)
    active = BooleanField(default=True)
    created_at = DateTimeField(default=utc_now)
    last_used_at = DateTimeField(null=True)

    class Meta:
        schema_manager_class = _ApiTokenSchema


class SsoProvider(SoftDeleteModel):
    """SSO provider configuration for OIDC or SAML."""

    id = AutoField()
    slug = CharField(unique=True)
    label = CharField()
    protocol = CharField(default="oidc", index=True)  # oidc | saml
    enabled = BooleanField(default=True)

    # Common mapping options
    subject_claim = CharField(default="sub")
    email_claim = CharField(default="email")
    username_claim = CharField(default="preferred_username")
    display_name_claim = CharField(default="name")
    groups_claim = CharField(default="groups")
    phone_claim = CharField(default="mobile")

    allowed_domains = JSONTextField(null=True)
    profile_claim_mappings = JSONTextField(null=True)

    auto_create_users = BooleanField(default=False)
    auto_link_by_email = BooleanField(default=True)
    require_verified_email = BooleanField(default=True)

    sync_group_memberships = BooleanField(default=True)
    remove_missing_group_memberships = BooleanField(default=False)

    # OIDC
    client_id = CharField(null=True)
    client_secret_encrypted = TextField(null=True)
    oidc_metadata_url = TextField(null=True)
    oidc_issuer = TextField(null=True)
    oidc_authorization_endpoint = TextField(null=True)
    oidc_token_endpoint = TextField(null=True)
    oidc_userinfo_endpoint = TextField(null=True)
    oidc_jwks_uri = TextField(null=True)
    oidc_scope = CharField(default="openid email profile")

    # SAML IdP
    saml_idp_entity_id = TextField(null=True)
    saml_idp_sso_url = TextField(null=True)
    saml_idp_slo_url = TextField(null=True)
    saml_idp_x509_cert = TextField(null=True)
    saml_idp_metadata_url = CharField(null=True, max_length=2048)

    # SAML SP
    saml_sp_entity_id = TextField(null=True)
    saml_sp_acs_url = TextField(null=True)
    saml_sp_sls_url = TextField(null=True)
    saml_sp_x509_cert = TextField(null=True)
    saml_sp_private_key_encrypted = TextField(null=True)
    saml_name_id_format = TextField(
        default="urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress"
    )

    extra_config = JSONTextField(null=True)

    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "sso_provider"


class SamlLoginReceipt(BaseModel):
    """Identifiers consumed together when accepting a SAML login."""

    provider = ForeignKeyField(SsoProvider, on_delete="CASCADE")
    request_hash = CharField(max_length=64)
    response_hash = CharField(max_length=64)
    assertion_hash = CharField(max_length=64)
    expires_at = DateTimeField(index=True)

    class Meta:
        table_name = "saml_login_receipt"
        indexes = (
            (("provider", "request_hash"), True),
            (("provider", "response_hash"), True),
            (("provider", "assertion_hash"), True),
        )


class SsoIdentity(BaseModel):
    """External SSO identity linked to local IncidentRelay user."""

    id = AutoField()
    user = ForeignKeyField(User, backref="sso_identities", on_delete="CASCADE")
    provider = ForeignKeyField(SsoProvider, backref="identities", on_delete="CASCADE")

    subject = CharField()
    email = CharField(null=True)
    username = CharField(null=True)

    raw_claims = JSONTextField(null=True)

    created_at = DateTimeField(default=utc_now)
    last_login_at = DateTimeField(null=True)

    class Meta:
        table_name = "sso_identity"
        indexes = (
            (("provider", "subject"), True),
        )


class SsoGroupMapping(BaseModel):
    """Map external SSO group value to IncidentRelay group and optional team role."""

    id = AutoField()
    provider = ForeignKeyField(SsoProvider, backref="group_mappings", on_delete="CASCADE")

    external_group = CharField()
    incidentrelay_group = ForeignKeyField(
        Group,
        backref="sso_group_mappings",
        on_delete="CASCADE",
    )

    group_role = CharField(default="viewer")
    incidentrelay_team = ForeignKeyField(
        Team,
        null=True,
        backref="sso_group_mappings",
        on_delete="CASCADE",
    )
    team_role = CharField(null=True)
    active = BooleanField(default=True)
    priority = IntegerField(default=100)

    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "sso_group_mapping"
        indexes = (
            (("provider", "external_group", "incidentrelay_group", "incidentrelay_team"), True),
        )


class AuditLog(BaseModel):
    """Audit log entry for API actions."""

    id = AutoField()
    group = ForeignKeyField(Group, null=True, backref="audit_logs", on_delete="SET NULL")
    team = ForeignKeyField(Team, null=True, backref="audit_logs", on_delete="SET NULL")
    user = ForeignKeyField(User, null=True, backref="audit_logs", on_delete="SET NULL")
    api_token = ForeignKeyField(ApiToken, null=True, backref="audit_logs", on_delete="SET NULL")
    action = CharField()
    object_type = CharField(null=True)
    object_id = IntegerField(null=True)
    message = TextField(null=True)
    data = JSONTextField(null=True)
    created_at = DateTimeField(default=utc_now)


class AppLock(BaseModel):
    """Distributed application lock stored in the database."""

    id = AutoField()
    name = CharField(unique=True)
    owner = CharField()
    expires_at = DateTimeField()
    updated_at = DateTimeField(default=utc_now)


class LoginThrottle(BaseModel):
    """Cross-worker login failure counter without storing raw identifiers."""

    id = AutoField()
    key_hash = CharField(unique=True, index=True)
    scope = CharField(index=True)  # ip | account
    failure_count = IntegerField(default=0)
    window_started_at = DateTimeField()
    blocked_until = DateTimeField(null=True, index=True)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "login_throttle"


class RotationLayer(SoftDeleteModel):
    """Schedule layer inside a rotation.

    Rotation stays the route-facing object.
    Layers define competing/overriding schedules inside it.
    Higher priority wins.
    """

    id = AutoField()
    rotation = ForeignKeyField(Rotation, backref="layers", on_delete="CASCADE")
    name = CharField()
    description = TextField(null=True)

    priority = IntegerField(default=0, index=True)

    start_at = DateTimeField(null=True)
    duration_seconds = IntegerField(null=True)

    rotation_type = CharField(null=True)
    interval_value = IntegerField(null=True)
    interval_unit = CharField(null=True)
    handoff_time = CharField(null=True)
    handoff_weekday = IntegerField(null=True)
    timezone = CharField(null=True)

    enabled = BooleanField(default=True)
    created_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "rotation_layer"
        indexes = (
            (("rotation", "priority"), False),
        )


class RotationLayerMember(BaseModel):
    """Versioned user membership inside a rotation layer."""

    id = AutoField()
    layer = ForeignKeyField(RotationLayer, backref="members", on_delete="CASCADE")
    user = ForeignKeyField(User, backref="rotation_layer_memberships", on_delete="CASCADE")
    position = IntegerField()
    active = BooleanField(default=True)

    # Period of this membership.
    # Removing a user closes the period.
    # Re-adding the same user creates a new row.
    starts_at = DateTimeField(default=utc_now, index=True)
    ends_at = DateTimeField(null=True, index=True)

    class Meta:
        table_name = "rotation_layer_member"
        indexes = (
            (("layer", "position", "starts_at"), False),
            (("layer", "user", "starts_at"), False),
            (("layer", "starts_at", "ends_at"), False),
        )


class RotationLayerRestriction(BaseModel):
    """Local-time active window for a rotation layer.

    weekday: 0=Monday ... 6=Sunday, null means every day.
    start_time/end_time are local to the layer timezone or rotation timezone.
    """

    id = AutoField()
    layer = ForeignKeyField(RotationLayer, backref="restrictions", on_delete="CASCADE")
    weekday = IntegerField(null=True)
    start_time = CharField()
    end_time = CharField()
    created_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "rotation_layer_restriction"
        indexes = (
            (("layer", "weekday"), False),
        )


class BrowserPushSubscription(BaseModel):
    id = AutoField()

    user = ForeignKeyField(
        User,
        backref="browser_push_subscriptions",
        on_delete="CASCADE",
    )

    endpoint = TextField()
    p256dh = TextField()
    auth = TextField()

    device_name = CharField(max_length=255, null=True)
    user_agent = TextField(null=True)

    enabled = BooleanField(default=True)
    deleted = BooleanField(default=False)
    deleted_at = DateTimeField(null=True)

    last_seen_at = DateTimeField(null=True)
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "browser_push_subscription"
        indexes = (
            # MySQL cannot index an entire TEXT column. Hash the complete URL,
            # since subscriptions can share an arbitrarily long prefix.
            _DialectSQL(
                SQL("CREATE UNIQUE INDEX IF NOT EXISTS browserpushsubscription_endpoint "
                    "ON browser_push_subscription (endpoint)"),
                SQL("CREATE UNIQUE INDEX browserpushsubscription_endpoint "
                    "ON browser_push_subscription ((UNHEX(SHA2(endpoint, 256))))"),
            ),
            (("user", "enabled", "deleted"), False),
        )


class BrowserPushActionToken(BaseModel):
    id = AutoField()

    user = ForeignKeyField(
        User,
        backref="browser_push_action_tokens",
        on_delete="CASCADE",
    )

    group = ForeignKeyField(
        AlertGroup,
        backref="browser_push_action_tokens",
        on_delete="CASCADE",
    )

    action = CharField(max_length=32)
    token_hash = CharField(max_length=128, unique=True)
    used_at = DateTimeField(null=True)
    expires_at = DateTimeField()
    created_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "browser_push_action_token"
        indexes = (
            (("group", "user", "action"), False),
            (("expires_at", "used_at"), False),
        )


class UserNotificationRule(SoftDeleteModel):
    """PagerDuty-like user notification rule."""

    id = AutoField()

    user = ForeignKeyField(
        User,
        backref="notification_rules",
        on_delete="CASCADE",
    )

    position = IntegerField(default=0)
    method = CharField(index=True)
    priorities = JSONTextField(null=True)
    delay_seconds = IntegerField(default=0)
    enabled = BooleanField(default=True)
    severities = JSONTextField(null=True)
    event_types = JSONTextField(null=True)

    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "user_notification_rule"
        indexes = (
            (("user", "position"), False),
            (("user", "enabled", "deleted"), False),
            (("method", "enabled"), False),
        )


class UserNotificationDelivery(BaseModel):
    """Scheduled or sent user-level notification delivery."""

    attempts = IntegerField(default=0)

    id = AutoField()

    group = ForeignKeyField(
        AlertGroup,
        backref="user_notification_deliveries",
        on_delete="CASCADE",
    )

    user = ForeignKeyField(
        User,
        backref="notification_deliveries",
        on_delete="CASCADE",
    )

    rule = ForeignKeyField(
        UserNotificationRule,
        null=True,
        backref="deliveries",
        on_delete="SET NULL",
    )

    method = CharField(index=True)
    event_type = CharField(index=True)

    status = CharField(default="pending", index=True)
    scheduled_at = DateTimeField(index=True)
    sent_at = DateTimeField(null=True)

    provider = CharField(null=True)
    external_message_id = CharField(null=True, index=True)
    external_channel_id = CharField(null=True)
    provider_status = CharField(null=True)
    provider_payload = JSONTextField(null=True)

    last_error = TextField(null=True)

    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "user_notification_delivery"
        indexes = (
            (("status", "scheduled_at"), False),
            (("group", "user", "method", "event_type"), False),
            (("rule", "group", "event_type"), False),
        )


class CalendarFeed(SoftDeleteModel):
    """Tokenized public ICS subscription feed for a team calendar."""

    id = AutoField()
    team = ForeignKeyField(Team, backref="calendar_feeds", on_delete="CASCADE")
    name = CharField(default="On-call calendar")
    token_prefix = CharField(index=True)
    token_hash = CharField()
    enabled = BooleanField(default=True)
    past_days = IntegerField(default=7)
    future_days = IntegerField(default=90)
    created_by = ForeignKeyField(
        User,
        null=True,
        backref="calendar_feeds",
        on_delete="SET NULL",
    )
    created_at = DateTimeField(default=utc_now)
    last_used_at = DateTimeField(null=True)

# BEGIN EVENT ORCHESTRATION V1 MODELS

EVENT_ORCHESTRATION_SCOPES = ("global", "service")
EVENT_ORCHESTRATION_MODES = ("active", "shadow", "disabled")
EVENT_ORCHESTRATION_COMPATIBILITY_MODES = ("legacy", "hybrid", "orchestration")
EVENT_ORCHESTRATION_VERSION_STATUSES = ("draft", "published", "archived")
EVENT_ORCHESTRATION_PROCESSING_MODES = (
    "continue",
    "stop",
    "evaluate_children",
    "children_then_continue",
)


class EventOrchestration(SoftDeleteModel):
    """A group-owned orchestration with one atomically selected active version."""

    id = AutoField()
    uid = UUIDField(default=uuid.uuid4, unique=True, index=True)
    group = ForeignKeyField(
        Group,
        backref="event_orchestrations",
        on_delete="CASCADE",
        index=True,
    )
    name = CharField(max_length=255)
    description = TextField(null=True)
    scope = CharField(max_length=32, default="global", index=True)
    service = ForeignKeyField(
        Service,
        backref="event_orchestrations",
        null=True,
        on_delete="SET NULL",
        index=True,
    )
    enabled = BooleanField(default=False, index=True)
    mode = CharField(max_length=32, default="disabled", index=True)
    compatibility_mode = CharField(max_length=32, default="hybrid", index=True)
    # Kept as an integer to avoid a circular DDL dependency between the
    # orchestration and orchestration-version tables. Repository code verifies
    # that the selected version belongs to this orchestration.
    active_version_id = IntegerField(null=True, index=True)
    created_by = ForeignKeyField(
        User,
        backref="created_event_orchestrations",
        null=True,
        on_delete="SET NULL",
    )
    created_at = DateTimeField(default=utc_now, index=True)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "event_orchestration"
        indexes = (
            (("group", "name"), True),
            (("group", "scope"), False),
            (("group", "mode", "enabled"), False),
            (("group", "compatibility_mode", "enabled"), False),
            (("service", "enabled"), False),
        )

    def save(self, *args, **kwargs):
        if self.scope not in EVENT_ORCHESTRATION_SCOPES:
            raise ValueError("Invalid orchestration scope")
        if self.mode not in EVENT_ORCHESTRATION_MODES:
            raise ValueError("Invalid orchestration mode")
        if self.compatibility_mode not in EVENT_ORCHESTRATION_COMPATIBILITY_MODES:
            raise ValueError("Invalid orchestration compatibility mode")

        if self.scope == "global" and self.service_id is not None:
            raise ValueError("Global orchestration cannot reference a service")
        if self.scope == "service" and self.service_id is None:
            raise ValueError("Service-scoped orchestration requires a service")

        if self.service_id is not None:
            service_group_id = (
                Service.select(Service.group)
                .where(Service.id == self.service_id)
                .scalar()
            )
            if service_group_id is None:
                raise ValueError("Referenced service does not exist")
            if int(service_group_id) != int(self.group_id):
                raise ValueError("Referenced service belongs to another group")

        self.updated_at = utc_now()
        return super().save(*args, **kwargs)


class EventOrchestrationVersion(BaseModel):
    """An immutable published orchestration definition."""

    id = AutoField()
    orchestration = ForeignKeyField(
        EventOrchestration,
        backref="versions",
        on_delete="CASCADE",
        index=True,
    )
    version_number = IntegerField()
    status = CharField(max_length=32, default="draft", index=True)
    definition_hash = CharField(max_length=64, null=True, index=True)
    definition_json = JSONTextField(default=dict)
    comment = TextField(null=True)
    created_by = ForeignKeyField(
        User,
        backref="created_event_orchestration_versions",
        null=True,
        on_delete="SET NULL",
    )
    published_by = ForeignKeyField(
        User,
        backref="published_event_orchestration_versions",
        null=True,
        on_delete="SET NULL",
    )
    created_at = DateTimeField(default=utc_now, index=True)
    updated_at = DateTimeField(default=utc_now)
    published_at = DateTimeField(null=True, index=True)

    class Meta:
        table_name = "event_orchestration_version"
        indexes = (
            (("orchestration", "version_number"), True),
            (("orchestration", "status"), False),
        )

    def save(self, *args, **kwargs):
        if self.status not in EVENT_ORCHESTRATION_VERSION_STATUSES:
            raise ValueError("Invalid orchestration version status")

        if self.id is None and self.status != "draft":
            raise ValueError("New orchestration versions must start as drafts")

        if self.id is not None:
            current = (
                EventOrchestrationVersion.select(
                    EventOrchestrationVersion.status,
                )
                .where(EventOrchestrationVersion.id == self.id)
                .dicts()
                .get()
            )
            dirty = {field.name for field in self.dirty_fields}
            current_status = current["status"]

            # A published version may only be archived. All other changes are
            # rejected. Repository publication uses an atomic UPDATE for this
            # narrowly allowed state transition.
            archive_only = (
                current_status == "published"
                and self.status == "archived"
                and dirty.issubset({"status", "updated_at"})
            )
            if current_status in ("published", "archived") and not archive_only:
                raise ValueError("Published orchestration versions are immutable")

        self.updated_at = utc_now()
        return super().save(*args, **kwargs)

    def delete_instance(self, *args, **kwargs):
        if self.status != "draft":
            raise ValueError("Published orchestration versions cannot be deleted")
        return super().delete_instance(*args, **kwargs)


class EventOrchestrationRule(BaseModel):
    """A deterministic ordered rule tree belonging to one draft/version."""

    id = AutoField()
    version = ForeignKeyField(
        EventOrchestrationVersion,
        backref="rules",
        on_delete="CASCADE",
        index=True,
    )
    parent_rule = ForeignKeyField(
        "self",
        backref="children",
        null=True,
        on_delete="CASCADE",
        index=True,
    )
    position = IntegerField(default=0)
    name = CharField(max_length=255)
    description = TextField(null=True)
    enabled = BooleanField(default=True, index=True)
    condition_tree_json = JSONTextField(default=dict)
    actions_json = JSONTextField(default=list)
    processing_mode = CharField(max_length=32, default="continue")
    created_at = DateTimeField(default=utc_now, index=True)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "event_orchestration_rule"
        indexes = (
            (("version", "parent_rule", "position"), True),
            (("version", "enabled"), False),
        )

    def _assert_draft(self):
        version_status = (
            EventOrchestrationVersion.select(EventOrchestrationVersion.status)
            .where(EventOrchestrationVersion.id == self.version_id)
            .scalar()
        )
        if version_status != "draft":
            raise ValueError("Rules of published orchestration versions are immutable")

    def save(self, *args, **kwargs):
        if self.processing_mode not in EVENT_ORCHESTRATION_PROCESSING_MODES:
            raise ValueError("Invalid orchestration rule processing mode")
        if self.version_id is None:
            raise ValueError("Orchestration rule requires a version")
        self._assert_draft()

        if self.parent_rule_id is not None:
            parent_version_id = (
                EventOrchestrationRule.select(EventOrchestrationRule.version)
                .where(EventOrchestrationRule.id == self.parent_rule_id)
                .scalar()
            )
            if parent_version_id is None:
                raise ValueError("Parent orchestration rule does not exist")
            if int(parent_version_id) != int(self.version_id):
                raise ValueError("Parent rule belongs to another version")

        self.updated_at = utc_now()
        return super().save(*args, **kwargs)

    def delete_instance(self, *args, **kwargs):
        self._assert_draft()
        return super().delete_instance(*args, **kwargs)


class OrchestrationIntakeToken(BaseModel):
    """Hashed intake credential scoped to a single orchestration."""

    id = AutoField()
    orchestration = ForeignKeyField(
        EventOrchestration,
        backref="intake_tokens",
        on_delete="CASCADE",
        index=True,
    )
    name = CharField(max_length=255)
    token_hash = CharField(max_length=255, unique=True, index=True)
    token_prefix = CharField(max_length=24, null=True, index=True)
    enabled = BooleanField(default=True, index=True)
    created_by = ForeignKeyField(
        User,
        backref="created_orchestration_intake_tokens",
        null=True,
        on_delete="SET NULL",
    )
    created_at = DateTimeField(default=utc_now, index=True)
    last_used_at = DateTimeField(null=True)
    revoked_at = DateTimeField(null=True, index=True)

    class Meta:
        table_name = "orchestration_intake_token"
        indexes = (
            (("orchestration", "name"), True),
            (("orchestration", "enabled"), False),
        )


class OrchestrationExecution(BaseModel):
    """Immutable execution audit record for explainability and retention."""

    id = AutoField()
    uid = UUIDField(default=uuid.uuid4, unique=True, index=True)
    group = ForeignKeyField(
        Group,
        backref="orchestration_executions",
        on_delete="CASCADE",
        index=True,
    )
    orchestration = ForeignKeyField(
        EventOrchestration,
        backref="executions",
        on_delete="CASCADE",
        index=True,
    )
    version = ForeignKeyField(
        EventOrchestrationVersion,
        backref="executions",
        on_delete="RESTRICT",
        index=True,
    )
    source = CharField(max_length=128, null=True, index=True)
    integration_name = CharField(max_length=255, null=True)
    event_fingerprint = CharField(max_length=255, null=True, index=True)
    disposition = CharField(max_length=64, null=True, index=True)
    matched_rule_count = IntegerField(default=0)
    duration_ms = IntegerField(null=True)
    trace_json = JSONTextField(default=dict)
    # Deliberately retained as scalar IDs: execution history must remain
    # readable even if an alert or alert group is later removed.
    alert_id = IntegerField(null=True, index=True)
    alert_group_id = IntegerField(null=True, index=True)
    created_at = DateTimeField(default=utc_now, index=True)
    expires_at = DateTimeField(null=True, index=True)

    class Meta:
        table_name = "orchestration_execution"
        indexes = (
            (("group", "created_at"), False),
            (("orchestration", "created_at"), False),
            (("version", "created_at"), False),
            (("event_fingerprint", "created_at"), False),
        )


class PendingOrchestratedEvent(BaseModel):
    """A paused normalized event waiting to enter the normal alert lifecycle."""

    id = AutoField()
    uid = UUIDField(default=uuid.uuid4, unique=True, index=True)
    group = ForeignKeyField(
        Group,
        backref="pending_orchestrated_events",
        on_delete="CASCADE",
        index=True,
    )
    orchestration = ForeignKeyField(
        EventOrchestration,
        backref="pending_events",
        on_delete="CASCADE",
        index=True,
    )
    version = ForeignKeyField(
        EventOrchestrationVersion,
        backref="pending_events",
        on_delete="RESTRICT",
        index=True,
    )
    route = ForeignKeyField(
        AlertRoute,
        null=True,
        backref="pending_orchestrated_events",
        on_delete="SET NULL",
        index=True,
    )
    service = ForeignKeyField(
        Service,
        null=True,
        backref="pending_orchestrated_events",
        on_delete="SET NULL",
        index=True,
    )
    source = CharField(max_length=128, index=True)
    integration_name = CharField(max_length=255, null=True)
    dedup_key = CharField(max_length=255, index=True)
    active_key = CharField(max_length=64, null=True, unique=True, index=True)
    normalized_event_json = JSONTextField(default=dict)
    context_json = JSONTextField(default=dict)
    activation_at = DateTimeField(index=True)
    status = CharField(max_length=32, default="pending", index=True)
    attempts = IntegerField(default=0)
    last_error = TextField(null=True)
    claim_token = CharField(max_length=64, null=True, index=True)
    claimed_at = DateTimeField(null=True, index=True)
    next_attempt_at = DateTimeField(null=True, index=True)
    created_at = DateTimeField(default=utc_now, index=True)
    updated_at = DateTimeField(default=utc_now)
    resolved_at = DateTimeField(null=True, index=True)
    activated_at = DateTimeField(null=True, index=True)

    class Meta:
        table_name = "pending_orchestrated_event"
        indexes = (
            (("status", "activation_at"), False),
            (("group", "source", "dedup_key"), False),
            (("status", "next_attempt_at"), False),
        )



ORCHESTRATION_WEBHOOK_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
ORCHESTRATION_WEBHOOK_PRIVATE_NETWORK_POLICIES = ("deny", "allowlist")
AUTOMATION_EXECUTION_STATUSES = (
    "pending",
    "running",
    "succeeded",
    "failed",
    "cancelled",
)


class OrchestrationWebhookAction(SoftDeleteModel):
    """Reusable group-owned outbound webhook action configuration."""

    id = AutoField()
    uid = UUIDField(default=uuid.uuid4, unique=True, index=True)
    group = ForeignKeyField(
        Group,
        backref="orchestration_webhook_actions",
        on_delete="CASCADE",
        index=True,
    )
    name = CharField(max_length=255)
    description = TextField(null=True)
    url = TextField()
    method = CharField(max_length=16, default="POST")
    headers_encrypted = TextField(null=True)
    body_template = TextField(null=True)
    timeout_seconds = IntegerField(default=10)
    retry_count = IntegerField(default=2)
    private_network_policy = CharField(max_length=32, default="deny")
    enabled = BooleanField(default=True, index=True)
    created_by = ForeignKeyField(
        User,
        backref="created_orchestration_webhook_actions",
        null=True,
        on_delete="SET NULL",
    )
    created_at = DateTimeField(default=utc_now, index=True)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "orchestration_webhook_action"
        indexes = (
            (("group", "name"), True),
            (("group", "enabled"), False),
        )

    def save(self, *args, **kwargs):
        self.method = str(self.method or "POST").upper()
        if self.method not in ORCHESTRATION_WEBHOOK_METHODS:
            raise ValueError("Invalid orchestration webhook method")
        if self.private_network_policy not in ORCHESTRATION_WEBHOOK_PRIVATE_NETWORK_POLICIES:
            raise ValueError("Invalid orchestration webhook private network policy")
        if isinstance(self.timeout_seconds, bool) or not 1 <= int(self.timeout_seconds) <= 60:
            raise ValueError("Webhook timeout must be between 1 and 60 seconds")
        if isinstance(self.retry_count, bool) or not 0 <= int(self.retry_count) <= 10:
            raise ValueError("Webhook retry count must be between 0 and 10")
        self.updated_at = utc_now()
        return super().save(*args, **kwargs)


class AutomationExecution(BaseModel):
    """Queued and audited execution of one orchestration webhook action."""

    id = AutoField()
    uid = UUIDField(default=uuid.uuid4, unique=True, index=True)
    action = ForeignKeyField(
        OrchestrationWebhookAction,
        backref="executions",
        on_delete="RESTRICT",
        index=True,
    )
    orchestration_execution = ForeignKeyField(
        OrchestrationExecution,
        backref="automation_executions",
        on_delete="CASCADE",
        index=True,
    )
    group = ForeignKeyField(
        Group,
        backref="automation_executions",
        on_delete="CASCADE",
        index=True,
    )
    alert_group_id = IntegerField(null=True, index=True)
    rule_path = CharField(max_length=512, null=True)
    status = CharField(max_length=32, default="pending", index=True)
    attempts = IntegerField(default=0)
    idempotency_key = CharField(max_length=128, unique=True, index=True)
    request_metadata_json = JSONTextField(default=dict)
    request_headers_encrypted = TextField(null=True)
    request_body_encrypted = TextField(null=True)
    response_status = IntegerField(null=True)
    response_excerpt_safe = TextField(null=True)
    error_safe = TextField(null=True)
    next_attempt_at = DateTimeField(null=True, index=True)
    claim_token = CharField(max_length=64, null=True, index=True)
    claimed_at = DateTimeField(null=True, index=True)
    created_at = DateTimeField(default=utc_now, index=True)
    started_at = DateTimeField(null=True, index=True)
    finished_at = DateTimeField(null=True, index=True)

    class Meta:
        table_name = "automation_execution"
        indexes = (
            (("status", "next_attempt_at"), False),
            (("group", "status", "created_at"), False),
            (("orchestration_execution", "created_at"), False),
        )

    def save(self, *args, **kwargs):
        if self.status not in AUTOMATION_EXECUTION_STATUSES:
            raise ValueError("Invalid automation execution status")
        return super().save(*args, **kwargs)

# END EVENT ORCHESTRATION V1 MODELS

class ChangeSource(BaseModel):
    """Reserve an owner/source namespace for one integration."""

    id = AutoField()
    integration = ForeignKeyField(
        ChangeIntegration, backref="sources", on_delete="RESTRICT"
    )
    owner_team = ForeignKeyField(Team, backref="change_sources", on_delete="RESTRICT")
    source = CharField(max_length=255)
    active = BooleanField(default=True)
    ordering_mode = CharField(
        default="timestamp",
        constraints=[Check("ordering_mode IN ('timestamp', 'sequence')")],
    )
    argocd_mappings = JSONTextField(default=list, constraints=[SQL("DEFAULT ('[]')")])
    gitlab_mappings = JSONTextField(default=list, constraints=[SQL("DEFAULT ('[]')")])
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "change_source"
        indexes = (
            (("owner_team", "source"), True),
            (("id", "integration", "owner_team"), True),
        )


class ChangeGrant(BaseModel):
    """Explicit claim permission scoped to a pinned Team or Service."""

    id = AutoField()
    source = ForeignKeyField(ChangeSource, backref="grants", on_delete="RESTRICT")
    capability = CharField(
        constraints=[
            Check("capability IN ('reference', 'changed', 'reported_affected')")
        ]
    )
    target_team = ForeignKeyField(Team, backref="change_grants", on_delete="RESTRICT")
    target_service = ForeignKeyField(
        Service,
        null=True,
        backref="change_grants",
        on_delete="RESTRICT",
    )
    target_key = CharField(max_length=64)
    active = BooleanField(default=True)
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "change_grant"
        indexes = ((("source", "capability", "target_key"), True),)
        constraints = [
            _DialectSQL(
                Check(
                    "target_key = CASE WHEN target_service_id IS NULL "
                    "THEN 'team:' || CAST(target_team_id AS TEXT) "
                    "ELSE 'service:' || CAST(target_service_id AS TEXT) END"
                ),
                Check(
                    "target_key = CASE WHEN target_service_id IS NULL "
                    "THEN CONCAT('team:', target_team_id) "
                    "ELSE CONCAT('service:', target_service_id) END"
                ),
            )
        ]


class Change(BaseModel):
    """Rebuildable operation projection; source carries the sender's name."""

    id = AutoField()
    uid = UUIDField(default=uuid.uuid4, unique=True)
    source = ForeignKeyField(ChangeSource, backref="changes", on_delete="RESTRICT")
    integration = ForeignKeyField(
        ChangeIntegration, backref="changes", on_delete="RESTRICT"
    )
    owner_team = ForeignKeyField(Team, backref="changes", on_delete="RESTRICT")
    external_change_id = CharField(max_length=255)
    kind = CharField(
        constraints=[
            Check(
                "kind IN ('deployment', 'configuration', 'infrastructure', "
                "'database', 'feature_flag', 'other')"
            )
        ]
    )
    environment = CharField(max_length=255, null=True)
    title = CharField(max_length=500)
    description = TextField(null=True)
    external_url = CharField(max_length=2048, null=True)
    status = CharField(
        default="unknown",
        constraints=[
            Check(
                "status IN ('unknown', 'running', 'succeeded', 'failed', 'rolled_back', 'cancelled')"
            )
        ],
    )
    lifecycle_conflict = BooleanField(default=False)
    diagnostics = JSONTextField(default=list)
    mapping_status = CharField(
        default="unmapped",
        constraints=[
            Check(
                "mapping_status IN ('mapped', 'partially_mapped', 'unmapped', 'mapping_failed')"
            )
        ],
    )
    ordering_mode = CharField(
        default="timestamp",
        constraints=[Check("ordering_mode IN ('timestamp', 'sequence')")],
    )
    started_at = DateTimeField(null=True)
    completed_at = DateTimeField(null=True)
    first_occurred_at = DateTimeField(null=True)
    last_occurred_at = DateTimeField(null=True)
    revision = BigIntegerField(default=1, constraints=[Check("revision > 0")])
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "change_record"
        indexes = (
            (("source", "external_change_id"), True),
            (("owner_team", "last_occurred_at"), False),
            (("id", "source", "integration"), True),
        )
        constraints = [
            Check("NOT lifecycle_conflict OR status = 'unknown'"),
            SQL(
                "FOREIGN KEY (source_id, integration_id, owner_team_id) "
                "REFERENCES change_source (id, integration_id, owner_team_id) "
                "ON DELETE RESTRICT"
            ),
        ]


class ChangeEvent(BaseModel):
    """Accepted event identity and evidence, retained independently of tokens."""

    id = AutoField()
    uid = UUIDField(default=uuid.uuid4, unique=True)
    change = ForeignKeyField(Change, backref="events", on_delete="RESTRICT")
    source = ForeignKeyField(ChangeSource, backref="events", on_delete="RESTRICT")
    integration = ForeignKeyField(
        ChangeIntegration, backref="events", on_delete="RESTRICT"
    )
    external_event_id = CharField(max_length=255)
    event_type = CharField(
        constraints=[
            Check(
                "event_type IN ('change.started', 'change.updated', 'change.succeeded', "
                "'change.failed', 'change.rolled_back', 'change.cancelled')"
            )
        ]
    )
    occurred_at = DateTimeField()
    received_at = DateTimeField(default=utc_now)
    source_sequence = BigIntegerField(
        null=True, constraints=[Check("source_sequence >= 0")]
    )
    actor_type = CharField(max_length=64, null=True)
    actor_label = CharField(max_length=255, null=True)
    details = JSONTextField(default=dict)
    projection_fields = JSONTextField(default=dict)
    submitted_references = JSONTextField(default=list)
    request_snapshot = JSONTextField(default=dict)
    request_digest = CharField(
        max_length=64, constraints=[Check("length(request_digest) = 64")]
    )
    ingest_token = ForeignKeyField(
        ApiToken, null=True, backref="change_events", on_delete="SET NULL"
    )
    schema_version = IntegerField(default=1, constraints=[Check("schema_version = 1")])

    class Meta:
        table_name = "change_event"
        indexes = (
            (("source", "external_event_id"), True),
            (("change", "source_sequence"), True),
            (("change", "occurred_at"), False),
            (("id", "change"), True),
        )
        constraints = [
            SQL(
                "FOREIGN KEY (change_id, source_id, integration_id) "
                "REFERENCES change_record (id, source_id, integration_id) ON DELETE RESTRICT"
            )
        ]


class ChangeServiceReference(BaseModel):
    """Submitted identity with an immutable numeric Team namespace."""

    id = AutoField()
    change = ForeignKeyField(Change, backref="service_references", on_delete="RESTRICT")
    first_event = ForeignKeyField(
        ChangeEvent, backref="service_references", on_delete="RESTRICT"
    )
    relation_type = CharField(
        constraints=[Check("relation_type IN ('changed', 'reported_affected')")]
    )
    ref_type = CharField(constraints=[Check("ref_type IN ('id', 'slug')")])
    requested_service_id = IntegerField(null=True)
    requested_service_slug = CharField(max_length=255, null=True)
    requested_team_id = IntegerField(null=True)
    requested_team_slug = CharField(max_length=255, null=True)
    namespace_team = ForeignKeyField(
        Team, backref="change_references", on_delete="RESTRICT"
    )
    normalized_ref_key = CharField(max_length=320)
    resolved_service = ForeignKeyField(
        Service, null=True, backref="change_references", on_delete="RESTRICT"
    )
    resolution_status = CharField(
        default="pending_resolution",
        constraints=[
            Check(
                "resolution_status IN ('resolved', 'pending_resolution', 'denied', 'invalid', 'expired')"
            )
        ],
    )
    verification_state = CharField(
        default="unverified",
        constraints=[
            Check("verification_state IN ('trusted', 'unverified', 'rejected')")
        ],
    )
    verification_evidence = JSONTextField(default=dict)
    verification_version = BigIntegerField(
        default=0, constraints=[Check("verification_version >= 0")]
    )
    resolved_at = DateTimeField(null=True)
    last_attempt_at = DateTimeField(null=True)
    attempts = IntegerField(default=0, constraints=[Check("attempts >= 0")])
    expires_at = DateTimeField(null=True)
    last_error_code = CharField(max_length=128, null=True)
    created_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "change_service_reference"
        indexes = (
            (("change", "relation_type", "normalized_ref_key"), True),
            (("resolution_status", "namespace_team", "requested_service_slug"), False),
            (("id", "change", "relation_type", "resolved_service"), True),
        )
        constraints = [
            Check(
                "(ref_type = 'id' AND requested_service_id > 0 "
                "AND requested_service_id IS NOT NULL AND requested_service_slug IS NULL) OR "
                "(ref_type = 'slug' AND requested_service_id IS NULL "
                "AND requested_service_slug IS NOT NULL AND length(requested_service_slug) > 0)"
            ),
            Check("requested_team_id IS NULL OR requested_team_slug IS NULL"),
            Check("resolution_status <> 'resolved' OR resolved_service_id IS NOT NULL"),
            Check(
                "resolution_status <> 'pending_resolution' OR "
                "(ref_type = 'slug' AND resolved_service_id IS NULL)"
            ),
            _DialectSQL(
                Check(
                    "normalized_ref_key = CASE WHEN ref_type = 'id' "
                    "THEN 'id:' || CAST(requested_service_id AS TEXT) ELSE "
                    "'slug:team-id:' || CAST(namespace_team_id AS TEXT) || '/' || requested_service_slug END"
                ),
                Check(
                    "normalized_ref_key = CASE WHEN ref_type = 'id' "
                    "THEN CONCAT('id:', requested_service_id) ELSE "
                    "CONCAT('slug:team-id:', namespace_team_id, '/', requested_service_slug) END"
                ),
            ),
            SQL(
                "FOREIGN KEY (first_event_id, change_id) "
                "REFERENCES change_event (id, change_id) ON DELETE RESTRICT"
            ),
        ]


class ChangeService(BaseModel):
    """Canonical Service relation; several submitted aliases may support it."""

    id = AutoField()
    change = ForeignKeyField(Change, backref="services", on_delete="RESTRICT")
    service = ForeignKeyField(Service, backref="changes", on_delete="RESTRICT")
    relation_type = CharField(
        constraints=[Check("relation_type IN ('changed', 'reported_affected')")]
    )
    first_reference = ForeignKeyField(
        ChangeServiceReference, backref="canonical_links", on_delete="RESTRICT"
    )
    verification_state = CharField(
        default="unverified",
        constraints=[
            Check("verification_state IN ('trusted', 'unverified', 'rejected')")
        ],
    )
    verification_evidence = JSONTextField(default=dict)
    input_stamp = JSONTextField(default=dict)
    identity_snapshot = JSONTextField(default=dict)
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "change_service"
        indexes = (
            (("change", "service", "relation_type"), True),
            (("service", "change"), False),
        )
        constraints = [
            SQL(
                "FOREIGN KEY (first_reference_id, change_id, relation_type, service_id) "
                "REFERENCES change_service_reference "
                "(id, change_id, relation_type, resolved_service_id) ON DELETE RESTRICT"
            )
        ]


class ChangeGraphState(BaseModel):
    """Singleton revision of the graph used for Change calculations."""

    id = IntegerField(primary_key=True, default=1, constraints=[Check("id = 1")])
    revision = BigIntegerField(default=1, constraints=[Check("revision > 0")])
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "change_graph_state"


class ChangeJob(BaseModel):
    """Durable coalesced request; processing is implemented in stage 5."""

    id = AutoField()
    job_type = CharField(
        max_length=64,
        constraints=[
            Check(
                "job_type IN ('resolve_references', 'refresh_impacts', 'refresh_correlations', "
                "'sync_service_timeline', 'discover_episode', 'discover_graph', 'discover_auth')"
            )
        ],
    )
    entity_id = IntegerField(constraints=[Check("entity_id > 0")])
    state = CharField(
        default="pending",
        constraints=[Check("state IN ('pending', 'running', 'done', 'dead')")],
    )
    requested_generation = BigIntegerField(default=1)
    claimed_generation = BigIntegerField(default=0)
    completed_generation = BigIntegerField(default=0)
    target_revision = BigIntegerField(
        default=0, constraints=[Check("target_revision >= 0")]
    )
    graph_revision = BigIntegerField(
        default=0, constraints=[Check("graph_revision >= 0")]
    )
    auth_revision = BigIntegerField(
        default=0, constraints=[Check("auth_revision >= 0")]
    )
    engine_version = CharField(max_length=64, null=True)
    lease_owner = CharField(max_length=255, null=True)
    lease_token = UUIDField(null=True, unique=True)
    lease_expires_at = DateTimeField(null=True)
    attempts = IntegerField(default=0, constraints=[Check("attempts >= 0")])
    next_attempt_at = DateTimeField(default=utc_now)
    last_error_class = CharField(max_length=128, null=True)
    cursor = JSONTextField(null=True)
    created_at = DateTimeField(default=utc_now)
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "change_job"
        indexes = (
            (("job_type", "entity_id"), True),
            (("state", "next_attempt_at"), False),
        )
        constraints = [
            Check(
                "requested_generation > 0 AND completed_generation >= 0 "
                "AND completed_generation <= claimed_generation "
                "AND claimed_generation <= requested_generation"
            ),
            Check(
                "state <> 'running' OR (lease_owner IS NOT NULL AND lease_token IS NOT NULL "
                "AND lease_expires_at IS NOT NULL AND claimed_generation > 0)"
            ),
        ]


class AlertGroupEpisode(BaseModel):
    """A technical firing cycle with an explicit quality of its start boundary."""
    _compiled_write_sql = True

    id = AutoField()
    uid = UUIDField(default=uuid.uuid4, unique=True)
    alert_group = ForeignKeyField(AlertGroup, backref="episodes", on_delete="CASCADE")
    ordinal = IntegerField(constraints=[Check("ordinal > 0")])
    started_at = DateTimeField(null=True)
    ended_at = DateTimeField(null=True)
    state = CharField(
        default="open", constraints=[Check("state IN ('open', 'resolved', 'merged')")]
    )
    start_quality = CharField(
        default="unknown", constraints=[Check("start_quality IN ('exact', 'unknown')")]
    )
    start_event = ForeignKeyField(
        AlertEvent, null=True, backref="started_episodes", on_delete="SET NULL"
    )
    end_event = ForeignKeyField(
        AlertEvent, null=True, backref="ended_episodes", on_delete="SET NULL"
    )
    correlation_context = JSONTextField(null=True)
    correlation_service_id = IntegerField(null=True)
    context_revision = BigIntegerField(
        default=1, constraints=[Check("context_revision > 0")]
    )
    created_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "alert_group_episode"
        indexes = (
            (("alert_group", "ordinal"), True),
            _DialectSQL(
                SQL(
                    "CREATE INDEX IF NOT EXISTS episode_correlation_service_start "
                    "ON alert_group_episode (correlation_service_id, started_at, id)"
                ),
                SQL(
                    "CREATE INDEX episode_correlation_service_start "
                    "ON alert_group_episode (correlation_service_id, started_at, id)"
                ),
            ),
            _DialectSQL(
                SQL(
                    "CREATE INDEX IF NOT EXISTS episode_correlation_start "
                    "ON alert_group_episode (started_at, id)"
                ),
                SQL(
                    "CREATE INDEX episode_correlation_start "
                    "ON alert_group_episode (started_at, id)"
                ),
            ),
            _DialectSQL(
                SQL(
                    "CREATE UNIQUE INDEX IF NOT EXISTS alert_group_episode_one_open "
                    "ON alert_group_episode (alert_group_id) WHERE state = 'open'"
                ),
                SQL(
                    "CREATE UNIQUE INDEX alert_group_episode_one_open "
                    "ON alert_group_episode ((CASE WHEN state = 'open' THEN alert_group_id END))"
                ),
            ),
        )
        constraints = [
            Check(
                "(start_quality = 'unknown' AND started_at IS NULL) OR "
                "(start_quality = 'exact' AND started_at IS NOT NULL)"
            ),
            Check("state <> 'open' OR ended_at IS NULL"),
            Check("started_at IS NULL OR ended_at IS NULL OR ended_at >= started_at"),
        ]


class OrchestrationHook(BaseModel):
    """One rule's deferred actions at a specific threshold in a firing episode."""

    id = AutoField()
    episode = ForeignKeyField(AlertGroupEpisode, backref="orchestration_hooks", on_delete="CASCADE")
    version = ForeignKeyField(EventOrchestrationVersion, backref="hooks", on_delete="CASCADE")
    rule_path = CharField()
    kind = CharField()
    threshold = IntegerField()
    due_at = DateTimeField(null=True)
    state = CharField(default="pending")
    attempts = IntegerField(default=0)
    plan = JSONTextField(default=dict)

    class Meta:
        table_name = "orchestration_hook"
        indexes = (
            (("episode", "version", "rule_path", "kind", "threshold"), True),
            (("state", "due_at"), False),
        )


class ChangeImpact(BaseModel):
    """Rebuildable dependency evidence rooted in an authorized changed Service."""

    id = AutoField()
    change = ForeignKeyField(Change, backref="impacts", on_delete="RESTRICT")
    service = ForeignKeyField(Service, backref="change_impacts", on_delete="RESTRICT")
    origin_service = ForeignKeyField(
        Service, backref="origin_change_impacts", on_delete="RESTRICT"
    )
    dependency_path_snapshot = JSONTextField(default=list)
    depth = IntegerField(constraints=[Check("depth >= 0 AND depth <= 5")])
    reason = CharField(max_length=64)
    input_stamp = JSONTextField(default=dict)
    engine_version = CharField(max_length=64)
    computed_at = DateTimeField(default=utc_now)
    active = BooleanField(default=True)

    class Meta:
        table_name = "change_impact"
        indexes = (
            (("change", "origin_service", "service"), True),
            (("service", "active", "change"), False),
        )


class ChangeAlertGroupCorrelation(BaseModel):
    """Computed suggestion with separately retained human review and evidence."""

    id = AutoField()
    change = ForeignKeyField(Change, backref="correlations", on_delete="RESTRICT")
    episode = ForeignKeyField(
        AlertGroupEpisode, backref="change_correlations", on_delete="RESTRICT"
    )
    score = IntegerField(null=True, constraints=[Check("score >= 0 AND score <= 100")])
    reason = CharField(max_length=64)
    evidence = JSONTextField(default=dict)
    input_stamp = JSONTextField(default=dict)
    engine_version = CharField(max_length=64)
    computed_at = DateTimeField(default=utc_now)
    active = BooleanField(default=True)
    review_status = CharField(
        default="suggested",
        constraints=[Check("review_status IN ('suggested', 'confirmed', 'rejected')")],
    )
    relation_type = CharField(
        default="potential_cause",
        constraints=[
            Check(
                "relation_type IN ('potential_cause', 'confirmed_cause', 'mitigation', 'context')"
            )
        ],
    )
    reviewed_by = ForeignKeyField(
        User, null=True, backref="change_reviews", on_delete="SET NULL"
    )
    reviewed_at = DateTimeField(null=True)
    review_evidence = JSONTextField(null=True)
    row_version = BigIntegerField(default=1, constraints=[Check("row_version > 0")])
    updated_at = DateTimeField(default=utc_now)

    class Meta:
        table_name = "change_alert_group_correlation"
        indexes = (
            (("change", "episode"), True),
            (("episode", "active", "score"), False),
        )


class ChangeIncidentLink(BaseModel):
    """A versioned manual link retained even after removal from an Incident."""

    id = AutoField()
    change = ForeignKeyField(Change, backref="incident_links", on_delete="RESTRICT")
    incident = ForeignKeyField(Incident, backref="change_links", on_delete="RESTRICT")
    relation_type = CharField(
        constraints=[Check(
            "relation_type IN ('context', 'potential_cause', 'confirmed_cause', 'mitigation')"
        )]
    )
    linked_by = ForeignKeyField(
        User, null=True, backref="linked_incident_changes", on_delete="SET NULL"
    )
    linked_at = DateTimeField(default=utc_now)
    removed_by = ForeignKeyField(
        User, null=True, backref="removed_incident_changes", on_delete="SET NULL"
    )
    removed_at = DateTimeField(null=True)
    row_version = BigIntegerField(default=1, constraints=[Check("row_version > 0")])

    class Meta:
        table_name = "change_incident_link"
        indexes = (
            (("change", "incident"), True),
            (("incident", "removed_at"), False),
        )
