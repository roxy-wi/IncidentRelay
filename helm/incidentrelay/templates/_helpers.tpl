{{/*
Expand the name of the chart.
*/}}
{{- define "incidentrelay.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name (63 char limit).
*/}}
{{- define "incidentrelay.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{/*
Chart name and version for the chart label.
*/}}
{{- define "incidentrelay.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels.
*/}}
{{- define "incidentrelay.labels" -}}
helm.sh/chart: {{ include "incidentrelay.chart" . }}
{{ include "incidentrelay.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Selector labels.
*/}}
{{- define "incidentrelay.selectorLabels" -}}
app.kubernetes.io/name: {{ include "incidentrelay.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
Service account name.
*/}}
{{- define "incidentrelay.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "incidentrelay.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}

{{/*
Image reference.
*/}}
{{- define "incidentrelay.image" -}}
{{- printf "%s:%s" .Values.image.repository (default .Chart.AppVersion .Values.image.tag) }}
{{- end }}

{{/*
Name of the Secret holding incidentrelay.conf.
*/}}
{{- define "incidentrelay.configSecretName" -}}
{{- default (printf "%s-config" (include "incidentrelay.fullname" .)) .Values.existingConfigSecret }}
{{- end }}

{{/*
Database type when known at render time. An external override can only
be resolved by the application after Kubernetes mounts the configuration.
*/}}
{{- define "incidentrelay.databaseType" -}}
{{- $database := default (dict) (get (default (dict) .Values.config) "database") -}}
{{- $type := default "sqlite" (get $database "type") -}}
{{- if or .Values.existingConfigSecret (hasKey (default (dict) .Values.configFrom) "database.type") -}}
{{- $type = "unknown" -}}
{{- end -}}
{{- range .Values.web.extraEnv -}}
{{- if eq .name "INCIDENTRELAY__DATABASE__TYPE" -}}
{{- $type = default "unknown" .value -}}
{{- else if eq .name "INCIDENTRELAY__DATABASE__TYPE__FILE" -}}
{{- $type = "unknown" -}}
{{- end -}}
{{- end -}}
{{- $type -}}
{{- end }}

{{/*
Validate chart-rendered configuration before creating workloads. Use get/default
so upgrades that reuse pre-2.0 values fail cleanly instead of dereferencing a
missing nested map.
*/}}
{{- define "incidentrelay.validateValues" -}}
{{- if not .Values.existingConfigSecret -}}
{{- $config := default (dict) .Values.config -}}
{{- $main := default (dict) (get $config "main") -}}
{{- $mainSecret := default "" (get $main "secret_key") -}}
{{- if and (not $mainSecret) (not (hasKey (default (dict) .Values.configFrom) "main.secret_key")) -}}
{{- fail "config.main.secret_key is required; set a unique random value, take it from a Secret with configFrom, or use existingConfigSecret" -}}
{{- end -}}
{{- $knownInsecure := list "dev-secret-key" "change-me" "change-this-secret-key" "change-this-jwt-secret" "change-this-mattermost-action-secret" -}}
{{- if has ($mainSecret | toString | trim) $knownInsecure -}}
{{- fail "config.main.secret_key uses a known insecure default; set a unique cryptographically random value" -}}
{{- end -}}
{{- $secretEncryptionKey := default $mainSecret (get $main "secret_encryption_key") -}}
{{- if has ($secretEncryptionKey | toString | trim) $knownInsecure -}}
{{- fail "config.main.secret_encryption_key uses a known insecure default; set a unique cryptographically random value or leave it empty to inherit main.secret_key" -}}
{{- end -}}
{{- $auth := default (dict) (get $config "auth") -}}
{{- $jwtSecret := default $mainSecret (get $auth "jwt_secret") -}}
{{- if has ($jwtSecret | toString | trim) $knownInsecure -}}
{{- fail "config.auth.jwt_secret uses a known insecure default; set a unique cryptographically random value or leave it empty to inherit main.secret_key" -}}
{{- end -}}
{{- $mattermost := default (dict) (get $config "mattermost") -}}
{{- $mattermostSecret := default $mainSecret (get $mattermost "action_secret") -}}
{{- if has ($mattermostSecret | toString | trim) $knownInsecure -}}
{{- fail "config.mattermost.action_secret uses a known insecure default; set a unique cryptographically random value or leave it empty to inherit main.secret_key" -}}
{{- end -}}
{{- $voice := default (dict) (get $config "voice") -}}
{{- $voiceSecret := default $mainSecret (get $voice "callback_secret") -}}
{{- if has ($voiceSecret | toString | trim) $knownInsecure -}}
{{- fail "config.voice.callback_secret uses a known insecure default; set a unique cryptographically random value or leave it empty to inherit main.secret_key" -}}
{{- end -}}
{{- $dbType := include "incidentrelay.databaseType" . -}}
{{- if and (eq $dbType "sqlite") (not .Values.persistence.enabled) -}}
{{- fail "SQLite requires persistence.enabled=true so web and worker pods share the same database; use PostgreSQL before disabling persistence" -}}
{{- end -}}
{{- if and (eq $dbType "sqlite") (gt (int .Values.web.replicaCount) 1) -}}
{{- fail "SQLite supports only web.replicaCount=1 in this chart; use PostgreSQL before scaling the web deployment" -}}
{{- end -}}
{{- end -}}
{{- end }}

{{/*
Whether /metrics is enabled, as far as the chart can tell: "true", "false",
or "unknown" when the value comes from outside the chart (a Secret, a
ConfigMap, a file or existingConfigSecret). As in the application, an
environment variable from web.extraEnv or configFrom wins over the config;
configFromEnv rejects setting it in both.
*/}}
{{- define "incidentrelay.metricsEnabled" -}}
{{- $truthy := list "1" "true" "yes" "y" "on" -}}
{{- $result := "" -}}
{{- range (default (list) .Values.web.extraEnv) -}}
{{- if eq (toString .name) "INCIDENTRELAY__METRICS__ENABLED" -}}
{{- if hasKey . "value" -}}
{{- $result = ternary "true" "false" (has (toString .value | trim | lower) $truthy) -}}
{{- else -}}
{{- $result = "unknown" -}}
{{- end -}}
{{- else if eq (toString .name) "INCIDENTRELAY__METRICS__ENABLED__FILE" -}}
{{- $result = "unknown" -}}
{{- end -}}
{{- end -}}
{{- if not $result -}}
{{- if or (hasKey (default (dict) .Values.configFrom) "metrics.enabled") .Values.existingConfigSecret -}}
{{- $result = "unknown" -}}
{{- else -}}
{{- $metrics := default (dict) (get (default (dict) .Values.config) "metrics") -}}
{{- $result = ternary "true" "false" (has (default "" (get $metrics "enabled") | toString | trim | lower) $truthy) -}}
{{- end -}}
{{- end -}}
{{- $result -}}
{{- end }}

{{/*
Where the web pod takes metrics.auth_token from, as YAML: an environment
variable from web.extraEnv or configFrom wins over the config, and
configFromEnv rejects setting it in both. A "secret" source carries the Secret key; for
an "unknown" one the chart can't tell which Secret holds the token. Empty
when no token is configured, as far as the chart can see.
*/}}
{{- define "incidentrelay.metricsTokenSource" -}}
{{- $source := dict -}}
{{- if not .Values.existingConfigSecret -}}
{{- $metrics := default (dict) (get (default (dict) .Values.config) "metrics") -}}
{{- if get $metrics "auth_token" -}}
{{- $source = dict "kind" "unknown" "from" "config.metrics.auth_token" -}}
{{- end -}}
{{- end -}}
{{- with get (default (dict) .Values.configFrom) "metrics.auth_token" -}}
{{- if hasKey . "secretKeyRef" -}}
{{- $source = dict "kind" "secret" "from" "configFrom.metrics.auth_token" "name" .secretKeyRef.name "key" .secretKeyRef.key -}}
{{- else -}}
{{- $source = dict "kind" "unknown" "from" "configFrom.metrics.auth_token" -}}
{{- end -}}
{{- end -}}
{{- range (default (list) .Values.web.extraEnv) -}}
{{- if eq (toString .name) "INCIDENTRELAY__METRICS__AUTH_TOKEN" -}}
{{- $secretKeyRef := dig "valueFrom" "secretKeyRef" (dict) . -}}
{{- if $secretKeyRef -}}
{{- $source = dict "kind" "secret" "from" "web.extraEnv" "name" $secretKeyRef.name "key" $secretKeyRef.key -}}
{{- else if and (hasKey . "value") (not .value) -}}
{{- /* An empty value turns token authentication off. */ -}}
{{- $source = dict -}}
{{- else -}}
{{- $source = dict "kind" "unknown" "from" "web.extraEnv" -}}
{{- end -}}
{{- else if eq (toString .name) "INCIDENTRELAY__METRICS__AUTH_TOKEN__FILE" -}}
{{- $source = dict "kind" "unknown" "from" "web.extraEnv" -}}
{{- end -}}
{{- end -}}
{{- with $source -}}
{{- toYaml . -}}
{{- end -}}
{{- end }}

{{/*
The Secret key the ServiceMonitor sends as the bearer token, as YAML:
serviceMonitor.bearerTokenSecret, or else the Secret the web pod takes
metrics.auth_token from.
*/}}
{{- define "incidentrelay.serviceMonitorTokenSecret" -}}
{{- $token := default (dict) .Values.serviceMonitor.bearerTokenSecret -}}
{{- if not $token -}}
{{- $source := include "incidentrelay.metricsTokenSource" . | fromYaml -}}
{{- if eq (toString (get $source "kind")) "secret" -}}
{{- $token = $source -}}
{{- end -}}
{{- end -}}
{{- with $token -}}
{{- toYaml (dict "name" .name "key" .key) -}}
{{- end -}}
{{- end }}

{{/*
Fail early when the ServiceMonitor can't scrape /metrics. This is
best-effort: values from outside the chart can't be checked.
*/}}
{{- define "incidentrelay.validateServiceMonitor" -}}
{{- $explicit := default (dict) .Values.serviceMonitor.bearerTokenSecret -}}
{{- if and $explicit (not (and $explicit.name $explicit.key)) -}}
{{- fail "serviceMonitor.bearerTokenSecret needs both name and key" -}}
{{- end -}}
{{- $source := include "incidentrelay.metricsTokenSource" . | fromYaml -}}
{{- $kind := toString (get $source "kind") -}}
{{- if and $explicit (eq $kind "secret") (or (ne (toString $explicit.name) (toString $source.name)) (ne (toString $explicit.key) (toString $source.key))) -}}
{{- fail (printf "serviceMonitor.bearerTokenSecret differs from the Secret the web pod takes metrics.auth_token from (%s), so Prometheus would get 401; remove serviceMonitor.bearerTokenSecret, the ServiceMonitor reuses that Secret" $source.from) -}}
{{- end -}}
{{- if eq (include "incidentrelay.metricsEnabled" .) "false" -}}
{{- fail "serviceMonitor.enabled needs the /metrics endpoint, but metrics are disabled; set config.metrics.enabled to true (an INCIDENTRELAY__METRICS__ENABLED variable in web.extraEnv takes precedence over it)" -}}
{{- end -}}
{{- if and (eq $kind "unknown") (not $explicit) -}}
{{- fail (printf "/metrics requires metrics.auth_token, but the ServiceMonitor can't tell which Secret holds it (it comes from %s); take it from a Secret with secretKeyRef or set serviceMonitor.bearerTokenSecret" $source.from) -}}
{{- end -}}
{{- end }}

{{/*
Render Helm config values without scientific notation for whole-number floats.
Helm can deserialize large YAML numbers as float64, and Go's default formatting
may render values such as 1048576 as 1.048576e+06. The application intentionally
parses integer settings strictly, so keep integer-valued floats in decimal form.
*/}}
{{- define "incidentrelay.configValue" -}}
{{- $value := . -}}
{{- if kindIs "float64" $value -}}
{{- if eq $value (floor $value) -}}
{{- printf "%.0f" $value -}}
{{- else -}}
{{- $value -}}
{{- end -}}
{{- else -}}
{{- $value -}}
{{- end -}}
{{- end }}

{{/*
Return a normalized 2.0 config map. This makes old Helm values safe to reuse:
security-related options introduced after 1.x are materialized before the INI
file is rendered, so the container entrypoint never generates different keys
inside separate PostgreSQL/multi-node pods.
*/}}
{{- define "incidentrelay.config" -}}
{{- if not .Values.existingConfigSecret -}}
{{- include "incidentrelay.validateValues" . -}}
{{- end -}}
{{- $config := deepCopy (default (dict) .Values.config) -}}
{{- $main := default (dict) (get $config "main") -}}
{{- $mainSecret := default "" (get $main "secret_key") -}}
{{- $_ := set $main "secret_encryption_key" (default $mainSecret (get $main "secret_encryption_key")) -}}
{{- $_ = set $config "main" $main -}}

{{- $authDefaults := dict
      "api_auth_required" true
      "rbac_enforced" true
      "jwt_secret" ""
      "jwt_expire_minutes" 1440
      "jwt_cookie_name" "incidentrelay_jwt"
      "jwt_cookie_secure" false
      "login_ip_max_failures" 60
      "login_ip_window_seconds" 60
      "login_ip_block_seconds" 60
      "login_account_max_failures" 20
      "login_account_window_seconds" 300
      "login_account_block_seconds" 300 -}}
{{- $auth := mergeOverwrite $authDefaults (default (dict) (get $config "auth")) -}}
{{- $_ = set $auth "jwt_secret" (default $mainSecret (get $auth "jwt_secret")) -}}
{{- $_ = set $config "auth" $auth -}}

{{- $mattermost := default (dict) (get $config "mattermost") -}}
{{- $_ = set $mattermost "action_secret" (default $mainSecret (get $mattermost "action_secret")) -}}
{{- $_ = set $config "mattermost" $mattermost -}}

{{- $voice := default (dict) (get $config "voice") -}}
{{- $_ = set $voice "callback_secret" (default $mainSecret (get $voice "callback_secret")) -}}
{{- $_ = set $config "voice" $voice -}}

{{ range $section, $options := $config -}}
[{{ $section }}]
{{ range $key, $value := $options -}}
{{ $key }} = {{ include "incidentrelay.configValue" $value }}
{{ end }}
{{ end -}}
{{- end }}


{{/*
Keep worker pods on the web pod's node whenever the shared data volume is
enabled. This makes the default ReadWriteOnce PVC schedulable for every worker
and also keeps the SQLite deployment on one node.
*/}}
{{- define "incidentrelay.dataWorkerAffinity" -}}
podAffinity:
  requiredDuringSchedulingIgnoredDuringExecution:
    - labelSelector:
        matchLabels:
          {{- include "incidentrelay.selectorLabels" . | nindent 10 }}
          app.kubernetes.io/component: web
      topologyKey: kubernetes.io/hostname
{{- end }}

{{/*
Name of the PVC backing /var/lib/incidentrelay.
*/}}
{{- define "incidentrelay.dataClaimName" -}}
{{- default (printf "%s-data" (include "incidentrelay.fullname" .)) .Values.persistence.existingClaim }}
{{- end }}

{{/*
Validate custom CA settings. The chart can either render the custom bundle or
read it from an existing ConfigMap, but never both at the same time.
*/}}
{{- define "incidentrelay.validateCustomCA" -}}
{{- $customCA := default (dict) .Values.customCA -}}
{{- $bundle := default "" (get $customCA "bundle") | toString | trim -}}
{{- $existingConfigMap := default "" (get $customCA "existingConfigMap") | toString | trim -}}
{{- if and $bundle $existingConfigMap -}}
{{- fail "customCA.bundle and customCA.existingConfigMap are mutually exclusive; configure only one" -}}
{{- end -}}
{{- end }}

{{/*
Return a non-empty value when custom CA trust is configured.
*/}}
{{- define "incidentrelay.customCAEnabled" -}}
{{- include "incidentrelay.validateCustomCA" . -}}
{{- $customCA := default (dict) .Values.customCA -}}
{{- $bundle := default "" (get $customCA "bundle") | toString | trim -}}
{{- $existingConfigMap := default "" (get $customCA "existingConfigMap") | toString | trim -}}
{{- if or $bundle $existingConfigMap -}}true{{- end -}}
{{- end }}

{{/*
Name of the ConfigMap holding only the user-provided CA certificates.
*/}}
{{- define "incidentrelay.customCAConfigMapName" -}}
{{- $customCA := default (dict) .Values.customCA -}}
{{- $existingConfigMap := default "" (get $customCA "existingConfigMap") | toString | trim -}}
{{- default (printf "%s-custom-ca" (include "incidentrelay.fullname" .)) $existingConfigMap -}}
{{- end }}

{{/*
Source key inside the custom CA ConfigMap. Inline bundles always use ca.crt;
existing ConfigMaps may expose the bundle under a different key.
*/}}
{{- define "incidentrelay.customCASourceKey" -}}
{{- $customCA := default (dict) .Values.customCA -}}
{{- $existingConfigMap := default "" (get $customCA "existingConfigMap") | toString | trim -}}
{{- if $existingConfigMap -}}
{{- $key := default "" (get $customCA "existingConfigMapKey") | toString | trim -}}
{{- default "ca.crt" $key -}}
{{- else -}}ca.crt{{- end -}}
{{- end }}

{{/*
Checksum annotation for custom CA configuration. Inline bundle changes trigger a
rollout automatically. For an external ConfigMap the chart can hash only the
reference; restart pods after changing the external ConfigMap contents.
*/}}
{{- define "incidentrelay.customCAChecksum" -}}
{{- if include "incidentrelay.customCAEnabled" . -}}
{{- $customCA := default (dict) .Values.customCA -}}
{{- $bundle := default "" (get $customCA "bundle") | toString -}}
{{- $existingConfigMap := default "" (get $customCA "existingConfigMap") | toString | trim -}}
{{- $key := include "incidentrelay.customCASourceKey" . -}}
{{- if $bundle -}}
checksum/custom-ca: {{ $bundle | sha256sum }}
{{- else -}}
checksum/custom-ca: {{ printf "%s:%s" $existingConfigMap $key | sha256sum }}
{{- end -}}
{{- end -}}
{{- end }}

{{/*
Environment variables that set config options from configFrom. The
application reads INCIDENTRELAY__<SECTION>__<OPTION> (and the __FILE form)
before incidentrelay.conf. When main.secret_key comes from here, the
entrypoint leaves empty shared security keys empty and the application falls
back to main.secret_key, so every pod uses the same keys.
*/}}
{{- define "incidentrelay.configFromEnv" -}}
{{- $components := list "web" -}}
{{- range $component := list "scheduler" "telegram" "slack" "max" -}}
{{- if (default (dict) (get $.Values $component)).enabled -}}
{{- $components = append $components $component -}}
{{- end -}}
{{- end -}}
{{- if include "incidentrelay.migrationJobEnabled" . -}}
{{- $components = append $components "migrationJob" -}}
{{- end -}}
{{- range $component := $components -}}
{{- range (default (dict) (get $.Values $component)).extraEnv -}}
{{- if eq .name "INCIDENTRELAY_SERVICE" -}}
{{- fail (printf "INCIDENTRELAY_SERVICE is managed by the chart; remove it from %s.extraEnv" $component) -}}
{{- else if and (eq .name "INCIDENTRELAY_RUN_MIGRATIONS") (ne (toString .value) "0") -}}
{{- fail (printf "Remove INCIDENTRELAY_RUN_MIGRATIONS from %s.extraEnv; use migrationJob.enabled" $component) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- range $key, $source := default (dict) .Values.configFrom }}
{{- if not (regexMatch "^[a-z0-9_]+\\.[a-z0-9_]+$" $key) -}}
{{- fail (printf "configFrom key %q must look like <section>.<option>, e.g. database.password" $key) -}}
{{- end -}}
{{- $parts := splitn "." 2 $key -}}
{{- $name := printf "INCIDENTRELAY__%s__%s" (upper $parts._0) (upper $parts._1) -}}
{{- /*
A container can't hold the same variable twice (server-side apply rejects
it, and a plain create keeps only one of them), and the application refuses
a variable together with its __FILE form.
*/ -}}
{{- range $component := $components -}}
{{- range (default (dict) (get $.Values $component)).extraEnv -}}
{{- if has (toString .name) (list $name (printf "%s__FILE" $name)) -}}
{{- fail (printf "configFrom.%s and %s.extraEnv (%s) set the same option; set it in only one of them" $key $component .name) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- $source = default (dict) $source -}}
{{- if ne (len (keys $source)) 1 -}}
{{- fail (printf "configFrom.%s must set exactly one of secretKeyRef, configMapKeyRef or file" $key) -}}
{{- end -}}
{{- if hasKey $source "file" }}
- name: {{ $name }}__FILE
  value: {{ $source.file | quote }}
{{- else if or (hasKey $source "secretKeyRef") (hasKey $source "configMapKeyRef") }}
- name: {{ $name }}
  valueFrom:
    {{- toYaml $source | nindent 4 }}
{{- else -}}
{{- fail (printf "configFrom.%s must set exactly one of secretKeyRef, configMapKeyRef or file" $key) -}}
{{- end }}
{{- end }}
{{- end }}

{{/*
Environment variables used by Python/OpenSSL and Requests so every component
uses the combined system + custom trust bundle.
*/}}
{{- define "incidentrelay.customCAEnv" -}}
{{- if include "incidentrelay.customCAEnabled" . }}
- name: SSL_CERT_FILE
  value: /etc/incidentrelay/ca/ca-bundle.crt
- name: REQUESTS_CA_BUNDLE
  value: /etc/incidentrelay/ca/ca-bundle.crt
{{- end }}
{{- end }}

{{/*
Init container that copies the image system trust store and appends custom PEM
certificates. It uses the same IncidentRelay image, so the system bundle path is
identical to the application container.
*/}}
{{- define "incidentrelay.customCAInitContainer" -}}
{{- if include "incidentrelay.customCAEnabled" . }}
- name: build-ca-bundle
  image: {{ include "incidentrelay.image" . }}
  imagePullPolicy: {{ .Values.image.pullPolicy }}
  {{- with .Values.securityContext }}
  securityContext:
    {{- toYaml . | nindent 4 }}
  {{- end }}
  command:
    - /bin/sh
    - -ec
    - |
      if [ ! -r "$SYSTEM_CA_BUNDLE" ]; then
        echo "system CA bundle is not readable: $SYSTEM_CA_BUNDLE" >&2
        exit 1
      fi
      if [ ! -s /custom-ca/ca.crt ]; then
        echo "custom CA bundle is empty: /custom-ca/ca.crt" >&2
        exit 1
      fi
      cat "$SYSTEM_CA_BUNDLE" > /ca-work/ca-bundle.crt
      printf '\n' >> /ca-work/ca-bundle.crt
      cat /custom-ca/ca.crt >> /ca-work/ca-bundle.crt
  env:
    - name: SYSTEM_CA_BUNDLE
      {{- $systemBundlePath := default "" (get (default (dict) .Values.customCA) "systemBundlePath") | toString | trim }}
      value: {{ default "/etc/ssl/certs/ca-certificates.crt" $systemBundlePath | quote }}
  volumeMounts:
    - name: custom-ca-source
      mountPath: /custom-ca
      readOnly: true
    - name: custom-ca-bundle
      mountPath: /ca-work
{{- end }}
{{- end }}

{{/*
Volumes shared by every component.
*/}}
{{- define "incidentrelay.volumes" -}}
- name: config
  secret:
    secretName: {{ include "incidentrelay.configSecretName" . }}
- name: data
  {{- if .Values.persistence.enabled }}
  persistentVolumeClaim:
    claimName: {{ include "incidentrelay.dataClaimName" . }}
  {{- else }}
  emptyDir: {}
  {{- end }}
- name: logs
  emptyDir: {}
- name: metrics
  emptyDir: {}
{{- if include "incidentrelay.customCAEnabled" . }}
- name: custom-ca-source
  configMap:
    name: {{ include "incidentrelay.customCAConfigMapName" . }}
    items:
      - key: {{ include "incidentrelay.customCASourceKey" . | quote }}
        path: ca.crt
- name: custom-ca-bundle
  emptyDir: {}
{{- end }}
{{- with .Values.extraVolumes }}
{{ toYaml . }}
{{- end }}
{{- end }}

{{/*
Volume mounts shared by every component.
*/}}
{{- define "incidentrelay.volumeMounts" -}}
- name: config
  mountPath: /etc/incidentrelay
  readOnly: true
- name: data
  mountPath: /var/lib/incidentrelay
- name: logs
  mountPath: /var/log/incidentrelay
{{- /*
prometheus_client keys its counter files by PID, so every pod gets its own
directory instead of sharing the data volume with other pods.
*/}}
- name: metrics
  mountPath: /var/lib/incidentrelay/metrics
{{- if include "incidentrelay.customCAEnabled" . }}
- name: custom-ca-bundle
  mountPath: /etc/incidentrelay/ca
  readOnly: true
{{- end }}
{{- with .Values.extraVolumeMounts }}
{{ toYaml . }}
{{- end }}
{{- end }}

{{/*
Pod annotation with the config checksum so config changes roll pods.
Empty when an existing Secret is used (the chart cannot see its content).
*/}}
{{- define "incidentrelay.configChecksum" -}}
{{- if not .Values.existingConfigSecret -}}
checksum/config: {{ include "incidentrelay.config" . | sha256sum }}
{{- end }}
{{- end }}

{{/* Old values supplied with Helm --reuse-values have no migrationJob map. */}}
{{- define "incidentrelay.migrationJobEnabled" -}}
{{- if dig "enabled" true (default (dict) .Values.migrationJob) }}true{{ end -}}
{{- end }}

{{/* Both the Job and the read-only schema check use the same entrypoint,
     configuration, mounts and security settings as the component they serve. */}}
{{- define "incidentrelay.migrationContainer" -}}
{{- $component := .component -}}
{{- $service := .service -}}
{{- with .root }}
- name: {{ $service }}
  image: {{ include "incidentrelay.image" . }}
  imagePullPolicy: {{ .Values.image.pullPolicy }}
  {{- with .Values.securityContext }}
  securityContext:
    {{- toYaml . | nindent 4 }}
  {{- end }}
  env:
    - name: INCIDENTRELAY_CONFIG_FILE
      value: /etc/incidentrelay/incidentrelay.conf
    - name: INCIDENTRELAY_SERVICE
      value: {{ $service }}
    {{- include "incidentrelay.customCAEnv" . | nindent 4 }}
    {{- with include "incidentrelay.configFromEnv" . }}
    {{- . | trim | nindent 4 }}
    {{- end }}
    {{- with $component.extraEnv }}
    {{- toYaml . | nindent 4 }}
    {{- end }}
  {{- with $component.resources }}
  resources:
    {{- toYaml . | nindent 4 }}
  {{- end }}
  volumeMounts:
    {{- include "incidentrelay.volumeMounts" . | nindent 4 }}
{{- end }}
{{- end }}
