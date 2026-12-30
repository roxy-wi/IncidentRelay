from peewee import JOIN, fn

from app.db import database_proxy as db
from app.modules.common import utc_now
from app.modules.db.catalog_pagination import catalog_page, catalog_search, catalog_summary
from app.modules.db.models import (
    BusinessService,
    BusinessServiceComponent,
    BusinessServiceIncidentImpact,
    BusinessServiceStatusHistory,
    Group,
    Service,
    Team,
)


def set_business_service_manual_status(
    business_service_id,
    manual_status,
    message=None,
    until=None,
    user_id=None,
):
    now = utc_now()

    BusinessService.update(
        manual_status=manual_status,
        manual_status_message=message,
        manual_status_until=until,
        manual_status_set_by=user_id,
        manual_status_set_at=now,
        updated_at=now,
    ).where(BusinessService.id == business_service_id).execute()

    return get_business_service(business_service_id)


def clear_business_service_manual_status(business_service_id):
    now = utc_now()

    BusinessService.update(
        manual_status=None,
        manual_status_message=None,
        manual_status_until=None,
        manual_status_set_by=None,
        manual_status_set_at=None,
        updated_at=now,
    ).where(BusinessService.id == business_service_id).execute()

    return get_business_service(business_service_id)


def _active_component_service_ids():
    """Return services that should be visible as business-service components."""
    return Service.select(Service.id).where(Service.deleted == False)  # noqa: E712


def get_business_service(business_service_id, *, include_deleted=False):
    query = BusinessService.select().where(BusinessService.id == business_service_id)
    if not include_deleted:
        query = query.where(BusinessService.deleted == False)  # noqa: E712
    return query.get()


def get_business_service_or_none(business_service_id):
    if not business_service_id:
        return None

    return BusinessService.get_or_none(
        (BusinessService.id == business_service_id)
        & (BusinessService.deleted == False)  # noqa: E712
    )


def _business_service_scope(group_id=None, public_only=False, active_only=True):
    query = BusinessService.select().where(BusinessService.deleted == False)  # noqa: E712

    if group_id:
        query = query.where(BusinessService.group == group_id)

    if public_only:
        query = query.where(BusinessService.public == True)  # noqa: E712

    if active_only:
        query = query.where(BusinessService.enabled == True)  # noqa: E712

    return query


def list_business_services(group_id=None, public_only=False, active_only=True):
    scope = _business_service_scope(group_id, public_only, active_only)
    return list(scope.order_by(BusinessService.public_order, BusinessService.name, BusinessService.id))


def business_services_to_refresh(group_id, public_only, refresh_all):
    """Select only IDs needed by the status calculator before reading the catalog."""
    scope = _business_service_scope(group_id, public_only)
    if not refresh_all:
        scope = scope.where(
            BusinessService.status_updated_at.is_null()
            | (BusinessService.manual_status.is_null(False) & (BusinessService.manual_status_until <= utc_now()))
        )
    return list(scope.select(BusinessService.id).order_by(BusinessService.id))


def paginate_business_services(*, group_id=None, public_only=False, page=1, page_size=25,
                               search="", status="", visibility=""):
    """Return a filtered page and summary for the authorized business catalog."""
    scope = _business_service_scope(group_id, public_only)
    summary = catalog_summary(
        scope,
        operational=BusinessService.status == "operational",
        affected=BusinessService.status.in_(("degraded", "partial_outage", "major_outage", "maintenance")),
        public=BusinessService.public,
    )
    query = (
        scope.select(BusinessService, Group, Team)
        .join_from(BusinessService, Group)
        .join_from(BusinessService, Team, JOIN.LEFT_OUTER)
    )
    if status:
        query = query.where(BusinessService.status == status)
    if visibility in ("public", "private"):
        query = query.where(BusinessService.public == (visibility == "public"))
    if search:
        fields = (BusinessService.name, BusinessService.slug, BusinessService.description,
                  Group.name, Group.slug, Team.name, Team.slug, BusinessService.status,
                  BusinessService.criticality, BusinessService.tier,
                  BusinessService.public_name, BusinessService.public_description)
        query = query.where(catalog_search(fields, search))
    order = (BusinessService.public_order, BusinessService.name, BusinessService.id)
    return catalog_page(query.order_by(*order), page, page_size, summary)


