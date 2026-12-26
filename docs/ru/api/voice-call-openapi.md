---
title: Voice Call OpenAPI Notes
description: Заметки OpenAPI по эндпоинтам голосовых вызовов IncidentRelay.
---

# Заметки по Voice Call OpenAPI

Создавайте звонки через API личных правил, а не через `/api/channels`. Для входа используйте учётную запись получателя. Пример звонка для критического алерта через минуту:

```http
POST /api/profile/notification-rules
Content-Type: application/json

{
  "method": "voice_call",
  "severities": ["critical"],
  "event_types": ["notification"],
  "delay_seconds": 60,
  "enabled": true
}
```

Проверьте правило через `GET /api/profile/notification-rules`. Для звонка нужен номер в профиле. [Голосовой провайдер](../voice-providers/configuration.md) настраивается для всей установки.
