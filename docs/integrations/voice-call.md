---
title: Voice calls
description: Set up personal voice notification rules, select recipients and respond using DTMF.
---

# Voice calls

A voice call is a **personal notification rule**, not a channel attached to a route. The number comes from the assigned user’s profile.

1. Have an administrator configure a [voice provider](../voice-providers/configuration.md). The built-in `stub` does not place real calls.
2. Save your profile `phone` number. Add a notification rule with method `voice_call`.
3. Choose events, priorities, severities and a delay. For a first test, select `notification`, use zero delay and assign a firing test alert to yourself.
4. Check delivery with the provider. Calls also support `reminder` and `escalation`. If the group is no longer `firing` at delivery time, no call is placed.

## In-call actions

With a provider that supports [DTMF callbacks](../voice-providers/callbacks.md), you can acknowledge or resolve an alert from the keypad. The recipient must still have responder access to the team.

[Example API rule](../api/voice-call-openapi.md).
