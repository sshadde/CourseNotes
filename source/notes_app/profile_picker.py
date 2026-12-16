import re
import subprocess
from collections.abc import Callable
from functools import partial
from pathlib import Path
from shutil import rmtree
from tempfile import mkdtemp

from PySide6.QtCore import QLockFile, Qt, QThread, QTimer
from PySide6.QtNetwork import QNetworkInterface
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from keyring.errors import PasswordDeleteError

from .credentials import remove_token
from .errors import VaultError
from .local_sync import (
    LocalService,
    LocalSync,
    read_setup,
    save_device_invitation,
    start_local_sync,
)
from .pairing import Invitation, lan_address, read_link
from .secure_window import SecureWindow
from .storage import VaultStore
from .style import STYLE
from .sync_storage import SyncStore
from .window import label


class ServiceJob(QThread):
    def __init__(self, path: Path, prepare: tuple[Path, str] | None, parent):
        super().__init__(parent)
        self.path = path
        self.prepare = prepare
        self.service: LocalService | None = None
        self.error = ""

    def run(self) -> None:
        try:
            self.service = start_local_sync(self.path, prepare=self.prepare)
        except VaultError as error:
            self.error = str(error)
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
            self.error = "Не удалось запустить локальную синхронизацию."


class InvitationJob(QThread):
    def __init__(
        self, service: LocalService, title: str, output: Path, host: str | None, parent
    ):
        super().__init__(parent)
        self.service = service
        self.title = title
        self.output = output
        self.host = host
        self.error = ""

    def run(self) -> None:
        try:
            save_device_invitation(self.service, self.title, self.output, self.host)
        except VaultError as error:
            self.error = str(error)
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
            self.error = "Не удалось сохранить приглашение."


