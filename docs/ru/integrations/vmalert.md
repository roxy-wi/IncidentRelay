---
title: VictoriaMetrics vmalert
description: Прямой приём алертов от vmalert без промежуточного Alertmanager
---

# VictoriaMetrics vmalert

Этот маршрут принимает уведомления непосредственно от vmalert. Если уведомления пересылает Alertmanager через `webhook_configs`, используйте [маршрут Alertmanager](alertmanager.md). При одновременной отправке через оба источника получатся независимые алерты.

## Настройка

1. Создайте маршрут в **Маршрутах**. Выберите команду, источник **VictoriaMetrics (vmalert)** и каналы уведомлений. При необходимости назначьте сервис.
2. Сохраните маршрут и скопируйте токен в файл `/etc/vmalert/incidentrelay.token` на стороне vmalert. В файле должен быть только токен, без префикса Bearer. Ограничьте доступ к файлу.
3. Добавьте к параметрам запуска vmalert две строки из карточки маршрута. Замените адрес примера своим адресом IncidentRelay.

```text
-notifier.url=https://ir.example.org/api/integrations/vmalert
-notifier.bearerTokenFile=/etc/vmalert/incidentrelay.token
```

vmalert сам добавляет `/api/v2/alerts`. В параметре `-notifier.url` этот суффикс не нужен. При нескольких получателях соблюдайте порядок параметров авторизации для каждого URL. Маршрут и команда определяются токеном маршрута.

## Проверка

Для проверки можно временно добавить правило в один из файлов `-rule` на тестовом экземпляре vmalert.

```yaml
groups:
  - name: ir-test
    interval: 15s
    rules:
      - alert: VMAlertTest
        expr: vector(1) > 0
        labels:
          severity: warning
          environment: test
        annotations:
          summary: Проверка доставки vmalert
```

В Alerts выберите **Labels** и найдите `alertname=VMAlertTest AND environment=test`. Замените выражение на `vector(0) > 0` и перезагрузите правила. После получения уведомления о восстановлении этот же алерт закроется.

## Формат и поведение

На `POST /api/integrations/vmalert/api/v2/alerts` отправляется массив из 1–1000 объектов. Минимальный пример для симулятора оркестрации с источником `vmalert` приведён ниже.

```json
[{"labels":{"alertname":"HighCPU","instance":"api:9100","severity":"critical"},"annotations":{"summary":"CPU > 90%"}}]
```

- Метка `alertname` обязательна. Метки и аннотации имеют строковые значения. Если один элемент некорректен, весь пакет отклоняется до обработки.
- Повторные уведомления с тем же набором исходных меток в том же маршруте обновляют активный алерт. Порядок меток, аннотации, временные отметки и `generatorURL` не меняют его идентичность.
- `startsAt` и `endsAt` передаются в RFC 3339 с часовым поясом. Отсутствующий или будущий `endsAt` означает активное состояние. Прошедший `endsAt` означает восстановление. Статус определяется при получении сообщения. Если vmalert перестал отправлять уведомления, отдельного таймера автоматического закрытия нет.
- `annotations.summary` задаёт заголовок, `description` или `message` — текст. Сохраняются `severity`, ссылка на источник и метки для фильтрации и оркестрации.

См. [параметры vmalert](https://docs.victoriametrics.com/victoriametrics/vmalert/).
