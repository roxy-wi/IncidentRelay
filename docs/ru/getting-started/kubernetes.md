---
title: Установка в Kubernetes
description: Развёртывание IncidentRelay в Kubernetes с помощью включённого Helm-чарта
---

# Установка в Kubernetes

Helm-чарт IncidentRelay публикуется как OCI-артефакт в GHCR и также хранится в репозитории в каталоге `helm/incidentrelay`. Он развёртывает веб-приложение и фоновые воркеры, формирует конфигурацию приложения в Secret и подключает пробы `/healthz` и `/readyz` к Kubernetes.

## Требования

```text
Kubernetes 1.23+
Helm 3.8+ или Helm 4
StorageClass, если используется стандартная конфигурация SQLite
```

## Что развёртывает чарт

```text
Job         <release>-migrate-<revision>  миграции схемы базы данных
Deployment  <release>-web        приложение Gunicorn + Flask
Deployment  <release>-scheduler  напоминания, эскалации, периодические задания
Deployment  <release>-telegram   воркер обратных вызовов Telegram (необязательно)
Deployment  <release>-slack      воркер Slack Socket Mode (необязательно)
Service     <release>            ClusterIP на порту 8080
Secret      <release>-config     сформированный incidentrelay.conf
PersistentVolumeClaim <release>-data   /var/lib/incidentrelay
ServiceAccount и Ingress, если он включён
```

Все компоненты используют один образ и выбираются переменной `INCIDENTRELAY_SERVICE` — точно так же, как при установке через Docker Compose.

## Быстрый старт

```bash
helm install incidentrelay \
  oci://ghcr.io/roxy-wi/incidentrelay-charts/incidentrelay \
  --version 2.7.1 \
  --set-string config.main.secret_key="$(openssl rand -hex 32)"
```

Поддержка OCI включена по умолчанию в Helm 3.8 и новее, поэтому `helm repo add` не требуется. Чарт загружает `ghcr.io/roxy-wi/incidentrelay`, а tag image по умолчанию берётся из `appVersion` чарта. Чтобы явно зафиксировать image:

```bash
helm upgrade --install incidentrelay \
  oci://ghcr.io/roxy-wi/incidentrelay-charts/incidentrelay \
  --version 2.7.1 \
  --set image.repository=ghcr.io/roxy-wi/incidentrelay \
  --set image.tag=2.7.1 \
  --set-string config.main.secret_key="$(openssl rand -hex 32)"
```

### Установка из исходного кода

Для разработки чарта или проверки ещё не выпущенных изменений установите встроенный чарт напрямую:

```bash
helm upgrade --install incidentrelay ./helm/incidentrelay \
  --set-string config.main.secret_key="$(openssl rand -hex 32)"
```

Следите за развёртыванием:

```bash
kubectl get pods -l app.kubernetes.io/instance=incidentrelay -w
```

## Безопасный запуск pod без root (с версии 2.3.1)

По умолчанию все компоненты, включая Job миграций и init-контейнеры,
работают без root. Чарт задаёт `runAsNonRoot: true`, UID/GID `10001`,
`fsGroup: 10001` и `fsGroupChangePolicy: OnRootMismatch`. Повышение
привилегий запрещено, Linux capabilities удалены, seccomp — `RuntimeDefault`.
Параметры можно переопределить через `podSecurityContext` и `securityContext`
в `values.yaml`.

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

**Перед обновлением** сделайте резервную копию SQLite PVC и убедитесь, что UID/GID
`10001` может читать и записывать данные в `/var/lib/incidentrelay`, включая
SQLite, runtime-конфиг и lock-файлы. Чарт **не запускает root init container**
для изменения владельцев. Kubernetes `fsGroup` исправляет права для многих
хранилищ, но NFS с `root_squash`, некоторые CSI-драйверы и PVC, на которых
`OnRootMismatch` пропускает рекурсивную обработку, требуют подготовки прав на
стороне хранилища. При несовместимости скорректируйте права до обновления либо
выберите подходящие непривилегированные `runAsUser`, `runAsGroup` и `fsGroup`.
Не используйте root-процессы как постоянное решение.

При `customCA` общий CA bundle создаётся непривилегированным init container на
`emptyDir`. Файлы внешних Secret/ConfigMap и `configFrom` должны быть доступны
для чтения выбранному UID. Для произвольного UID в OpenShift подготовьте
записываемые тома и подходящий `fsGroup`: если домашний каталог образа
недоступен, entrypoint переключит `HOME` на `/tmp`.

Проверка после развёртывания:

