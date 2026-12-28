---
title: Примеры голосовых провайдеров
description: Примеры пользовательских голосовых провайдеров для IncidentRelay.
---

# Примеры голосовых провайдеров IncidentRelay

Этот каталог содержит примеры пользовательских голосовых провайдеров.

## Файлы

```text
example_http.py        Full HTTP provider example with TTS, callbacks, DTMF and polling.
mango_template.py      Mango-like provider template. Adjust API details according to provider docs.
stub_callback_test.py  Minimal provider useful for callback tests.
```

## Установка примера провайдера

```bash
sudo mkdir -p /usr/local/lib/incidentrelay/voice_providers
sudo cp docs/examples/voice_providers/example_http.py \
  /usr/local/lib/incidentrelay/voice_providers/example_http.py
```

Пример настроек для тестовой установки:

```ini
[voice]
provider = example_http

[voice_provider]
api_url = https://voice.example.com/api
api_token = ${VOICE_API_TOKEN}
timeout = 10
```

Замените URL, задайте переменную окружения и перезапустите веб-приложение и планировщик. Для проверки создайте [личное правило](../../api/voice-call-openapi.md).
