from pydantic import ValidationError
import pytest

from app.config import Settings


def _valid_secret() -> str:
    return "test-secret-key-that-is-long-enough-for-validation-123456"


def test_blank_optional_biostar_ids_from_env_file_are_treated_as_unset(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join([
            f"SECRET_KEY={_valid_secret()}",
            "BIOSTAR_VIRTUAL_DEVICE_ID=",
            'BIOSTAR_DEVICE_GROUP_ID=""',
            "BIOSTAR_SYNC_ENABLED=false",
        ]),
        encoding="utf-8",
    )

    settings = Settings(_env_file=env_file)

    assert settings.biostar_virtual_device_id is None
    assert settings.biostar_device_group_id is None
    assert settings.biostar_sync_enabled is False


def test_numeric_biostar_ids_are_parsed_as_integers():
    settings = Settings(
        _env_file=None,
        secret_key=_valid_secret(),
        biostar_virtual_device_id="100001",
        biostar_device_group_id="3",
    )

    assert settings.biostar_virtual_device_id == 100001
    assert settings.biostar_device_group_id == 3


def test_invalid_biostar_id_is_not_silently_ignored():
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            secret_key=_valid_secret(),
            biostar_virtual_device_id="not-an-id",
        )



def test_biostar_user_group_id_must_be_positive_numeric():
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        Settings(_env_file=None, secret_key=_valid_secret(), biostar_user_group_id="All Users")

    settings = Settings(_env_file=None, secret_key=_valid_secret(), biostar_user_group_id="001")
    assert settings.biostar_user_group_id == "1"
