from app.api.openapi.endpoints.profile import PROFILE_SCHEMA, PROFILE_UPDATE_SCHEMA
from app.i18n import SUPPORTED_LOCALES


def test_profile_openapi_documents_ui_preferences():
    profile_properties = PROFILE_SCHEMA["properties"]
    update_properties = PROFILE_UPDATE_SCHEMA["properties"]

    assert profile_properties["locale"]["enum"] == list(SUPPORTED_LOCALES)
    assert profile_properties["theme"]["enum"] == ["system", "light", "dark"]
    assert update_properties["locale"]["enum"] == list(SUPPORTED_LOCALES)
    assert update_properties["theme"]["enum"] == ["system", "light", "dark"]


def test_shift_messengers_are_documented_for_profile_reads_and_updates():
    for schema in (PROFILE_SCHEMA, PROFILE_UPDATE_SCHEMA):
        fields = schema["properties"]
        assert set(fields["shift_messengers"]["items"]["enum"]) == {"telegram", "mattermost", "slack", "max"}
        assert "notify_oncall_shift_start_mattermost" not in fields
