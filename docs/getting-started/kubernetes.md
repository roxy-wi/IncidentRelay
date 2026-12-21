---
title: Kubernetes Installation
description: Deploy IncidentRelay to Kubernetes with the bundled Helm chart
---

# Kubernetes Installation

The IncidentRelay Helm chart is published as an OCI artifact in GHCR and is also kept in this repository at `helm/incidentrelay`. It deploys the web application and the background workers, renders the application config into a Secret, and wires the `/healthz` and `/readyz` probes to Kubernetes.

## Requirements

```text
Kubernetes 1.23+
Helm 3.8+ or Helm 4
a StorageClass, if you keep the default SQLite setup
```

## What the chart deploys

```text
Job         <release>-migrate-<revision>  database schema migrations
Deployment  <release>-web        Gunicorn + Flask application
Deployment  <release>-scheduler  reminders, escalations, periodic jobs
Deployment  <release>-telegram   Telegram callback worker (optional)
Deployment  <release>-slack      Slack Socket Mode worker (optional)
Service     <release>            ClusterIP on port 8080
Secret      <release>-config     rendered incidentrelay.conf
PersistentVolumeClaim <release>-data   /var/lib/incidentrelay
ServiceAccount, and an Ingress when enabled
```

Each component runs the same image and is selected by `INCIDENTRELAY_SERVICE`, exactly as in the Docker Compose setup.

## Quick start

```bash
helm install incidentrelay \
  oci://ghcr.io/roxy-wi/incidentrelay-charts/incidentrelay \
  --version 2.7.0 \
  --set-string config.main.secret_key="$(openssl rand -hex 32)"
```

OCI support is enabled by default in Helm 3.8 and later. No `helm repo add` step is required. The chart pulls `ghcr.io/roxy-wi/incidentrelay` and defaults the image tag to the chart `appVersion`. To pin an explicit image:

```bash
helm upgrade --install incidentrelay \
  oci://ghcr.io/roxy-wi/incidentrelay-charts/incidentrelay \
  --version 2.7.0 \
  --set image.repository=ghcr.io/roxy-wi/incidentrelay \
  --set image.tag=2.7.0 \
  --set-string config.main.secret_key="$(openssl rand -hex 32)"
```

### Install from a source checkout

For chart development or testing unreleased changes, install the bundled chart directly:

```bash
helm upgrade --install incidentrelay ./helm/incidentrelay \
  --set-string config.main.secret_key="$(openssl rand -hex 32)"
```

Watch the rollout:

```bash
kubectl get pods -l app.kubernetes.io/instance=incidentrelay -w
```

## Non-root pod security (2.3.1 and later)

The chart runs all workloads, including the migration Job and init containers,
with secure defaults: `runAsNonRoot: true`, UID/GID `10001`, `fsGroup: 10001`
with `fsGroupChangePolicy: OnRootMismatch`, no privilege escalation or Linux
capabilities, and `RuntimeDefault` seccomp. These are set in
`podSecurityContext` and `securityContext` in `values.yaml` and can be
customized for your storage and security policies.

```yaml
podSecurityContext:
  runAsNonRoot: true
  runAsUser: 10001
  runAsGroup: 10001
  fsGroup: 10001
  fsGroupChangePolicy: OnRootMismatch
securityContext:
  allowPrivilegeEscalation: false
  capabilities:
    drop: [ALL]
  seccompProfile:
    type: RuntimeDefault
```

**Upgrade preflight:** take a backup of the SQLite PVC, then check that the
existing `/var/lib/incidentrelay` PVC (including SQLite, runtime config and
lock files) is writable by UID/GID `10001`. The chart does **not** run a root
permission-repair init container. Kubernetes `fsGroup` adjusts permissions for
many supported volumes; NFS with `root_squash`, some CSI drivers and existing
PVCs for which `OnRootMismatch` skips recursion may need a one-time
storage-side permission repair. If a PV cannot provide appropriate access,
fix it before upgrading, or choose a compatible non-root `runAsUser` /
`runAsGroup` / `fsGroup` in your Helm values. Do not use a root workload as a
permanent workaround.

`customCA` uses an `emptyDir` for the combined bundle, written by the same
non-root UID as the main container. External Secret/ConfigMap mounts and
`configFrom` files must remain readable by the configured UID. If an OpenShift
policy forces an arbitrary UID, provide writable volumes and a compatible
`fsGroup`; the entrypoint falls back to `HOME=/tmp` if the image home cannot be
written.

