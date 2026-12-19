---
title: Alertmanager Integration
description: Prometheus Alertmanager route setup and payload handling.
---

# Alertmanager integration

Alertmanager sends alerts to the same endpoint for both routing options.

```text
POST /api/integrations/alertmanager
```

Use a **route intake token** for a single IncidentRelay route. To send alerts to [multiple teams through one receiver](#one-receiver-for-multiple-teams), use a **personal API token (PAT)**. Both use the same HTTP header.

```text
Authorization: Bearer <token>
```

## Route setup

Create a route with source `alertmanager` and attach at least one notification channel. For a single route, copy its intake token into the credentials file used below.

## Alertmanager configuration example

A minimal `alertmanager.yml` receiver can send both firing and resolved notifications directly to IncidentRelay:

```yaml
route:
  receiver: incidentrelay
  group_by:
    - alertname
    - cluster
    - service
  group_wait: 30s
  group_interval: 5m
  repeat_interval: 4h

receivers:
  - name: incidentrelay
    webhook_configs:
      - url: https://incidentrelay.example.com/api/integrations/alertmanager
        send_resolved: true
        http_config:
          authorization:
            type: Bearer
            credentials_file: /etc/alertmanager/secrets/incidentrelay-route-token
```

Store only the token value in the file referenced by `credentials_file`. Alertmanager adds the `Bearer ` prefix. Use a mounted secret file to keep credentials out of version control.

For a small test installation, the token can also be configured inline:

```yaml
receivers:
  - name: incidentrelay
    webhook_configs:
      - url: https://incidentrelay.example.com/api/integrations/alertmanager
        send_resolved: true
        http_config:
          authorization:
            type: Bearer
            credentials: ROUTE_TOKEN
```

`send_resolved: true` is important. Without resolved notifications, IncidentRelay cannot automatically close the corresponding alert when Alertmanager reports recovery.

If only part of the Alertmanager tree should go to IncidentRelay, route that subset to the receiver instead of making it the default receiver:

```yaml
route:
  receiver: default-receiver
  routes:
    - receiver: incidentrelay
      matchers:
        - team="infra"
        - environment="production"
```

After changing the configuration, validate it before reloading Alertmanager:

```bash
amtool check-config /etc/alertmanager/alertmanager.yml
```

## One receiver for multiple teams

Suppose Infra normally handles alerts, but Web owns the API service. You can keep one Alertmanager receiver and webhook URL. Each team still needs its own IncidentRelay route. An Infra route token restricts intake to that route, so trying to switch to Web with `set_team` returns `403 Alert intake access denied`.

1. In the same IncidentRelay group, enable an `alertmanager` route for each team. Check that the Web route's matchers accept the incoming labels. Selecting Web does not rewrite `labels.team`.
2. Give a dedicated account **Group Viewer** in that group and **Team Responder** on Infra and Web. The PAT uses the account's current permissions. To limit access to these two teams, give the account no broader roles.
3. Sign in as that account. In [Profile → API tokens → Generate token](../usage/profile-and-tokens.md), select the group and grant only `alerts:write`. Replace the route token in the receiver's `credentials_file` with the PAT. Keep the same webhook URL and Bearer authentication.
4. Include the starting team's slug in each alert's `labels.team`, or use `labels.oncall_team` if `team` is absent. IncidentRelay uses that slug to find the group whose global rules to run. The group restriction on the PAT alone does not select an orchestration.
5. In [Event Orchestration](../usage/event-orchestration.md), create a global rule in that group. Match **all** of the conditions below, add the two actions, then publish and enable the orchestration in `active` mode with `hybrid` compatibility.

| Rule setting | Value |
| --- | --- |
| Condition | `event.source` equals `alertmanager` |
| Condition | `labels.app` equals `api` |
| Action | `set_team` → Web |
| Action | `set_service` → API |

For example, the following item in the webhook's `alerts` array starts in Infra's group and matches the rule.

```json
{
  "status": "firing",
  "fingerprint": "api-latency-1",
  "labels": {"alertname": "HighLatency", "team": "infra", "app": "api"}
}
```

In **Alerts**, verify that the alert belongs to Web and shows the API service. Send the same fingerprint and routing labels on recovery with `status` set to `resolved`. If you get `Alert did not match any active route`, check the destination team's route, source and matchers.

## Service assignment

After a route matches the incoming alert, IncidentRelay can attach the alert to a service.

There are two ways:

1. Select a default service on the route.
2. Configure service match rules.

Use a default service when all alerts through the route belong to the same system. Use service match rules when one route receives alerts for multiple systems.

Example service match rule for RabbitMQ:

```json
{
  "labels": {
    "job": "RabbitMQ",
    "rabbitmq": {
      "op": "regex",
      "value": "^rabbitmq-cloud$"
    }
  }
}
```

This can attach matching alerts to the `RabbitMQ Cloud` service.

## Payload example

```json
{
  "status": "firing",
  "externalURL": "https://alertmanager.example.com",
  "alerts": [
    {
      "status": "firing",
      "labels": {
        "alertname": "RabbitMQClusterPartition",
        "severity": "critical",
        "instance": "rabbit-1",
        "team": "infra",
        "job": "RabbitMQ",
        "rabbitmq": "rabbitmq-cloud"
      },
      "annotations": {
        "summary": "RabbitMQ cluster partition detected",
        "description": "Erlang distribution link is not healthy",
        "event_link": "https://grafana.example.com/d/rabbitmq/rabbitmq?viewPanel=12",
        "runbook_url": "https://wiki.example.com/runbooks/rabbitmq-cluster-partition"
      },
      "generatorURL": "https://prometheus.example.com/graph?g0.expr=erlang_vm_dist_node_state",
      "fingerprint": "rabbitmq-cloud-partition-rabbit-1"
    }
  ]
}
```

`generatorURL` is the standard Alertmanager source link to the expression that generated the alert. IncidentRelay uses it as `event_link` when a more specific link is not provided in annotations.

IncidentRelay also supports these annotation aliases for the source event link:

```text
event_link
event_url
alert_url
source_url
dashboard_url
panel_url
runbook_url
```

The first non-empty value is stored in `labels.event_link` and exposed as `alert.event_link` in the alert API response.

## Grafana Alerting compatibility

Grafana-managed alert webhooks can include fields such as `dashboardURL`, `panelURL`, and `silenceURL`.

`dashboardURL` and `panelURL` can be used as source-event links. `silenceURL` is not used as `event_link`, because it points to a silence action rather than the original event or dashboard. If present, it should be stored separately as `labels.silence_url`.

## Normalized fields

| IncidentRelay field | Source |
|---|---|
| `source` | `alertmanager` |
| `team_slug` | With a PAT, each alert's `labels.team` or `labels.oncall_team`. A route token supplies its own team's slug. |
| `external_id` | `fingerprint` or `labels.alertname` |
| `title` | `annotations.summary`, then `labels.alertname` |
| `message` | `annotations.description` or `annotations.message` |
| `severity` | `labels.severity` |
| `labels` | alert item labels plus helper labels such as `event_link`, `generator_url`, and `alertmanager_url` |
| `event_link` | `annotations.event_link`, `annotations.event_url`, `annotations.alert_url`, `annotations.source_url`, `annotations.dashboard_url`, `annotations.panel_url`, `annotations.runbook_url`, `generatorURL`, `dashboardURL`, or `panelURL` |
| `status` | item status or top-level status, default `firing` |

## Resolve events

Use the same fingerprint and grouping data for resolved events.

That lets IncidentRelay update the existing alert instead of creating a new one.
