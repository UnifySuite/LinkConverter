"""
apps/link_converter/downloader.py
─────────────────────────────────
Módulo de extracción de metadatos y descarga de videos, audios e imágenes.

Arquitectura:
- Usa `QProcess` para invocar `yt-dlp` de forma aislada, permitiendo cancelación
  inmediata (incluyendo FFmpeg hijo), ruta final exacta (`--print after_move:filepath`)
  y actualización independiente del binario `yt-dlp`.
- Usa `QNetworkAccessManager` + `Pillow` (con fallback a `QImage`) para descargar y
  recodificar imágenes reales (JPG/PNG/WEBP) sin bloquear el hilo de interfaz.
- Modela el ciclo de vida con `DownloadStatus(Enum)` y `MediaItem(dataclass)`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from urllib.parse import urlparse

from PyQt6.QtCore import QObject, QProcess, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QImage
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from apps.link_converter.platform_detector import detect_platform

logger = logging.getLogger("link_converter.downloader")

_FFMPEG_LOCK = threading.Lock()
_FFMPEG_CACHE: str | None = None
_FFMPEG_CHECKED = False


class DownloadStatus(Enum):
    PENDING = "pending"
    FETCHING = "fetching"
    QUEUED = "queued"
    DOWNLOADING = "downloading"
    PROCESSING = "processing"
    DONE = "done"
    ERROR = "error"
    CANCELLED = "cancelled"


@dataclass
class MediaItem:
    url: str
    title: str
    uploader: str = ""
    duration: str = ""
    thumbnail_url: str = ""
    default_type: str = "video"
    platform_name: str = ""
    platform_icon: str | None = None
    allow_types: list[str] = field(default_factory=lambda: ["video", "audio"])


def sanitize_filename(name: str, fallback: str = "archivo") -> str:
    """Elimina caracteres inválidos para nombres de archivo en Windows/POSIX."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", (name or "").strip())
    cleaned = cleaned.rstrip(" .")
    return cleaned[:180] if cleaned else fallback


def ensure_unique_path(dest_path: str) -> str:
    """Evita sobrescribir archivos existentes añadiendo ' (1)', ' (2)', etc."""
    if not os.path.exists(dest_path):
        return dest_path
    base, ext = os.path.splitext(dest_path)
    counter = 1
    while True:
        candidate = f"{base} ({counter}){ext}"
        if not os.path.exists(candidate):
            return candidate
        counter += 1


def format_duration(seconds: float | int | None) -> str:
    """Convierte segundos a MM:SS o HH:MM:SS."""
    if not seconds or seconds <= 0:
        return ""
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def get_ffmpeg_binary_path() -> str | None:
    """
    Localiza o prepara el ejecutable funcional de FFmpeg de forma thread-safe.
    No modifica el directorio interno de `imageio_ffmpeg` (que puede ser de solo lectura).
    """
    global _FFMPEG_CACHE, _FFMPEG_CHECKED

    with _FFMPEG_LOCK:
        if _FFMPEG_CHECKED and _FFMPEG_CACHE and os.path.isfile(_FFMPEG_CACHE):
            return _FFMPEG_CACHE

        # 1. FFmpeg en el PATH del sistema
        for name in ("ffmpeg.exe", "ffmpeg"):
            found = shutil.which(name)
            if found and os.path.isfile(found):
                _FFMPEG_CACHE = found
                _FFMPEG_CHECKED = True
                return found

        # 2. Carpeta global compartida de UnifySuite (~/.unifysuite/bin)
        user_home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
        hub_bin = os.path.join(user_home, ".unifysuite", "bin")
        exe_name = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
        hub_ffmpeg = os.path.join(hub_bin, exe_name)
        hub_ffprobe = os.path.join(hub_bin, "ffprobe.exe")

        # Limpiar ffprobe falso de versiones antiguas
        if os.path.isfile(hub_ffprobe) and os.path.isfile(hub_ffmpeg):
            try:
                if os.path.getsize(hub_ffprobe) == os.path.getsize(hub_ffmpeg):
                    os.remove(hub_ffprobe)
            except OSError:
                pass

        if os.path.isfile(hub_ffmpeg):
            _FFMPEG_CACHE = hub_ffmpeg
            _FFMPEG_CHECKED = True
            return hub_ffmpeg

        # 3. Fallback: imageio_ffmpeg (copia atómica única a ~/.unifysuite/bin)
        try:
            import imageio_ffmpeg

            orig_exe = imageio_ffmpeg.get_ffmpeg_exe()
            if orig_exe and os.path.isfile(orig_exe):
                try:
                    os.makedirs(hub_bin, exist_ok=True)
                    fd, tmp_path = tempfile.mkstemp(dir=hub_bin, suffix=".tmp")
                    os.close(fd)
                    try:
                        shutil.copyfile(orig_exe, tmp_path)
                        os.replace(tmp_path, hub_ffmpeg)
                        _FFMPEG_CACHE = hub_ffmpeg
                        _FFMPEG_CHECKED = True
                        return hub_ffmpeg
                    finally:
                        if os.path.exists(tmp_path):
                            os.remove(tmp_path)
                except OSError:
                    _FFMPEG_CACHE = orig_exe
                    _FFMPEG_CHECKED = True
                    return orig_exe
        except Exception as exc:
            logger.warning("No se pudo localizar FFmpeg: %s", exc)

        _FFMPEG_CHECKED = True
        return None