class ProfilePicker(QMainWindow):
    def __init__(self, data_dir: Path, *, idle_ms: int):
        super().__init__()
        self.data_dir = data_dir.resolve()
        self.idle_ms = idle_ms
        self.profiles_dir = self.data_dir / "profiles"
        self.sync_dir = self.data_dir / "local-sync"
        self.primary_removed = self.data_dir / "primary.removed"
        self.windows: dict[Path, SecureWindow] = {}
        self.hosts: dict[Path, LocalSync] = {}
        self.jobs: dict[Path, ServiceJob] = {}
        self.invitation_job: InvitationJob | None = None
        self.services: dict[Path, LocalService] = {}
        self.service_locks: dict[Path, QLockFile] = {}
        self.monitor = QTimer(self, interval=1000)
        self.monitor.timeout.connect(self._monitor_services)

        self.setWindowTitle("Заметки – профили")
        self.resize(850, 530)
        self.setMinimumSize(735, 370)
        self.setStyleSheet(STYLE)
        panel = QWidget(objectName="access")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(26, 22, 26, 22)
        layout.setSpacing(14)
        layout.addWidget(label("Профили заметок", "brand"))
        layout.addWidget(self._build_profiles(), 1)
        self.setCentralWidget(panel)
        self._refresh_profiles()

    def _build_profiles(self) -> QFrame:
        card = QFrame(objectName="accessCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.addWidget(label("Мои профили", "fieldLabel"))
        self.profile_list = QListWidget()
        self.profile_list.setAccessibleName("Мои профили")
        self.profile_list.itemActivated.connect(lambda _item: self._open_selected())
        self.profile_list.currentItemChanged.connect(self._selected_changed)
        layout.addWidget(self.profile_list)
        self.profile_detail = label("", "muted")
        self.profile_detail.setTextFormat(Qt.TextFormat.PlainText)
        self.profile_detail.setWordWrap(True)
        layout.addWidget(self.profile_detail)
        actions = QHBoxLayout()
        self.open_button = QPushButton("Открыть")
        self.open_button.setProperty("primary", True)
        self.open_button.clicked.connect(self._open_selected)
        new_profile = QPushButton("Новый профиль")
        new_profile.clicked.connect(self._new_profile)
        folder = QPushButton("Выбрать папку…")
        folder.clicked.connect(self._choose_folder)
        self.delete_button = QPushButton("Удалить профиль")
        self.delete_button.clicked.connect(self._delete_selected)
        for button in (self.open_button, new_profile, folder, self.delete_button):
            actions.addWidget(button)
        actions.addStretch()

        self.sync_button = QPushButton("Синхронизация")
        menu = QMenu(self.sync_button)
        self.enable_sync = menu.addAction("Включить синхронизацию")
        self.enable_sync.triggered.connect(self._enable_selected_sync)
        self.invite_device = menu.addAction("Пригласить устройство…")
        self.invite_device.triggered.connect(self._invite_selected)
        self.sync_separator = menu.addSeparator()
        self.join_vault = menu.addAction("Подключиться к хранилищу…")
        self.join_vault.triggered.connect(self._join_vault)
        self.sync_button.setMenu(menu)
        actions.addWidget(self.sync_button)
        layout.addLayout(actions)

        self.profile_status = label("", "accessMessage")
        self.profile_status.setWordWrap(True)
        self.profile_status.hide()
        layout.addWidget(self.profile_status)
        return card

    def _profile_message(self, message: str) -> None:
        self.profile_status.setText(message)
        self.profile_status.setVisible(bool(message))

    def _selected_path(self) -> Path | None:
        item = self.profile_list.currentItem()
        return Path(item.data(Qt.ItemDataRole.UserRole)) if item is not None else None

    def _selected_changed(self) -> None:
        self._profile_message("")
        self._update_actions()

    def _update_actions(self) -> None:
        path = self._selected_path()
        host = self.hosts.get(path)
        linked = path is not None and (path / "connection.json").is_file()
        self.open_button.setEnabled(path is not None)
        self.delete_button.setEnabled(path is not None and self._can_delete(path))
        enable = path is not None and host is None and not linked
        invite = host is not None
        detail = "Локальный профиль"
        if host is not None:
            detail = "Общее хранилище | сервис на этом компьютере"
        elif linked:
            try:
                detail = f"Подключено к хранилищу «{read_link(path).title}»"
            except VaultError as error:
                detail = str(error)
        elif enable and (path / "notes.sqlite3").is_file():
            store = VaultStore(path / "notes.sqlite3")
            try:
                if SyncStore(store, store.header()).state().origin is not None:
                    enable = False
                    detail = "Подключено к сервису синхронизации"
            except VaultError as error:
                enable = False
                detail = str(error)
        self.enable_sync.setVisible(enable)
        self.enable_sync.setEnabled(enable)
        self.invite_device.setVisible(invite)
        self.invite_device.setEnabled(invite and self.invitation_job is None)
        self.sync_separator.setVisible(enable or invite)
        self.profile_detail.setText(detail if path is not None else "")

    def _name(self, path: Path) -> str:
        return "Основной профиль" if path == self.data_dir / "profile" else path.name

    @staticmethod
    def _matches_vault(path: Path, config: LocalSync) -> bool:
        db = path / "notes.sqlite3"
        if not db.is_file():
            return False
        try:
            return VaultStore(db).header().vault_id == config.vault_id
        except VaultError:
            return False

    def _read_hosts(self) -> dict[Path, LocalSync]:
        if not self.sync_dir.is_dir():
            return {}
        hosts = {}
        for folder in self.sync_dir.iterdir():
            if not folder.is_dir():
                continue
            try:
                config = read_setup(folder)
            except VaultError:
                continue
            primary = config.primary.resolve()
            if self._matches_vault(primary, config):
                hosts[primary] = config
        return hosts

    def _refresh_profiles(self, selected: Path | None = None) -> None:
        if selected is None:
            selected = self._selected_path()
        self.profile_list.clear()
        primary = self.data_dir / "profile"
        profiles = {}
        try:
            if primary.exists() or not self.primary_removed.exists():
                profiles[primary] = "Основной профиль"
            for path in self.data_dir.iterdir() if self.data_dir.is_dir() else ():
                if path not in profiles and (path / "notes.sqlite3").is_file():
                    profiles[path.resolve()] = path.name
            if self.profiles_dir.is_dir():
                for path in self.profiles_dir.iterdir():
                    if path.is_dir():
                        profiles[path.resolve()] = path.name
            self.hosts = self._read_hosts()
            for path in self.hosts:
                profiles.setdefault(path, self._name(path))
        except OSError:
            self._profile_message("Не удалось прочитать список профилей.")
        row = 0
        for index, (path, name) in enumerate(profiles.items()):
            item = QListWidgetItem(name)
            item.setData(Qt.ItemDataRole.UserRole, str(path))
            item.setToolTip(str(path))
            self.profile_list.addItem(item)
            if path == selected:
                row = index
        self.profile_list.setCurrentRow(row)
        self._update_actions()

    def _ask_name(self, title: str) -> str | None:
        name, ok = QInputDialog.getText(self, title, "Название профиля")
        if not ok:
            return None
        name = name.strip()
        if not re.fullmatch(r"[^\W_][\w -]{0,39}", name):
            self._profile_message(
                "Укажите название до 40 символов из букв, цифр, пробелов, дефисов или подчёркиваний."
            )
            return None
        return name

    def _new_profile(self) -> None:
        name = self._ask_name("Новый профиль")
        if name is None:
            return
        path = self.profiles_dir / name
        try:
            path.mkdir(parents=True)
        except FileExistsError:
            self._refresh_profiles(path)
            self._profile_message("Профиль с таким названием уже есть.")
            return
        except OSError:
            self._profile_message("Не удалось создать папку профиля.")
            return
        self._refresh_profiles(path)
        self._open_window(path, name)

    def _open_selected(self) -> None:
        path = self._selected_path()
        if path is not None:
            self._open_profile(path, self.profile_list.currentItem().text())

    def _can_delete(self, path: Path) -> bool:
        return (
            path.is_dir()
            and path == path.resolve()
            and path.parent in (self.data_dir, self.profiles_dir)
        )

    def _delete_selected(self) -> None:
        path = self._selected_path()
        if path is None or not self._can_delete(path):
            return
        host = self.hosts.get(path)
        if self.jobs or self.invitation_job is not None:
            self._profile_message("Дождитесь завершения операции синхронизации.")
            return
        warning = (
            "Профиль, его заметки, черновики и настройки на этом компьютере "
            "будут удалены без возможности восстановления в приложении."
        )
        if host is not None:
            warning += "\n\nСервис синхронизации остановится, его локальная база будет удалена."
        dialog = QMessageBox(
            QMessageBox.Icon.Question, "Удалить профиль", warning, parent=self
        )
        dialog.setInformativeText(
            f"Выбран профиль «{self.profile_list.currentItem().text()}»."
        )
        delete = dialog.addButton("Удалить", QMessageBox.ButtonRole.AcceptRole)
        cancel = dialog.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(cancel)
        dialog.setEscapeButton(cancel)
        dialog.exec()
        if dialog.clickedButton() != delete:
            return
        if not self._can_delete(path):
            self._refresh_profiles()
            return
        window = self.windows.get(path)
        if window is not None and not window.close():
            self._profile_message(
                "Дождитесь закрытия окна профиля и повторите удаление."
            )
            return
        lock = QLockFile(str(path / "profile.lock"))
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            self._profile_message(
                "Закройте этот профиль во всех окнах и повторите удаление."
            )
            return
        # Windows refuses to move a directory containing an open lock file.
        lock.unlock()
        service_path = host.directory if host is not None else None
        service_lock = None
        if service_path is not None and service_path not in self.services:
            service_lock = QLockFile(str(service_path) + ".lock")
            service_lock.setStaleLockTime(0)
            if not service_lock.tryLock(0):
                self._profile_message(
                    "Закройте другое окно, управляющее синхронизацией."
                )
                return
        device_id = self._device_to_remove(path, host)
        try:
            if path == self.data_dir / "profile":
                self.primary_removed.touch(exist_ok=True)
            self._remove_profile_folder(path)
            if service_path in self.services:
                self._stop_service(service_path)
            if service_path is not None:
                self._remove_service_data(service_path)
        except OSError:
            self._refresh_profiles()
            self._profile_message(
                "Не удалось завершить удаление. Проверьте доступ к папке данных."
            )
            return
        finally:
            if service_lock is not None:
                service_lock.unlock()
        self._refresh_profiles()
        if device_id is not None:
            try:
                remove_token(device_id)
            except PasswordDeleteError:
                pass  # The device key is already absent.
            except Exception:
                self._profile_message(
                    "Профиль удалён. Windows не удалось удалить ключ подключения."
                )
                return
        self._profile_message("Профиль удалён.")

    @staticmethod
    def _device_to_remove(path: Path, host: LocalSync | None) -> str | None:
        if host is not None:
            return host.owner_id
        if (path / "connection.json").is_file():
            try:
                return read_link(path).connection.device_id
            except VaultError:
                pass
        return None

    def _remove_profile_folder(self, path: Path) -> None:
        staging = Path(mkdtemp(prefix=".remove-profile-", dir=self.data_dir))
        moved = staging / path.name
        try:
            path.rename(moved)
            rmtree(moved)
        except OSError:
            if moved.exists():
                moved.rename(path)
            raise
        finally:
            if not moved.exists():
                staging.rmdir()

    def _remove_service_data(self, path: Path) -> None:
        if path != path.resolve() or path.parent != self.sync_dir:
            raise OSError("Путь к сервису перенаправлен.")
        rmtree(path)

    def _choose_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Выберите папку профиля", str(self.data_dir)
        )
        if not folder:
            return
        path = Path(folder).resolve()
        if not (path / "notes.sqlite3").is_file():
            self._profile_message(
                "Выберите папку существующего профиля с notes.sqlite3."
            )
            return
        self._profile_message("")
        self._open_profile(path, self._name(path))

    def _open_profile(self, path: Path, name: str) -> None:
        config = self.hosts.get(path)
        if config is None:
            if (path / "connection.json").is_file():
                self._open_linked(path, name)
                return
            ca = path.parent / "tls" / "ca.pem"
            self._open_window(path, name, ca=ca if ca.is_file() else None)
            return
        if not self._matches_vault(path, config):
            self._profile_message("Не найдена база данных исходного профиля.")
            return
        first_open = path not in self.windows
        window = self._open_window(
            path, name, connection=config.connection(), ca=config.ca
        )
        if first_open:
            window.exchange_succeeded.connect(
                partial(self._mark_ready, config.directory)
            )
        self._start_service(config.directory)

    def _open_linked(self, path: Path, name: str) -> None:
        try:
            profile = read_link(path)
        except VaultError as error:
            self._profile_message(str(error))
            return
        for owner, config in self.hosts.items():
            if config.vault_id == profile.connection.vault_id and self._matches_vault(
                owner, config
            ):
                self._start_service(config.directory)
                break
        self._open_window(
            path,
            name,
            connection=profile.connection,
            ca=path / "connection-ca.pem",
            join=True,
        )

    def _open_window(self, path: Path, name: str, **options) -> SecureWindow:
        path = path.resolve()
        existing = self.windows.get(path)
        if existing is not None:
            existing.setWindowState(
                existing.windowState() & ~Qt.WindowState.WindowMinimized
            )
            existing.raise_()
            existing.activateWindow()
            return existing
        window = SecureWindow(path, idle_ms=self.idle_ms, **options)
        window.setWindowTitle(f"Заметки – {name}")
        window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        window.closed.connect(lambda: self.windows.pop(path, None))
        self.windows[path] = window
        window.show()
        return window

    def _enable_selected_sync(self) -> None:
        path = self._selected_path()
        if path is None or path in self.hosts:
            return
        window = self.windows.get(path)
        if window is None or window.editor is None:
            self._profile_message("Сначала откройте и разблокируйте выбранный профиль.")
            return
        notes = window.editor.notes
        try:
            if notes.sync.state().origin is not None:
                self._profile_message("Этот профиль уже подключён к сервису.")
                return
        except VaultError as error:
            self._profile_message(str(error))
            return
        vault_id = notes.header.vault_id
        self._start_service(
            self.sync_dir / vault_id,
            partial(self._enable_completed, path),
            prepare=(path, vault_id),
        )

    def _enable_completed(self, path: Path, service: LocalService) -> None:
        self._refresh_profiles(path)
        window = self.windows.get(path)
        if window is not None:
            config = service.config
            window.exchange_succeeded.connect(
                partial(self._mark_ready, config.directory)
            )
            window.enable_connection(config.connection(), config.ca)
        self._profile_message(
            "Синхронизация включена. Дождитесь сообщения «Обмен выполнен» в редакторе."
        )

    def _mark_ready(self, path: Path) -> None:
        service = self.services.get(path)
        if service is not None:
            service.header_ready = True

    def _invite_selected(self) -> None:
        path = self._selected_path()
        config = self.hosts.get(path)
        if (
            config is not None
            and self.invite_device.isEnabled()
            and self._matches_vault(path, config)
        ):
            self._start_service(config.directory, self._choose_invitation)

    def _choose_invitation(self, service: LocalService) -> None:
        if not service.header_ready:
            self._profile_message(
                "Откройте хранилище и дождитесь сообщения «Обмен выполнен»."
            )
            return
        local = "На этом компьютере"
        choices = {local: None}
        flag = QNetworkInterface.InterfaceFlag
        for interface in QNetworkInterface.allInterfaces():
            if not (interface.flags() & flag.IsUp):
                continue
            for entry in interface.addressEntries():
                try:
                    ip = lan_address(entry.ip().toString())
                except ValueError:
                    continue
                choices[
                    f"В локальной сети · {interface.humanReadableName()} · {ip}"
                ] = ip
        choice, accepted = QInputDialog.getItem(
            self,
            "Пригласить устройство",
            "Где откроют приглашение?",
            list(choices),
            0,
            False,
        )
        if not accepted:
            return
        output, _ = QFileDialog.getSaveFileName(
            self,
            "Сохранить приглашение для одного устройства",
            str(Path.home() / "Заметки.notesinvite"),
            "Приглашение Заметок (*.notesinvite)",
        )
        if not output:
            return
        path = Path(output)
        if path.suffix.casefold() != ".notesinvite":
            path = path.with_suffix(".notesinvite")
            if path.exists():
                self._profile_message(
                    "Файл с расширением .notesinvite уже существует. Выберите другое имя."
                )
                return
        job = InvitationJob(
            service, self._name(service.config.primary), path, choices[choice], self
        )
        job.finished.connect(self._invitation_finished)
        self.invitation_job = job
        self._update_actions()
        self._profile_message("Готовится приглашение…")
        job.start()

    def _invitation_finished(self) -> None:
        job, self.invitation_job = self.invitation_job, None
        self._update_actions()
        self._profile_message(
            job.error
            or "Приглашение сохранено. Откройте его через «Подключиться к хранилищу»."
        )
        job.deleteLater()

    def _join_vault(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(
            self, "Открыть приглашение", "", "Приглашение Заметок (*.notesinvite)"
        )
        if not filename:
            return
        try:
            invitation = Invitation.read(Path(filename))
        except VaultError as error:
            self._profile_message(str(error))
            return
        name = self._ask_name(f"Подключиться к хранилищу «{invitation.profile.title}»")
        if name is None:
            return
        path = self.profiles_dir / name
        lock = QLockFile(
            str(self.data_dir / f"join-{invitation.profile.connection.device_id}.lock")
        )
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            if not lock.tryLock(0):
                self._profile_message("Это приглашение уже открывается в другом окне.")
                return
            invitation.install(path)
        except FileExistsError:
            self._profile_message(
                "Профиль с таким названием уже есть. Укажите новое название."
            )
            return
        except VaultError as error:
            self._profile_message(str(error))
            return
        except OSError:
            self._profile_message("Не удалось сохранить подключение профиля.")
            return
        finally:
            lock.unlock()
        path = path.resolve()
        self._refresh_profiles(path)
        self._open_linked(path, name)

    def _start_service(
        self,
        path: Path,
        ready: Callable[[LocalService], None] | None = None,
        *,
        prepare: tuple[Path, str] | None = None,
    ) -> None:
        existing = self.services.get(path)
        if existing is not None:
            if existing.process.poll() is None:
                if ready is not None:
                    ready(existing)
                return
            self._stop_service(path)
        if path in self.jobs:
            self._profile_message(
                "Локальная синхронизация запускается. Попробуйте через несколько секунд."
            )
            return
        lock = QLockFile(str(path) + ".lock")
        lock.setStaleLockTime(0)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            self._profile_message("Нет доступа к папке данных приложения.")
            return
        if not lock.tryLock(0):
            if ready is not None:
                self._profile_message(
                    "Управление этим сервисом открыто в другом окне приложения."
                )
            return
        self.service_locks[path] = lock
        job = ServiceJob(path, prepare, self)
        self.jobs[path] = job
        job.finished.connect(partial(self._service_started, path, ready))
        self._profile_message("Запускается локальная синхронизация…")
        job.start()

    def _service_started(
        self, path: Path, ready: Callable[[LocalService], None] | None
    ) -> None:
        job = self.jobs.pop(path)
        service = job.service
        job.deleteLater()
        if service is None:
            self._stop_service(path)
            if job.prepare is not None and path.is_dir():
                self._refresh_profiles()
            self._profile_message(job.error)
            return
        self.services[path] = service
        self.monitor.start()
        self._profile_message(service.network_error)
        if ready is not None:
            ready(service)

    def _stop_service(self, path: Path) -> None:
        service = self.services.pop(path, None)
        if service is not None:
            service.stop()
        self.service_locks.pop(path).unlock()
        if not self.services:
            self.monitor.stop()

    def _monitor_services(self) -> None:
        for path, service in list(self.services.items()):
            if (
                self.invitation_job is not None
                and self.invitation_job.service is service
            ):
                continue
            if service.process.poll() is not None:
                self._stop_service(path)
                self._profile_message(
                    "Локальная синхронизация остановилась. Откройте связанный профиль для повторного запуска."
                )

    def closeEvent(self, event) -> None:
        if (
            self.jobs
            or self.invitation_job is not None
            or not all(window.close() for window in list(self.windows.values()))
        ):
            event.ignore()
            return
        for path in list(self.services):
            self._stop_service(path)
        event.accept()
