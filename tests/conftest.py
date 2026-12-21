import pytest

from localdive import config


@pytest.fixture(autouse=True, scope="session")
def _machine_independent_settings(tmp_path_factory):
    """Tests use the code defaults (role "local"), never this PC's config/settings.json."""
    old = config.DEFAULT_PATH
    config.DEFAULT_PATH = tmp_path_factory.mktemp("config") / "settings.json"
    yield
    config.DEFAULT_PATH = old