def get_ytdlp_command() -> list[str]:
    """
    Resuelve el comando base para invocar yt-dlp en un QProcess aislado.
    Prioriza binarios externos actualizables (ej. ~/.unifysuite/bin/yt-dlp.exe)
    y cae con seguridad al módulo empaquetado.
    """
    exe_names = ("yt-dlp.exe", "yt-dlp") if sys.platform == "win32" else ("yt-dlp",)

    # 1. Binario externo actualizable en ~/.unifysuite/bin
    user_home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    hub_bin = os.path.join(user_home, ".unifysuite", "bin")
    for name in exe_names:
        cand = os.path.join(hub_bin, name)
        if os.path.isfile(cand):
            return [cand]

    # 2. Binario sidecar junto al ejecutable
    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    for name in exe_names:
        cand = os.path.join(exe_dir, name)
        if os.path.isfile(cand):
            return [cand]

    # 3. Binario en PATH (incluye venv/Scripts/yt-dlp.exe en desarrollo)
    for name in exe_names:
        found = shutil.which(name)
        if found and os.path.isfile(found):
            return [found]

    # 4. Fallback al propio ejecutable congelado o Python actual
    if getattr(sys, "frozen", False):
        return [sys.executable, "--ytdlp-cli"]
    return [sys.executable, "-m", "yt_dlp"]


def build_format_selector(
    media_type: str,
    fmt: str,
    quality: str,
    has_ffmpeg: bool = True,
) -> str:
    """
    Construye el selector de formatos de yt-dlp priorizando siempre
    `bestvideo+bestaudio` cuando FFmpeg está disponible para evitar
    descargas degradadas a 360p en YouTube.
    """
    mtype = (media_type or "video").lower()
    ext = (fmt or "mp4").lower()
    qual = (quality or "best").lower()

    if mtype == "audio":
        return "bestaudio/best"

    if not has_ffmpeg:
        if qual == "best":
            return f"best[ext={ext}]/best[ext=mp4]/best"
        return f"best[height<={qual}][ext={ext}]/best[height<={qual}]/best"

    if qual == "best":
        if ext == "mp4":
            return (
                "bestvideo[ext=mp4]+bestaudio[ext=m4a]"
                "/bestvideo+bestaudio"
                "/best[ext=mp4]/best"
            )
        return f"bestvideo+bestaudio/best[ext={ext}]/best"

    if ext == "mp4":
        return (
            f"bestvideo[height<={qual}][ext=mp4]+bestaudio[ext=m4a]"
            f"/bestvideo[height<={qual}]+bestaudio"
            f"/best[height<={qual}][ext=mp4]"
            f"/best[height<={qual}]/best"
        )
    return (
        f"bestvideo[height<={qual}]+bestaudio"
        f"/best[height<={qual}][ext={ext}]"
        f"/best[height<={qual}]/best"
    )


