"""Application entrypoint for Click Sync."""

from __future__ import annotations

import sys
from pathlib import Path
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from bandclick.ui.main_window import MainWindow


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("Click Sync")
    app.setWindowIcon(QIcon(str(Path(__file__).resolve().parent.parent.parent / "ClickSync.ico")))
    window = MainWindow()
    window.showMaximized()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
