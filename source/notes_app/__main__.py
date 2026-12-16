import argparse
import sys
from pathlib import Path

from PySide6.QtCore import QStandardPaths
from PySide6.QtGui import QColor, QFont, QIcon, QPalette
from PySide6.QtWidgets import QApplication


def _configure_app(app: QApplication) -> None:
    app.setApplicationName("Заметки")
    icon = Path(__file__).with_name("resources") / "course-notes.ico"
    app.setWindowIcon(QIcon(str(icon)))
    app.setStyle("Fusion")
    app.setFont(QFont("Segoe UI", 10))
    palette = app.palette()
    for role, color in (
        (QPalette.ColorRole.Window, "#f9fbfd"),
        (QPalette.ColorRole.WindowText, "#17283e"),
        (QPalette.ColorRole.Base, "#ffffff"),
        (QPalette.ColorRole.Text, "#17283e"),
        (QPalette.ColorRole.PlaceholderText, "#5b7088"),
        (QPalette.ColorRole.Button, "#ffffff"),
        (QPalette.ColorRole.ButtonText, "#17283e"),
        (QPalette.ColorRole.Highlight, "#215bb0"),
        (QPalette.ColorRole.HighlightedText, "#ffffff"),
    ):
        palette.setColor(role, QColor(color))
    app.setPalette(palette)


def main() -> int:
    parser = argparse.ArgumentParser(description="Настольные заметки")
    parser.add_argument("--profile", type=Path, help="Каталог отдельного хранилища")
    parser.add_argument(
        "--lock-after",
        type=int,
        default=300,
        metavar="SECONDS",
        help="Блокировать после указанного времени бездействия",
    )
    parser.add_argument("--sync-url", help="HTTPS-адрес сервиса синхронизации")
    parser.add_argument(
        "--vault-id", help="Идентификатор хранилища при первом подключении"
    )
    parser.add_argument(
        "--device-id", help="Идентификатор устройства при первом подключении"
    )
    parser.add_argument(
        "--vault-info",
        action="store_true",
        help="Показать ID существующего локального хранилища",
    )
    parser.add_argument("--ca", type=Path, help="Доверенный CA сервиса синхронизации")
    parser.add_argument(
        "--join",
        action="store_true",
        help="Подключить чистый профиль к хранилищу сервиса",
    )
    args = parser.parse_args()
    setup = (args.sync_url, args.vault_id, args.device_id)
    if any(setup) and not all(setup):
        parser.error("--sync-url, --vault-id и --device-id указываются вместе")
    if args.join and not all(setup):
        parser.error("--join требует параметров подключения")
    if not 1 <= args.lock_after <= 86_400:
        parser.error("--lock-after должен быть от 1 до 86400 секунд")

    if args.vault_info:
        from .errors import VaultError
        from .storage import VaultStore

        if args.profile is None or any(setup) or args.ca:
            parser.error("--vault-info требует только путь существующего профиля")
        try:
            print(VaultStore(args.profile / "notes.sqlite3").header().vault_id)
        except VaultError as error:
            parser.exit(1, f"{error}\n")
        return 0

    if sys.platform == "win32":
        from ctypes import c_wchar_p, windll

        set_app_id = windll.shell32.SetCurrentProcessExplicitAppUserModelID
        set_app_id.argtypes = [c_wchar_p]
        set_app_id("CourseNotes.Windows.Client")

    app = QApplication(sys.argv[:1])
    _configure_app(app)
    from .secure_window import SecureWindow
    from .sync_transport import Connection

    try:
        connection = Connection.parse(*setup) if all(setup) else None
    except ValueError:
        parser.error("Проверьте HTTPS-адрес и идентификаторы подключения.")

    local_data = QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.GenericDataLocation
    )
    data_dir = Path(local_data) / "CourseNotes"
    if args.profile is None and connection is None and args.ca is None:
        from .profile_picker import ProfilePicker

        window = ProfilePicker(data_dir, idle_ms=args.lock_after * 1000)
        window.show()
    else:
        window = SecureWindow(
            args.profile or data_dir / "profile",
            idle_ms=args.lock_after * 1000,
            connection=connection,
            ca=args.ca,
            join=args.join,
        )
        window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
