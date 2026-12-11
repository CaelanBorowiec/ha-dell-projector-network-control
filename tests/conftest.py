"""Load the Home Assistant test plugin when it is installed.

Coordinator tests request ``enable_custom_integrations``. Client tests do not,
so they stay free of the Home Assistant event loop.
"""

from __future__ import annotations

try:
    import pytest_homeassistant_custom_component  # noqa: F401
except ImportError:
    pass
else:
    pytest_plugins = "pytest_homeassistant_custom_component"
