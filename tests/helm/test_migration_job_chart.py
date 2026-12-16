"""Check the migration Job and startup ordering for each database backend."""

from pathlib import Path
import shutil
import subprocess

import pytest
import yaml


CHART = Path(__file__).resolve().parents[2] / "helm" / "incidentrelay"
pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def _render(tmp_path, values, *, upgrade=False, error=None):
    path = tmp_path / "values.yaml"
    path.write_text(yaml.safe_dump(values), encoding="utf-8")
    command = ["helm", "template", "ir", str(CHART), "-f", str(path)]
    if upgrade:
        command.append("--is-upgrade")
    result = subprocess.run(command, capture_output=True, text=True)
    if error:
        assert result.returncode != 0
        assert error in result.stderr
        return
    assert result.returncode == 0, result.stderr
    resources = {}
    for doc in yaml.safe_load_all(result.stdout):
        if doc:
            key = doc["kind"], doc["metadata"]["name"]
            assert key not in resources, f"Duplicate resource: {key}"
            resources[key] = doc
    return resources


def _env(container):
    return {entry["name"]: entry for entry in container["env"]}


def _pod(resource):
    return resource["spec"]["template"]["spec"]


@pytest.mark.parametrize("upgrade", [False, True])
@pytest.mark.parametrize("backend,persistent", [("sqlite", True), ("postgresql", False), ("postgresql", True)])
def test_one_job_migrates_and_every_service_waits(tmp_path, backend, persistent, upgrade):
    values = {
        "config": {"main": {"secret_key": "test-key-for-helm-rendering"}, "database": {"type": backend}},
        "web": {"replicaCount": 1 if persistent else 3},
        "max": {"enabled": True},
        "persistence": {"enabled": persistent},
    }
    docs = _render(tmp_path, values, upgrade=upgrade)
    job, = [doc for (kind, _), doc in docs.items() if kind == "Job"]
    assert job["metadata"]["name"] == "ir-incidentrelay-migrate-1"
    assert "helm.sh/hook" not in job["metadata"].get("annotations", {})
    assert job["spec"]["backoffLimit"] == 0
    pod = _pod(job)
    assert pod["restartPolicy"] == "Never"
    assert not pod.get("initContainers")
    migrate, = pod["containers"]
    assert _env(migrate)["INCIDENTRELAY_SERVICE"]["value"] == "migrate"
    web = _pod(docs["Deployment", "ir-incidentrelay-web"])
    assert pod["serviceAccountName"] == web["serviceAccountName"]
    assert pod["securityContext"] == web["securityContext"]
    assert pod["volumes"] == web["volumes"]
    assert migrate["volumeMounts"] == web["containers"][0]["volumeMounts"]
    data, = [vol for vol in pod["volumes"] if vol["name"] == "data"]
    if persistent:
        assert data["persistentVolumeClaim"]["claimName"] == "ir-incidentrelay-data"
        assert ("PersistentVolumeClaim", "ir-incidentrelay-data") in docs
        assert pod["affinity"] == _pod(docs["Deployment", "ir-incidentrelay-scheduler"])["affinity"]
    else:
        assert "emptyDir" in data
        assert "affinity" not in pod

    for name in ("web", "scheduler", "max", "telegram", "slack"):
        deployment = _pod(docs["Deployment", f"ir-incidentrelay-{name}"])
        wait, = deployment["initContainers"]
        service, = deployment["containers"]
        assert _env(wait)["INCIDENTRELAY_SERVICE"]["value"] == "wait-for-migrations"
        assert _env(service)["INCIDENTRELAY_SERVICE"]["value"] == name
        assert wait["image"] == migrate["image"] == service["image"]
        assert wait["securityContext"] == migrate["securityContext"] == service["securityContext"]
        assert wait["volumeMounts"] == service["volumeMounts"]
        assert "INCIDENTRELAY_RUN_MIGRATIONS" not in _env(service)


