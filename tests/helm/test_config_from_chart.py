from pathlib import Path
import shutil
import subprocess
import textwrap

import pytest


ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "helm" / "incidentrelay"
COMPONENTS = ("web", "scheduler", "slack", "telegram")
CONFIG_CONTAINERS = 2 * len(COMPONENTS) + 1  # Services, schema checks and the single migration Job.

requires_helm = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def _helm_template(tmp_path, values_yaml):
    values = tmp_path / "values.yaml"
    values.write_text(textwrap.dedent(values_yaml), encoding="utf-8")
    return subprocess.run(
        ["helm", "template", "incidentrelay", str(CHART), "-f", str(values)],
        text=True,
        capture_output=True,
    )


def _secret_env(name, secret, key):
    return (
        f"            - name: {name}\n"
        "              valueFrom:\n"
        "                secretKeyRef:\n"
        f"                  key: {key}\n"
        f"                  name: {secret}\n"
    )


def test_config_from_is_documented_and_wired_to_every_component():
    values = (CHART / "values.yaml").read_text(encoding="utf-8")
    assert "configFrom: {}" in values

    for component in COMPONENTS:
        deployment = (CHART / "templates" / f"deployment-{component}.yaml").read_text(encoding="utf-8")
        assert 'include "incidentrelay.configFromEnv"' in deployment


@requires_helm
def test_empty_config_from_renders_no_override_env(tmp_path):
    result = _helm_template(
        tmp_path,
        """\
        config:
          main:
            secret_key: test-secret-key-for-helm-rendering
        """,
    )

    assert result.returncode == 0, result.stderr
    assert "INCIDENTRELAY__" not in result.stdout


@requires_helm
def test_config_from_renders_secret_configmap_and_file_sources(tmp_path):
    result = _helm_template(
        tmp_path,
        """\
        config:
          main:
            secret_key: test-secret-key-for-helm-rendering
        configFrom:
          database.password:
            secretKeyRef:
              name: incidentrelay-db
              key: password
          server.public_base_url:
            configMapKeyRef:
              name: incidentrelay-settings
              key: public-base-url
          smtp.password:
            file: /mnt/secrets-store/smtp-password
        """,
    )

    assert result.returncode == 0, result.stderr
    rendered = result.stdout
    assert rendered.count(
        _secret_env("INCIDENTRELAY__DATABASE__PASSWORD", "incidentrelay-db", "password")
    ) == CONFIG_CONTAINERS
    assert rendered.count(
        "            - name: INCIDENTRELAY__SERVER__PUBLIC_BASE_URL\n"
        "              valueFrom:\n"
        "                configMapKeyRef:\n"
        "                  key: public-base-url\n"
        "                  name: incidentrelay-settings\n"
    ) == CONFIG_CONTAINERS
    assert rendered.count(
        "            - name: INCIDENTRELAY__SMTP__PASSWORD__FILE\n"
        '              value: "/mnt/secrets-store/smtp-password"\n'
    ) == CONFIG_CONTAINERS


@requires_helm
def test_secret_key_from_config_from_is_not_required_in_config(tmp_path):
    result = _helm_template(
        tmp_path,
        """\
        config:
          auth:
            jwt_secret: separate-jwt-secret-for-helm-rendering
        configFrom:
          main.secret_key:
            secretKeyRef:
              name: incidentrelay-secrets
              key: secret-key
        """,
    )

    assert result.returncode == 0, result.stderr
    rendered = result.stdout
    assert rendered.count(
        _secret_env("INCIDENTRELAY__MAIN__SECRET_KEY", "incidentrelay-secrets", "secret-key")
    ) == CONFIG_CONTAINERS
    # Empty shared keys are left to the application's fallback to main.secret_key
    # (see tests/docker), so the chart only passes the options from configFrom.
    assert rendered.count("- name: INCIDENTRELAY__") == CONFIG_CONTAINERS
    assert "secret_encryption_key = \n" in rendered
    assert "jwt_secret = separate-jwt-secret-for-helm-rendering" in rendered


@requires_helm
def test_config_from_with_existing_config_secret_renders_only_the_given_options(tmp_path):
    result = _helm_template(
        tmp_path,
        """\
        existingConfigSecret: incidentrelay-config
        configFrom:
          main.secret_key:
            secretKeyRef:
              name: incidentrelay-secrets
              key: secret-key
        """,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.count("- name: INCIDENTRELAY__MAIN__SECRET_KEY\n") == CONFIG_CONTAINERS
    assert result.stdout.count("- name: INCIDENTRELAY__") == CONFIG_CONTAINERS


@requires_helm
def test_secret_key_is_still_required_without_config_from(tmp_path):
    result = _helm_template(tmp_path, "config: {}\n")

    assert result.returncode != 0
    assert "config.main.secret_key is required" in result.stderr


@requires_helm
@pytest.mark.parametrize(
    ("config_from", "message"),
    [
        ("Database.Password:\n    file: /x", 'configFrom key "Database.Password" must look like <section>.<option>'),
        ("password:\n    file: /x", 'configFrom key "password" must look like <section>.<option>'),
        ("smtp.password: {}", "configFrom.smtp.password must set exactly one of"),
        (
            "smtp.password:\n    file: /x\n    secretKeyRef: {name: s, key: k}",
            "configFrom.smtp.password must set exactly one of",
        ),
        ("smtp.password:\n    path: /x", "configFrom.smtp.password must set exactly one of"),
    ],
)
def test_config_from_rejects_invalid_entries(tmp_path, config_from, message):
    result = _helm_template(
        tmp_path,
        "config:\n  main:\n    secret_key: test-secret-key-for-helm-rendering\n"
        f"configFrom:\n  {config_from}\n",
    )

    assert result.returncode != 0
    assert message in result.stderr


@requires_helm
@pytest.mark.parametrize(
    ("config_from", "component", "variable"),
    [
        ("secretKeyRef: {name: db, key: password}", "web", "INCIDENTRELAY__DATABASE__PASSWORD"),
        # A variable and its __FILE form can't be combined either.
        ("file: /mnt/secrets-store/db-password", "scheduler", "INCIDENTRELAY__DATABASE__PASSWORD"),
        ("secretKeyRef: {name: db, key: password}", "slack", "INCIDENTRELAY__DATABASE__PASSWORD__FILE"),
    ],
    ids=["same-variable", "variable-and-file", "file-and-variable"],
)
def test_config_from_rejects_options_also_set_in_extra_env(tmp_path, config_from, component, variable):
    # A Deployment can't hold the same variable twice: server-side apply
    # (Helm 4) rejects it, and a plain create keeps only one of them.
    result = _helm_template(
        tmp_path,
        "config:\n  main:\n    secret_key: test-secret-key-for-helm-rendering\n"
        f"configFrom:\n  database.password:\n    {config_from}\n"
        f"{component}:\n  extraEnv:\n    - name: {variable}\n      value: other\n",
    )

    assert result.returncode != 0
    assert (
        f"configFrom.database.password and {component}.extraEnv ({variable}) set the same option"
        in result.stderr
    )


@requires_helm
def test_config_from_ignores_extra_env_of_disabled_components(tmp_path):
    result = _helm_template(
        tmp_path,
        """\
        config:
          main:
            secret_key: test-secret-key-for-helm-rendering
        configFrom:
          database.password:
            secretKeyRef: {name: db, key: password}
        telegram:
          enabled: false
          extraEnv:
            - name: INCIDENTRELAY__DATABASE__PASSWORD
              value: other
        """,
    )

    assert result.returncode == 0, result.stderr