def create_business_service(data):
    data = dict(data)
    now = utc_now()
    existing = BusinessService.get_or_none(
        (BusinessService.group == data["group"])
        & (BusinessService.slug == data["slug"])
    )
    if existing is not None and existing.deleted:
        for field, value in data.items():
            setattr(existing, field, value)
        existing.status = data.get("status", "unknown")
        existing.status_source = data.get("status_source", "calculated")
        existing.enabled = data.get("enabled", True)
        existing.deleted = False
        existing.deleted_at = None
        existing.updated_at = now
        existing.save()
        return existing

    data.setdefault("status", "unknown")
    data.setdefault("status_source", "calculated")
    data.setdefault("created_at", now)
    data["updated_at"] = now
    return BusinessService.create(**data)


def update_business_service(business_service_id, data):
    business_service = get_business_service(business_service_id)

    for field, value in data.items():
        setattr(business_service, field, value)

    business_service.updated_at = utc_now()
    business_service.save()

    return business_service


def soft_delete_business_service(business_service_id):
    with db.atomic():
        business_service = get_business_service(business_service_id)
        now = utc_now()
        business_service.deleted = True
        business_service.deleted_at = now
        business_service.enabled = False
        business_service.updated_at = now
        business_service.save()

        BusinessServiceComponent.update(
            deleted=True,
            deleted_at=now,
            enabled=False,
            updated_at=now,
        ).where(BusinessServiceComponent.business_service == business_service.id).execute()

        return business_service


def list_business_service_components(business_service_id, active_only=True):
    query = BusinessServiceComponent.select().where(
        (BusinessServiceComponent.business_service == business_service_id)
        & (BusinessServiceComponent.deleted == False)  # noqa: E712
        & (BusinessServiceComponent.service.in_(_active_component_service_ids()))
    )

    if active_only:
        query = query.where(BusinessServiceComponent.enabled == True)  # noqa: E712

    return list(query.order_by(BusinessServiceComponent.position.asc(), BusinessServiceComponent.id.asc()))


def list_business_service_components_for_groups(group_ids=None, active_only=True):
    query = (
        BusinessServiceComponent
        .select(BusinessServiceComponent, BusinessService)
        .join(BusinessService)
        .where(
            (BusinessService.deleted == False)  # noqa: E712
            & (BusinessServiceComponent.deleted == False)  # noqa: E712
            & (BusinessServiceComponent.service.in_(_active_component_service_ids()))
        )
    )

    if group_ids is not None:
        group_ids = list(group_ids or [])
        if not group_ids:
            return []
        query = query.where(BusinessService.group.in_(group_ids))

    if active_only:
        query = query.where(
            (BusinessService.enabled == True)  # noqa: E712
            & (BusinessServiceComponent.enabled == True)  # noqa: E712
        )

    return list(
        query.order_by(
            BusinessService.public_order.asc(),
            BusinessService.name.asc(),
            BusinessServiceComponent.position.asc(),
            BusinessServiceComponent.id.asc(),
        )
    )


def list_components_for_service(service_id, active_only=True):
    query = BusinessServiceComponent.select().where(
        (BusinessServiceComponent.service == service_id)
        & (BusinessServiceComponent.deleted == False)  # noqa: E712
        & (BusinessServiceComponent.service.in_(_active_component_service_ids()))
    )

    if active_only:
        query = query.where(BusinessServiceComponent.enabled == True)  # noqa: E712

    return list(query)


def create_business_service_component(business_service_id, data):
    data = dict(data)
    now = utc_now()
    existing = BusinessServiceComponent.get_or_none(
        (BusinessServiceComponent.business_service == business_service_id)
        & (BusinessServiceComponent.service == data["service"])
    )
    if existing is not None and existing.deleted:
        for field, value in data.items():
            setattr(existing, field, value)
        existing.business_service = business_service_id
        existing.enabled = data.get("enabled", True)
        existing.deleted = False
        existing.deleted_at = None
        existing.updated_at = now
        existing.save()
        return existing

    data["business_service"] = business_service_id
    data.setdefault("created_at", now)
    data["updated_at"] = now
    return BusinessServiceComponent.create(**data)


def update_business_service_component(component_id, data):
    component = BusinessServiceComponent.get_by_id(component_id)

    for field, value in data.items():
        setattr(component, field, value)

    component.updated_at = utc_now()
    component.save()

    return component


