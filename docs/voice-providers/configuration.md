---
title: Voice Provider Configuration
description: IncidentRelay voice provider configuration
---

# Voice Provider Configuration

## Main IncidentRelay configuration

IncidentRelay reads voice provider settings from the main config file.

Example:

```ini
[voice]
provider = stub
; Replace stub with an installed module for real calls
callback_secret =
text_template = IncidentRelay alert {alert_id}. {title}. Severity {severity}. {message}. Press 1 to acknowledge. Press 2 to resolve.
dtmf_actions = {"1": "acknowledge", "2": "resolve"}

[voice_provider]
api_url = https://voice.example.com/api
api_token = ${VOICE_API_TOKEN}
timeout = 10
```

## Settings

### provider

Specify the provider name without `.py`. `stub` does not place real calls. Install custom modules under `/usr/local/lib/incidentrelay/voice_providers` wherever calls and callbacks are processed.

### callback_secret

Set a dedicated random secret; otherwise the application secret is used. Send `request.callback_secret` in a [request header](callbacks.md), never in the URL.

## Provider file names

Provider file names must contain only letters, numbers and underscore.

Valid examples:

```text
mango.py
zadarma.py
internal_pbx.py
voice_gateway_1.py
```

Invalid examples:

```text
mango-provider.py
my.provider.py
provider backup.py
```

For example, select `mango.py` with `provider = mango` in `[voice]`. The provider receives the options from `[voice_provider]` as a dictionary. Values like `${VOICE_API_TOKEN}` are resolved from the process environment.

## Speech and keypad

Set `text_template` and `dtmf_actions` in `[voice]`. Template fields include `{alert_id}`, `{title}`, `{message}`, `{severity}`, `{team}` and `{assignee}`. The provider receives hints in `request.action_hints`. For a custom keypad layout, return an explicit action from `parse_callback()`; if only a digit is supplied, 1 acknowledges and 2 resolves.

Set event, severity and delay filters on a [personal rule](../api/voice-call-openapi.md). Provider settings and the callback secret are installation-wide.

## Config validation

A provider may define `validate_config()`.

This method is called before the provider is used.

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

Use this method to check required fields early.

Report missing option names, never secret values.
