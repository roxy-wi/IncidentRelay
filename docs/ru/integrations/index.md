---
title: Интеграции
description: Источники входящих алертов и исходящие каналы уведомлений
---

# Интеграции

Для отслеживания деплоев используйте [Argo CD Notifications](argocd.md) или [GitLab](gitlab-changes.md).
Эта интеграция записывает изменения и связанные сервисы, не создавая входящие алерты.

В IncidentRelay есть два разных уровня интеграций. При настройке или устранении неполадок держите их отдельно.

```text
Monitoring system -> Incoming integration -> Route -> Notification channels -> User action
```

Браузерные push-уведомления на уровне профиля отделены от каналов уведомлений. Пользователи включают браузерные/PWA push-уведомления в разделе «Профиль», и алерты доставляются на активные устройства с браузерными push-уведомлениями назначенного пользователя. Подробнее: [Браузерные push-уведомления](../usage/browser-push.md).

## Входящие интеграции алертов

Поле `source` маршрута определяет формат входящего алерта. Способ аутентификации зависит от источника.

| Источник            | Эндпоинт                                   | Документация                                              |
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
| Универсальный вебхук / PagerDuty Events API v2 / Slack Incoming Webhooks | `POST /api/integrations/webhook` | [Универсальный вебхук](generic-webhook.md) |

Для одного маршрута обычно нужен его токен приёма. AWS SNS, Cloud.ru SMN и Sentry вместо него проверяют подпись сообщения. В их URL замените `{route_id}` числовым ID маршрута. Для нескольких команд за одним получателем Alertmanager используйте [персональный токен с ограниченными правами](alertmanager.md#alertmanager-pat).

## Каналы уведомлений

Каналы уведомлений доставляют алерты после того, как маршрут сопоставил входящий алерт.

| Тип канала      | Назначение                                                                     | Документация                                  |
|-----------------|--------------------------------------------------------------------------------|-----------------------------------------------|
| Mattermost      | Уведомления в чате, опциональные кнопки ACK/Resolve/Shelve, обновления сообщений       | [Канал Mattermost](mattermost.md)             |
| Telegram        | Уведомления через Telegram Bot API, опциональные inline-действия                | [Канал Telegram](telegram.md)                 |
| MAX             | Уведомления, обновление сообщений и ChatOps с подтверждённой привязкой аккаунта | [MAX ChatOps](max.md)                         |
| Email           | Отправляет на email пользователя, резервный или фиксированный адрес                 | [Канал Email](email.md)                       |
| Slack           | Уведомления через входящий webhook или Bot API с действиями ACK/Resolve/Shelve и обновлениями | [Канал Slack](slack.md)                      |
| Feishu / Lark | Текстовые уведомления через вебхук бота с опциональной подписью | [Feishu / Lark](lark.md) |
| Discord         | Отправляет уведомления в вебхук Discord                                         | [Каналы на основе вебхуков](webhook-channels.md) |
| Microsoft Teams | Отправляет уведомления в вебхук Teams                                           | [Каналы на основе вебхуков](webhook-channels.md) |
| Webhook         | Отправляет payload уведомления на пользовательский HTTP-эндпоинт                | [Каналы на основе вебхуков](webhook-channels.md) |

[Голосовые вызовы](voice-call.md) настраиваются в профиле пользователя, а не в списке каналов маршрута.

Сначала прочитайте про общее поведение каналов: [Каналы уведомлений](channels.md).

## Обычный порядок настройки

```text
1. Создайте группу.
2. Создайте пользователей и заполните контактные данные.
3. При необходимости настройте push и попросите пользователей включить его в профиле.
4. Создайте команду.
5. Создайте ротацию и назначьте дежурных.
6. Настройте каналы уведомлений.
7. Создайте маршрут и привяжите каналы.
8. Выберите способ аутентификации для нужной интеграции.
9. Настройте отправителя (например, Alertmanager или Zabbix).
10. Отправьте тестовый алерт.
11. Проверьте доставку и доступные действия: ACK, Resolve, Shelve.
```

## Диагностика доставки

Когда алерт не уведомляет пользователя через канал, проверьте цепочку по порядку:

```text
Данные события → совпадение маршрута → каналы маршрута → фильтр важности → отправка → внешний провайдер
```

Для браузерных push-уведомлений проверяйте вместо этого цепочку на уровне профиля:

```text
Исполнитель алерта → активная подписка на push → сервис-воркер и разрешения браузера
```

Если тестовое уведомление в канал работает, а реальные алерты — нет, проблема обычно в сопоставлении маршрута, привязке канала к маршруту, фильтрации по severity, отсутствии контактных данных ответственного или в правиле заглушки (silence).

Если тест браузерного push-уведомления работает, а push реального алерта — нет, проверьте, что алерт назначен тому же пользователю, который включил push в разделе «Профиль».
