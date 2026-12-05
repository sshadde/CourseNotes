"""Ключ устройства хранится в диспетчере учётных данных Windows."""

import argparse
from getpass import getpass

from .errors import VaultError
from .sync_protocol import identifier, token_bytes


def _backend():
    from keyring.backends.Windows import WinVaultKeyring

    return WinVaultKeyring()


def _service(device_id: str) -> str:
    return f"CourseNotes/v1/{identifier(device_id)}"


def get_token(device_id: str) -> str:
    try:
        token = _backend().get_password(_service(device_id), device_id)
    except Exception:
        raise VaultError("Диспетчер учётных данных Windows недоступен.") from None
    if token is None:
        raise VaultError("Сохраните ключ доступа для этого устройства.")
    return token


def set_token(device_id: str, token: str) -> None:
    service = _service(device_id)
    token_bytes(token)
    try:
        _backend().set_password(service, device_id, token)
    except Exception:
        raise VaultError("Диспетчер учётных данных Windows не сохранил ключ.") from None


def remove_token(device_id: str) -> None:
    _backend().delete_password(_service(device_id), device_id)


def main():
    parser = argparse.ArgumentParser(
        description="Сохранить или удалить ключ доступа устройства"
    )
    parser.add_argument("action", choices=("set", "remove"))
    parser.add_argument("device_id")
    args = parser.parse_args()
    try:
        if args.action == "set":
            set_token(args.device_id, getpass("Ключ доступа устройства: "))
            print("Ключ сохранён в диспетчере учётных данных Windows.")
        else:
            remove_token(args.device_id)
            print("Ключ удалён.")
    except Exception:
        parser.exit(
            1, "Команда не выполнена. Проверьте ID и доступ к диспетчеру Windows.\n"
        )


if __name__ == "__main__":
    main()
