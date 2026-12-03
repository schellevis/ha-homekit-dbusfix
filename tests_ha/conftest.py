from unittest.mock import patch

import pytest

from custom_components.homekit_dbusfix import patch as hk_patch
from custom_components.homekit_dbusfix.dbus_stats import DbusUnavailable


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture(autouse=True)
def no_system_bus():
    """Never touch a real system bus; tests that need a count patch async_count."""
    with patch(
        "custom_components.homekit_dbusfix.dbus_stats.DbusConnectionCounter.async_sample",
        side_effect=DbusUnavailable("no system bus in tests"),
    ):
        yield


@pytest.fixture(autouse=True)
def reset_patch():
    hk_patch.remove()
    hk_patch.stats.stale_clients_released = 0
    yield
    hk_patch.remove()