def count_components_by_business_service_ids(business_service_ids, active_only=True):
    business_service_ids = list(business_service_ids or [])

    if not business_service_ids:
        return {}

    query = (
        BusinessServiceComponent
        .select(
            BusinessServiceComponent.business_service,
            fn.COUNT(BusinessServiceComponent.id).alias("components_count"),
        )
        .where(
            (BusinessServiceComponent.business_service.in_(business_service_ids))
            & (BusinessServiceComponent.deleted == False)  # noqa: E712
        )
        .group_by(BusinessServiceComponent.business_service)
    )

    if active_only:
        query = query.where(BusinessServiceComponent.enabled == True)  # noqa: E712

    return {
        item.business_service_id: item.components_count
        for item in query
    }


def soft_delete_business_service_component(component_id):
    component = BusinessServiceComponent.get_by_id(component_id)
    now = utc_now()
    component.deleted = True
    component.deleted_at = now
    component.enabled = False
    component.updated_at = now
    component.save()
    return component


def create_business_service_status_history(
    business_service,
    old_status,
    new_status,
    *,
    status_source="calculated",
    message=None,
    impact_score=0,
    component_snapshot=None,
):
    return BusinessServiceStatusHistory.create(
        business_service=business_service,
        old_status=old_status,
        new_status=new_status,
        status_source=status_source,
        message=message,
        impact_score=impact_score,
        component_snapshot=component_snapshot or [],
    )


def list_business_service_status_history(business_service_id, limit=50):
    return list(
        BusinessServiceStatusHistory
        .select()
        .where(BusinessServiceStatusHistory.business_service == business_service_id)
        .order_by(BusinessServiceStatusHistory.created_at.desc())
        .limit(limit)
    )


def get_incident_impact(business_service_id, group_id, relation="component_alert"):
    return BusinessServiceIncidentImpact.get_or_none(
        (BusinessServiceIncidentImpact.business_service == business_service_id)
        & (BusinessServiceIncidentImpact.group == group_id)
        & (BusinessServiceIncidentImpact.relation == relation)
    )


def upsert_incident_impact(
    business_service,
    group,
    *,
    service=None,
    impact_status,
    impact_score=0,
    relation="component_alert",
    reason=None,
    component_snapshot=None,
):
    now = utc_now()

    impact, created = BusinessServiceIncidentImpact.get_or_create(
        business_service=business_service.id,
        group=group.id,
        relation=relation,
        defaults={
            "service": getattr(service, "id", None),
            "impact_status": impact_status,
            "impact_score": impact_score,
            "reason": reason,
            "active": True,
            "component_snapshot": component_snapshot or [],
            "first_seen_at": now,
            "last_seen_at": now,
            "updated_at": now,
        },
    )

    if created:
        return impact

    impact.service = getattr(service, "id", None)
    impact.impact_status = impact_status
    impact.impact_score = impact_score
    impact.reason = reason
    impact.active = True
    impact.component_snapshot = component_snapshot or []
    impact.last_seen_at = now
    impact.updated_at = now
    impact.save()

    return impact


def deactivate_incident_impacts_for_group(group_id):
    now = utc_now()

    return (
        BusinessServiceIncidentImpact
        .update(active=False, updated_at=now, last_seen_at=now)
        .where(
            (BusinessServiceIncidentImpact.group == group_id)
            & (BusinessServiceIncidentImpact.active == True)  # noqa: E712
        )
        .execute()
    )


def page_incident_impacts(group_ids):
    """Fetch active impacts with the service fields used by list summaries."""
    impact = BusinessServiceIncidentImpact
    return (
        impact.select(impact.id, impact.group, impact.business_service, impact.impact_score,
                      impact.impact_status, BusinessService.id, BusinessService.slug,
                      BusinessService.name, BusinessService.public_name)
        .join(BusinessService)
        .where(impact.group.in_(group_ids), impact.active)
        .order_by(impact.impact_score.desc())
    )


def list_active_incident_impacts(group_id):
    return list(
        BusinessServiceIncidentImpact
        .select()
        .where(
            (BusinessServiceIncidentImpact.group == group_id)
            & (BusinessServiceIncidentImpact.active == True)  # noqa: E712
        )
        .order_by(BusinessServiceIncidentImpact.impact_score.desc())
    )


def get_business_service_component(component_id):
    return BusinessServiceComponent.get_by_id(component_id)
