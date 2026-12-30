"""
core/config.py
──────────────
Metadatos globales de la aplicación sincronizados con `version.json`.
"""

from core.updater import GITHUB_REPO, get_current_version

APP_VERSION = f"v{get_current_version()}"

__all__ = ["APP_VERSION", "GITHUB_REPO"]
