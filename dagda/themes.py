"""Themes: how Dagda looks.

Every page loads `static/css/dagda.css` (layout, and the "Plain" colours), then the
chosen theme's stylesheet on top of it. A theme mostly redefines the colour
variables at the top of dagda.css; it can restyle anything else too.

To add a theme: write `static/css/themes/<slug>.css` and add a `Theme` to THEMES.
It shows up in Settings straight away.
"""

from __future__ import annotations

from dataclasses import dataclass

COOKIE = "dagda_theme"  # remembers the theme for the login page


@dataclass(frozen=True)
class Theme:
    slug: str
    name: str
    description: str
    swatches: tuple[str, ...]  # a few colours for the picker in Settings
    scheme: str = "light dark"  # CSS color-scheme: "dark", "light" or both
    stylesheet: bool = True  # False for Plain, which is dagda.css on its own

    @property
    def css(self) -> str | None:
        return f"css/themes/{self.slug}.css" if self.stylesheet else None


THEMES = [
    Theme(
        "cassette",
        "Cassette futurism",
        "Cream hardware panels, 70s stripes, amber LCD readouts.",
        ("#efe7d2", "#d9531e", "#e9a23b", "#2f7f78"),
        scheme="light",
    ),
    Theme(
        "plain",
        "Plain",
        "Clean and quiet. Follows your device's light or dark mode.",
        ("#f6f6f4", "#ffffff", "#2f6fdb"),
        stylesheet=False,
    ),
    Theme(
        "terminal",
        "Retro terminal",
        "Green phosphor on black, outlined boxes, monospace everything.",
        ("#050a06", "#3dff7a", "#ffcc33"),
        scheme="dark",
    ),
    Theme(
        "frosted",
        "Frosted glass",
        "Deep purple, soft glows and translucent rounded cards.",
        ("#130b2b", "#8b5cf6", "#d946ef"),
        scheme="dark",
    ),
]

DEFAULT = "cassette"  # Ben's choice
BY_SLUG = {theme.slug: theme for theme in THEMES}


def get(slug: str | None) -> Theme:
    return BY_SLUG.get(slug or "", BY_SLUG[DEFAULT])


def choices() -> list[tuple[str, str]]:
    return [(theme.slug, theme.name) for theme in THEMES]