def test_job_and_wait_use_the_web_database_settings_and_ca(tmp_path):
    values = {
        "existingConfigSecret": "ir-config",
        "serviceAccount": {"create": False, "name": "shared"},
        "customCA": {"existingConfigMap": "external-ca"},
        "configFrom": {
            "database.password": {"file": "/creds/password"},
            "database.type": {"configMapKeyRef": {"name": "db", "key": "backend"}},
        },
        "web": {"extraEnv": [{"name": "INCIDENTRELAY__DATABASE__PORT", "value": "5433"}]},
        "extraVolumes": [{"name": "credentials", "secret": {"secretName": "pg"}}],
        "extraVolumeMounts": [{"name": "credentials", "mountPath": "/creds", "readOnly": True}],
        "persistence": {"existingClaim": "existing-data"},
    }
    docs = _render(tmp_path, values)
    assert not any(kind in {"Secret", "ConfigMap", "PersistentVolumeClaim", "ServiceAccount"} for kind, _ in docs)
    pod = _pod(docs["Job", "ir-incidentrelay-migrate-1"])
    web = _pod(docs["Deployment", "ir-incidentrelay-web"])
    assert pod["serviceAccountName"] == "shared"
    assert pod["initContainers"] == web["initContainers"][:1]
    assert pod["initContainers"][0]["name"] == "build-ca-bundle"
    volumes = {row["name"]: row for row in pod["volumes"]}
    assert volumes["data"]["persistentVolumeClaim"]["claimName"] == "existing-data"
    assert volumes["config"]["secret"]["secretName"] == "ir-config"
    assert volumes["custom-ca-source"]["configMap"]["name"] == "external-ca"
    assert volumes["credentials"]["secret"]["secretName"] == "pg"
    for container in (pod["containers"][0], web["initContainers"][1], web["containers"][0]):
        env = _env(container)
        assert env["INCIDENTRELAY__DATABASE__TYPE"]["valueFrom"] == values["configFrom"]["database.type"]
        assert env["INCIDENTRELAY__DATABASE__PASSWORD__FILE"]["value"] == "/creds/password"
        assert env["INCIDENTRELAY__DATABASE__PORT"]["value"] == "5433"
        assert values["extraVolumeMounts"][0] in container["volumeMounts"]


def test_job_pod_settings_are_independent_of_web_and_wait_containers(tmp_path):
    web = {
        "podLabels": {"only-web": "true"},
        "podAnnotations": {"web.example.com/scrape": "true"},
        "resources": {"limits": {"cpu": "500m"}},
        "nodeSelector": {"pool": "web"},
        "tolerations": [{"key": "web", "operator": "Exists"}],
        "affinity": {"podAntiAffinity": {"preferredDuringSchedulingIgnoredDuringExecution": []}},
    }
    job = {
        "podLabels": {"only-job": "true", "app.kubernetes.io/component": "web"},
        "podAnnotations": {"job.example.com/scrape": "false"},
        "resources": {"requests": {"memory": "128Mi"}},
        "nodeSelector": {"pool": "batch"},
        "tolerations": [{"key": "batch", "operator": "Exists"}],
        "affinity": {"nodeAffinity": {"preferredDuringSchedulingIgnoredDuringExecution": []}},
    }
    values = {
        "config": {"main": {"secret_key": "test-key-for-helm-rendering"}, "database": {"type": "postgresql"}},
        "persistence": {"enabled": False},
        "web": web,
        "migrationJob": job,
    }
    docs = _render(tmp_path, values, upgrade=True)
    template = docs["Job", "ir-incidentrelay-migrate-1"]["spec"]["template"]
    labels = template["metadata"]["labels"]
    assert labels["app.kubernetes.io/component"] == "migrate"
    assert labels["only-job"] == "true" and "only-web" not in labels
    assert template["metadata"]["annotations"] == job["podAnnotations"]
    assert template["spec"]["containers"][0]["resources"] == job["resources"]
    web_template = docs["Deployment", "ir-incidentrelay-web"]["spec"]["template"]
    assert "only-job" not in web_template["metadata"]["labels"]
    for field in ("nodeSelector", "tolerations", "affinity"):
        assert template["spec"][field] == job[field]
        assert web_template["spec"][field] == web[field]
    for container in ("initContainers", "containers"):
        assert web_template["spec"][container][0]["resources"] == web["resources"]

    del values["migrationJob"]
    defaults = _render(tmp_path, values)["Job", "ir-incidentrelay-migrate-1"]["spec"]["template"]
    assert "only-web" not in defaults["metadata"]["labels"]
    assert "annotations" not in defaults["metadata"]
    assert "resources" not in defaults["spec"]["containers"][0]
    assert not {"nodeSelector", "tolerations", "affinity"}.intersection(defaults["spec"])


@pytest.mark.parametrize("replicas", [0, 1])
def test_job_affinity_keeps_user_constraints_with_shared_data(tmp_path, replicas):
    required = "requiredDuringSchedulingIgnoredDuringExecution"
    term = {"labelSelector": {"matchLabels": {"tier": "data"}}, "topologyKey": "topology.kubernetes.io/zone"}
    avoid = {"labelSelector": {"matchLabels": {"tier": "compute"}}, "topologyKey": "kubernetes.io/hostname"}
    affinity = {"podAffinity": {required: [term]}, "podAntiAffinity": {required: [avoid]}}
    docs = _render(tmp_path, {
        "existingConfigSecret": "ir-config", "web": {"replicaCount": replicas},
        "migrationJob": {"affinity": affinity},
    })
    actual = _pod(docs["Job", "ir-incidentrelay-migrate-1"])["affinity"]
    assert actual["podAntiAffinity"] == affinity["podAntiAffinity"]
    terms = actual["podAffinity"][required]
    assert terms[0] == term and len(terms) == 1 + replicas
    if replicas:
        assert terms[1]["topologyKey"] == "kubernetes.io/hostname"
        assert terms[1]["labelSelector"]["matchLabels"]["app.kubernetes.io/component"] == "web"


