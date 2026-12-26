---
title: Voice Provider Troubleshooting
description: Common custom voice provider problems
---

# Voice Provider Troubleshooting

## Provider not found

Error example:

```text
voice provider not found: mango
```

Check:

```text
- File exists: /usr/local/lib/incidentrelay/voice_providers/mango.py
- [voice] provider = mango
- File name contains only letters, numbers and underscore
- IncidentRelay was restarted after adding the file
```

## Provider class is missing

Error example:

```text
voice provider mango must define Provider(BaseVoiceProvider)
```

Check that your module contains:

```python
class Provider(BaseVoiceProvider):
    ...
```

The class name must be exactly:

```text
Provider
```

## Config field is missing

Error example:

```text
mango config requires: api_url, api_token
```

Verify required fields in `[voice_provider]` and make sure referenced environment variables are available to both the web application and scheduler. Do not log tokens.

## Calls are not sent

Check the assignee’s phone number and [personal rule](../integrations/voice-call.md). Match its event, priority and severity filters. Verify the scheduler is running, the delay has elapsed, the group is still firing and the selected provider is not `stub`.

## Callback rejected or DTMF ignored

Check that the provider posts to the original `request.callback_url` with its delivery ID and sends the secret in a [header](callbacks.md). Verify `public_base_url`, provider settings and `[voice]` on all nodes. Check the output of `parse_callback()` and the recipient’s responder permissions. Do not substitute the provider call ID for the delivery ID.


## Provider request hangs

Check:

```text
- All HTTP requests have timeouts.
- Provider API endpoint is reachable from IncidentRelay.
- DNS resolution works.
- Firewall allows outbound provider traffic.
```

Good:

```python
requests.post(url, json=payload, timeout=10)
```

Bad:

```python
requests.post(url, json=payload)
```

## Testing checklist

Before enabling a provider in production:

```text
1. Set the phone number on a test profile.
2. Create a personal voice_call rule.
3. Restrict it to one severity.
4. Assign a matching firing test alert to this user.
5. Check IncidentRelay logs.
6. Check provider-side logs or dashboard.
7. Confirm that call_id is returned.
8. Confirm that call status callbacks are received.
9. Confirm that DTMF callback with digit 1 acknowledges the alert.
10. Confirm that DTMF callback with digit 2 resolves the alert.
11. Confirm that provider errors are visible in IncidentRelay logs.
12. Confirm that secrets and full phone numbers are not logged.
13. Configure personal rules for production alerts.
```
