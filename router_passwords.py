"""Store remembered SSH passwords in the current macOS user's Keychain."""

import ctypes
import os
import sys
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from threading import Lock


_SECURITY_FRAMEWORK = "/System/Library/Frameworks/Security.framework/Security"
_CORE_FOUNDATION = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
_SERVICE_PREFIX = b"io.github.lucasgarciamoreira92-rgb.plataforma-de-rede.ssh."
_USER_KEYCHAIN_DOMAIN = 0
_ITEM_NOT_FOUND = -25300
_DUPLICATE_ITEM = -25299
_PERMISSION_ERRORS = frozenset({-61, -128, -25292, -25293, -25308, -25315})
_VOID = ctypes.c_void_p
_LENGTH = ctypes.c_uint32
_STATUS = ctypes.c_int32


class PasswordStoreError(Exception):
    """A Keychain failure safe to display without exposing a credential."""


def _bind(library, name, result_type, *argument_types):
    function = getattr(library, name)
    function.restype = result_type
    function.argtypes = argument_types
    return function


def _error(status, operation):
    if status in _PERMISSION_ERRORS:
        return PasswordStoreError("O macOS não autorizou o acesso às Chaves. Confira o aviso de permissão ou desbloqueie as chaves de início de sessão.")
    return PasswordStoreError(f"Não foi possível {operation} nas Chaves do macOS.")


def _account_data(account):
    if not isinstance(account, str) or not 1 <= len(account) <= 1024 or "\0" in account:
        raise PasswordStoreError("A identificação da senha SSH é inválida.")
    try:
        return account.encode("utf-8")
    except UnicodeError:
        raise PasswordStoreError("A identificação da senha SSH é inválida.") from None


def _password_data(password):
    if not isinstance(password, str) or not 1 <= len(password) <= 1024 or "\0" in password:
        raise PasswordStoreError("Informe uma senha SSH válida para guardar nas Chaves do macOS.")
    try:
        return bytearray(password, "utf-8")
    except UnicodeError:
        raise PasswordStoreError("Informe uma senha SSH válida para guardar nas Chaves do macOS.") from None


class _MacKeychain:
    def __init__(self, data_dir):
        namespace = sha256(os.fsencode(Path(data_dir).resolve())).hexdigest().encode("ascii")
        self._service = _SERVICE_PREFIX + namespace
        self._lock = Lock()

        try:
            security = ctypes.CDLL(_SECURITY_FRAMEWORK)
            foundation = ctypes.CDLL(_CORE_FOUNDATION)
            ref_out = ctypes.POINTER(_VOID)
            length_out = ctypes.POINTER(_LENGTH)
            text = ctypes.c_char_p
            self._copy_default = _bind(security, "SecKeychainCopyDomainDefault", _STATUS, ctypes.c_int, ref_out)
            self._find = _bind(security, "SecKeychainFindGenericPassword", _STATUS,
                               _VOID, _LENGTH, text, _LENGTH, text, length_out, ref_out, ref_out)
            self._add = _bind(security, "SecKeychainAddGenericPassword", _STATUS,
                              _VOID, _LENGTH, text, _LENGTH, text, _LENGTH, _VOID, ref_out)
            self._update = _bind(security, "SecKeychainItemModifyAttributesAndData", _STATUS, _VOID, _VOID, _LENGTH, _VOID)
            self._delete = _bind(security, "SecKeychainItemDelete", _STATUS, _VOID)
            self._free_data = _bind(security, "SecKeychainItemFreeContent", _STATUS, _VOID, _VOID)
            self._release = _bind(foundation, "CFRelease", None, _VOID)
        except (AttributeError, OSError):
            raise PasswordStoreError("As Chaves do macOS estão indisponíveis nesta instalação.") from None

    @contextmanager
    def _keychain(self):
        keychain = _VOID()
        status = self._copy_default(_USER_KEYCHAIN_DOMAIN, ctypes.byref(keychain))
        try:
            if status or not keychain:
                raise _error(status, "abrir o chaveiro de início de sessão")
            yield keychain
        finally:
            if keychain:
                self._release(keychain)

    def _search(self, keychain, account, length, data, item):
        return self._find(keychain, len(self._service), self._service, len(account), account, length, data, item)

    @contextmanager
    def _item(self, keychain, account):
        # Searching by attributes can locate the item without requesting its secret data.
        item = _VOID()
        status = self._search(keychain, account, None, None, ctypes.byref(item))
        try:
            if status == _ITEM_NOT_FOUND:
                yield None
            elif status or not item:
                raise _error(status, "localizar a senha SSH")
            else:
                yield item
        finally:
            if item:
                self._release(item)

    def has(self, account):
        """Check whether the item exists without requesting its password bytes."""
        account = _account_data(account)
        with self._lock, self._keychain() as keychain, self._item(keychain, account) as item:
            return item is not None

    def get(self, account):
        account = _account_data(account)
        with self._lock, self._keychain() as keychain:
            length = _LENGTH()
            data = _VOID()
            status = self._search(keychain, account, ctypes.byref(length), ctypes.byref(data), None)
            try:
                if status == _ITEM_NOT_FOUND:
                    return None
                if status or not data or not length.value:
                    raise _error(status, "ler a senha SSH")
                return ctypes.string_at(data, length.value).decode("utf-8")
            except UnicodeError:
                raise PasswordStoreError("A senha SSH guardada nas Chaves do macOS não pôde ser lida.") from None
            finally:
                if data:
                    ctypes.memset(data, 0, length.value)
                    self._free_data(None, data)

    def set(self, account, password):
        account = _account_data(account)
        payload = _password_data(password)
        data = (ctypes.c_ubyte * len(payload)).from_buffer(payload)
        try:
            with self._lock, self._keychain() as keychain:
                status = self._add(keychain, len(self._service), self._service, len(account), account,
                                   len(payload), data, None)
                if status == _DUPLICATE_ITEM:
                    with self._item(keychain, account) as item:
                        status = self._update(item, None, len(payload), data) if item else _ITEM_NOT_FOUND
                    if status == _ITEM_NOT_FOUND:
                        status = self._add(keychain, len(self._service), self._service, len(account), account,
                                           len(payload), data, None)
                if status:
                    raise _error(status, "guardar a senha SSH")
        finally:
            ctypes.memset(data, 0, len(payload))

    def delete(self, account):
        account = _account_data(account)
        with self._lock, self._keychain() as keychain, self._item(keychain, account) as item:
            if item is not None:
                status = self._delete(item)
                if status not in (0, _ITEM_NOT_FOUND):
                    raise _error(status, "remover a senha SSH")


def password_store(data_dir):
    """Return the native storage backend when running on macOS."""
    return _MacKeychain(data_dir) if sys.platform == "darwin" else None
