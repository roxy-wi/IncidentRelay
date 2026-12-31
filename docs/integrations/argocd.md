---
title: Argo CD
description: Track sync operations in Change Intelligence and application health in Alerts
---

# Argo CD Notifications

A sync creates a deployment in Change Intelligence. An optional second webhook opens and resolves application health alerts. A successful sync can therefore remain successful even if the application degrades later.

## Configure IncidentRelay

1. On upgrade run `python manage.py migrate`. Existing sources start with no Argo CD rules.
2. Enable **Accept Change Events** and **Background change processing** in **Administration → System settings**. Check that the worker is running.
3. Create a **Change integration** and select its owner Team. Use a separate source for each Argo CD instance. In **Permissions**, grant **Changed** on the target Services or their Team.
4. Open **Sources → Edit source → Argo CD syncs**. Match the Application's exact `metadata.namespace` and `metadata.name`. For example, map `argocd/payments` to environment `production` and Service Payments API. The destination namespace is independent.
5. Copy the webhook URL, download the Notifications YAML and save the source. Issue an integration credential on the **Tokens** tab and store it securely.

## Configure Argo CD

Replace the example URL in the downloaded template with the copied HTTPS URL reachable from the Notifications controller. Check the source ID in `/api/change-events/argocd/12`. Store the raw token without a Bearer prefix in the key `ir-change-token` of `argocd-notifications-secret` in the controller namespace. Keep credentials out of annotations and ConfigMaps.

Merge the template's `data` entries into the existing `argocd-notifications-cm`. Preserve existing configuration. For deployment tracking alone omit the three entries after the Optional health alerts comment. To include application links, set `argocdUrl` in the existing `context` block without a trailing slash.

Subscribe each Application in its manifest.

```yaml
metadata:
  annotations:
    notifications.argoproj.io/subscribe.ir-sync.incidentrelay: ""
```

Sync the Application and check the Service timeline. Running starts a deployment, Succeeded completes it successfully, and Failed or Error marks it failed. The template includes the terminal revision when `syncResult.revision` is available. It omits multi-source revision arrays.

## Enable application health alerts

1. Create a separate [Webhook route](generic-webhook.md). Select the same Service as the deployment, using orchestration rules on the `namespace` and `application` labels if needed. Enable automatic correlation for that Service to see related changes.
2. Set `ir-health-token` in the same Secret to the route token. Set the URL in `service.webhook.incidentrelay-health` to your own `https://ir.example.org/api/integrations/webhook` endpoint.
3. Add a second Application annotation, `notifications.argoproj.io/subscribe.ir-health.incidentrelay-health: ""`. Degraded opens an alert and Healthy resolves it by Application UID. In Alerts search for `alertname=ArgoCDDegraded AND application=payments`.

## Verify delivery

A source supports up to 100 mappings with up to 100 Services each. Use timestamp ordering. When editing a source via PATCH use the current integration revision. Omit `argocd_mappings` to preserve rules or send an empty list to clear them.

```json
{"argocd_mappings":[{"namespace":"argocd","application":"payments","environment":"production","service_ids":[10]}],"expected_revision":7}
```

A new phase returns HTTP 201 and an exact redelivery returns 200. The operation identity includes the source, Application namespace, name, UID and start time. Syncing the same revision again with a different start time creates a separate deployment.

- `200 ignored` means the namespace/name pair did not match a rule.
- `401` or `403` means the token, source or Service permissions need attention.
- `409` indicates changed content for a previously accepted phase.
- `422` indicates invalid input. Check timezone offsets and supply `finished_at` only for terminal phases.

See Argo CD [webhooks](https://argo-cd.readthedocs.io/en/stable/operator-manual/notifications/services/webhook/) and [triggers](https://argo-cd.readthedocs.io/en/stable/operator-manual/notifications/triggers/).