Verify after rollout:

```bash
kubectl exec deploy/incidentrelay-web -- id
kubectl exec deploy/incidentrelay-web -- test -w /var/lib/incidentrelay
kubectl get pods -l app.kubernetes.io/instance=incidentrelay
```

## Configuration

IncidentRelay reads every setting from a single INI file mounted at `/etc/incidentrelay/incidentrelay.conf`. The chart renders that file from the `config` map in `values.yaml`: top-level keys become INI sections, nested keys become options.

```yaml
config:
  main:
    secret_key: ""
  auth:
    api_auth_required: true
    rbac_enforced: true
    jwt_secret: ""
  server:
    host: 0.0.0.0
    port: 8080
    public_base_url: https://incidentrelay.example.com
```

becomes:

```ini
[main]
secret_key =

[auth]
api_auth_required = true
rbac_enforced = true
jwt_secret = <same shared secret when left empty in values.yaml>

[server]
host = 0.0.0.0
port = 8080
public_base_url = https://incidentrelay.example.com
```

Anything valid in `incidentrelay.conf` can be set this way. See [Configuration](configuration.md) for the available options.

Set `public_base_url` to the address users actually reach. It is used for generated links and callbacks.

For chart-rendered configuration, `config.main.secret_key` is required. IncidentRelay 2.0 uses it as the shared fallback for `main.secret_encryption_key`, `auth.jwt_secret`, `mattermost.action_secret`, and `voice.callback_secret` when those values are empty. This is intentional: every pod must use stable shared signing/encryption keys, especially when PostgreSQL is used and `/var/lib/incidentrelay` is not shared. You can override any of those values with a separate random secret.

### Bring your own Secret

The rendered file carries credentials, so the chart stores it in a Secret. To manage that Secret yourself instead, create one with the whole config under the key `incidentrelay.conf` and point the chart at it:

```bash
kubectl create secret generic incidentrelay-config \
  --from-file=incidentrelay.conf=./incidentrelay.conf
```

```yaml
existingConfigSecret: incidentrelay-config
```

When `existingConfigSecret` is set, the `config` map is ignored and the chart renders no Secret of its own.

!!! note
    The chart adds a `checksum/config` pod annotation so config changes restart the pods automatically. With `existingConfigSecret` the chart cannot see the content, so the annotation is omitted — restart the pods yourself after changing the Secret.

### Secrets from existing Secrets or files

To keep credentials out of `values.yaml`, take any option from a Secret, a ConfigMap or a file with `configFrom`. Keys are `<section>.<option>`, and each entry sets exactly one of `secretKeyRef`, `configMapKeyRef` or `file`:

```yaml
configFrom:
  main.secret_key:
    secretKeyRef:
      name: incidentrelay-secrets
      key: secret-key
  database.password:
    secretKeyRef:
      name: incidentrelay-db
      key: password
  smtp.password:
    file: /mnt/secrets-store/smtp-password
```

