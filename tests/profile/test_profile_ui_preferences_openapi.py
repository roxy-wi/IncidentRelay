from app.api.openapi.endpoints.profile import PROFILE_SCHEMA, PROFILE_UPDATE_SCHEMA, paths
from app.i18n import SUPPORTED_LOCALES


def test_profile_openapi_documents_ui_preferences():
    endpoint = paths()["/api/profile"]
    profile_properties = endpoint["get"]["responses"]["200"]["content"]["application/json"]["schema"]["properties"]
    update_properties = endpoint["put"]["requestBody"]["content"]["application/json"]["schema"]["properties"]

    assert profile_properties["locale"]["enum"] == list(SUPPORTED_LOCALES)
    assert profile_properties["theme"]["enum"] == ["system", "light", "dark"]
    assert update_properties["locale"]["enum"] == list(SUPPORTED_LOCALES)
    assert update_properties["theme"]["enum"] == ["system", "light", "dark"]
    assert profile_properties["interface_density"]["enum"] == ["normal", "compact"]
    assert profile_properties["interface_density"]["default"] == "normal"
    assert update_properties["interface_density"]["enum"] == ["normal", "compact", None]
    assert update_properties["interface_density"]["nullable"] is True
    styles = profile_properties["interface_style"]["enum"]
    assert styles[0] == "classic" and "journal" in styles
    assert update_properties["interface_style"]["enum"] == [*styles, None]


def test_shift_messengers_are_documented_for_profile_reads_and_updates():
    for schema in (PROFILE_SCHEMA, PROFILE_UPDATE_SCHEMA):
        fields = schema["properties"]
        assert set(fields["shift_messengers"]["items"]["enum"]) == {"telegram", "mattermost", "slack", "max"}
        assert "notify_oncall_shift_start_mattermost" not in fields
