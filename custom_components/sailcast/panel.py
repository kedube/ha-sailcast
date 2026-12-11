"""The SailCast sidebar panel, and the dashboard card.

The card's loader goes on every page while SailCast is set up, so the card
is in the dashboard's card picker; the card itself loads when one is shown.
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Final

from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant, callback
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN, NAME

_LOGGER = logging.getLogger(__name__)

PANEL_URL_PATH: Final = "sailcast"
PANEL_ELEMENT: Final = "sailcast-panel"
PANEL_ICON: Final = "mdi:sail-boat"

# The built panel module. CI builds it into each release; for development,
# run `npm run build` in frontend/.
STATIC_URL: Final = "/sailcast_static"
FRONTEND_DIR: Final = Path(__file__).parent / "frontend"
MODULE_FILE: Final = "sailcast-panel.js"
CARD_FILE: Final = "sailcast-card.js"

DATA_STATIC_REGISTERED: HassKey[bool] = HassKey(f"{DOMAIN}_static_registered")
DATA_CARD_URL: HassKey[str] = HassKey(f"{DOMAIN}_card_url")


async def async_register_panel(hass: HomeAssistant) -> None:
    """Serve the panel's module and add the panel to the sidebar."""
    # A static path can only be registered once while Home Assistant runs,
    # and the entry can be reloaded many times.
    if not hass.data.get(DATA_STATIC_REGISTERED):
        await hass.http.async_register_static_paths(
            [StaticPathConfig(STATIC_URL, str(FRONTEND_DIR), cache_headers=False)]
        )
        hass.data[DATA_STATIC_REGISTERED] = True
    # The panel stays while the entry reloads after a settings change, so
    # whoever is using it isn't sent elsewhere.
    if PANEL_URL_PATH in hass.data.get(frontend.DATA_PANELS, {}):
        return

    version, card_version = await hass.async_add_executor_job(_versions)
    card_url = f"{STATIC_URL}/{CARD_FILE}?v={card_version}"
    frontend.add_extra_js_url(hass, card_url)
    hass.data[DATA_CARD_URL] = card_url
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=PANEL_URL_PATH,
        webcomponent_name=PANEL_ELEMENT,
        sidebar_title=NAME,
        sidebar_icon=PANEL_ICON,
        module_url=f"{STATIC_URL}/{MODULE_FILE}?v={version}",
        embed_iframe=False,
        require_admin=False,
        # The panel pads itself for notches and rounded corners.
        handle_safe_area=True,
    )


@callback
def async_remove_panel(hass: HomeAssistant) -> None:
    """Remove the panel from the sidebar, and the card's loader."""
    frontend.async_remove_panel(hass, PANEL_URL_PATH, warn_if_unknown=False)
    if card_url := hass.data.pop(DATA_CARD_URL, None):
        frontend.remove_extra_js_url(hass, card_url)


def _versions() -> tuple[str, str]:
    """Return short hashes of the panel and card, so browsers load each build."""
    try:
        panel, card = (
            hashlib.sha256((FRONTEND_DIR / name).read_bytes()).hexdigest()[:12]
            for name in (MODULE_FILE, CARD_FILE)
        )
    except FileNotFoundError:
        _LOGGER.warning(
            "The SailCast panel isn't built. Install a release, or run "
            "`npm run build` in the repository's frontend folder"
        )
        return "missing", "missing"
    return panel, card
