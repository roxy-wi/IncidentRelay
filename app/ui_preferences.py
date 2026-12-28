"""User interface preference helpers."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from stat import S_ISREG

from flask import current_app, has_app_context, has_request_context, request

from app.services.rbac import can_read_group

DEFAULT_THEME = "system"
SUPPORTED_THEMES = ("system", "light", "dark")
DEFAULT_INTERFACE_STYLE = "classic"
DEFAULT_INTERFACE_DENSITY = "normal"
INTERFACE_DENSITIES = (DEFAULT_INTERFACE_DENSITY, "compact")
_STYLE_ID = re.compile(r"[a-z][a-z0-9-]{0,31}")
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class InterfaceStyle:
    """An installed stylesheet and its optional display names."""

    id: str
    version: str
    names: dict[str, str]

    def label(self, locale: str) -> str:
        """Fall back to English, then to a readable directory name."""
        return self.names.get(locale) or self.names.get("en") or self.id.replace("-", " ").capitalize()


def _style_names(path: Path) -> dict[str, str]:
    """Read optional names without letting a bad translation hide a theme."""
    try:
        names = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(names, dict) or not all(
            isinstance(name, str) and name.strip() for name in names.values()
        ):
            raise ValueError("expected a mapping of locales to non-empty names")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        _LOGGER.warning("Ignoring theme labels in %s: %s", path, exc)
        return {}
    return names


def _revision(path: Path) -> tuple[int, int, int] | None:
    """Identify changed or atomically replaced files without reading their content."""
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    if not S_ISREG(info.st_mode):
        return None
    return info.st_mtime_ns, info.st_size, info.st_ino


@lru_cache(maxsize=128)
def _load_style(css: Path, css_revision: tuple, names_revision: tuple | None) -> InterfaceStyle:
    """Read CSS and optional labels only when either file has changed."""
    version = hashlib.sha256(css.read_bytes()).hexdigest()[:12]
    names = _style_names(css.with_name("names.json")) if names_revision else {}
    return InterfaceStyle(css.parent.name, version, names)


def get_interface_styles() -> dict[str, InterfaceStyle]:
    """Share one catalog across validation and rendering in the current request."""
    if not has_request_context():
        return _discover_interface_styles()
    if not hasattr(request, "interface_styles"):
        request.interface_styles = _discover_interface_styles()
    return request.interface_styles


def _discover_interface_styles() -> dict[str, InterfaceStyle]:
    """Read the installed styles from the application's static directory."""
    static = Path(current_app.static_folder) if has_app_context() else Path(__file__).parent / "static"
    directory = static / "themes"
    styles = {}
    for css in sorted(directory.glob("*/theme.css")):
        slug = css.parent.name
        if not _STYLE_ID.fullmatch(slug):
            continue
        try:
            css_revision = _revision(css)
            if css_revision is not None:
                styles[slug] = _load_style(css, css_revision, _revision(css.with_name("names.json")))
        except FileNotFoundError:
            continue  # The theme was removed between directory listing and read.
        except OSError as exc:
            _LOGGER.warning("Skipping unreadable theme %s: %s", css, exc)
            continue
    # The base palette is included with every installation and is listed first.
    if DEFAULT_INTERFACE_STYLE not in styles:
        raise RuntimeError(f"Missing base theme in {directory / DEFAULT_INTERFACE_STYLE}")
    return {DEFAULT_INTERFACE_STYLE: styles.pop(DEFAULT_INTERFACE_STYLE), **styles}


def validate_interface_style(value: str | None) -> str | None:
    """Accept an installed style or an empty preference."""
    if value is not None and value not in get_interface_styles():
        raise ValueError("unsupported interface style")
    return value


def user_interface_style(user) -> str:
    """Prefer a personal style, then the active group's style, then Classic."""
    style = getattr(user, "interface_style", None)
    styles = get_interface_styles()
    if style in styles:
        return style
    group = getattr(user, "active_group", None)
    if (group and group.active and not group.deleted and group.default_interface_style in styles
            and can_read_group(user, group.id)):
        return group.default_interface_style
    return DEFAULT_INTERFACE_STYLE


def normalize_theme(value: str | None) -> str | None:
    """Normalize a theme preference and reject unsupported values."""
    if value is None:
        return None

    normalized = str(value).strip().lower()
    if normalized in SUPPORTED_THEMES:
        return normalized

    return None


def get_current_theme() -> str:
    """Return the authenticated user's color mode or the system default."""
    user = getattr(request, "current_user", None)
    return normalize_theme(getattr(user, "theme", None)) or DEFAULT_THEME


def user_interface_density(user) -> str:
    """Resolve the personal table spacing without persisting a default."""
    density = getattr(user, "interface_density", None)
    return density if density in INTERFACE_DENSITIES else DEFAULT_INTERFACE_DENSITY


def interface_context() -> dict:
    """Use account preferences, or the last appearance on this browser before login."""
    user = getattr(request, "current_user", None)
    styles = get_interface_styles()
    if user is not None:
        style = user_interface_style(user)
        theme = get_current_theme()
    else:
        style, _, mode = request.cookies.get("incidentrelay_appearance", "").partition(".")
        theme = normalize_theme(mode)
    return {
        "interface_styles": styles,
        "base_interface_style": styles[DEFAULT_INTERFACE_STYLE],
        "current_interface_style": style if style in styles else DEFAULT_INTERFACE_STYLE,
        "interface_style_override": getattr(user, "interface_style", None),
        "current_theme": theme or DEFAULT_THEME,
        "current_interface_density": user_interface_density(user),
    }
