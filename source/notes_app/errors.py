class VaultError(Exception):
    """Сообщение для интерфейса без приватного содержимого."""


class PasswordError(VaultError):
    """Пароль не открывает заголовок."""


class NoteLimitError(VaultError):
    """Текст выходит за пределы формата заметки."""
