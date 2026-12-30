"""
apps/link_converter/link_converter_window.py
────────────────────────────────────────────
Ventana principal de LinkConverter (UnifySuite).
Incluye cola concurrente basada en `DownloadStatus(Enum)`, descargas de
miniaturas/imágenes 100% asíncronas vía `QNetworkAccessManager`, soporte
drag & drop, formato global para playlists, cambio de tema/sonido en vivo
y cierre limpio de procesos hijos.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from urllib.parse import urlparse

from PyQt6.QtCore import QSettings, Qt, QTimer, QUrl
from PyQt6.QtGui import QDragEnterEvent, QDropEvent, QIcon, QImage, QPixmap
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from apps.link_converter.downloader import (
    DownloadStatus,
    DownloadWorker,
    MediaItem,
    MetadataWorker,
    convert_and_save_image,
    sanitize_filename,
)
from apps.link_converter.i18n import t
from apps.link_converter.platform_detector import detect_platform
from apps.link_converter.ui_theme import apply_window_theme, get_app_colors
from core.sound_manager import SoundManager
from core.theme_manager import ThemeManager

logger = logging.getLogger("link_converter.ui")


def get_asset_path(*parts: str) -> str:
    """Resuelve rutas dentro de assets/ tanto en desarrollo como en PyInstaller."""
    if getattr(sys, "frozen", False):
        base_dir = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(sys.executable)))
    else:
        base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base_dir, "assets", *parts)


def extract_valid_urls(raw: str) -> list[str]:
    """
    Extrae URLs http(s) válidas separadas por espacios o saltos de línea,
    preservando comas internas de URLs y eliminando duplicados en orden.
    """
    seen: set[str] = set()
    result: list[str] = []
    for token in (raw or "").split():
        cand = token.strip()
        if not cand:
            continue
        parsed = urlparse(cand)
        if parsed.scheme in ("http", "https") and parsed.netloc:
            if cand not in seen:
                seen.add(cand)
                result.append(cand)
    return result


def open_path_in_os(path: str) -> bool:
    """Abre un archivo o carpeta usando el visor del sistema operativo de forma segura."""
    if not path or not os.path.exists(path):
        return False
    try:
        if sys.platform == "win32":
            os.startfile(path)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
        return True
    except Exception as exc:
        logger.warning("No se pudo abrir %s: %s", path, exc)
        return False


class DownloadCard(QFrame):
    """Tarjeta individual interactiva para cada video, audio o imagen en la cola."""

    def __init__(self, item: MediaItem, output_dir: str, parent_manager: LinkConverterWindow):
        super().__init__()
        self.item = item
        self.output_dir = output_dir
        self.parent_manager = parent_manager
        self._colors = parent_manager._colors
        self.worker: DownloadWorker | None = None
        self.saved_path: str | None = None
        self.status: DownloadStatus = DownloadStatus.PENDING
        self._thumb_reply: QNetworkReply | None = None
        self._save_thumb_reply: QNetworkReply | None = None
        self._destroyed = False

        self.init_ui()
        self.apply_theme()

    @property
    def is_downloading(self) -> bool:
        return self.status in (DownloadStatus.DOWNLOADING, DownloadStatus.PROCESSING)

    @property
    def is_finished(self) -> bool:
        return self.status == DownloadStatus.DONE

    @property
    def can_start(self) -> bool:
        return self.status in (
            DownloadStatus.PENDING,
            DownloadStatus.QUEUED,
            DownloadStatus.ERROR,
            DownloadStatus.CANCELLED,
        )

    def init_ui(self) -> None:
        self.setObjectName("downloadCard")
        self.setFixedHeight(125)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(14)

        # 1. Miniatura / Icono de plataforma
        self.thumb_label = QLabel()
        self.thumb_label.setFixedSize(110, 75)
        self.thumb_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._set_platform_fallback_icon()
        self._load_thumbnail(self.item.thumbnail_url)
        layout.addWidget(self.thumb_label)

        # 2. Información del contenido
        info_layout = QVBoxLayout()
        info_layout.setSpacing(4)

        display_title = self.item.title
        if len(display_title) > 78:
            display_title = display_title[:75].rstrip() + "..."
        self.title_label = QLabel(display_title)
        self.title_label.setToolTip(self.item.title)
        self.title_label.setWordWrap(False)
        info_layout.addWidget(self.title_label)

        meta_parts = [p for p in (self.item.platform_name, self.item.uploader, self.item.duration) if p]
        self.meta_label = QLabel("   •   ".join(meta_parts))
        info_layout.addWidget(self.meta_label)

        self.prog_bar = QProgressBar()
        self.prog_bar.setFixedHeight(8)
        self.prog_bar.setTextVisible(False)
        self.prog_bar.setValue(0)
        self.prog_bar.setVisible(False)
        info_layout.addWidget(self.prog_bar)

        self.status_lbl = QLabel("")
        self.status_lbl.setVisible(False)
        info_layout.addWidget(self.status_lbl)

        layout.addLayout(info_layout, stretch=1)

        # 3. Controles por tarjeta
        controls_layout = QVBoxLayout()
        controls_layout.setSpacing(6)
        controls_layout.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        top_controls = QHBoxLayout()
        top_controls.setSpacing(6)

        self.type_combo = QComboBox()
        if self.item.default_type == "image" or self.item.allow_types == ["image"]:
            self.type_combo.addItems(["JPG", "PNG", "WEBP"])
        elif self.item.allow_types == ["audio"]:
            self.type_combo.addItems(["MP3", "M4A", "WAV"])
        else:
            self.type_combo.addItems(["MP4", "MKV", "MP3", "M4A", "WAV"])
            if self.item.default_type == "audio":
                self.type_combo.setCurrentText("MP3")
        self.type_combo.currentIndexChanged.connect(self._on_type_changed)
        top_controls.addWidget(self.type_combo)

        self.qual_combo = QComboBox()
        self.qual_combo.addItems([t("quality_best"), "1080p", "720p", "480p"])
        top_controls.addWidget(self.qual_combo)
        self._on_type_changed(0)

        self.btn_del = QPushButton("✕")
        self.btn_del.setFixedSize(28, 28)
        self.btn_del.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_del.setToolTip(t("tooltip_remove"))
        self.btn_del.clicked.connect(self.remove_card)
        top_controls.addWidget(self.btn_del)

        controls_layout.addLayout(top_controls)

        action_row = QHBoxLayout()
        action_row.setSpacing(6)

        self.btn_thumb = QPushButton(t("btn_thumbnail"))
        self.btn_thumb.setFixedHeight(34)
        self.btn_thumb.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_thumb.setToolTip(t("tooltip_thumbnail"))
        self.btn_thumb.setEnabled(bool(self.item.thumbnail_url))
        self.btn_thumb.clicked.connect(self.save_thumbnail_hd)
        action_row.addWidget(self.btn_thumb)

        self.btn_action = QPushButton(t("btn_download"))
        self.btn_action.setFixedHeight(34)
        self.btn_action.setFixedWidth(130)
        self.btn_action.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_action.clicked.connect(self.start_download)
        action_row.addWidget(self.btn_action)

        controls_layout.addLayout(action_row)
        layout.addLayout(controls_layout)

    def apply_theme(self) -> None:
        self._colors = self.parent_manager._colors
        c = self._colors
        accent_txt = c.get("accent_text", "#FFFFFF")

        self.setStyleSheet(f"""
            QFrame#downloadCard {{
                background-color: {c['card']};
                border: 1px solid {c['border']};
                border-radius: 14px;
            }}
        """)
        self.thumb_label.setStyleSheet(f"background-color: {c['bg']}; border-radius: 8px;")
        self.title_label.setStyleSheet(f"color: {c['text_main']}; font-weight: 700; font-size: 11pt;")
        self.meta_label.setStyleSheet(f"color: {c['text_muted']}; font-size: 8.5pt;")
        self.prog_bar.setStyleSheet(f"""
            QProgressBar {{
                background: {c['bg']};
                border-radius: 4px;
            }}
            QProgressBar::chunk {{
                background: {c['accent']};
                border-radius: 4px;
            }}
        """)
        combo_qss = self._combo_style()
        self.type_combo.setStyleSheet(combo_qss)
        self.qual_combo.setStyleSheet(combo_qss)

        self.btn_del.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                color: {c['text_muted']};
                border: 1px solid {c['border']};
                border-radius: 6px;
                font-weight: bold;
            }}
            QPushButton:hover {{
                background-color: rgba(235, 87, 87, 0.2);
                color: #FF5A5A;
                border-color: #FF5A5A;
            }}
        """)
        self.btn_thumb.setStyleSheet(f"""
            QPushButton {{
                background-color: {c['bg']};
                color: {c['text_main']};
                border: 1px solid {c['border']};
                border-radius: 8px;
                font-weight: 600;
                font-size: 8.5pt;
                padding: 0 8px;
            }}
            QPushButton:hover {{
                border-color: {c['accent']};
                color: {c['accent']};
            }}
        """)
        self._apply_action_button_style(accent_txt)
        self._apply_status_label_style()

    def _apply_action_button_style(self, accent_txt: str = "#FFFFFF") -> None:
        c = self._colors
        if self.status in (DownloadStatus.DOWNLOADING, DownloadStatus.PROCESSING):
            self.btn_action.setStyleSheet("""
                QPushButton {
                    background-color: rgba(235, 87, 87, 0.16);
                    color: #FF5A5A;
                    border: 1px solid #FF5A5A;
                    border-radius: 8px;
                    font-weight: 700;
                    font-size: 9.5pt;
                }
                QPushButton:hover {
                    background-color: rgba(235, 87, 87, 0.28);
                }
            """)
        elif self.status == DownloadStatus.DONE:
            self.btn_action.setStyleSheet("""
                QPushButton {
                    background-color: #2E7D32;
                    color: #FFFFFF;
                    border: none;
                    border-radius: 8px;
                    font-weight: 700;
                    font-size: 9.5pt;
                }
                QPushButton:hover {
                    background-color: #388E3C;
                }
            """)
        else:
            self.btn_action.setStyleSheet(f"""
                QPushButton {{
                    background-color: {c['accent']};
                    color: {accent_txt};
                    border: none;
                    border-radius: 8px;
                    font-weight: 700;
                    font-size: 9.5pt;
                }}
                QPushButton:hover {{
                    background-color: {c['accent_hover']};
                }}
                QPushButton:disabled {{
                    background-color: {c['border']};
                    color: {c['text_muted']};
                }}
            """)

    def _apply_status_label_style(self) -> None:
        if self.status == DownloadStatus.DONE:
            self.status_lbl.setStyleSheet("color: #2E9E5B; font-weight: 700; font-size: 8.5pt;")
        elif self.status in (DownloadStatus.ERROR, DownloadStatus.CANCELLED):
            self.status_lbl.setStyleSheet("color: #E04848; font-weight: 600; font-size: 8.5pt;")
        else:
            self.status_lbl.setStyleSheet(
                f"color: {self._colors['text_muted']}; font-size: 8.5pt; font-weight: 600;"
            )

    def _combo_style(self) -> str:
        c = self._colors
        return f"""
            QComboBox {{
                background-color: {c['bg']};
                color: {c['text_main']};
                border: 1px solid {c['border']};
                border-radius: 7px;
                padding: 4px 8px;
                font-size: 8.5pt;
                font-weight: 600;
            }}
            QComboBox::drop-down {{
                border: none;
                padding-right: 6px;
            }}
            QComboBox QAbstractItemView {{
                background-color: {c['card']};
                color: {c['text_main']};
                border: 1px solid {c['border']};
                selection-background-color: {c['accent']};
                selection-color: #FFFFFF;
                outline: none;
                padding: 4px;
            }}
            QComboBox QAbstractItemView::item {{
                min-height: 26px;
                color: {c['text_main']};
                padding: 4px 8px;
            }}
            QComboBox QAbstractItemView::item:selected {{
                background-color: {c['accent']};
                color: #FFFFFF;
            }}
        """

    def _set_platform_fallback_icon(self) -> None:
        if not self.item.platform_icon:
            return
        icon_file = get_asset_path("apps", "link_converter", self.item.platform_icon)
        if os.path.isfile(icon_file):
            pix = QPixmap(icon_file)
            if not pix.isNull():
                self.thumb_label.setPixmap(
                    pix.scaled(
                        48,
                        48,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )

    def _on_type_changed(self, _idx: int) -> None:
        text = self.type_combo.currentText().upper()
        self.qual_combo.setVisible(text in ("MP4", "MKV"))

    def apply_global_preset(self, fmt: str, quality: str) -> None:
        """Aplica formato y calidad global si la tarjeta aún no inició."""
        if not self.can_start:
            return
        idx = self.type_combo.findText(fmt.upper())
        if idx >= 0:
            self.type_combo.setCurrentIndex(idx)
        q_idx = self.qual_combo.findText(quality)
        if q_idx >= 0 and self.qual_combo.isVisible():
            self.qual_combo.setCurrentIndex(q_idx)

    def _load_thumbnail(self, thumb_url: str) -> None:
        if not thumb_url:
            return
        req = QNetworkRequest(QUrl(thumb_url))
        req.setHeader(
            QNetworkRequest.KnownHeaders.UserAgentHeader,
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        )
        req.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy,
        )
        reply = self.parent_manager.network_manager.get(req)
        self._thumb_reply = reply
        reply.finished.connect(self._on_thumbnail_loaded)

    def _on_thumbnail_loaded(self) -> None:
        reply = self._thumb_reply
        self._thumb_reply = None
        if reply is None:
            return
        try:
            if self._destroyed or reply.error() != QNetworkReply.NetworkError.NoError:
                return
            raw = bytes(reply.readAll())
            img = QImage()
            if img.loadFromData(raw):
                pix = QPixmap.fromImage(img).scaled(
                    110,
                    75,
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
                self.thumb_label.setPixmap(pix)
        finally:
            reply.deleteLater()

    def save_thumbnail_hd(self) -> None:
        thumb_url = self.item.thumbnail_url
        if not thumb_url:
            QMessageBox.warning(self, t("dlg_no_thumb_title"), t("dlg_no_thumb_msg"))
            return

        default_name = f"{sanitize_filename(self.item.title, 'miniatura')}.jpg"
        save_path, _ = QFileDialog.getSaveFileName(
            self,
            t("dlg_save_thumb_title"),
            os.path.join(self.output_dir, default_name),
            "Imágenes (*.jpg *.png *.webp)",
        )
        if not save_path:
            return

        self.btn_thumb.setEnabled(False)
        req = QNetworkRequest(QUrl(thumb_url))
        req.setHeader(
            QNetworkRequest.KnownHeaders.UserAgentHeader,
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        )
        req.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy,
        )
        reply = self.parent_manager.network_manager.get(req)
        self._save_thumb_reply = reply
        reply.finished.connect(lambda: self._on_save_thumbnail_finished(save_path))

    def _on_save_thumbnail_finished(self, save_path: str) -> None:
        reply = self._save_thumb_reply
        self._save_thumb_reply = None
        if reply is None:
            return
        try:
            if not self._destroyed:
                self.btn_thumb.setEnabled(True)
            if self._destroyed:
                return
            if reply.error() != QNetworkReply.NetworkError.NoError:
                QMessageBox.critical(
                    self,
                    t("dlg_thumb_err_title"),
                    t("dlg_thumb_err_msg", err=reply.errorString()),
                )
                return
            raw = bytes(reply.readAll())
            ext = os.path.splitext(save_path)[1].lstrip(".") or "jpg"
            convert_and_save_image(raw, save_path, ext)
            QMessageBox.information(
                self,
                t("dlg_thumb_saved_title"),
                t("dlg_thumb_saved_msg", path=save_path),
            )
        except Exception as exc:
            if not self._destroyed:
                QMessageBox.critical(
                    self,
                    t("dlg_thumb_err_title"),
                    t("dlg_thumb_err_msg", err=exc),
                )
        finally:
            reply.deleteLater()

    def mark_queued(self) -> None:
        if not self.can_start:
            return
        self.status = DownloadStatus.QUEUED
        self.status_lbl.setVisible(True)
        self.status_lbl.setText(t("status_queued"))
        self._apply_status_label_style()

    def start_download(self) -> None:
        if self.status == DownloadStatus.DONE:
            target = self.saved_path if (self.saved_path and os.path.exists(self.saved_path)) else self.output_dir
            open_path_in_os(target)
            return

        if self.is_downloading:
            if self.worker:
                self.worker.cancel()
            return

        self.status = DownloadStatus.DOWNLOADING
        self.prog_bar.setValue(0)
        self.prog_bar.setVisible(True)
        self.status_lbl.setVisible(True)
        self.status_lbl.setText(t("status_starting"))
        self._apply_status_label_style()

        self.btn_action.setText(t("btn_cancel"))
        self._apply_action_button_style()
        self.type_combo.setEnabled(False)
        self.qual_combo.setEnabled(False)

        clean_type = self.type_combo.currentText().strip().upper()
        if clean_type in ("MP3", "M4A", "WAV"):
            media_type = "audio"
            fmt = clean_type.lower()
        elif clean_type in ("MP4", "MKV"):
            media_type = "video"
            fmt = clean_type.lower()
        else:
            media_type = "image"
            fmt = clean_type.lower()

        q_str = self.qual_combo.currentText()
        qual = "best" if q_str == t("quality_best") else q_str.replace("p", "")

        self.worker = DownloadWorker(
            self.item.url,
            media_type=media_type,
            fmt=fmt,
            quality=qual,
            output_dir=self.output_dir,
            parent=self,
            network_manager=self.parent_manager.network_manager,
            title_hint=self.item.title,
        )
        self.worker.progress.connect(self._on_progress)
        self.worker.status_changed.connect(self._on_status_changed)
        self.worker.finished.connect(self._on_finished)
        self.worker.cancelled.connect(self._on_cancelled)
        self.worker.error.connect(self._on_error)
        self.worker.start()

    def _on_status_changed(self, new_status: DownloadStatus) -> None:
        if self._destroyed:
            return
        self.status = new_status
        self._apply_status_label_style()
        self._apply_action_button_style()

    def _on_progress(self, pct: int, status_text: str) -> None:
        if self._destroyed:
            return
        self.prog_bar.setValue(pct)
        self.status_lbl.setText(status_text)

    def _on_finished(self, _title: str, saved_path: str) -> None:
        if self._destroyed:
            return
        SoundManager.instance().play("success")
        self.status = DownloadStatus.DONE
        self.saved_path = saved_path
        self.prog_bar.setVisible(False)
        self.status_lbl.setText(t("status_done"))
        self._apply_status_label_style()

        self.btn_action.setText(t("btn_open_file"))
        self._apply_action_button_style()
        self.parent_manager._on_card_completed()

    def _on_cancelled(self) -> None:
        if self._destroyed:
            return
        self.status = DownloadStatus.CANCELLED
        self.prog_bar.setVisible(False)
        self.status_lbl.setText(t("status_cancelled"))
        self._apply_status_label_style()

        self.btn_action.setText(t("btn_retry"))
        self._apply_action_button_style()
        self.type_combo.setEnabled(True)
        self.qual_combo.setEnabled(True)
        self.parent_manager._on_card_completed()

    def _on_error(self, err_msg: str) -> None:
        if self._destroyed:
            return
        self.status = DownloadStatus.ERROR
        self.prog_bar.setVisible(False)
        self.status_lbl.setText(t("status_error", msg=err_msg))
        self._apply_status_label_style()

        self.btn_action.setText(t("btn_retry"))
        self._apply_action_button_style()
        self.type_combo.setEnabled(True)
        self.qual_combo.setEnabled(True)
        self.parent_manager._on_card_completed()

    def cleanup(self) -> None:
        """Aborta cualquier petición de red o proceso hijo antes de destruir la tarjeta."""
        self._destroyed = True
        if self._thumb_reply is not None:
            self._thumb_reply.abort()
            self._thumb_reply = None
        if self._save_thumb_reply is not None:
            self._save_thumb_reply.abort()
            self._save_thumb_reply = None
        if self.worker and self.worker.is_running():
            self.worker.cancel()

    def remove_card(self) -> None:
        self.cleanup()
        self.parent_manager.remove_card(self)


