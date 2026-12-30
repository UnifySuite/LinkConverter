import sys


# Modo CLI interno para invocar yt-dlp en un QProcess aislado desde el .exe congelado
if len(sys.argv) > 1 and sys.argv[1] == "--ytdlp-cli":
    import yt_dlp

    sys.exit(yt_dlp.main(sys.argv[2:]))

import traceback

from PyQt6.QtCore import QThread
from PyQt6.QtWidgets import QApplication, QMessageBox

from apps.link_converter.link_converter_window import LinkConverterWindow
from core.logging_config import setup_logging
from core.updater import schedule_update_check

logger = setup_logging()


def global_exception_handler(exc_type, exc_value, exc_traceback) -> None:
    err_msg = "".join(traceback.format_exception(exc_type, exc_value, exc_traceback))
    logger.critical("Excepción no controlada:\n%s", err_msg)

    app = QApplication.instance()
    if app and QThread.currentThread() == app.thread():
        msg = QMessageBox()
        msg.setIcon(QMessageBox.Icon.Critical)
        msg.setWindowTitle("Error Fatal")
        msg.setText("Ocurrió un error inesperado.")
        msg.setDetailedText(err_msg)
        msg.exec()


sys.excepthook = global_exception_handler


def main() -> None:
    app = QApplication(sys.argv)
    app.setApplicationName("LinkConverter")
    app.setOrganizationName("UnifySuite")

    window = LinkConverterWindow()
    window.show()
    schedule_update_check(window)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