```bash
kubectl exec deploy/incidentrelay-web -- id
kubectl exec deploy/incidentrelay-web -- test -w /var/lib/incidentrelay
kubectl get pods -l app.kubernetes.io/instance=incidentrelay
```

## Конфигурация

IncidentRelay читает все настройки из одного INI-файла, смонтированного по пути `/etc/incidentrelay/incidentrelay.conf`. Чарт формирует этот файл из объекта `config` в `values.yaml`: ключи верхнего уровня становятся разделами INI, а вложенные ключи — параметрами.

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

превращается в:

```ini
[main]
secret_key =

[auth]
api_auth_required = true
rbac_enforced = true
jwt_secret = <общий secret, если значение оставлено пустым в values.yaml>

[server]
host = 0.0.0.0
port = 8080
public_base_url = https://incidentrelay.example.com
```

Таким способом можно задать всё, что допустимо в `incidentrelay.conf`. Список доступных параметров см. в разделе [Конфигурация](configuration.md).

Укажите в `public_base_url` адрес, по которому пользователи действительно открывают приложение. Он используется в создаваемых ссылках и обратных вызовах.

При конфигурации, создаваемой самим чартом, `config.main.secret_key` обязателен. В IncidentRelay 2.0 он используется как общий fallback для `main.secret_encryption_key`, `auth.jwt_secret`, `mattermost.action_secret` и `voice.callback_secret`, если соответствующие значения оставлены пустыми. Это нужно, чтобы все pod'ы использовали стабильные общие ключи, особенно при PostgreSQL, когда `/var/lib/incidentrelay` не является общим томом. При необходимости каждый из этих секретов можно задать отдельным случайным значением.

### Собственный Secret

Сформированный файл содержит учётные данные, поэтому чарт хранит его в Secret. Если вы хотите управлять Secret самостоятельно, создайте его, поместив полную конфигурацию в ключ `incidentrelay.conf`, и укажите его в чарте:

```bash
kubectl create secret generic incidentrelay-config \
  --from-file=incidentrelay.conf=./incidentrelay.conf
```

```yaml
existingConfigSecret: incidentrelay-config
```

Когда задан `existingConfigSecret`, объект `config` игнорируется, а чарт не создаёт собственный Secret.

!!! note "Примечание"
    Чарт добавляет к pod'ам аннотацию `checksum/config`, чтобы при изменении конфигурации они перезапускались автоматически. При использовании `existingConfigSecret` чарт не видит его содержимое, поэтому аннотация не добавляется — после изменения Secret перезапустите pod'ы самостоятельно.

### Секреты из существующих Secret и файлов

Чтобы не хранить учётные данные в `values.yaml`, возьмите любой параметр из Secret, ConfigMap или файла через `configFrom`. Ключи имеют вид `<секция>.<параметр>`, а в каждой записи задаётся ровно один из `secretKeyRef`, `configMapKeyRef` или `file`:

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

