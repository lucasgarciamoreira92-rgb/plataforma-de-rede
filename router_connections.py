"""SSH settings, configuration snapshots and reviewed operations for local equipment."""

import ipaddress
import json
import re
import secrets
import threading
import uuid
from datetime import datetime, timezone
from hashlib import sha256
from time import monotonic

from device_config import write_json_atomic
from router_changes import apply_change, change_options, change_state_digest, plan_change
from router_passwords import PasswordStoreError, password_store
from router_snapshot import build_snapshot
from router_ssh import (
    COLLECTION_PLATFORMS, SUPPORTED_PLATFORMS, RouterHostKeyUnknown, RouterSSHError,
    collect_config, normalize_fingerprint, test_connection,
)


DNS_LABEL = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?")
PREVIEW_LIFETIME = 300
MAX_PREVIEWS = 128
HOST_KEY_LIFETIME = 180


class RouterConnectionError(ValueError):
    """Invalid SSH settings or request."""


class RouterConnectionMissing(RouterConnectionError):
    """The selected equipment or its SSH settings are unavailable."""


class RouterConnectionConflict(RouterConnectionError):
    """Another action is in progress or the settings changed during an action."""


class RouterPasswordRequired(RouterConnectionError):
    """The operation requires an explicitly entered password."""


def valid_password(value):
    return isinstance(value, str) and 1 <= len(value) <= 1024 and "\0" not in value


def normalize_connection(request):
    host = request.get("host")
    if not isinstance(host, str) or not 1 <= len(host.strip()) <= 253:
        raise RouterConnectionError("Informe o IP ou o nome DNS do equipamento.")
    host = host.strip()
    if not host.isprintable() or any(char.isspace() for char in host):
        raise RouterConnectionError("Informe apenas o IP ou o nome DNS, sem espaços.")
    try:
        host = str(ipaddress.ip_address(host))
    except ValueError:
        if not all(DNS_LABEL.fullmatch(label) for label in host.rstrip(".").split(".")) or host.endswith(".."):
            raise RouterConnectionError("Informe apenas o IP ou o nome DNS, sem URL ou porta.") from None
        host = host.lower()

    port = request.get("port")
    if type(port) is not int or not 1 <= port <= 65535:
        raise RouterConnectionError("Informe uma porta SSH entre 1 e 65535.")

    username = request.get("username")
    if (
        not isinstance(username, str) or not 1 <= len(username.strip()) <= 128
        or not username.strip().isprintable() or any(char.isspace() for char in username.strip())
    ):
        raise RouterConnectionError("Informe o usuário SSH.")

    platform = request.get("platform")
    if not isinstance(platform, str) or platform not in SUPPORTED_PLATFORMS:
        raise RouterConnectionError("Selecione a plataforma do equipamento.")

    fingerprint = request.get("fingerprint")
    if fingerprint in (None, ""):
        fingerprint = None
    else:
        try:
            fingerprint = normalize_fingerprint(fingerprint)
        except RouterSSHError as error:
            raise RouterConnectionError(str(error)) from error

    auth = request.get("auth")
    if auth not in ("password", "key"):
        raise RouterConnectionError("Selecione senha ou chave SSH local.")

    return {
        "host": host, "port": port, "username": username.strip(),
        "platform": platform, "fingerprint": fingerprint, "auth": auth,
    }


