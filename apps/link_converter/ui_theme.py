"""
apps/link_converter/ui_theme.py
───────────────────────────────
Helper ligero que consulta los estilos actuales del ThemeManager global.
"""

from __future__ import annotations

from PyQt6.QtWidgets import QFrame, QVBoxLayout, QWidget

from core.theme_manager import ThemeManager

RADIUS_LG = 18
RADIUS_MD = 12
RADIUS_SM = 10


def _tm() -> ThemeManager:
    return ThemeManager.instance()


def apply_window_theme(widget: QWidget) -> None:
    widget.setStyleSheet(_tm().app_styles()["window"])


def make_card_container() -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setObjectName("mainCard")
    card.setStyleSheet(_tm().app_styles()["card"])
    layout = QVBoxLayout(card)
    layout.setContentsMargins(24, 24, 24, 24)
    layout.setSpacing(14)
    return card, layout


def get_button_style() -> str:
    return _tm().app_styles()["button"]


def get_soft_button_style() -> str:
    return _tm().app_styles()["soft_button"]


def get_remove_button_style() -> str:
    return _tm().app_styles()["remove_button"]


def get_convert_button_style() -> str:
    return _tm().app_styles()["convert_button"]


def get_ffmpeg_button_style() -> str:
    return _tm().app_styles()["ffmpeg_button"]


def get_combo_style() -> str:
    return _tm().app_styles()["combo"]


def get_drop_label_style() -> str:
    return _tm().app_styles()["drop_label"]


def get_app_colors() -> dict[str, str]:
    return _tm().app_colors()