def convert_and_save_image(raw_bytes: bytes, dest_path: str, target_fmt: str) -> str:
    """
    Recodifica realmente una imagen descargada al formato destino (JPG/PNG/WEBP)
    usando Pillow (con fallback a QImage).
    """
    fmt = (target_fmt or "jpg").strip().lower()
    pil_fmt = "JPEG" if fmt in ("jpg", "jpeg") else fmt.upper()

    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw_bytes)) as img:
            if pil_fmt == "JPEG":
                if img.mode in ("RGBA", "LA", "P"):
                    bg = Image.new("RGB", img.size, (255, 255, 255))
                    rgba = img.convert("RGBA")
                    bg.paste(rgba, mask=rgba.split()[-1])
                    out_img = bg
                else:
                    out_img = img.convert("RGB")
                out_img.save(dest_path, format="JPEG", quality=92, optimize=True)
            elif pil_fmt == "WEBP":
                img.save(dest_path, format="WEBP", quality=90)
            else:
                img.save(dest_path, format=pil_fmt)
        return dest_path
    except ImportError:
        pass

    qimg = QImage()
    if not qimg.loadFromData(raw_bytes):
        raise ValueError("El archivo descargado no es una imagen válida.")
    if pil_fmt == "JPEG":
        qimg = qimg.convertToFormat(QImage.Format.Format_RGB888)
    if not qimg.save(dest_path, pil_fmt, 92):
        raise OSError(f"No se pudo guardar la imagen en formato {pil_fmt}.")
    return dest_path


def parse_error(err: Exception | str) -> str:
    """Convierte errores técnicos de yt-dlp/red en mensajes claros para el usuario."""
    original = str(err).strip()
    msg = original.lower()

    if ("private" in msg and "login" in msg) or "sign in" in msg or "authentication required" in msg:
        return "Contenido privado o requiere inicio de sesión."
    if "unavailable" in msg or "not available" in msg:
        return "Video no disponible o eliminado."
    if "age" in msg and ("restrict" in msg or "confirm" in msg):
        return "Restricción de edad en la plataforma."
    if "copyright" in msg or "has been blocked" in msg:
        return "Bloqueado por derechos de autor."
    if "unsupported url" in msg or "no video formats" in msg or "unable to extract" in msg:
        return "URL no compatible o no válida."
    if "connection" in msg or "network" in msg or "timed out" in msg or "getaddrinfo" in msg:
        return "Error de conexión de red."
    if "ffmpeg" in msg and ("not found" in msg or "install" in msg):
        return "Se requiere FFmpeg para procesar este formato."

    # Extraer la última línea ERROR: si viene de stderr de yt-dlp
    for line in reversed(original.splitlines()):
        stripped = line.strip()
        if stripped.lower().startswith("error:"):
            original = stripped[6:].strip()
            break

    if len(original) > 180:
        return original[:180] + "..."
    return original or "Error desconocido durante el proceso."


def _kill_process_tree(process: QProcess) -> None:
    """Termina el QProcess y cualquier subproceso hijo (ej. ffmpeg.exe) de inmediato."""
    pid = process.processId()
    if pid and sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=3,
            )
        except Exception:
            pass
    if process.state() != QProcess.ProcessState.NotRunning:
        process.kill()