class RouterConnectionStore:
    def __init__(self, directory, layout):
        self.directory = directory
        self.layout = layout
        try:
            self.passwords = password_store(directory.parent)
        except PasswordStoreError:
            self.passwords = None
        self.lock = threading.Lock()
        self.active = {}
        self.previews = {}
        self.host_key_offers = {}
        self.status_cache = {}

    def _require_device(self, node_id):
        if not any(node["id"] == node_id for node in self.layout.load()["nodes"]):
            raise RouterConnectionMissing("Cadastre o equipamento no inventário local para configurar o SSH.")

    def _path(self, node_id):
        key = sha256(node_id.encode("utf-8")).hexdigest()
        return self.directory / f"{key}.json"

    def _load(self, node_id):
        try:
            record = json.loads(self._path(node_id).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"connection": None, "snapshot": None, "revision": None}
        except ValueError as error:
            raise OSError("O registro local de SSH está inválido.") from error
        try:
            connection = normalize_connection(record["connection"])
            snapshot = record["snapshot"]
            revision = record["revision"]
            if not isinstance(revision, str) or (snapshot is not None and not isinstance(snapshot, dict)):
                raise ValueError
            if snapshot is not None and not (
                isinstance(snapshot.get("config"), str)
                and isinstance(snapshot.get("collected_at"), str)
                and isinstance(snapshot.get("summary"), dict)
            ):
                raise ValueError
        except (KeyError, TypeError, ValueError) as error:
            raise OSError("O registro local de SSH está inválido.") from error
        return {"connection": connection, "snapshot": snapshot, "revision": revision}

    @staticmethod
    def _password_account(node_id, connection):
        if not connection or connection["auth"] != "password" or not connection["fingerprint"]:
            return None
        identity = [node_id, connection["host"], connection["port"], connection["username"], connection["fingerprint"]]
        return sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()

    def _password_flags(self, node_id, connection):
        account = self._password_account(node_id, connection)
        available = self.passwords is not None
        saved = False
        if available and account:
            try:
                saved = self.passwords.has(account)
            except PasswordStoreError:
                pass
        return {"can_remember_password": available, "password_saved": saved}

    def _view(self, node_id, record):
        connection = record["connection"]
        snapshot = record["snapshot"]
        if snapshot is not None:
            snapshot = {
                **{key: snapshot[key] for key in ("collected_at", "config", "summary")},
                "complete": snapshot.get("complete") is True,
                "partial": snapshot.get("partial") is True,
            }
        return {"connection": connection, "snapshot": snapshot, **self._password_flags(node_id, connection)}

    def statuses(self, node_ids):
        """Refresh small inventory summaries without repeatedly loading configuration text."""
        with self.lock:
            self.status_cache = {key: value for key, value in self.status_cache.items() if key in node_ids}
            statuses = {}
            for node_id in node_ids:
                configured, collected_at, platform = False, None, None
                try:
                    modified = self._path(node_id).stat().st_mtime_ns
                    cached = self.status_cache.get(node_id)
                    if cached is None or cached[0] != modified:
                        record = self._load(node_id)
                        connection = record["connection"]
                        collected_at = (record["snapshot"] or {}).get("collected_at")
                        cached = (modified, bool(connection), collected_at, connection["platform"] if connection else None)
                        self.status_cache[node_id] = cached
                    _, configured, collected_at, platform = cached
                except FileNotFoundError:
                    self.status_cache.pop(node_id, None)
                except OSError:
                    # The individual SSH view reports a stored record error.
                    configured = True
                statuses[node_id] = {"ssh_configured": configured, "ssh_collected_at": collected_at,
                                     "ssh_platform": platform}
            return statuses

    def get(self, node_id):
        with self.lock:
            self._require_device(node_id)
            record = self._load(node_id)
        return self._view(node_id, record)

    def save(self, node_id, request):
        connection = normalize_connection(request)
        with self.lock:
            self._require_device(node_id)
            record = self._load(node_id)
            previous = record["connection"]
            if previous and (previous["host"], previous["port"]) == (connection["host"], connection["port"]):
                pinned = previous["fingerprint"]
                if pinned and connection["fingerprint"] not in (None, pinned):
                    raise RouterConnectionConflict("Redefina a chave de confiança antes de usar uma chave diferente.")
                connection["fingerprint"] = pinned or connection["fingerprint"]
            if connection != record["connection"]:
                if node_id in self.active:
                    raise RouterConnectionConflict("Aguarde a operação SSH em andamento antes de editar a conexão.")
                record = {"connection": connection, "snapshot": None, "revision": uuid.uuid4().hex}
                self._store(node_id, record)
                self.host_key_offers.pop(node_id, None)
                previous_account = self._password_account(node_id, previous)
                if previous_account != self._password_account(node_id, connection):
                    self._discard_password(previous_account)
        return self._view(node_id, record)

    def offer_host_key(self, node_id, error):
        """Bind a key observed during the reserved connection to its current settings."""
        with self.lock:
            self._require_device(node_id)
            record = self._load(node_id)
            connection = record["connection"]
            if not connection or connection["fingerprint"] is not None:
                raise RouterConnectionConflict("A confiança da conexão mudou. Conecte novamente.")
            now = monotonic()
            self.host_key_offers = {key: offer for key, offer in self.host_key_offers.items() if offer["until"] > now}
            if node_id not in self.host_key_offers and len(self.host_key_offers) >= MAX_PREVIEWS:
                self.host_key_offers.pop(next(iter(self.host_key_offers)))
            token = secrets.token_urlsafe(24)
            self.host_key_offers[node_id] = {"token": token, "revision": record["revision"],
                                              "fingerprint": error.fingerprint, "until": now + HOST_KEY_LIFETIME}
            return {"token": token, "algorithm": error.algorithm, "fingerprint": error.fingerprint,
                    "host": connection["host"], "port": connection["port"]}

    def trust_host_key(self, node_id, token):
        if not isinstance(token, str) or len(token) != 32 or not token.isascii():
            raise RouterConnectionError("Confirme a chave mostrada pelo equipamento.")
        with self.lock:
            self._require_device(node_id)
            record = self._load(node_id)
            offer = self.host_key_offers.get(node_id)
            connection = record["connection"]
            if (not connection or connection["fingerprint"] is not None or not offer
                    or offer["until"] <= monotonic() or offer["revision"] != record["revision"]
                    or not secrets.compare_digest(offer["token"], token)):
                raise RouterConnectionConflict("A confirmação expirou ou a conexão mudou. Conecte novamente.")
            if node_id in self.active:
                raise RouterConnectionConflict("Aguarde a operação SSH em andamento antes de confirmar a chave.")
            record = {"connection": {**connection, "fingerprint": offer["fingerprint"]},
                      "snapshot": None, "revision": uuid.uuid4().hex}
            self._store(node_id, record)
            self.host_key_offers.pop(node_id, None)
        return self._view(node_id, record)

    def forget_host_key(self, node_id):
        with self.lock:
            self._require_device(node_id)
            record = self._load(node_id)
            connection = record["connection"]
            if connection is None:
                raise RouterConnectionMissing("Salve os dados da conexão SSH primeiro.")
            if node_id in self.active:
                raise RouterConnectionConflict("Encerre a sessão SSH antes de redefinir a chave.")
            if connection["fingerprint"] is not None:
                record = {"connection": {**connection, "fingerprint": None},
                          "snapshot": None, "revision": uuid.uuid4().hex}
                self._store(node_id, record)
                self._discard_password(self._password_account(node_id, connection))
            self.host_key_offers.pop(node_id, None)
        return self._view(node_id, record)

    def _discard_password(self, account):
        if self.passwords is not None and account:
            try:
                self.passwords.delete(account)
            except PasswordStoreError:
                # Credentials for the old identity remain out of scope for the new connection.
                pass

    def forget_password(self, node_id):
        with self.lock:
            self._require_device(node_id)
            record = self._load(node_id)
            if node_id in self.active:
                raise RouterConnectionConflict("Encerre a sessão SSH antes de esquecer a senha.")
            account = self._password_account(node_id, record["connection"])
            if self.passwords is not None and account:
                self.passwords.delete(account)
        return self._view(node_id, record)

    def remember_authenticated_password(self, node_id, password, enabled):
        if enabled is not True or not valid_password(password):
            return None
        with self.lock:
            connection = self._load(node_id)["connection"]
            account = self._password_account(node_id, connection)
        if account:
            if self.passwords is None:
                return "O armazenamento de senha nas Chaves do macOS está indisponível."
            try:
                self.passwords.set(account, password)
            except PasswordStoreError as error:
                return str(error)
        return None

    def _store(self, node_id, record):
        write_json_atomic(self._path(node_id), record)
        self.status_cache.pop(node_id, None)

    @staticmethod
    def _target(connection):
        return connection["fingerprint"] or (connection["host"], connection["port"])

    def _operation_settings(self, node_id, connection, password):
        if connection is None:
            raise RouterConnectionMissing("Salve os dados da conexão SSH primeiro.")
        if connection["auth"] == "password":
            if password not in (None, "") and not valid_password(password):
                raise RouterPasswordRequired("Informe a senha SSH para esta operação.")
        else:
            password = None
        target = self._target(connection)
        if node_id in self.active or target in self.active.values() or len(self.active) >= 4:
            raise RouterConnectionConflict("Já há uma operação SSH em andamento. Aguarde e tente novamente.")
        settings = {key: value for key, value in connection.items() if key != "auth"}
        return {**settings, "password": password or None}

    def _resolve_password(self, node_id, connection, settings):
        if connection["auth"] != "password" or settings["password"] is not None:
            return
        account = self._password_account(node_id, connection)
        saved = None
        if self.passwords is not None and account:
            try:
                saved = self.passwords.get(account)
            except PasswordStoreError as error:
                raise RouterPasswordRequired("Não foi possível recuperar a senha das Chaves. Digite a senha SSH.") from error
        if not valid_password(saved):
            raise RouterPasswordRequired("Informe a senha SSH para esta operação.")
        settings["password"] = saved

    def terminal_options(self, node_id):
        with self.lock:
            self._require_device(node_id)
            connection = self._load(node_id)["connection"]
        return {"configured": connection is not None,
                "auth": connection["auth"] if connection else None,
                "platform": connection["platform"] if connection else None,
                **self._password_flags(node_id, connection)}

    def reserve_terminal(self, node_id, password):
        with self.lock:
            self._require_device(node_id)
            connection = self._load(node_id)["connection"]
            settings = self._operation_settings(node_id, connection, password)
            self.active[node_id] = self._target(settings)
        try:
            self._resolve_password(node_id, connection, settings)
        except BaseException:
            self.release_terminal(node_id)
            raise
        return settings

    def release_terminal(self, node_id):
        with self.lock:
            self.active.pop(node_id, None)

    def _record_snapshot(self, node_id, record, raw):
        platform = record["connection"]["platform"]
        collected_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        try:
            snapshot = build_snapshot(platform, raw, collected_at)
            snapshot["change_state_digest"] = change_state_digest(platform, raw)
        except ValueError as error:
            raise RouterSSHError("invalid_config", str(error)) from error
        with self.lock:
            self._require_device(node_id)
            if self._load(node_id)["revision"] != record["revision"]:
                raise RouterConnectionConflict("A conexão foi alterada durante a operação. Tente novamente.")
            record["snapshot"] = snapshot
            self._store(node_id, record)

    def perform(self, node_id, password, *, collect, remember_password=False):
        with self.lock:
            self._require_device(node_id)
            record = self._load(node_id)
            connection = record["connection"]
            settings = self._operation_settings(node_id, connection, password)
            self.active[node_id] = self._target(settings)
        try:
            self._resolve_password(node_id, connection, settings)
            if collect:
                self._record_snapshot(node_id, record, collect_config(**settings))
            else:
                test_connection(**settings)
            warning = self.remember_authenticated_password(node_id, password, remember_password)
            result = (self._view(node_id, record) if collect else
                      {"message": "Conexão SSH autenticada.", **self._password_flags(node_id, connection)})
            if warning:
                result["warning"] = warning
            return result
        except RouterHostKeyUnknown as error:
            error.confirmation = self.offer_host_key(node_id, error)
            raise
        finally:
            with self.lock:
                self.active.pop(node_id)

    @staticmethod
    def _change_options(record):
        connection = record["connection"]
        snapshot = record["snapshot"]
        result = {
            "platform": connection["platform"] if connection else None,
            "auth": connection["auth"] if connection else None,
            "collected_at": snapshot["collected_at"] if snapshot else None,
            "interfaces": [], "addresses": [], "operations": [], "address_families": [],
        }
        if not connection:
            return {**result, "message": "Configure a conexão SSH deste equipamento."}
        if connection["platform"] not in COLLECTION_PLATFORMS:
            return {**result, "message": "Abra o Console SSH para gerenciar este equipamento."}
        if not snapshot:
            return {**result, "message": "Leia a configuração em execução para carregar as interfaces e os endereços."}
        return {**result, **change_options(
            connection["platform"], snapshot["config"], interface_names=snapshot.get("interface_names", ()),
        )}

    def options(self, node_id):
        with self.lock:
            self._require_device(node_id)
            record = self._load(node_id)
        return {**self._change_options(record), **self._password_flags(node_id, record["connection"])}

    def preview(self, node_id, request):
        with self.lock:
            self._require_device(node_id)
            record = self._load(node_id)
            connection = record["connection"]
            snapshot = record["snapshot"]
            if not connection or not snapshot:
                raise RouterConnectionConflict("Leia a configuração do equipamento antes de revisar uma alteração.")
            plan = plan_change(connection["platform"], snapshot["config"], request,
                               state_digest=snapshot.get("change_state_digest"),
                               interface_names=snapshot.get("interface_names", ()),
                               complete=snapshot.get("complete") is True)
            now = monotonic()
            self.previews = {key: value for key, value in self.previews.items() if value["expires"] > now}
            if len(self.previews) >= MAX_PREVIEWS:
                self.previews.pop(next(iter(self.previews)))
            token = secrets.token_urlsafe(24)
            self.previews[token] = {"node_id": node_id, "revision": record["revision"],
                                    "expires": now + PREVIEW_LIFETIME, "plan": plan}
            return {"token": token, "before": plan["before"], "after": plan["after"],
                    "message": "Confira a alteração antes de aplicar no equipamento."}

    def apply(self, node_id, token, password):
        if not isinstance(token, str) or len(token) != 32:
            raise RouterConnectionError("Revise a alteração antes de aplicar.")
        with self.lock:
            self._require_device(node_id)
            record = self._load(node_id)
            preview = self.previews.get(token)
            if (not preview or preview["expires"] <= monotonic() or preview["node_id"] != node_id
                    or preview["revision"] != record["revision"]):
                raise RouterConnectionConflict("A prévia expirou ou a conexão mudou. Revise a alteração novamente.")
            settings = self._operation_settings(node_id, record["connection"], password)
            self.active[node_id] = self._target(settings)
        try:
            self._resolve_password(node_id, record["connection"], settings)
            with self.lock:
                self.previews.pop(token, None)
            updated = apply_change(**settings, plan=preview["plan"])
            try:
                self._record_snapshot(node_id, record, updated)
            except (ValueError, RouterSSHError, OSError) as error:
                raise RouterSSHError(
                    "change_uncertain",
                    "O equipamento confirmou a alteração, mas a leitura local não foi atualizada. Leia a configuração antes de tentar novamente.",
                ) from error
            return {"message": "Alteração aplicada e confirmada na configuração em execução.",
                    "options": {**self._change_options(record), **self._password_flags(node_id, record["connection"])}}
        finally:
            with self.lock:
                self.active.pop(node_id)
