---
title: Voice Call OpenAPI Notes
description: OpenAPI notes for IncidentRelay voice call endpoints.
---

# Voice Call OpenAPI Notes

Use the personal notification rules API, not `/api/channels`. Authenticate as the intended recipient. Example: call one minute after a critical alert:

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

Verify the rule with `GET /api/profile/notification-rules`. Calls require a profile phone number. The [voice provider](../voice-providers/configuration.md) is configured for the whole installation.