class LinkConverterWindow(QWidget):
    """Muro de Tarjetas Dinámicas con soporte multi-enlace, playlists y descargas concurrentes."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(t("app_title"))
        self.resize(1040, 740)
        self.setMinimumSize(920, 620)
        self.setAcceptDrops(True)

        self._tm = ThemeManager.instance()
        self._colors = get_app_colors()
        self._settings = QSettings("UnifySuite", "LinkConverter")
        self.network_manager = QNetworkAccessManager(self)

        icon_path = get_asset_path("hub", "UnifySuite.ico")
        if os.path.isfile(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        self.cards: list[DownloadCard] = []
        self.max_concurrent = 3
        self.download_queue: list[DownloadCard] = []
        self._active_meta_workers: list[MetadataWorker] = []

        # Carpeta de salida persistente
        saved_dir = str(self._settings.value("output_dir", "") or "")
        downloads = os.path.join(os.environ.get("USERPROFILE", os.path.expanduser("~")), "Downloads")
        if saved_dir and os.path.isdir(saved_dir):
            self.output_dir = saved_dir
        elif os.path.isdir(downloads):
            self.output_dir = downloads
        else:
            self.output_dir = os.path.expanduser("~")

        self.init_ui()
        self._apply_theme_all()

        QTimer.singleShot(400, self.check_clipboard_on_startup)

    def init_ui(self) -> None:
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(28, 20, 28, 20)
        main_layout.setSpacing(14)

        # ── 1. Header ────────────────────────────────────────────────────────
        header_row = QHBoxLayout()
        title_box = QVBoxLayout()
        self.header_title = QLabel(t("header_title"))
        self.header_desc = QLabel(t("header_subtitle"))
        title_box.addWidget(self.header_title)
        title_box.addWidget(self.header_desc)
        header_row.addLayout(title_box)
        header_row.addStretch()

        self.btn_sound = QPushButton()
        self.btn_sound.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sound.setFixedHeight(34)
        self.btn_sound.clicked.connect(self._toggle_sound)
        header_row.addWidget(self.btn_sound)

        self.btn_theme = QPushButton()
        self.btn_theme.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_theme.setFixedHeight(34)
        self.btn_theme.clicked.connect(self._toggle_theme)
        header_row.addWidget(self.btn_theme)

        self.exit_btn = QPushButton(t("btn_exit"))
        self.exit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.exit_btn.setFixedHeight(34)
        self.exit_btn.clicked.connect(self.close)
        header_row.addWidget(self.exit_btn)
        main_layout.addLayout(header_row)

        # ── 2. Barra de Entrada y Acciones Rápidas ───────────────────────────
        self.input_card = QFrame()
        input_layout = QVBoxLayout(self.input_card)
        input_layout.setSpacing(10)

        entry_row = QHBoxLayout()
        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText(t("input_placeholder"))
        self.url_input.setFixedHeight(44)
        self.url_input.returnPressed.connect(self.add_urls_from_input)
        entry_row.addWidget(self.url_input)

        self.btn_add = QPushButton(t("btn_add_link"))
        self.btn_add.setFixedHeight(44)
        self.btn_add.setFixedWidth(145)
        self.btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add.clicked.connect(self.add_urls_from_input)
        entry_row.addWidget(self.btn_add)
        input_layout.addLayout(entry_row)

        sub_row = QHBoxLayout()
        self.btn_clipboard = QPushButton(t("btn_clipboard"))
        self.btn_clipboard.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clipboard.clicked.connect(self.paste_from_clipboard)
        sub_row.addWidget(self.btn_clipboard)

        self.btn_folder = QPushButton(t("save_in", folder=os.path.basename(self.output_dir) or self.output_dir))
        self.btn_folder.setToolTip(self.output_dir)
        self.btn_folder.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_folder.clicked.connect(self.change_output_folder)
        sub_row.addWidget(self.btn_folder)

        self.btn_open_folder = QPushButton(t("btn_open_folder"))
        self.btn_open_folder.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_folder.clicked.connect(lambda: open_path_in_os(self.output_dir))
        sub_row.addWidget(self.btn_open_folder)

        sub_row.addStretch()

        self.btn_cancel_all = QPushButton(t("btn_cancel_all"))
        self.btn_cancel_all.setVisible(False)
        self.btn_cancel_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel_all.clicked.connect(self.cancel_all_downloads)
        sub_row.addWidget(self.btn_cancel_all)

        self.btn_download_all = QPushButton(t("btn_download_all", count=0))
        self.btn_download_all.setEnabled(False)
        self.btn_download_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_download_all.clicked.connect(self.start_download_all)
        sub_row.addWidget(self.btn_download_all)

        self.btn_clear_done = QPushButton(t("btn_clear_done"))
        self.btn_clear_done.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear_done.clicked.connect(self.clear_completed)
        sub_row.addWidget(self.btn_clear_done)

        input_layout.addLayout(sub_row)

        # Fila de formato global para lotes/playlists
        global_row = QHBoxLayout()
        self.global_fmt_lbl = QLabel(t("global_format_label"))
        global_row.addWidget(self.global_fmt_lbl)

        self.global_type_combo = QComboBox()
        self.global_type_combo.addItems(["MP4", "MKV", "MP3", "M4A", "WAV"])
        self.global_type_combo.currentIndexChanged.connect(self._on_global_type_changed)
        global_row.addWidget(self.global_type_combo)

        self.global_qual_combo = QComboBox()
        self.global_qual_combo.addItems([t("quality_best"), "1080p", "720p", "480p"])
        global_row.addWidget(self.global_qual_combo)

        self.btn_apply_all = QPushButton(t("btn_apply_all"))
        self.btn_apply_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_apply_all.clicked.connect(self.apply_global_format)
        global_row.addWidget(self.btn_apply_all)

        global_row.addStretch()

        self.loading_banner = QLabel(t("loading_metadata"))
        self.loading_banner.setVisible(False)
        global_row.addWidget(self.loading_banner)

        input_layout.addLayout(global_row)
        main_layout.addWidget(self.input_card)

        # ── 3. Muro de Tarjetas Dinámicas ────────────────────────────────────
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)

        self.cards_container = QWidget()
        self.cards_layout = QVBoxLayout(self.cards_container)
        self.cards_layout.setContentsMargins(14, 14, 14, 14)
        self.cards_layout.setSpacing(10)
        self.cards_layout.addStretch()

        self.empty_label = QLabel(t("empty_prompt"))
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cards_layout.insertWidget(0, self.empty_label)

        self.scroll.setWidget(self.cards_container)
        main_layout.addWidget(self.scroll)

        self._update_sound_button()

    def _sub_btn_style(self) -> str:
        c = self._colors
        return f"""
            QPushButton {{
                background-color: {c['bg']};
                color: {c['text_main']};
                border: 1px solid {c['border']};
                border-radius: 8px;
                padding: 6px 12px;
                font-size: 9pt;
                font-weight: 600;
            }}
            QPushButton:hover {{
                border-color: {c['accent']};
            }}
        """

    def _apply_theme_all(self) -> None:
        apply_window_theme(self)
        self._colors = get_app_colors()
        c = self._colors
        accent_txt = c.get("accent_text", "#FFFFFF")

        self.header_title.setStyleSheet(
            f"font-size: 19pt; font-weight: 800; color: {c['text_main']}; letter-spacing: 0.5px;"
        )
        self.header_desc.setStyleSheet(f"color: {c['text_muted']}; font-size: 10pt;")
        self.btn_theme.setText(t("btn_theme_light") if self._tm.is_dark else t("btn_theme_dark"))
        self.btn_theme.setStyleSheet(self._sub_btn_style())
        self.btn_sound.setStyleSheet(self._sub_btn_style())

        self.exit_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                color: {c['text_muted']};
                padding: 4px 14px;
                border-radius: 8px;
                font-weight: 600;
                border: 1px solid {c['border']};
            }}
            QPushButton:hover {{
                background-color: rgba(235, 87, 87, 0.15);
                color: #FF5A5A;
                border-color: rgba(235, 87, 87, 0.4);
            }}
        """)

        self.input_card.setStyleSheet(
            f"background-color: {c['card']}; border: 1px solid {c['border']}; border-radius: 14px; padding: 12px;"
        )
        self.url_input.setStyleSheet(f"""
            QLineEdit {{
                background-color: {c['bg']};
                color: {c['text_main']};
                border: 1.5px solid {c['border']};
                border-radius: 10px;
                padding: 0 14px;
                font-size: 11pt;
            }}
            QLineEdit:focus {{
                border-color: {c['accent']};
            }}
        """)
        self.btn_add.setStyleSheet(f"""
            QPushButton {{
                background-color: {c['accent']};
                color: {accent_txt};
                border: none;
                border-radius: 10px;
                font-size: 10.5pt;
                font-weight: 700;
            }}
            QPushButton:hover {{
                background-color: {c['accent_hover']};
            }}
        """)

        sub_qss = self._sub_btn_style()
        self.btn_clipboard.setStyleSheet(sub_qss)
        self.btn_folder.setStyleSheet(sub_qss)
        self.btn_open_folder.setStyleSheet(sub_qss)
        self.btn_clear_done.setStyleSheet(sub_qss)
        self.btn_apply_all.setStyleSheet(sub_qss)

        self.btn_download_all.setStyleSheet(f"""
            QPushButton {{
                background-color: #2E7D32;
                color: #FFFFFF;
                border-radius: 8px;
                padding: 6px 16px;
                font-weight: bold;
            }}
            QPushButton:hover {{ background-color: #388E3C; }}
            QPushButton:disabled {{ background-color: {c['border']}; color: {c['text_muted']}; }}
        """)
        self.btn_cancel_all.setStyleSheet("""
            QPushButton {
                background-color: rgba(235, 87, 87, 0.16);
                color: #FF5A5A;
                border: 1px solid #FF5A5A;
                border-radius: 8px;
                padding: 6px 12px;
                font-weight: bold;
            }
            QPushButton:hover { background-color: rgba(235, 87, 87, 0.28); }
        """)

        self.global_fmt_lbl.setStyleSheet(f"color: {c['text_muted']}; font-size: 9pt; font-weight: 600;")
        self.loading_banner.setStyleSheet(f"color: {c['accent']}; font-size: 9pt; font-weight: 700;")

        combo_qss = f"""
            QComboBox {{
                background-color: {c['bg']};
                color: {c['text_main']};
                border: 1px solid {c['border']};
                border-radius: 7px;
                padding: 4px 8px;
                font-size: 8.5pt;
                font-weight: 600;
            }}
            QComboBox QAbstractItemView {{
                background-color: {c['card']};
                color: {c['text_main']};
                border: 1px solid {c['border']};
                selection-background-color: {c['accent']};
                selection-color: #FFFFFF;
            }}
        """
        self.global_type_combo.setStyleSheet(combo_qss)
        self.global_qual_combo.setStyleSheet(combo_qss)

        self.scroll.setStyleSheet(f"""
            QScrollArea {{
                border: 1px solid {c['border']};
                border-radius: 14px;
                background-color: {c['bg']};
            }}
        """)
        self.empty_label.setStyleSheet(
            f"color: {c['text_muted']}; font-size: 11pt; font-weight: 600; padding: 50px;"
        )

        for card in self.cards:
            card.apply_theme()

    def _toggle_theme(self) -> None:
        self._tm.toggle()
        self._apply_theme_all()

    def _toggle_sound(self) -> None:
        SoundManager.instance().toggle()
        self._update_sound_button()

    def _update_sound_button(self) -> None:
        enabled = SoundManager.instance().is_enabled()
        self.btn_sound.setText(t("btn_sound_on") if enabled else t("btn_sound_off"))

    def _on_global_type_changed(self, _idx: int) -> None:
        fmt = self.global_type_combo.currentText().upper()
        self.global_qual_combo.setVisible(fmt in ("MP4", "MKV"))

    def apply_global_format(self) -> None:
        fmt = self.global_type_combo.currentText()
        qual = self.global_qual_combo.currentText()
        for card in self.cards:
            card.apply_global_preset(fmt, qual)

    # ── Drag & Drop de URLs ──────────────────────────────────────────────────
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        mime = event.mimeData()
        if mime and (mime.hasUrls() or mime.hasText()):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        mime = event.mimeData()
        if not mime:
            return
        raw_parts: list[str] = []
        if mime.hasUrls():
            raw_parts.extend(u.toString() for u in mime.urls())
        elif mime.hasText():
            raw_parts.append(mime.text())
        urls = extract_valid_urls("\n".join(raw_parts))
        if urls:
            self._enqueue_urls(urls)
            event.acceptProposedAction()

    # ── Portapapeles y carpetas ──────────────────────────────────────────────
    def check_clipboard_on_startup(self) -> None:
        cb = QApplication.clipboard()
        if not cb:
            return
        urls = extract_valid_urls(cb.text())
        if urls:
            self.url_input.setText(urls[0])

    def paste_from_clipboard(self) -> None:
        cb = QApplication.clipboard()
        if not cb:
            return
        text = cb.text().strip()
        if text:
            self.url_input.setText(text)
            self.add_urls_from_input()

    def change_output_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, t("dlg_select_folder"), self.output_dir)
        if folder:
            self.output_dir = folder
            self._settings.setValue("output_dir", folder)
            self.btn_folder.setText(t("save_in", folder=os.path.basename(folder) or folder))
            self.btn_folder.setToolTip(folder)
            for card in self.cards:
                card.output_dir = folder

    # ── Gestión de enlaces y tarjetas ────────────────────────────────────────
    def add_urls_from_input(self) -> None:
        raw = self.url_input.text().strip()
        if not raw:
            return

        urls = extract_valid_urls(raw)
        if not urls:
            QMessageBox.warning(self, t("dlg_invalid_url_title"), t("dlg_invalid_url_msg"))
            return

        self.url_input.clear()
        self._enqueue_urls(urls)

    def _enqueue_urls(self, urls: list[str]) -> None:
        existing_urls = {c.item.url for c in self.cards}
        new_urls = [u for u in urls if u not in existing_urls]
        if not new_urls:
            return

        self.empty_label.setVisible(False)
        for u in new_urls:
            self._fetch_and_create_card(u)

    def _update_loading_banner(self) -> None:
        self.loading_banner.setVisible(len(self._active_meta_workers) > 0)

    def _fetch_and_create_card(self, url: str) -> None:
        meta_worker = MetadataWorker(url, parent=self)
        self._active_meta_workers.append(meta_worker)
        self._update_loading_banner()

        def on_info_ready(items: list[MediaItem]) -> None:
            if len(items) > 1:
                reply = QMessageBox.question(
                    self,
                    t("dlg_playlist_title"),
                    t("dlg_playlist_msg", count=len(items)),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if reply == QMessageBox.StandardButton.Yes:
                    for it in items:
                        self._add_card(it)
                else:
                    self._add_card(items[0])
            elif items:
                self._add_card(items[0])

        def on_info_error(err: str) -> None:
            p_name, p_icon, c_type, a_types = detect_platform(url)
            fallback_item = MediaItem(
                url=url,
                title=url,
                uploader=t("metadata_fallback", err=err),
                duration="",
                thumbnail_url="",
                default_type="audio" if c_type == "audio" else ("image" if c_type == "image" else "video"),
                platform_name=p_name,
                platform_icon=p_icon,
                allow_types=a_types,
            )
            self._add_card(fallback_item)

        def on_meta_finished() -> None:
            if meta_worker in self._active_meta_workers:
                self._active_meta_workers.remove(meta_worker)
            self._update_loading_banner()
            meta_worker.deleteLater()

        meta_worker.finished_info.connect(on_info_ready)
        meta_worker.error.connect(on_info_error)
        meta_worker.finished.connect(on_meta_finished)
        meta_worker.start()

    def _add_card(self, item: MediaItem) -> None:
        if any(c.item.url == item.url for c in self.cards):
            return
        card = DownloadCard(item, self.output_dir, self)
        self.cards.append(card)
        self.cards_layout.insertWidget(len(self.cards) - 1, card)
        self.empty_label.setVisible(False)
        self._update_all_button()

    def remove_card(self, card: DownloadCard) -> None:
        card.cleanup()
        if card in self.download_queue:
            self.download_queue.remove(card)
        if card in self.cards:
            self.cards.remove(card)
            self.cards_layout.removeWidget(card)
            card.deleteLater()
            self._update_all_button()

        if not self.cards and not self._active_meta_workers:
            self.empty_label.setVisible(True)

    def clear_completed(self) -> None:
        completed = [c for c in self.cards if c.is_finished]
        for card in completed:
            card.cleanup()
            self.remove_card(card)

    def _update_all_button(self) -> None:
        pending = [c for c in self.cards if c.can_start]
        active = sum(1 for c in self.cards if c.is_downloading)
        self.btn_download_all.setText(t("btn_download_all", count=len(pending)))
        self.btn_download_all.setEnabled(len(pending) > 0)
        self.btn_cancel_all.setVisible(active > 0 or len(self.download_queue) > 0)

    def start_download_all(self) -> None:
        """Encola todas las tarjetas pendientes sin duplicar las que ya están en cola."""
        for card in self.cards:
            if card.can_start and card not in self.download_queue:
                card.mark_queued()
                self.download_queue.append(card)
        self._pump_queue()

    def cancel_all_downloads(self) -> None:
        self.download_queue.clear()
        for card in list(self.cards):
            if card.is_downloading and card.worker:
                card.worker.cancel()
            elif card.status == DownloadStatus.QUEUED:
                card.status = DownloadStatus.CANCELLED
                card.status_lbl.setText(t("status_cancelled"))
                card._apply_status_label_style()
        self._update_all_button()

    def _pump_queue(self) -> None:
        active_count = sum(1 for c in self.cards if c.is_downloading)
        while active_count < self.max_concurrent and self.download_queue:
            next_card = self.download_queue.pop(0)
            if next_card not in self.cards or not next_card.can_start:
                continue
            next_card.start_download()
            active_count += 1
        self._update_all_button()

    def _on_card_completed(self) -> None:
        self._update_all_button()
        self._pump_queue()

    # ── Cierre seguro ────────────────────────────────────────────────────────
    def closeEvent(self, event) -> None:
        active_cards = [c for c in self.cards if c.is_downloading]
        if active_cards:
            reply = QMessageBox.question(
                self,
                t("dlg_close_confirm_title"),
                t("dlg_close_confirm_msg", count=len(active_cards)),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return

        self.download_queue.clear()
        for mw in list(self._active_meta_workers):
            mw.cancel()
        self._active_meta_workers.clear()

        for card in list(self.cards):
            card.cleanup()

        super().closeEvent(event)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = LinkConverterWindow()
    window.show()
    sys.exit(app.exec())
