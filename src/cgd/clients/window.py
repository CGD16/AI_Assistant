"""The desktop application: the local page in a window of its own."""

import os
import signal
from importlib.resources import files
from types import FrameType

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QIcon, QPixmap
from PySide6.QtWebEngineCore import (
    QWebEngineNavigationRequest,
    QWebEngineNewWindowRequest,
    QWebEnginePage,
    QWebEnginePermission,
    QWebEngineProfile,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication
from shiboken6 import delete

from cgd.clients.connection import Service


def show(service: Service) -> None:
    """Show the window and return when the user closes it."""
    name = service.status().assistant_name
    # Otherwise complains that no desktop entry is installed, which changes nothing here.
    os.environ.setdefault("QT_LOGGING_RULES", "qt.qpa.services=false")
    app = QApplication([name])
    app.setApplicationName(name)
    app.setDesktopFileName("cgd")
    icon = QPixmap()
    icon.loadFromData(files("cgd").joinpath("web/icon.svg").read_bytes())
    app.setWindowIcon(QIcon(icon))

    start = QUrl(service.login_url())
    profile = QWebEngineProfile()  # keeps nothing on disk; every start signs in again
    view = QWebEngineView()
    page = QWebEnginePage(profile, view)

    def stay(request: QWebEngineNavigationRequest) -> None:
        """Only the local service may be shown in this window, because it is signed in."""
        url = request.url()
        if (url.scheme(), url.host(), url.port()) != (start.scheme(), start.host(), start.port()):
            request.reject()

    def allow_microphone(permission: QWebEnginePermission) -> None:
        """The page only asks after a click on its button. Nothing else is permitted."""
        wanted = (
            permission.permissionType() == QWebEnginePermission.PermissionType.MediaAudioCapture
        )
        origin = permission.origin()
        if wanted and (origin.host(), origin.port()) == (start.host(), start.port()):
            permission.grant()
        else:
            permission.deny()

    page.navigationRequested.connect(stay)
    page.permissionRequested.connect(allow_microphone)
    page.newWindowRequested.connect(_open_in_browser)
    page.titleChanged.connect(view.setWindowTitle)
    view.setPage(page)
    view.resize(1160, 820)
    view.load(start)
    view.show()

    def stop(_signal: int, _frame: FrameType | None) -> None:
        app.quit()

    previous = signal.signal(signal.SIGINT, stop)
    timer = QTimer()  # Python only notices Ctrl+C while its own code runs.
    timer.timeout.connect(_nothing)
    timer.start(200)
    app.exec()
    signal.signal(signal.SIGINT, previous)
    delete(view)  # together with the page, which has to go before its profile


def _nothing() -> None: ...


def _open_in_browser(request: QWebEngineNewWindowRequest) -> None:
    if request.requestedUrl().scheme() in ("http", "https"):
        QDesktopServices.openUrl(request.requestedUrl())
