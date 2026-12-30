"""
apps/link_converter/i18n.py
───────────────────────────
Gestor de internacionalización ligero para UnifySuite-LinkConverter.
"""

from __future__ import annotations

import json
import locale
import os
import sys

_CURRENT_LANG: str | None = None

STRINGS: dict[str, dict[str, str]] = {
    "es": {
        "app_title": "Convertidor de Links — UnifySuite",
        "header_title": "LINK CONVERTER",
        "header_subtitle": "Descarga videos, audios o playlists completas de YouTube, TikTok, Instagram y más.",
        "btn_add_link": "Añadir Enlace",
        "btn_clipboard": "Pegar del Portapapeles",
        "btn_download_all": "Descargar Todo ({count})",
        "btn_cancel_all": "Cancelar Cola",
        "btn_clear_done": "Limpiar Completados",
        "btn_exit": "Salir",
        "btn_theme_dark": "Modo Oscuro",
        "btn_theme_light": "Modo Claro",
        "btn_sound_on": "Sonido: ON",
        "btn_sound_off": "Sonido: OFF",
        "btn_open_folder": "Abrir Carpeta",
        "btn_apply_all": "Aplicar a todos",
        "save_in": "Guardar en: {folder}",
        "input_placeholder": "Pega uno o varios enlaces (YouTube, TikTok, Instagram, Playlists...)",
        "empty_prompt": "Pega o añade un enlace arriba (o arrastra una URL aquí) para comenzar.",
        "loading_metadata": "Obteniendo información del enlace...",
        "status_queued": "En cola...",
        "status_starting": "Iniciando descarga...",
        "status_done": "Completado",
        "status_cancelled": "Cancelado",
        "status_error": "Error: {msg}",
        "btn_download": "Descargar",
        "btn_cancel": "Cancelar",
        "btn_retry": "Reintentar",
        "btn_open_file": "Abrir Archivo",
        "btn_thumbnail": "Miniatura",
        "tooltip_thumbnail": "Guardar carátula/miniatura HD original",
        "tooltip_remove": "Quitar de la lista",
        "quality_best": "Máxima",
        "dlg_invalid_url_title": "Enlace Inválido",
        "dlg_invalid_url_msg": "Por favor ingresa una URL válida (http:// o https://).",
        "dlg_playlist_title": "Playlist Detectada",
        "dlg_playlist_msg": "Se detectó una lista de reproducción con {count} elementos.\n¿Deseas agregar todos a la cola de descargas?",
        "dlg_select_folder": "Seleccionar Carpeta de Descargas",
        "dlg_no_thumb_title": "Sin Miniatura",
        "dlg_no_thumb_msg": "Este enlace no posee miniatura disponible.",
        "dlg_save_thumb_title": "Guardar Miniatura HD",
        "dlg_thumb_saved_title": "Miniatura Guardada",
        "dlg_thumb_saved_msg": "Se guardó la miniatura con éxito en:\n{path}",
        "dlg_thumb_err_title": "Error al Guardar",
        "dlg_thumb_err_msg": "No se pudo descargar la miniatura:\n{err}",
        "dlg_close_confirm_title": "Descargas en curso",
        "dlg_close_confirm_msg": "Hay {count} descarga(s) activa(s). ¿Deseas cancelarlas y salir?",
        "metadata_fallback": "No se pudo extraer metadata ({err})",
        "global_format_label": "Formato global:",
    },
    "en": {
        "app_title": "Link Converter — UnifySuite",
        "header_title": "LINK CONVERTER",
        "header_subtitle": "Download videos, audio, or full playlists from YouTube, TikTok, Instagram & more.",
        "btn_add_link": "Add Link",
        "btn_clipboard": "Paste from Clipboard",
        "btn_download_all": "Download All ({count})",
        "btn_cancel_all": "Cancel Queue",
        "btn_clear_done": "Clear Completed",
        "btn_exit": "Exit",
        "btn_theme_dark": "Dark Mode",
        "btn_theme_light": "Light Mode",
        "btn_sound_on": "Sound: ON",
        "btn_sound_off": "Sound: OFF",
        "btn_open_folder": "Open Folder",
        "btn_apply_all": "Apply to all",
        "save_in": "Save to: {folder}",
        "input_placeholder": "Paste one or more links (YouTube, TikTok, Instagram, Playlists...)",
        "empty_prompt": "Paste or add a link above (or drag a URL here) to start downloading.",
        "loading_metadata": "Fetching link metadata...",
        "status_queued": "Queued...",
        "status_starting": "Starting download...",
        "status_done": "Completed",
        "status_cancelled": "Cancelled",
        "status_error": "Error: {msg}",
        "btn_download": "Download",
        "btn_cancel": "Cancel",
        "btn_retry": "Retry",
        "btn_open_file": "Open File",
        "btn_thumbnail": "Thumbnail",
        "tooltip_thumbnail": "Save original HD thumbnail",
        "tooltip_remove": "Remove from list",
        "quality_best": "Best",
        "dlg_invalid_url_title": "Invalid Link",
        "dlg_invalid_url_msg": "Please enter a valid URL (http:// or https://).",
        "dlg_playlist_title": "Playlist Detected",
        "dlg_playlist_msg": "A playlist with {count} items was detected.\nDo you want to add all of them to the download queue?",
        "dlg_select_folder": "Select Download Folder",
        "dlg_no_thumb_title": "No Thumbnail",
        "dlg_no_thumb_msg": "This link has no thumbnail available.",
        "dlg_save_thumb_title": "Save HD Thumbnail",
        "dlg_thumb_saved_title": "Thumbnail Saved",
        "dlg_thumb_saved_msg": "Thumbnail saved successfully to:\n{path}",
        "dlg_thumb_err_title": "Save Error",
        "dlg_thumb_err_msg": "Could not download the thumbnail:\n{err}",
        "dlg_close_confirm_title": "Downloads in progress",
        "dlg_close_confirm_msg": "There are {count} active download(s). Cancel them and exit?",
        "metadata_fallback": "Could not fetch metadata ({err})",
        "global_format_label": "Global format:",
    },
}