Чарт передаёт их всем компонентам как переменные окружения `INCIDENTRELAY__<SECTION>__<OPTION>`, которые имеют приоритет над `incidentrelay.conf` (см. [Переопределение через переменные окружения](configuration.md#переопределение-через-переменные-окружения)). Если `main.secret_key` задан через `configFrom`, указывать его в `config` больше не нужно, а пустые общие ключи (`main.secret_encryption_key`, `auth.jwt_secret`, `mattermost.action_secret`, `voice.callback_secret`) берут его значение — в том числе с `existingConfigSecret`, — поэтому во всех pod'ах ключи одинаковые. Не задавайте один и тот же параметр одновременно в `configFrom` и в `extraEnv` компонента: в Deployment не может быть одной и той же переменной дважды, поэтому чарт откажется его рендерить.

`file` работает с любым томом, смонтированным в pod'ы, например с [Secrets Store CSI Driver](https://secrets-store-csi-driver.sigs.k8s.io/) и `SecretProviderClass` для AWS Systems Manager Parameter Store, Secrets Manager или Vault:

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

Доступ pod'ов к облачному провайдеру настраивается через `serviceAccount.annotations`, например с помощью IAM-ролей для service account в EKS.

!!! note "Примечание"
    Pod'ы не перезапускаются при изменении Secret или файла, на которые ссылается `configFrom`. После смены значения перезапустите их.

## База данных

### SQLite (по умолчанию)

SQLite работает без дополнительной настройки. Все компоненты монтируют один PersistentVolumeClaim в `/var/lib/incidentrelay`.

```yaml
persistence:
  enabled: true
  accessModes:
    - ReadWriteOnce
  size: 1Gi
  storageClass: ""
```

!!! warning "Предупреждение"
    SQLite поддерживается только при `persistence.enabled=true` и `web.replicaCount=1`. Для конфигурации SQLite, создаваемой самим чартом, чарт автоматически добавляет обязательный pod affinity для scheduler/Telegram/Slack, чтобы они запускались на том же узле, что и web pod, и монтировали один ReadWriteOnce claim. SQLite на сетевом ReadWriteMany-хранилище (например NFS) всё равно использовать нельзя. Для многоузловой или горизонтально масштабируемой конфигурации используйте PostgreSQL.

PVC создаётся чартом и поэтому удаляется командой `helm uninstall`. Чтобы сохранить данные, создайте claim самостоятельно и укажите ссылку на него:

```yaml
persistence:
  existingClaim: incidentrelay-data
```

### PostgreSQL

Для production-нагрузки подключите чарт к PostgreSQL и отключите постоянное хранилище:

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

Чтобы не хранить пароль в `values.yaml`, задайте `database.password` через [`configFrom`](#секреты-из-существующих-secret-и-файлов).

## Миграции и масштабирование веб-компонента

Для SQLite и PostgreSQL чарт создаёт один Job на ревизию Helm. Job выполняет
`python app/migrate.py migrate` с тем же образом, Secret конфигурации, `configFrom`
и томом данных, что и web. Общие для всех компонентов настройки
задавайте в `config`, `existingConfigSecret` или `configFrom`. Базу выбирает
`database.type`. При `type: postgresql` файл SQLite на подключённом томе
не используется. Миграции схемы не переносят данные между базами.

Задавайте `resources`, `podLabels`, `podAnnotations`, `nodeSelector`, `tolerations`
и `affinity` отдельно в секции `migrationJob`. При обновлении скопируйте из `web`
те настройки, которые нужны и для Job. Если включён общий PVC и есть хотя бы одна
реплика web, чарт дополнительно требует запустить Job на узле с pod web.
Проверьте, что правила размещения и `tolerations` Job допускают этот узел.

Job наследует `web.extraEnv`. Запись в `migrationJob.extraEnv` целиком заменяет
переменную с тем же именем или добавляет новую. Убедитесь, что Job и сервисы
подключаются к одной базе. Контейнеры ожидания используют настройки своего сервиса.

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

В каждом pod веб-приложения и воркеров init-контейнер `wait-for-migrations`
проверяет историю миграций и ждёт готовности схемы. Миграции применяет только
Job. Если он завершился с ошибкой, проверьте логи, устраните причину и повторите
обновление. Чтобы Helm дождался завершения Job и запуска компонентов, добавьте
к команде установки или обновления `--wait --wait-for-jobs --timeout 20m`.
На выполнение Job отведено 15 минут.

```bash
kubectl logs -n <namespace> -l app.kubernetes.io/instance=<release>,app.kubernetes.io/component=migrate
```

Удалите `web.runMigrations` из старых values. По умолчанию Job включён.
Если миграции до развёртывания выполняет отдельный пайплайн, отключите Job
и проверку схемы при старте.

```yaml
migrationJob:
  enabled: false
```

Для SQLite оставьте `persistence.enabled: true`, одну реплику web и стратегию
`Recreate`. С PostgreSQL можно увеличить `web.replicaCount` и задать
`web.strategy.type: RollingUpdate`. Если новая схема несовместима с работающей
версией, перед обновлением остановите запись в базу из старых pod.

## Пробы состояния

Веб-deployment использует следующие эндпоинты проб без аутентификации:

```text
/healthz  liveness   возвращает 200, пока процесс обслуживает запросы; не обращается к базе данных
/readyz   readiness  возвращает 200, только если база данных доступна и все миграции применены
```

Startup-проба даёт первому запуску до пяти минут — этого достаточно для выполнения миграций на новой базе данных.

## Метрики

Веб-компонент умеет отдавать метрики Prometheus по адресу `/metrics` (см. [Секция metrics](configuration.md#секция-metrics)). Включите эндпоинт в конфигурации и закройте его токеном из Secret:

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

Включайте метрики через `config` или `configFrom`, а не только через `web.extraEnv`: эту настройку читают и планировщик, и воркеры чатов, а планировщик записывает heartbeat, только пока метрики включены.

Если используется Prometheus Operator, чарт может создать ServiceMonitor, который собирает метрики с веб-Service. Токен он берёт из того же Secret, из которого его берёт веб-pod: через `secretKeyRef` в `configFrom` или в `web.extraEnv`:

```yaml
serviceMonitor:
  enabled: true
  interval: 30s
  labels:
    release: kube-prometheus-stack  # лейблы, по которым ваш Prometheus выбирает ServiceMonitor
```

Если чарт не может определить, в каком Secret хранится токен, например с `existingConfigSecret`, токеном из файла или заданным открытым текстом, укажите ServiceMonitor ключ Secret, в котором он хранится:

```yaml
serviceMonitor:
  enabled: true
  bearerTokenSecret:
    name: incidentrelay-metrics
    key: token
```

Кроме того, Prometheus должен искать ServiceMonitor в namespace, куда установлен IncidentRelay: лейблы выше проверяются только его `serviceMonitorSelector`, а в каких namespace искать, решает `serviceMonitorNamespaceSelector`.

Чарт не создаст ServiceMonitor, который точно не сможет собирать метрики: если метрики выключены в `config.metrics.enabled` или переменной `INCIDENTRELAY__METRICS__ENABLED` в `web.extraEnv`, если задан `metrics.auth_token`, но чарт не может определить, в каком Secret он хранится, или если `bearerTokenSecret` указывает не на тот Secret, который использует веб-pod. Проверка не всеобъемлющая: значения из Secret, ConfigMap, файлов и `existingConfigSecret` чарту не видны, поэтому успешный сбор метрик она не гарантирует.

`/metrics` отдаёт только веб-pod, поэтому счётчики, которые пишут планировщик и воркеры чатов, не собираются; метрики, которые вычисляются из базы данных, собираются. Каждый pod хранит файлы счётчиков в собственном `emptyDir` в `/var/lib/incidentrelay/metrics`, поэтому несколько веб-реплик не делят их между собой.

## Доступ

По умолчанию Service имеет тип `ClusterIP`. Для быстрой проверки:

```bash
kubectl port-forward svc/incidentrelay 8080:8080
```

```text
http://127.0.0.1:8080/login
```

Для постоянного доступа включите Ingress:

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

Значение `config.server.public_base_url` должно соответствовать хосту Ingress.

## Создание первого администратора

```bash
kubectl exec -it deploy/incidentrelay-web -- \
  python manage.py create-admin \
    --username admin \
    --password 'change-me-123' \
    --email admin@example.com
```

Перед использованием в production смените пароль, затем перейдите к разделу [Первый вход и настройка](first-login.md).

## Воркеры

Планировщик обрабатывает ротации, напоминания и эскалации. Без него напоминания и эскалации вообще не работают:

```yaml
scheduler:
  enabled: true
```

Воркер Telegram обрабатывает кнопки обратных вызовов. Если бот не настроен, воркер безвредно простаивает:

```yaml
telegram:
  enabled: true
```

Воркер Slack поддерживает WebSocket-соединение Socket Mode, через которое работают интерактивные кнопки `Acknowledge`, `Resolve`, `Shelve 1h` и `Unshelve`. Сами сообщения Slack отправляет веб-компонент, поэтому без этого воркера уведомления продолжат поступать — не будут работать только кнопки:

```yaml
slack:
  enabled: true
```

Без настроенного канала Slack воркер простаивает. Он самостоятельно получает конфигурацию канала из базы данных, поэтому после добавления канала перезапускать pod не нужно. Для Socket Mode не требуется публичный Request URL, поэтому этот режим обычно выбирают для кластеров, не доступных из интернета. Настройка приложения Slack описана в разделе [Slack](../integrations/slack.md).

Для каждого компонента доступны обычные параметры размещения и ресурсов:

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

## Логи

Приложение записывает JSON-логи в файлы в каталоге `/var/log/incidentrelay`, а не в стандартный вывод, поэтому `kubectl logs` показывает только сообщение entrypoint. Читайте файлы напрямую:

```bash
kubectl exec deploy/incidentrelay-web -- tail -f /var/log/incidentrelay/incidentrelay.log
kubectl exec deploy/incidentrelay-scheduler -- tail -f /var/log/incidentrelay/incidentrelay-scheduler.log
```

Для логов используется том `emptyDir`, поэтому после перезапуска pod'а файлы не сохраняются. Структура файлов описана в разделе [Логирование](../administration/logging.md).

## Пользовательские голосовые провайдеры

Подключите плагины провайдеров ко всем компонентам с помощью общих дополнительных томов:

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

## Обновление и удаление

### Проверка ключа шифрования в 2.5.1 {#encryption-key-verification}

Проверочный хеш ключа шифрования с солью теперь хранится в БД и переживает
пересоздание pod при PostgreSQL и `persistence.enabled: false`. Каждый компонент
проверяет ключ до запуска. Пустой `main.secret_encryption_key` наследует действующий
`main.secret_key`, включая `configFrom`, переменные окружения и `__FILE`.
Храните постоянный общий ключ в Kubernetes Secret: `emptyDir` не сохраняет
случайно сгенерированные ключи между пересозданиями pod.

Первое обновление с версии без проверочного хеша в БД:

1. Сохраните резервную копию БД и исходных ключей. Убедитесь, что все компоненты
   используют один основной ключ шифрования. Сохраните отдельный ключ SSO, если он есть.
2. Остановите старые pod web, scheduler, Telegram и Slack и другие процессы записи
   в БД. Отключите автомасштабирование и автоматическое восстановление этих pod
   на время процедуры. Для первого обновления потребуется окно обслуживания.
3. Запустите одноразовый pod/Job с новым образом и той же конфигурацией, Secret,
   окружением и БД. Выполните `python manage.py migrate`, затем
   `python -m app.check_encryption_key`. Миграция создаёт только пустую запись.
   Проверка сверяет прежний runtime-хеш, если он доступен, и проверяет расшифровку
   всех сохранённых зашифрованных значений SSO/orchestration перед регистрацией ключа.
4. После успешной проверки запустите новую версию. Несколько новых pod могут
   проверять ключ одновременно. Увеличивайте число реплик после первичной регистрации.

Несовпадение ключа или нерасшифровываемое значение прерывает запуск без перезаписи
хеша. Восстановите исходный Secret и пересоздайте соответствующие pod. Не удаляйте
проверочную запись и не меняйте Secret для обхода ошибки. Если прежний ключ утерян
или данные повреждены, потребуется разбор и восстановление из резервной копии.
Автоматическое перешифрование и ротация ключа в эту функцию не входят.
После успешной регистрации обычные перезапуски не требуют отдельной команды.

### Обновление с 1.2 на 2.1 или новее

!!! warning "Предупреждение"
    IncidentRelay 2.1 блокирует private/loopback/link-local/reserved адреса
    исходящих HTTP-запросов, если они не разрешены явно. Внутренние OIDC
    metadata/JWKS endpoints и исходящие webhook/API-интеграции, работавшие в
    1.2, после обновления Helm-чарта могут перестать работать.

Для конфигурации, создаваемой чартом, до обновления добавьте необходимые
внутренние CIDR/IP:

```yaml
config:
  security:
    outbound_private_network_allowlist: "10.20.0.0/16,192.168.50.10/32"
```

Если используется `existingConfigSecret`, измените содержащийся в нём
`incidentrelay.conf`:

```ini
[security]
outbound_private_network_allowlist = 10.20.0.0/16,192.168.50.10/32
```

Разрешите внутренние DNS-имена из кластера и добавьте только те адреса, которые
действительно нужны IncidentRelay. Поведение fail-closed для DNS и
дополнительные примеры описаны в разделе
[Политика исходящих HTTP-подключений](configuration.md#политика-исходящих-http-подключений).

### Обновление с 1.x до 2.0

Чарт 2.0 умеет повторно использовать values от 1.x. При рендеринге он добавляет новые безопасные настройки авторизации и общие JWT/encryption/callback secrets до формирования `incidentrelay.conf`, поэтому старые values не приводят к генерации разных runtime-ключей в разных pod'ах. `config.main.secret_key` при этом должен быть задан уникальным случайным значением.

При использовании `existingConfigSecret` Helm не может нормализовать внешний файл. До обновления на 2.0 убедитесь, что в нём задан корректный `main.secret_key`, включены нужные настройки `[auth]` и используется стабильный `auth.jwt_secret` (либо параметр отсутствует/пустой и приложение использует `main.secret_key`).

Для SQLite оставьте `persistence.enabled=true` и `web.replicaCount=1`. Для PostgreSQL и многоузловой установки можно установить `persistence.enabled=false`, когда все security secrets уже стабильно заданы в сгенерированной или внешней конфигурации.

```bash
helm upgrade incidentrelay \
  oci://ghcr.io/roxy-wi/incidentrelay-charts/incidentrelay \
  --version 2.7.1 \
  --reuse-values
```

```bash
helm uninstall incidentrelay
```

Команда `helm uninstall` также удаляет созданный чартом PersistentVolumeClaim, а вместе с ним и базу данных SQLite. Используйте `persistence.existingClaim`, если данные должны сохраняться после удаления релиза.