def test_job_overrides_web_env_by_name_without_changing_the_wait(tmp_path):
    web_env = [
        {"name": "INCIDENTRELAY__DATABASE__PORT", "value": "5432"},
        {"name": "INCIDENTRELAY__DATABASE__USER", "value": "app"},
        {"name": "ACCOUNT", "value": "$(INCIDENTRELAY__DATABASE__USER)"},
    ]
    job_env = [
        {"name": "INCIDENTRELAY__DATABASE__USER", "valueFrom": {"secretKeyRef": {"name": "db", "key": "migrator"}}},
        {"name": "JOB_ONLY", "value": "test"},
    ]
    docs = _render(tmp_path, {
        "existingConfigSecret": "ir-config", "web": {"extraEnv": web_env},
        "migrationJob": {"extraEnv": job_env},
    })
    migrate = _pod(docs["Job", "ir-incidentrelay-migrate-1"])["containers"][0]
    assert len(_env(migrate)) == len(migrate["env"])
    assert migrate["env"][-4:] == [web_env[0], job_env[0], web_env[2], job_env[1]]
    web = _pod(docs["Deployment", "ir-incidentrelay-web"])
    for container in web["initContainers"] + web["containers"]:
        assert container["env"][-3:] == web_env
        assert "JOB_ONLY" not in _env(container)


@pytest.mark.parametrize("name", ["INCIDENTRELAY__DATABASE__USER", "INCIDENTRELAY__DATABASE__USER__FILE"])
def test_job_env_cannot_duplicate_config_from(tmp_path, name):
    _render(tmp_path, {
        "existingConfigSecret": "ir-config",
        "configFrom": {"database.user": {"file": "/creds/user"}},
        "migrationJob": {"extraEnv": [{"name": name, "value": "other"}]},
    }, error="configFrom.database.user and migrationJob.extraEnv")


def test_job_rejects_mixed_file_and_direct_settings_after_inheritance(tmp_path):
    _render(tmp_path, {
        "existingConfigSecret": "ir-config",
        "web": {"extraEnv": [{"name": "INCIDENTRELAY__DATABASE__USER__FILE", "value": "/creds/user"}]},
        "migrationJob": {"extraEnv": [{"name": "INCIDENTRELAY__DATABASE__USER", "value": "other"}]},
    }, error="check web.extraEnv and migrationJob.extraEnv")


def test_upgrade_without_migration_job_map_keeps_web_environment(tmp_path):
    values = {
        "existingConfigSecret": "ir-config",
        "migrationJob": None,
        "web": {"extraEnv": [{"name": "INCIDENTRELAY__DATABASE__PORT", "value": "5433"}]},
    }
    docs = _render(tmp_path, values, upgrade=True)
    container, = _pod(docs["Job", "ir-incidentrelay-migrate-1"])["containers"]
    assert _env(container)["INCIDENTRELAY__DATABASE__PORT"]["value"] == "5433"


def test_external_migrations_disable_the_job_and_the_wait(tmp_path):
    docs = _render(tmp_path, {
        "existingConfigSecret": "ir-config",
        "migrationJob": {"enabled": False, "extraEnv": [{"name": "INCIDENTRELAY_SERVICE", "value": "ignored"}]},
    })
    assert not any(kind == "Job" for kind, _ in docs)
    for (kind, _), doc in docs.items():
        if kind == "Deployment":
            assert "initContainers" not in _pod(doc)
            assert "INCIDENTRELAY_RUN_MIGRATIONS" not in _env(_pod(doc)["containers"][0])


@pytest.mark.parametrize("component", ["web", "scheduler", "max", "migrationJob"])
def test_prevent_services_from_also_running_migrations(tmp_path, component):
    values = {
        "existingConfigSecret": "ir-config",
        component: {"enabled": True, "extraEnv": [{"name": "INCIDENTRELAY_RUN_MIGRATIONS", "value": "1"}]},
    }
    _render(tmp_path, values, error="Remove INCIDENTRELAY_RUN_MIGRATIONS")


@pytest.mark.parametrize("component", ["web", "migrationJob"])
def test_service_is_managed_by_the_chart(tmp_path, component):
    values = {
        "existingConfigSecret": "ir-config",
        component: {"extraEnv": [{"name": "INCIDENTRELAY_SERVICE", "value": "migrate"}]},
    }
    _render(tmp_path, values, error="INCIDENTRELAY_SERVICE is managed by the chart")


def test_legacy_web_option_does_not_start_a_second_migrator(tmp_path):
    values = {"existingConfigSecret": "ir-config", "web": {"runMigrations": True}}
    docs = _render(tmp_path, values)
    assert ("Job", "ir-incidentrelay-migrate-1") in docs
    web = _pod(docs["Deployment", "ir-incidentrelay-web"])
    assert "INCIDENTRELAY_RUN_MIGRATIONS" not in _env(web["containers"][0])
