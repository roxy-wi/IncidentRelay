---
title: Integrations
description: Incoming alert sources and outgoing notification channels
---

# Integrations

Track deployments with [Argo CD Notifications](argocd.md) or [GitLab deployments](gitlab-changes.md).
This integration records Changes and their related Services; it does not create incoming alerts.

IncidentRelay has two different integration layers. Keep them separate when configuring or troubleshooting the system.

```text
Monitoring system -> Incoming integration -> Route -> Notification channels -> User action
```

Profile-level browser push is separate from notification channels. Users enable browser/PWA push in Profile, and alerts are delivered to active browser push devices of the assigned user. Read more: [Browser Push](../usage/browser-push.md).

## Incoming alert integrations

The route’s `source` determines the incoming alert format. Authentication depends on the sender.

| Source              | Endpoint                                   | Documentation                                             |
|---------------------|--------------------------------------------|-----------------------------------------------------------|
| Alertmanager | `POST /api/integrations/alertmanager` | [Alertmanager](alertmanager.md) |
| VictoriaMetrics vmalert | `POST /api/integrations/vmalert/api/v2/alerts` | [vmalert](vmalert.md) |
| AWS SNS / CloudWatch | `POST /api/integrations/aws-sns/{route_id}` | [AWS SNS / CloudWatch](aws-sns-cloudwatch.md) |
| Grafana | `POST /api/integrations/grafana` | [Grafana](grafana.md) |
| OpenSearch Alerting | `POST /api/integrations/opensearch` | [OpenSearch](opensearch.md) |
| Kibana Alerting | `POST /api/integrations/kibana` | [Kibana](kibana.md) |
| Datadog | `POST /api/integrations/datadog` | [Datadog](datadog.md) |
| New Relic | `POST /api/integrations/new-relic` | [New Relic](new-relic.md) |
| Google Cloud Monitoring | `POST /api/integrations/google-cloud-monitoring` | [Google Cloud Monitoring](google-cloud-monitoring.md) |
| Yandex Monium (Cloud Functions) | `POST /api/integrations/yandex-monium` | [Yandex Monium](yandex-monium.md) |
| Azure Monitor | `POST /api/integrations/azure-monitor` | [Azure Monitor](azure-monitor.md) |
| Cloud.ru Cloud Eye / SMN | `POST /api/integrations/cloud-ru/{route_id}` | [Cloud.ru](cloud-ru.md) |
| Nagios | `POST /api/integrations/nagios` | [Nagios](nagios.md) |
| Uptime Kuma | `POST /api/integrations/uptime-kuma` | [Uptime Kuma](uptime-kuma.md) |
| RMON | `POST /api/integrations/rmon` | [RMON](rmon.md) |
| Zabbix | `POST /api/integrations/zabbix` | [Zabbix](zabbix.md) |
| Sentry | `POST /api/integrations/sentry/{route_id}` | [Sentry](sentry.md) |
| LibreNMS | `POST /api/integrations/librenms` | [LibreNMS](librenms.md) |
| Generic webhook / PagerDuty Events API v2 / Slack Incoming Webhooks | `POST /api/integrations/webhook` | [Generic webhook](generic-webhook.md) |

Most senders use a route intake token for one route. AWS SNS, Cloud.ru SMN and Sentry verify signed messages instead. Replace `{route_id}` in their URLs with the numeric route ID. For one Alertmanager receiver serving multiple teams, use a [scoped personal token](alertmanager.md#one-receiver-for-multiple-teams).

## Notification channels

Notification channels deliver alerts after a route has matched an incoming alert.

| Channel type    | Purpose                                                                        | Documentation                                 |
|-----------------|--------------------------------------------------------------------------------|-----------------------------------------------|
| Mattermost      | Chat notifications, optional ACK/Resolve/Shelve buttons, message updates              | [Mattermost channel](mattermost.md)           |
| Telegram        | Telegram Bot API notifications, optional inline actions                        | [Telegram channel](telegram.md)               |
| MAX             | Bot notifications, message updates and verified ChatOps actions                | [MAX ChatOps](max.md)                         |
| Email           | Sends email to assignee, fallback or fixed recipient                               | [Email channel](email.md)                     |
| Slack           | Incoming webhook or Bot API notifications with ACK/Resolve/Shelve actions and updates   | [Slack channel](slack.md)                      |
| Feishu / Lark   | Custom bot webhook notifications with optional signature verification                   | [Feishu / Lark channel](lark.md)               |
| Discord         | Sends notifications to a Discord webhook                                       | [Webhook-based channels](webhook-channels.md) |
| Microsoft Teams | Sends notifications to a Teams webhook                                         | [Webhook-based channels](webhook-channels.md) |
| Webhook         | Sends notification payloads to a custom HTTP endpoint                          | [Webhook-based channels](webhook-channels.md) |

Set up [voice calls](voice-call.md) as personal notification rules, not as route channels.

Read the common channel behavior first: [Notification channels](channels.md).

## Common setup order

```text
1. Create a group
2. Create users and fill contact fields, such as email, phone, Telegram ID
3. Optional: configure browser push and ask users to enable it in Profile
4. Create a team
5. Create a rotation and assign on-call users
6. Create notification channels
7. Create a route and attach channels
8. Configure sender authentication for the chosen integration
9. Configure Alertmanager, Zabbix, or webhook sender
10. Send a test alert
11. Verify notification delivery and ACK/Resolve/Shelve flow
```

## Troubleshooting direction

When an alert does not notify a user through a channel, check the chain in order:

```text
Incoming payload -> route match -> route channels -> channel severity filter -> notifier -> external provider
```

For browser push, check the profile-level chain instead:

```text
alert assignee -> assignee has active browser push subscription -> service worker/browser notification
```

If a test channel notification works but real alerts do not, the issue is usually route matching, route-channel binding, severity filtering, missing assignee contact data, or a silence rule.

If the browser push test works but the real alert push does not, check that the alert is assigned to the same user who enabled push in Profile.
