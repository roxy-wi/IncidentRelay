---
title: Настройка голосового провайдера
description: Настройка голосового провайдера IncidentRelay
---

# Настройка голосового провайдера

## Основная конфигурация IncidentRelay

IncidentRelay читает настройки голосового провайдера из основного файла конфигурации.

Пример:

```ini
[voice]
provider = stub
; Для реальных звонков замените stub именем установленного модуля
callback_secret =
text_template = IncidentRelay alert {alert_id}. {title}. Severity {severity}. {message}. Press 1 to acknowledge. Press 2 to resolve.
dtmf_actions = {"1": "acknowledge", "2": "resolve"}

[voice_provider]
api_url = https://voice.example.com/api
api_token = ${VOICE_API_TOKEN}
timeout = 10
```

## Настройки

### provider

Укажите имя провайдера без `.py`. `stub` не совершает реальных звонков. Установите собственный модуль в `/usr/local/lib/incidentrelay/voice_providers` на всех узлах, обрабатывающих звонки и колбэки.

### callback_secret

Задайте отдельный случайный секрет, иначе используется секрет приложения. Провайдер должен передавать `request.callback_secret` в [заголовке запроса](callbacks.md), не в URL.

## Имена файлов провайдеров

Имена файлов провайдеров должны содержать только буквы, цифры и подчёркивание.

Допустимые примеры:

```text
mango.py
zadarma.py
internal_pbx.py
voice_gateway_1.py
```

Недопустимые примеры:

```text
mango-provider.py
my.provider.py
provider backup.py
```

Например, для файла `mango.py` укажите `provider = mango` в секции `[voice]`. Параметры из `[voice_provider]` передаются провайдеру как словарь. Значение вида `${VOICE_API_TOKEN}` читается из окружения процесса.

## Текст и клавиши

Задайте `text_template` и `dtmf_actions` в `[voice]`. Доступны подстановки `{alert_id}`, `{title}`, `{message}`, `{severity}`, `{team}` и `{assignee}`. Провайдер получает подсказки в `request.action_hints`. Для нестандартной раскладки возвращайте явное действие из `parse_callback()`; если пришла только цифра, 1 подтверждает алерт, 2 закрывает его.

В [личном правиле](../api/voice-call-openapi.md) задаются события, важность и задержка. Провайдер и секрет общие для всей установки.

## Проверка конфигурации

Провайдер может определить `validate_config()`.

Этот метод вызывается перед использованием провайдера.

```python
class Provider(BaseVoiceProvider):
    name = "mango"

    @classmethod
    def validate_config(cls, config):
        """Validate required provider settings."""

        required_fields = ["api_url", "api_token"]

        missing = [
            field
            for field in required_fields
            if not config.get(field)
        ]

        if missing:
            raise RuntimeError(
                f"mango provider config requires: {', '.join(missing)}"
            )
```

Используйте этот метод для ранней проверки обязательных полей.

Указывайте в ошибке имена недостающих параметров, но не значения секретов.
