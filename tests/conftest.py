"""Fixtures for the Home Assistant tests."""

from __future__ import annotations

from unittest.mock import AsyncMock, Mock, patch

import pytest

from fake_dme import FakeDme


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(hass, enable_custom_integrations):
    """Allow loading custom_components/yamaha_dme; treat its dependencies as already set up."""
    hass.config.components.update({"file_upload", "frontend", "http", "usb"})
    hass.http = Mock(async_register_static_paths=AsyncMock())
    with patch("custom_components.yamaha_dme.add_extra_js_url") as add_extra_js_url:
        yield add_extra_js_url


@pytest.fixture
def dme() -> FakeDme:
    """A DME with the user's setup list loaded."""
    return FakeDme(params={1: -2000, 2: 0, 3: 2000, 5: -40}, meters={4: [-5000]})


@pytest.fixture
def mock_serial(dme: FakeDme):
    """Replace the serial port with the simulated DME."""

    async def connect(**kwargs):
        return await dme.connect()

    with patch("custom_components.yamaha_dme.open_serial_connection", side_effect=connect):
        yield dme
