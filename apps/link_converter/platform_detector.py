"""
apps/link_converter/platform_detector.py
────────────────────────────────────────
Detecta la plataforma y el tipo de contenido de una URL analizando su hostname
real (sin falsos positivos como `netflix.com` -> `x.com`).

Devuelve una tupla de 4 elementos: (nombre, icono, content_type, allow_types)
  - nombre       : str        — nombre de la plataforma
  - icono        : str | None — nombre del archivo de ícono en assets/apps/link_converter
  - content_type : str        — "video" | "audio" | "image" | "any"
  - allow_types  : list[str]  — tipos permitidos, ej. ["video", "audio"], ["image"], ["audio"]
"""

from __future__ import annotations

from urllib.parse import urlparse

IMAGE_EXTENSIONS = (
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".bmp",
    ".tiff",
    ".tif",
    ".svg",
    ".avif",
)

# (domains_tuple, nombre, icono, content_type, allow_types)
PLATFORM_MAP: list[tuple[tuple[str, ...], str, str | None, str, list[str]]] = [
    # Solo audio
    (("soundcloud.com", "on.soundcloud.com"), "SoundCloud", "soundcloud.png", "audio", ["audio"]),
    # Video + audio
    (("youtube.com", "youtu.be", "music.youtube.com"), "YouTube", "youtube.png", "video", ["video", "audio"]),
    (("tiktok.com", "vm.tiktok.com", "vt.tiktok.com"), "TikTok", "tiktok.png", "video", ["video", "audio"]),
    (("twitch.tv", "clips.twitch.tv"), "Twitch", "twitch.png", "video", ["video", "audio"]),
    (("vimeo.com",), "Vimeo", "vimeo.png", "video", ["video", "audio"]),
    (("facebook.com", "fb.com", "fb.watch"), "Facebook", "facebook.png", "video", ["video", "audio"]),
    (("twitter.com", "x.com", "t.co"), "X / Twitter", "x.png", "any", ["video", "audio", "image"]),
    # Imágenes
    (("imgur.com", "i.imgur.com"), "Imgur", None, "image", ["image"]),
    (("pinterest.com", "pin.it"), "Pinterest", None, "image", ["image"]),
    # Instagram: video o imagen
    (("instagram.com", "instagr.am"), "Instagram", "instagram.png", "any", ["video", "audio", "image"]),
]


def _host_matches(host: str, domain: str) -> bool:
    """True si `host` es exactamente `domain` o un subdominio suyo."""
    return host == domain or host.endswith(f".{domain}")


def detect_platform(url: str) -> tuple[str, str | None, str, list[str]]:
    """
    Detecta la plataforma y tipo de contenido de una URL.
    """
    url_clean = (url or "").strip()
    if not url_clean:
        return ("URL detectada", None, "any", ["video", "audio", "image"])

    try:
        parsed = urlparse(url_clean if "://" in url_clean else f"https://{url_clean}")
        path_lower = (parsed.path or "").lower()
        host = (parsed.hostname or "").lower()
    except Exception:
        return ("URL detectada", None, "any", ["video", "audio", "image"])

    # 1. Extensión de imagen directa
    if any(path_lower.endswith(ext) for ext in IMAGE_EXTENSIONS):
        return ("Imagen directa", None, "image", ["image"])

    # 2. Plataforma conocida por hostname exacto/subdominio
    if host:
        for domains, name, icon, ctype, allow in PLATFORM_MAP:
            if any(_host_matches(host, d) for d in domains):
                return (name, icon, ctype, list(allow))

    # 3. Plataforma desconocida — permitir todo
    return ("URL detectada", None, "any", ["video", "audio", "image"])


def is_audio_only(url: str) -> bool:
    """True si la plataforma solo soporta descarga de audio."""
    _, _, ctype, _ = detect_platform(url)
    return ctype == "audio"
