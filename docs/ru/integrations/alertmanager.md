---
title: Интеграция с Alertmanager
description: Настройка маршрута для Prometheus Alertmanager и обработка payload.
---

# Интеграция с Alertmanager

В обоих вариантах маршрутизации Alertmanager отправляет алерты на один и тот же адрес.

```text
POST /api/integrations/alertmanager
```

Для одного маршрута IncidentRelay используйте **токен приёма маршрута**. Чтобы направлять алерты [нескольким командам через один receiver](#alertmanager-pat), используйте **персональный API-токен (PAT)**. Оба токена передаются в одном и том же HTTP-заголовке.

```text
Authorization: Bearer <token>
```

## Настройка маршрута

Создайте маршрут с источником `alertmanager` и привяжите хотя бы один канал уведомлений. Если маршрут один, сохраните его токен приёма в файле, указанном в параметре `credentials_file` ниже.

## Пример конфигурации Alertmanager

Минимальный receiver в `alertmanager.yml` может отправлять в IncidentRelay как firing, так и resolved уведомления:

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

В файле, указанном в `credentials_file`, храните только значение токена. Префикс `Bearer ` добавляет Alertmanager. Используйте подключаемый файл с секретом, чтобы токен не попал в репозиторий.

Для небольшой тестовой инсталляции токен можно указать непосредственно в конфигурации:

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

`send_resolved: true` важен: без resolved-уведомлений IncidentRelay не сможет автоматически закрывать соответствующий алерт после восстановления в Alertmanager.

Если в IncidentRelay должна уходить только часть дерева маршрутизации Alertmanager, направьте в receiver только нужную ветку вместо использования его как receiver по умолчанию:

```yaml
route:
  receiver: default-receiver
  routes:
    - receiver: incidentrelay
      matchers:
        - team="infra"
        - environment="production"
```

После изменения конфигурации проверьте её перед reload Alertmanager:

```bash
amtool check-config /etc/alertmanager/alertmanager.yml
```

<a id="alertmanager-pat"></a>

## Один receiver для нескольких команд

Допустим, обычно алерты получает Infra, а за сервис API отвечает Web. В Alertmanager можно оставить один receiver и один URL вебхука. В IncidentRelay каждой команде нужен свой маршрут. Токен маршрута Infra разрешает приём только на этот маршрут, поэтому попытка выбрать Web через `set_team` вернёт `403 Alert intake access denied`.

1. В одной группе IncidentRelay включите для каждой команды маршрут с источником `alertmanager`. Проверьте, что условия маршрута Web подходят под входящие метки. При выборе Web значение `labels.team` сохраняется.
2. Создайте отдельную учётную запись. Назначьте ей роль **Наблюдатель группы** в общей группе и **Участник реагирования** в командах Infra и Web. PAT использует текущие права владельца. Чтобы ограничить доступ этими двумя командами, не давайте учётной записи более широких прав.
3. Войдите под этой учётной записью. Откройте [Профиль → API-токены → Создать токен](../usage/profile-and-tokens.md), выберите группу и укажите только право `alerts:write`. В файле, указанном в `credentials_file`, замените токен маршрута на PAT. Оставьте прежний URL вебхука и тип авторизации Bearer.
4. В каждом алерте передавайте slug исходной команды в `labels.team`. Если метки `team` нет, можно использовать `labels.oncall_team`. По этому значению IncidentRelay определяет, для какой группы запустить глобальные правила. Одного ограничения PAT по группе для этого недостаточно.
5. В разделе [Event Orchestration](../usage/event-orchestration.md) создайте глобальное правило для этой группы. Выберите совпадение **всех** условий из таблицы и добавьте оба действия. Опубликуйте оркестрацию и включите её в режиме `active` с режимом совместимости `hybrid`.

| Настройка правила | Значение |
| --- | --- |
| Условие | `event.source` равно `alertmanager` |
| Условие | `labels.app` равно `api` |
| Действие | `set_team` → Web |
| Действие | `set_service` → API |

Для этого элемента массива `alerts` IncidentRelay найдёт группу по метке `team` и направит алерт в Web по метке `app`.

```json
{
  "status": "firing",
  "fingerprint": "api-latency-1",
  "labels": {"alertname": "HighLatency", "team": "infra", "app": "api"}
}
```

В разделе **Алерты** проверьте, что у алерта указаны команда Web и сервис API. При восстановлении передавайте тот же `fingerprint` и те же метки маршрутизации со статусом `resolved`. Если получаете `Alert did not match any active route`, проверьте маршрут целевой команды, его источник и условия сопоставления.

## Назначение сервиса

После того как маршрут сопоставит входящий алерт, IncidentRelay может привязать алерт к сервису.

Есть два способа:

1. Выбрать сервис по умолчанию на маршруте.
2. Настроить правила сопоставления сервисов.

Используйте сервис по умолчанию, когда все алерты через маршрут относятся к одной системе. Используйте правила сопоставления сервисов, когда один маршрут получает алерты для нескольких систем.

Пример правила сопоставления сервиса для RabbitMQ:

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

Это может привязать совпадающие алерты к сервису `RabbitMQ Cloud`.

## Пример payload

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

`generatorURL` — это стандартная для Alertmanager ссылка на источник, ведущая к выражению, которое сгенерировало алерт. IncidentRelay использует её как `event_link`, если более конкретная ссылка не указана в аннотациях.

IncidentRelay также поддерживает следующие псевдонимы аннотаций для ссылки на исходное событие:

```text
event_link
event_url
alert_url
source_url
dashboard_url
panel_url
runbook_url
```

Первое непустое значение сохраняется в `labels.event_link` и предоставляется как `alert.event_link` в ответе API алертов.

## Совместимость с Grafana Alerting

Вебхуки алертов, управляемых Grafana, могут включать такие поля, как `dashboardURL`, `panelURL` и `silenceURL`.

`dashboardURL` и `panelURL` можно использовать как ссылки на исходное событие. `silenceURL` не используется как `event_link`, потому что она указывает на действие заглушки (silence), а не на исходное событие или дашборд. При наличии она должна сохраняться отдельно как `labels.silence_url`.

## Нормализованные поля

| Поле IncidentRelay | Источник |
|---|---|
| `source` | `alertmanager` |
| `team_slug` | При использовании PAT берётся из `labels.team` или `labels.oncall_team` каждого алерта. Токен маршрута задаёт slug своей команды. |
| `external_id` | `fingerprint` или `labels.alertname` |
| `title` | `annotations.summary`, затем `labels.alertname` |
| `message` | `annotations.description` или `annotations.message` |
| `severity` | `labels.severity` |
| `labels` | метки элемента алерта плюс вспомогательные метки, такие как `event_link`, `generator_url` и `alertmanager_url` |
| `event_link` | `annotations.event_link`, `annotations.event_url`, `annotations.alert_url`, `annotations.source_url`, `annotations.dashboard_url`, `annotations.panel_url`, `annotations.runbook_url`, `generatorURL`, `dashboardURL` или `panelURL` |
| `status` | статус элемента или верхнеуровневый статус, по умолчанию `firing` |

## События разрешения

Используйте тот же fingerprint и данные группировки для событий разрешения (resolved).

Это позволяет IncidentRelay обновлять существующий алерт вместо создания нового.
