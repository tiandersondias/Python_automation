import os

import reflex as rx
from reflex.constants import StateManagerMode
from reflex_base.plugins.sitemap import SitemapPlugin

redis_url = os.getenv("REDIS_URL") or None

config = rx.Config(
    app_name="warehouse_dashboard",
    telemetry_enabled=False,
    disable_plugins=[SitemapPlugin],
    redis_url=redis_url,
    state_manager_mode=(StateManagerMode.REDIS if redis_url else StateManagerMode.DISK),
    plugins=[
        rx.plugins.RadixThemesPlugin(
            theme=rx.theme(
                appearance="light",
                accent_color="blue",
                radius="medium",
            )
        )
    ],
)