class MetadataWorker(QObject):
    """
    Extrae título, duración, miniatura y entradas de playlist usando `QProcess`.
    Emite `finished_info(list[MediaItem])` o `error(str)`.
    """

    finished_info = pyqtSignal(list)
    error = pyqtSignal(str)
    finished = pyqtSignal()

    def __init__(self, url: str, parent: QObject | None = None):
        super().__init__(parent)
        self.url = url.strip()
        self._process: QProcess | None = None
        self._stdout_chunks: list[str] = []
        self._stderr_chunks: list[str] = []
        self._cancelled = False
        self._done = False

    def start(self) -> None:
        platform_name, platform_icon, content_type, allow_types = detect_platform(self.url)

        if content_type == "image" and allow_types == ["image"] and platform_name == "Imagen directa":
            parsed = urlparse(self.url)
            raw_name = os.path.basename(parsed.path) or "imagen_descargada"
            item = MediaItem(
                url=self.url,
                title=raw_name,
                uploader="Enlace Directo",
                duration="",
                thumbnail_url=self.url,
                default_type="image",
                platform_name=platform_name,
                platform_icon=platform_icon,
                allow_types=allow_types,
            )
            QTimer.singleShot(0, lambda: self._emit_direct_image(item))
            return

        cmd = get_ytdlp_command()
        args = cmd[1:] + [
            "--dump-single-json",
            "--flat-playlist",
            "--no-warnings",
            "--ignore-errors",
            "--no-check-formats",
            self.url,
        ]
        ff_loc = get_ffmpeg_binary_path()
        if ff_loc:
            args = cmd[1:] + ["--ffmpeg-location", ff_loc] + args[len(cmd[1:]):]

        self._process = QProcess(self)
        self._process.readyReadStandardOutput.connect(self._on_stdout)
        self._process.readyReadStandardError.connect(self._on_stderr)
        self._process.finished.connect(self._on_finished)
        self._process.errorOccurred.connect(self._on_proc_error)
        self._process.start(cmd[0], args)

    def _emit_direct_image(self, item: MediaItem) -> None:
        if self._done:
            return
        self._done = True
        if not self._cancelled:
            self.finished_info.emit([item])
        self.finished.emit()

    def cancel(self) -> None:
        self._cancelled = True
        if self._process and self._process.state() != QProcess.ProcessState.NotRunning:
            _kill_process_tree(self._process)

    def _on_stdout(self) -> None:
        if self._process:
            data = bytes(self._process.readAllStandardOutput()).decode("utf-8", errors="replace")
            self._stdout_chunks.append(data)

    def _on_stderr(self) -> None:
        if self._process:
            data = bytes(self._process.readAllStandardError()).decode("utf-8", errors="replace")
            self._stderr_chunks.append(data)

    def _on_proc_error(self, _err) -> None:
        if self._done or self._cancelled:
            return
        self._done = True
        msg = self._process.errorString() if self._process else "No se pudo iniciar yt-dlp."
        logger.error("Error de QProcess en MetadataWorker: %s", msg)
        self.error.emit(parse_error(msg))
        self.finished.emit()

    def _on_finished(self, exit_code: int, _exit_status) -> None:
        if self._done:
            return
        self._done = True
        if self._cancelled:
            self.finished.emit()
            return

        stdout_text = "".join(self._stdout_chunks).strip()
        stderr_text = "".join(self._stderr_chunks).strip()

        if not stdout_text:
            err_msg = parse_error(stderr_text or f"yt-dlp terminó con código {exit_code}")
            self.error.emit(err_msg)
            self.finished.emit()
            return

        try:
            # Si hubo múltiples líneas JSON por --ignore-errors, tomar el último objeto válido
            info = None
            for line in reversed(stdout_text.splitlines()):
                line = line.strip()
                if line.startswith("{"):
                    try:
                        info = json.loads(line)
                        break
                    except json.JSONDecodeError:
                        continue
            if info is None:
                info = json.loads(stdout_text)
        except json.JSONDecodeError as exc:
            logger.error("JSON inválido de yt-dlp: %s", exc)
            self.error.emit(parse_error(stderr_text or str(exc)))
            self.finished.emit()
            return

        items = self._parse_info_dict(info)
        if not items:
            self.error.emit("No se encontraron videos o medios disponibles en el enlace.")
        else:
            self.finished_info.emit(items)
        self.finished.emit()

    def _parse_info_dict(self, info: dict) -> list[MediaItem]:
        platform_name, platform_icon, content_type, allow_types = detect_platform(self.url)
        default_type = "audio" if content_type == "audio" else "video"

        entries = info.get("entries")
        if entries:
            items: list[MediaItem] = []
            playlist_title = info.get("title") or "Lista de Reproducción"
            extractor_key = str(info.get("extractor_key") or "").lower()
            is_youtube = "youtube" in extractor_key or "youtube" in self.url.lower()

            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                e_url = entry.get("url") or entry.get("webpage_url")
                if not e_url and is_youtube and entry.get("id"):
                    e_url = f"https://www.youtube.com/watch?v={entry['id']}"
                if not e_url:
                    continue

                p_name, p_icon, c_type, a_types = detect_platform(e_url)
                thumb = entry.get("thumbnail") or ""
                if not thumb and isinstance(entry.get("thumbnails"), list) and entry["thumbnails"]:
                    thumb = entry["thumbnails"][-1].get("url", "")

                items.append(
                    MediaItem(
                        url=e_url,
                        title=entry.get("title") or "Sin título",
                        uploader=entry.get("uploader") or entry.get("channel") or playlist_title,
                        duration=format_duration(entry.get("duration")),
                        thumbnail_url=thumb,
                        default_type="audio" if c_type == "audio" else "video",
                        platform_name=p_name,
                        platform_icon=p_icon,
                        allow_types=a_types,
                    )
                )
            return items

        thumb = info.get("thumbnail") or ""
        if not thumb and isinstance(info.get("thumbnails"), list) and info["thumbnails"]:
            thumb = info["thumbnails"][-1].get("url", "")

        return [
            MediaItem(
                url=info.get("webpage_url") or self.url,
                title=info.get("title") or "Descarga Multimedia",
                uploader=info.get("uploader") or info.get("channel") or platform_name,
                duration=format_duration(info.get("duration")),
                thumbnail_url=thumb,
                default_type=default_type,
                platform_name=platform_name,
                platform_icon=platform_icon,
                allow_types=allow_types,
            )
        ]


