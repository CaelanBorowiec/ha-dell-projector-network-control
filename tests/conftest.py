"""Load the Home Assistant test plugin when it is installed.

Coordinator tests request ``enable_custom_integrations``. Client tests do not,
so they stay free of the Home Assistant event loop.
"""

from __future__ import annotations

import pytest

try:
    import pytest_homeassistant_custom_component  # noqa: F401
except ImportError:
    pass
else:
    pytest_plugins = "pytest_homeassistant_custom_component"

    @pytest.fixture(autouse=True)
    def _allow_fake_projector_socket(socket_enabled: None) -> None:
        """The plugin blocks sockets; the fake projector listens on 127.0.0.1."""
