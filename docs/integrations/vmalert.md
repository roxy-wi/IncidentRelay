---
title: VictoriaMetrics vmalert
description: Route alerts from vmalert directly into IncidentRelay
---

# VictoriaMetrics vmalert

Choose this source when vmalert sends notifications directly. If Alertmanager forwards alerts using `webhook_configs`, use the [Alertmanager route](alertmanager.md). Sending through both paths produces independent alerts.

## Configuration

1. In **Routes**, create a route for your team. Select **VictoriaMetrics (vmalert)** and choose channels and an optional service.
2. Save the route. Store only its token, without a Bearer prefix, in `/etc/vmalert/incidentrelay.token` on the vmalert host. Restrict access to this file.
3. Add the two flags shown in the route dialog to your vmalert startup arguments. Replace the example host with your IncidentRelay address.

```text
-notifier.url=https://ir.example.org/api/integrations/vmalert
-notifier.bearerTokenFile=/etc/vmalert/incidentrelay.token
```

vmalert appends `/api/v2/alerts` automatically. Omit this suffix from the notifier URL. When using multiple notifiers, align authentication flags with each URL in order. The route token selects the route and team.

## Verification

Add a temporary rule to a test vmalert rules file.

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
          summary: vmalert delivery test
```

In Alerts, select **Labels** and search for `alertname=VMAlertTest AND environment=test`. Change the expression to `vector(0) > 0` and reload the rules. Check that the recovery notification resolves the same alert.

## Payload and lifecycle

`POST /api/integrations/vmalert/api/v2/alerts` accepts a JSON array containing 1–1000 items. You can also paste this example into the orchestration simulator with source `vmalert`.

```json
[{"labels":{"alertname":"HighCPU","instance":"api:9100","severity":"critical"},"annotations":{"summary":"CPU > 90%"}}]
```

- Each alert needs a nonempty `alertname` label. Labels and annotations have string values. Invalid items fail validation before any item is processed.
- Repeated notifications with the same original labels on the same route update one active alert. Label ordering, annotations, timestamps and `generatorURL` do not affect identity.
- Use RFC 3339 timestamps with timezone for `startsAt` and `endsAt`. An absent or future `endsAt` means firing. An elapsed `endsAt` means resolved. Status is evaluated at receipt. If the sender stops, there is no separate expiry timer.
- The title uses `annotations.summary` or `alertname`. The message uses `description` or `message`. Severity, source links and labels are available for filtering and orchestration.

See [vmalert configuration](https://docs.victoriametrics.com/victoriametrics/vmalert/).