The chart passes them to every component as `INCIDENTRELAY__<SECTION>__<OPTION>` environment variables, which take precedence over `incidentrelay.conf` (see [Environment overrides](configuration.md#environment-overrides)). When `main.secret_key` comes from `configFrom`, it no longer has to be set in `config`, and the shared keys left empty (`main.secret_encryption_key`, `auth.jwt_secret`, `mattermost.action_secret`, `voice.callback_secret`) fall back to it, with `existingConfigSecret` too, so every pod uses the same keys. Don't set the same option in `configFrom` and in a component's `extraEnv` as well: a Deployment can't hold the same variable twice, so the chart refuses to render it.

`file` works with any volume mounted into the pods, for example the [Secrets Store CSI Driver](https://secrets-store-csi-driver.sigs.k8s.io/) with a `SecretProviderClass` for AWS Systems Manager Parameter Store, Secrets Manager or Vault:

```yaml
extraVolumes:
  - name: secrets-store
    csi:
      driver: secrets-store.csi.k8s.io
      readOnly: true
      volumeAttributes:
        secretProviderClass: incidentrelay
extraVolumeMounts:
  - name: secrets-store
    mountPath: /mnt/secrets-store
    readOnly: true
```

Use `serviceAccount.annotations` to give the pods access to the cloud provider, for example with IAM roles for service accounts on EKS.

!!! note
    Pods are not restarted when a referenced Secret or file changes. Restart them after rotating a value.

## Database

### SQLite (default)

SQLite works out of the box. All components mount one PersistentVolumeClaim for `/var/lib/incidentrelay`.

```yaml
persistence:
  enabled: true
  accessModes:
    - ReadWriteOnce
  size: 1Gi
  storageClass: ""
```

!!! warning
    SQLite is supported only with `persistence.enabled=true` and `web.replicaCount=1`. For chart-rendered SQLite configuration, the chart automatically adds required pod affinity to scheduler/Telegram/Slack workers so they run on the web pod's node and can mount the same ReadWriteOnce claim. SQLite over network-backed ReadWriteMany storage such as NFS is still unsafe. For anything multi-node or horizontally scaled, use PostgreSQL.

The PVC is created by the chart and therefore removed by `helm uninstall`. To keep the data, create the claim yourself and reference it:

```yaml
persistence:
  existingClaim: incidentrelay-data
```

### PostgreSQL

For production, point the chart at PostgreSQL and turn persistence off:

```yaml
config:
  database:
    type: postgresql
    host: postgres.example.svc
    port: 5432
    name: incidentrelay
    user: incidentrelay
    password: <database-password>

persistence:
  enabled: false
```

To keep the password out of `values.yaml`, set `database.password` with [`configFrom`](#secrets-from-existing-secrets-or-files) instead.

## Migrations and scaling the web component

The chart creates one Job per Helm revision for both SQLite and PostgreSQL.
It runs `python app/migrate.py migrate` using the same image, config Secret,
`configFrom` and data volume as web. Put settings shared by all
components in `config`, `existingConfigSecret` or `configFrom`. The database type
selects the backend even when an old SQLite volume is still mounted.
Schema migrations do not transfer data between databases.

Set `resources`, `podLabels`, `podAnnotations`, `nodeSelector`, `tolerations` and
`affinity` under `migrationJob`. On upgrade, copy any of these settings that the
Job needs from `web`. With a shared PVC and at least one web replica, the chart
also requires the Job to run on a web pod's node. Make sure its placement rules
and tolerations allow that node.

The Job inherits `web.extraEnv`. Each entry in `migrationJob.extraEnv` replaces
the entire entry with the same name or adds a new variable. Keep the Job and
services pointed at the same database. The wait containers use their own
service's settings.

```yaml
migrationJob:
  resources:
    requests:
      memory: 256Mi
  podLabels:
    workload: migration
  extraEnv:
    - name: PYTHONUNBUFFERED
      value: "1"
```

The `wait-for-migrations` init container in each web and worker pod checks the
migration history before the service starts. Only the Job applies migrations.
If it fails, inspect its logs and fix the cause before running another upgrade.
Use `--wait --wait-for-jobs --timeout 20m` on install and upgrade to make Helm
wait for the Job and the workloads. The Job has a 15-minute deadline.

```bash
kubectl logs -n <namespace> -l app.kubernetes.io/instance=<release>,app.kubernetes.io/component=migrate
```

Remove `web.runMigrations` from old values. The Job is enabled by default.
If a separate pipeline already applies migrations before deployment, disable
the Job and its startup checks with the following setting.

```yaml
migrationJob:
  enabled: false
```

For SQLite, keep `persistence.enabled: true`, one web replica and the default
`Recreate` strategy. With PostgreSQL you can increase `web.replicaCount` and set
`web.strategy.type: RollingUpdate`. Stop old writers before applying a schema
change incompatible with the running version.

## Health probes

The web deployment is wired to the unauthenticated probe endpoints:

```text
/healthz  liveness   200 as long as the process serves requests; does not touch the database
/readyz   readiness  200 only when the database is reachable and all migrations are applied
```

A startup probe allows up to five minutes for the first boot, which covers migrations on a fresh database.

## Metrics

The web component can serve Prometheus metrics at `/metrics` (see the [Metrics section](configuration.md#metrics-section)). Turn the endpoint on in the config and protect it with a token from a Secret:

```bash
kubectl create secret generic incidentrelay-metrics \
  --namespace incidentrelay \
  --from-literal=token="$(openssl rand -hex 32)"
```

```yaml
config:
  metrics:
    enabled: true
configFrom:
  metrics.auth_token:
    secretKeyRef:
      name: incidentrelay-metrics
      key: token
```

Turn metrics on in `config` or `configFrom` rather than only through `web.extraEnv`: the scheduler and the chat workers read the setting too, and the scheduler records its heartbeat only while metrics are enabled.

With the Prometheus Operator, the chart can also render a ServiceMonitor that scrapes the web Service. It sends the token from the Secret the web pod takes `metrics.auth_token` from, through a `secretKeyRef` in `configFrom` or in `web.extraEnv`:

```yaml
serviceMonitor:
  enabled: true
  interval: 30s
  labels:
    release: kube-prometheus-stack  # the labels your Prometheus selects ServiceMonitors by
```

When the chart can't tell which Secret holds the token, for example with `existingConfigSecret`, a token from a file or a plain value, point the ServiceMonitor at the Secret key that holds it:

```yaml
serviceMonitor:
  enabled: true
  bearerTokenSecret:
    name: incidentrelay-metrics
    key: token
```

Prometheus must also be allowed to discover ServiceMonitors in the namespace where IncidentRelay is installed: the labels above only match its `serviceMonitorSelector`, while its `serviceMonitorNamespaceSelector` decides which namespaces it looks in.

The chart refuses to render a ServiceMonitor it knows can't scrape: when metrics are disabled in `config.metrics.enabled` or in an `INCIDENTRELAY__METRICS__ENABLED` variable in `web.extraEnv`, when `metrics.auth_token` is set but the chart can't tell which Secret holds it, or when `bearerTokenSecret` points at a different Secret than the web pod uses. The check is best-effort: values from Secrets, ConfigMaps, files or `existingConfigSecret` aren't visible to the chart, so it can't guarantee a successful scrape.

Only the web pod serves `/metrics`, so counters recorded by the scheduler and the chat workers aren't scraped; the gauges computed from the database are. Every pod keeps its counter files in its own `emptyDir` at `/var/lib/incidentrelay/metrics`, so several web replicas don't share them.

## Access

By default the Service is `ClusterIP`. For a quick look:

```bash
kubectl port-forward svc/incidentrelay 8080:8080
```

```text
http://127.0.0.1:8080/login
```

For permanent access, enable the Ingress:

```yaml
ingress:
  enabled: true
  className: nginx
  annotations:
    cert-manager.io/cluster-issuer: letsencrypt
  hosts:
    - host: incidentrelay.example.com
      paths:
        - path: /
          pathType: Prefix
  tls:
    - hosts:
        - incidentrelay.example.com
      secretName: incidentrelay-tls
```

Keep `config.server.public_base_url` in sync with the Ingress host.

## Create the first admin user

```bash
kubectl exec -it deploy/incidentrelay-web -- \
  python manage.py create-admin \
    --username admin \
    --password 'change-me-123' \
    --email admin@example.com
```

Change the password before production use, then continue with [First Login and Setup](first-login.md).

## Workers

The scheduler evaluates rotations, reminders and escalations. It is required for reminders and escalations to work at all:

```yaml
scheduler:
  enabled: true
```

The Telegram worker processes callback buttons. It idles harmlessly without a configured bot:

```yaml
telegram:
  enabled: true
```

The Slack worker holds the Socket Mode WebSocket that carries interactive `Acknowledge`, `Resolve`, `Shelve 1h` and `Unshelve` buttons. Slack messages themselves are sent by the web component, so without this worker notifications still arrive — only their buttons do nothing:

```yaml
slack:
  enabled: true
```

It idles without a configured Slack channel, and picks up channel configuration from the database on its own, so no pod restart is needed after adding one. Socket Mode needs no public Request URL, which makes it the usual choice for clusters that are not exposed to the internet. See [Slack](../integrations/slack.md) for the Slack app setup.

Each component accepts the usual placement and sizing knobs:

```yaml
scheduler:
  resources:
    requests:
      cpu: 100m
      memory: 256Mi
  nodeSelector: {}
  tolerations: []
  affinity: {}
  extraEnv: []
```

## Logs

The application writes JSON logs to files under `/var/log/incidentrelay`, not to standard output, so `kubectl logs` shows only the entrypoint banner. Read the files directly:

```bash
kubectl exec deploy/incidentrelay-web -- tail -f /var/log/incidentrelay/incidentrelay.log
kubectl exec deploy/incidentrelay-scheduler -- tail -f /var/log/incidentrelay/incidentrelay-scheduler.log
```

The log volume is an `emptyDir`, so these files do not survive a pod restart. See [Logging](../administration/logging.md) for the file layout.

## Custom voice providers

Mount provider plugins into every component with the shared extra volumes:

```yaml
extraVolumes:
  - name: voice-providers
    configMap:
      name: incidentrelay-voice-providers

extraVolumeMounts:
  - name: voice-providers
    mountPath: /usr/local/lib/incidentrelay/voice_providers
    readOnly: true
```

## Upgrade and uninstall

### Encryption key verification in 2.5.1

The database now persists a salted verifier of the effective encryption key.
It survives pod recreation with PostgreSQL and `persistence.enabled: false`.
Every component verifies the key before starting. An empty
`main.secret_encryption_key` inherits the effective `main.secret_key`, including
`configFrom`, environment and `__FILE` overrides. Keep a stable shared key in
your Kubernetes Secret; an `emptyDir` cannot preserve a generated key.

For the first upgrade from a version without the database verifier:

1. Back up the database and original key material. Confirm all components use
   the same main encryption key. Preserve any separate SSO encryption key.
2. Stop old web, scheduler, Telegram and Slack pods and any other database
   writers. Disable automatic scaling/reconciliation that would restart them
   during bootstrap. Use a maintenance window for this first upgrade.
3. Run a one-off migration pod/Job using the new image and exactly the same
   configuration, Secret mounts, environment and database as the deployment.
   Run `python manage.py migrate`, then `python -m app.check_encryption_key`.
   The migration only creates an empty verification record. The check verifies
   the legacy runtime-file hash when present and authenticates all existing
   encrypted SSO/orchestration values before registering the key.
4. Start the new deployment only after the check succeeds. Multiple new pods
   can verify concurrently. Complete this bootstrap before scaling replicas.

A mismatch or unreadable ciphertext stops startup without overwriting the
verifier. Restore the original Secret and recreate affected pods. Do not delete
the verification row or rotate the Secret to work around an error. When the
old key is unavailable or data is damaged, investigate/recover from backup;
automatic re-encryption and key rotation are outside this feature.
After successful bootstrap, regular pod restarts need no initialization command.

### Upgrading from 1.2 to 2.1 or later

!!! warning
    IncidentRelay 2.1 blocks private/loopback/link-local/reserved outbound HTTP
    destinations unless they are explicitly allowed. Internal OIDC
    metadata/JWKS endpoints and outgoing webhook/API integrations that worked in
    1.2 can therefore stop working after the chart upgrade.

For chart-rendered configuration, add the required internal CIDRs/IPs before
the upgrade:

```yaml
config:
  security:
    outbound_private_network_allowlist: "10.20.0.0/16,192.168.50.10/32"
```

If you use `existingConfigSecret`, update its `incidentrelay.conf` instead:

```ini
[security]
outbound_private_network_allowlist = 10.20.0.0/16,192.168.50.10/32
```

Resolve internal hostnames from the cluster and allow only the addresses that
IncidentRelay actually needs. See
[Outbound HTTP network policy](configuration.md#outbound-http-network-policy)
for DNS fail-closed behavior and additional examples.

### Upgrading from 1.x to 2.0

The 2.0 chart can reuse 1.x values. During rendering it materializes the new secure auth defaults and shared JWT/encryption/callback secrets before creating `incidentrelay.conf`, so old values do not cause different pods to generate different runtime keys. `config.main.secret_key` must still be present and must be a unique random value.

If you use `existingConfigSecret`, Helm cannot normalize that external file. Before the 2.0 upgrade, make sure it contains a valid `main.secret_key`, enables the desired `[auth]` settings, and uses a stable `auth.jwt_secret` (or omits/leaves it empty so the application falls back to `main.secret_key`).

For SQLite, keep `persistence.enabled=true` and `web.replicaCount=1`. For PostgreSQL/multi-node deployments, set `persistence.enabled=false` once every security secret is stable in the rendered or external config.

```bash
helm upgrade incidentrelay \
  oci://ghcr.io/roxy-wi/incidentrelay-charts/incidentrelay \
  --version 2.7.0 \
  --reuse-values
```

```bash
helm uninstall incidentrelay
```

`helm uninstall` also deletes the PersistentVolumeClaim created by the chart, and with it the SQLite database. Use `persistence.existingClaim` if you need the data to outlive the release.
