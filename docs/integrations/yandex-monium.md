---
title: Yandex Monium
description: Receive Monium alert and recovery notifications through Yandex Cloud Functions.
---

# Yandex Monium

Monium invokes a Python function when an alert changes state. The function forwards the notification to an IncidentRelay Yandex Monium route. It uses only the Python standard library.

## Connect a project

1. In IncidentRelay, create a route for the Monium project. Choose **Yandex Monium**, assign the receiving team and copy the route intake token. Use a separate route per project so alerts with the same ID in different projects stay independent.
2. In Yandex Cloud Functions, create a Python 3 function. Copy `examples/yandex_monium/index.py` from the IncidentRelay release into the function as `index.py`, set the entry point to `index.handler` and set the execution timeout to 30 seconds. [Function source](https://github.com/roxy-wi/IncidentRelay/blob/v2.7.0/examples/yandex_monium/index.py)
3. Set `INCIDENTRELAY_WEBHOOK_URL` to the full HTTPS endpoint reachable from the function, for example `https://relay.example.com/api/integrations/yandex-monium`. Store the route token in Lockbox and expose its value to the function version as `INCIDENTRELAY_ROUTE_TOKEN`. Grant the function's service account `lockbox.payloadViewer` on that secret. [Providing Lockbox secrets to a function](https://yandex.cloud/en/docs/functions/operations/function/lockbox-secret-transmit)
4. Enable asynchronous invocation for the function version. Set a retry count and select a service account with permission to invoke the function. An HTTP rejection or a connection timeout fails the invocation so the configured retries can run. [Asynchronous invocation settings](https://yandex.cloud/en/docs/functions/operations/function/function-invoke-async)
5. In Monium, open **Alerts and SLO → Notification methods** and create a **Cloud Function** channel. Select the function and a service account with the `functions.functionInvoker` and `functions.viewer` roles. Attach the channel to the alert and include **OK** among the states it sends. [Monium notification channel settings](https://yandex.cloud/en/docs/monium/operations/alert/create-channel-function)

Leave route grouping empty (`[]`) to give each sub-alert its own group. The function generates the deduplication key automatically. Existing Webhook routes still accept events at `/api/integrations/webhook`. When switching, let open alerts on the old route recover before changing the URL and token.

## Alert lifecycle

| Delivered Monium state | IncidentRelay state | Severity |
|---|---|---|
| Alarm | Firing | Critical |
| Warning | Firing | Warning |
| No data | Firing | Warning |
| Error | Firing | Critical |
| OK | Resolved | Info |

Within the route, the function identifies an alert by `alertId` and its full set of sub-alert labels. A repeat updates the open alert. An OK for one host resolves only that host's alert. The Monium labels are available for service matching, and the function uses the `description` or `summary` annotation as the message. IncidentRelay processes events in arrival order. A delayed Alarm delivered after OK can start a new occurrence.

## Verify delivery

On the function's **Testing** tab, invoke the handler twice with this event.

```json
{
  "alertId": "monium-integration-test",
  "alertName": "Database latency",
  "alertStatus": "ALARM",
  "labels": {"host": "db1"},
  "annotations": {"description": "Latency exceeded the threshold"}
}
```

In IncidentRelay, check that the route has one open alert for `db1`. Change only `alertStatus` to `OK` and invoke the function again. The same alert should be resolved. To verify the channel binding as well, trigger and clear a test alert in Monium.