class DownloadWorker(QObject):
    """
    Descarga individual de un enlace hacia `output_dir`.
    - Video/Audio: `QProcess` ejecutando `yt-dlp`.
    - Imagen: `QNetworkAccessManager` + recodificación real con `Pillow`/`QImage`.
    """

    progress = pyqtSignal(int, str)
    status_changed = pyqtSignal(object)  # DownloadStatus
    finished = pyqtSignal(str, str)  # (title, saved_path)
    cancelled = pyqtSignal()
    error = pyqtSignal(str)

    _PROG_RE = re.compile(r"PROG:\s*([0-9.]+)%?\|(.*)$")

    def __init__(
        self,
        url: str,
        media_type: str = "video",
        fmt: str = "mp4",
        quality: str = "best",
        output_dir: str = "",
        parent: QObject | None = None,
        start_time: str = "",
        end_time: str = "",
        network_manager: QNetworkAccessManager | None = None,
        title_hint: str = "",
    ):
        super().__init__(parent)
        self.url = url.strip()
        self.output_dir = output_dir or os.path.expanduser("~")
        self.media_type = (media_type or "video").lower()
        self.quality = (quality or "best").lower()
        self.fmt = (fmt or "mp4").lower()
        self.start_time = (start_time or "").strip()
        self.end_time = (end_time or "").strip()
        self.title_hint = title_hint

        self._nam = network_manager
        self._reply: QNetworkReply | None = None
        self._process: QProcess | None = None
        self._stderr_lines: list[str] = []
        self._is_cancelled = False
        self._done = False
        self._last_percent = -1
        self._target_stem = ""
        self._final_path = ""
        self._stdout_buffer = ""

    def start(self) -> None:
        if not os.path.isdir(self.output_dir):
            try:
                os.makedirs(self.output_dir, exist_ok=True)
            except OSError as exc:
                self.error.emit(f"Carpeta de destino inválida: {exc}")
                return

        self.status_changed.emit(DownloadStatus.DOWNLOADING)
        if self.media_type == "image":
            self._start_image_download()
        else:
            self._start_ytdlp_download()

    def cancel(self) -> None:
        self._is_cancelled = True
        if self._reply is not None:
            self._reply.abort()
            self._reply = None
        if self._process and self._process.state() != QProcess.ProcessState.NotRunning:
            _kill_process_tree(self._process)
        self.status_changed.emit(DownloadStatus.CANCELLED)

    def is_running(self) -> bool:
        if self._reply is not None:
            return True
        if self._process is not None:
            return self._process.state() != QProcess.ProcessState.NotRunning
        return False

    # ── Descarga y conversión real de imágenes (QNetworkAccessManager) ─────────
    def _start_image_download(self) -> None:
        if self._nam is None:
            self._nam = QNetworkAccessManager(self)

        self.progress.emit(5, "Conectando...")
        req = QNetworkRequest(QUrl(self.url))
        req.setHeader(
            QNetworkRequest.KnownHeaders.UserAgentHeader,
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        )
        req.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy,
        )
        self._reply = self._nam.get(req)
        self._reply.downloadProgress.connect(self._on_image_progress)
        self._reply.finished.connect(self._on_image_finished)

    def _on_image_progress(self, received: int, total: int) -> None:
        if self._is_cancelled:
            return
        if total > 0:
            pct = min(5 + int((received / total) * 85), 90)
            if pct != self._last_percent:
                self._last_percent = pct
                self.progress.emit(pct, f"Descargando {pct}%")
        elif received > 0:
            kb = received / 1024
            self.progress.emit(50, f"Descargando {kb:.0f} KB...")

    def _cleanup_partial_files(self) -> None:
        """Elimina archivos temporales `.part` y `.ytdl` creados por esta descarga al cancelar."""
        if not self._target_stem or not os.path.isdir(self.output_dir):
            return
        stem_base = os.path.basename(self._target_stem)
        try:
            for entry in os.listdir(self.output_dir):
                if entry.startswith(stem_base) and (
                    entry.endswith(".part")
                    or entry.endswith(".ytdl")
                    or ".part-Frag" in entry
                ):
                    try:
                        os.remove(os.path.join(self.output_dir, entry))
                    except OSError:
                        pass
        except OSError:
            pass

    def _on_image_finished(self) -> None:
        reply = self._reply
        self._reply = None
        if reply is None or self._done:
            if reply is not None:
                reply.deleteLater()
            return
        self._done = True

        try:
            if self._is_cancelled:
                self.status_changed.emit(DownloadStatus.CANCELLED)
                self.cancelled.emit()
                return

            if reply.error() != QNetworkReply.NetworkError.NoError:
                self.error.emit(parse_error(reply.errorString()))
                return

            raw = bytes(reply.readAll())
            if not raw:
                self.error.emit("La respuesta del servidor está vacía.")
                return

            self.status_changed.emit(DownloadStatus.PROCESSING)
            self.progress.emit(95, f"Convirtiendo a {self.fmt.upper()}...")

            parsed = urlparse(self.url)
            raw_name = os.path.basename(parsed.path) or self.title_hint or "imagen"
            base, _ = os.path.splitext(raw_name)
            safe_base = sanitize_filename(base, fallback="imagen")
            dest = ensure_unique_path(os.path.join(self.output_dir, f"{safe_base}.{self.fmt}"))

            convert_and_save_image(raw, dest, self.fmt)
            self._final_path = dest
            self.progress.emit(100, "Completado")
            self.status_changed.emit(DownloadStatus.DONE)
            self.finished.emit(os.path.basename(dest), dest)
        except Exception as exc:
            logger.exception("Error descargando/convirtiendo imagen: %s", exc)
            if self._final_path and os.path.exists(self._final_path):
                try:
                    os.remove(self._final_path)
                except OSError:
                    pass
            self.error.emit(parse_error(exc))
        finally:
            reply.deleteLater()

    # ── Descarga de video/audio vía QProcess(yt-dlp) ───────────────────────────
    def _start_ytdlp_download(self) -> None:
        ffmpeg_location = get_ffmpeg_binary_path()
        has_ffmpeg = bool(ffmpeg_location)

        if self.media_type == "audio" and not has_ffmpeg:
            self.error.emit("No se encontró FFmpeg. Es necesario para extraer audio.")
            return

        cmd = get_ytdlp_command()
        output_template = os.path.join(self.output_dir, "%(title).180B [%(id)s].%(ext)s")
        fmt_selector = build_format_selector(self.media_type, self.fmt, self.quality, has_ffmpeg)

        args = cmd[1:] + [
            "--newline",
            "--no-warnings",
            "--no-playlist",
            "--windows-filenames",
            "--progress-template",
            "download:PROG:%(progress._percent_str)s|%(progress._speed_str)s",
            "--progress-template",
            "postprocess:POST:%(progress.status)s",
            "--print",
            "before_dl:TARGET:%(filename)s",
            "--print",
            "after_move:FINALPATH:%(filepath)s",
            "-o",
            output_template,
            "-f",
            fmt_selector,
        ]

        if ffmpeg_location:
            args.extend(["--ffmpeg-location", ffmpeg_location])

        if self.media_type == "audio":
            args.extend(["-x", "--audio-format", self.fmt, "--audio-quality", "192K"])
        elif has_ffmpeg:
            args.extend(["--merge-output-format", self.fmt])

        if (self.start_time or self.end_time) and has_ffmpeg:
            start = self.start_time or "00:00:00"
            end = self.end_time or "inf"
            args.extend(["--download-sections", f"*{start}-{end}"])

        args.append(self.url)

        self._process = QProcess(self)
        self._process.readyReadStandardOutput.connect(self._on_ytdlp_stdout)
        self._process.readyReadStandardError.connect(self._on_ytdlp_stderr)
        self._process.finished.connect(self._on_ytdlp_finished)
        self._process.errorOccurred.connect(self._on_ytdlp_proc_error)
        logger.info("Iniciando descarga yt-dlp: %s (%s/%s)", self.url, self.media_type, self.fmt)
        self._process.start(cmd[0], args)

    def _on_ytdlp_stdout(self) -> None:
        if not self._process:
            return
        chunk = bytes(self._process.readAllStandardOutput()).decode("utf-8", errors="replace")
        self._stdout_buffer += chunk
        while "\n" in self._stdout_buffer:
            line, self._stdout_buffer = self._stdout_buffer.split("\n", 1)
            self._handle_output_line(line.strip())

    def _handle_output_line(self, line: str) -> None:
        if not line:
            return
        if line.startswith("TARGET:"):
            target = line[len("TARGET:"):].strip()
            if target:
                self._target_stem = os.path.splitext(target)[0]
            return

        if line.startswith("FINALPATH:"):
            path = line[len("FINALPATH:"):].strip()
            if path:
                self._final_path = path
            return

        if line.startswith("POST:"):
            self.status_changed.emit(DownloadStatus.PROCESSING)
            self.progress.emit(98, "Procesando archivo...")
            return

        match = self._PROG_RE.search(line)
        if match:
            try:
                pct = max(0, min(99, int(float(match.group(1)))))
            except ValueError:
                return
            speed = match.group(2).strip()
            if pct != self._last_percent:
                self._last_percent = pct
                speed_txt = f" • {speed}" if speed and speed.lower() != "n/a" else ""
                self.progress.emit(pct, f"Descargando {pct}%{speed_txt}")

    def _on_ytdlp_stderr(self) -> None:
        if not self._process:
            return
        chunk = bytes(self._process.readAllStandardError()).decode("utf-8", errors="replace")
        for line in chunk.splitlines():
            stripped = line.strip()
            if stripped:
                self._stderr_lines.append(stripped)

    def _on_ytdlp_proc_error(self, _err) -> None:
        if self._done or self._is_cancelled:
            return
        self._done = True
        msg = self._process.errorString() if self._process else "No se pudo ejecutar yt-dlp."
        logger.error("Error de QProcess en DownloadWorker: %s", msg)
        self.status_changed.emit(DownloadStatus.ERROR)
        self.error.emit(parse_error(msg))

    def _on_ytdlp_finished(self, exit_code: int, _exit_status) -> None:
        if self._done:
            return
        self._done = True
        if self._stdout_buffer.strip():
            self._handle_output_line(self._stdout_buffer.strip())
            self._stdout_buffer = ""

        if self._is_cancelled:
            self._cleanup_partial_files()
            self.status_changed.emit(DownloadStatus.CANCELLED)
            self.cancelled.emit()
            return

        if exit_code == 0:
            title = (
                os.path.basename(self._final_path)
                if self._final_path
                else (self.title_hint or "archivo")
            )
            self.progress.emit(100, "Completado")
            self.status_changed.emit(DownloadStatus.DONE)
            self.finished.emit(title, self._final_path)
        else:
            err_text = "\n".join(self._stderr_lines) or f"yt-dlp terminó con código {exit_code}"
            logger.error("Fallo en descarga (%s): %s", self.url, err_text)
            self.status_changed.emit(DownloadStatus.ERROR)
            self.error.emit(parse_error(err_text))