def set_language(lang: str | None) -> None:
    """Fija o reinicia el idioma activo (útil en tests y selector de idioma)."""
    global _CURRENT_LANG
    if lang in ("es", "en"):
        _CURRENT_LANG = lang
    elif lang is None:
        _CURRENT_LANG = None


def get_current_language() -> str:
    global _CURRENT_LANG
    if _CURRENT_LANG:
        return _CURRENT_LANG

    # 1. Argumento CLI
    for arg in sys.argv[1:]:
        if arg.startswith("--lang="):
            val = arg.split("=", 1)[1].strip().lower()
            if val in ("es", "en"):
                _CURRENT_LANG = val
                return _CURRENT_LANG

    # 2. Variables de entorno
    for env_var in ("UNIFYSUITE_APP_LANG", "UNIFYSUITE_LANG", "LANG"):
        val = os.environ.get(env_var, "").lower()
        if val.startswith("es"):
            _CURRENT_LANG = "es"
            return "es"
        if val.startswith("en"):
            _CURRENT_LANG = "en"
            return "en"

    # 3. config_lang.json local
    base_dir = os.path.dirname(os.path.abspath(sys.argv[0]))
    for cfg in (
        os.path.join(base_dir, "config_lang.json"),
        os.path.join(base_dir, "..", "config_lang.json"),
    ):
        if os.path.isfile(cfg):
            try:
                with open(cfg, encoding="utf-8") as fh:
                    data = json.load(fh)
                val = data.get("language")
                if val in ("es", "en"):
                    _CURRENT_LANG = val
                    return _CURRENT_LANG
            except Exception:
                pass

    # 4. Locale del sistema (compatible con Python 3.11–3.15+)
    try:
        lang_code, _ = locale.getlocale()
        if lang_code:
            low = lang_code.lower()
            if low.startswith("en") or "english" in low:
                _CURRENT_LANG = "en"
                return "en"
            if low.startswith("es") or "spanish" in low:
                _CURRENT_LANG = "es"
                return "es"
    except Exception:
        pass

    _CURRENT_LANG = "es"
    return "es"


def t(key: str, **kwargs) -> str:
    lang = get_current_language()
    text = STRINGS.get(lang, STRINGS["es"]).get(key, STRINGS["es"].get(key, key))
    if kwargs:
        try:
            return text.format(**kwargs)
        except Exception:
            return text
    return text
