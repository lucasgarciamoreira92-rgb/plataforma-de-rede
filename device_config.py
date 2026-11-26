"""Local, revisioned VLAN configuration for an explicitly supplied device registry."""

import json
import os
import tempfile
import threading
from copy import deepcopy
from hashlib import sha256


class DeviceConfigError(ValueError):
    """An invalid VLAN configuration request."""


class DeviceConfigNotFound(DeviceConfigError):
    """The requested device has no linked configuration."""


class DeviceConfigConflict(DeviceConfigError):
    """The working revision is no longer current."""


def write_json_atomic(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False
        ) as temporary:
            temporary_path = temporary.name
            json.dump(value, temporary, ensure_ascii=False, indent=2)
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            try:
                os.unlink(temporary_path)
            except FileNotFoundError:
                pass


def _vlan_id(value):
    if type(value) is not int or not 1 <= value <= 4094:
        raise DeviceConfigError("Informe um ID de VLAN inteiro entre 1 e 4094.")
    return value


def _membership(value, ports):
    if not isinstance(value, list) or len(value) > len(ports):
        raise DeviceConfigError("Confira a lista de interfaces da VLAN.")
    seen = set()
    for name in value:
        if not isinstance(name, str) or name not in ports:
            raise DeviceConfigError("Selecione apenas interfaces cadastradas no equipamento.")
        if name in seen:
            raise DeviceConfigError("Uma interface aparece mais de uma vez no mesmo modo de associação.")
        seen.add(name)
    return [port for port in ports if port in seen]


def _vlan(value, ports):
    if not isinstance(value, dict):
        raise DeviceConfigError("Informe os dados da VLAN.")
    vlan_id = _vlan_id(value.get("id"))
    name = value.get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 64 or not name.isprintable():
        raise DeviceConfigError("Informe um nome de VLAN de até 64 caracteres em uma linha.")
    tagged = _membership(value.get("tagged", []), ports)
    untagged = _membership(value.get("untagged", []), ports)
    if set(tagged).intersection(untagged):
        raise DeviceConfigError("Cada interface precisa ficar em apenas um modo nesta VLAN.")
    return {"id": vlan_id, "name": name.strip(), "tagged": tagged, "untagged": untagged}


def _available_untagged(vlan, others):
    untagged = set(vlan["untagged"])
    for other in others:
        if other["id"] != vlan["id"] and untagged.intersection(other["untagged"]):
            raise DeviceConfigError(f"Uma interface selecionada já está sem tag na VLAN {other['id']}.")


class DeviceConfigStore:
    def __init__(self, directory, devices=None):
        self.directory = directory
        self.devices = deepcopy(devices) if devices is not None else {}
        self.lock = threading.Lock()

    def has_device(self, node_id):
        return isinstance(node_id, str) and node_id in self.devices

    def _path(self, node_id):
        encoded_id = sha256(node_id.encode("utf-8")).hexdigest()
        return self.directory / f"{encoded_id}.json"

    def _load(self, node_id):
        if not self.has_device(node_id):
            raise DeviceConfigNotFound("A configuração do equipamento selecionado ainda está indisponível.")
        device = self.devices[node_id]
        result = {key: deepcopy(device.get(key, default)) for key, default in (
            ("vendor", ""), ("model", ""), ("interfaces", []), ("vlans", []),
            ("addresses", []), ("routes", []),
        )}
        result.update(node_id=node_id, revision=1)
        path = self._path(node_id)
        try:
            stored = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return result
        except (OSError, ValueError) as error:
            raise OSError("Falha ao ler a configuração do equipamento.") from error

        try:
            revision = stored["revision"]
            vlans = stored["vlans"]
            if type(revision) is not int or revision < 1 or not isinstance(vlans, list) or len(vlans) > 4094:
                raise ValueError
            ports = [interface["name"] for interface in result["interfaces"]]
            normalized = [_vlan(vlan, ports) for vlan in vlans]
            if len({vlan["id"] for vlan in normalized}) != len(normalized):
                raise ValueError
            used = set()
            for vlan in normalized:
                if used.intersection(vlan["untagged"]):
                    raise ValueError
                used.update(vlan["untagged"])
        except (KeyError, TypeError, ValueError) as error:
            raise OSError("Configuração de equipamento inválida.") from error
        result.update(revision=revision, vlans=sorted(normalized, key=lambda vlan: vlan["id"]))
        return result

    def get(self, node_id):
        with self.lock:
            return self._load(node_id)

    def change(self, request, preview):
        if not isinstance(request, dict):
            raise DeviceConfigError("Envie uma operação de VLAN válida.")
        with self.lock:
            current = self._load(request.get("node_id"))
            revision = request.get("revision")
            if type(revision) is not int or revision < 1:
                raise DeviceConfigError("Informe a revisão consultada antes da alteração.")
            if revision != current["revision"]:
                raise DeviceConfigConflict("A configuração mudou. Recarregue o equipamento e confira a alteração.")

            operation = request.get("operation")
            if operation not in ("create", "update", "delete"):
                raise DeviceConfigError("Selecione criar, editar ou excluir uma VLAN.")
            existing = {vlan["id"]: vlan for vlan in current["vlans"]}
            ports = [interface["name"] for interface in current["interfaces"]]
            before = after = None
            if operation == "create":
                after = _vlan(request.get("vlan"), ports)
                vlan_id = after["id"]
                if vlan_id in existing:
                    raise DeviceConfigError("Já existe uma VLAN com esse ID.")
            else:
                vlan_id = _vlan_id(request.get("vlan_id"))
                before = existing.get(vlan_id)
                if before is None:
                    raise DeviceConfigError("A VLAN selecionada não está mais na configuração.")
                if operation == "update":
                    after = _vlan(request.get("vlan"), ports)
                    if after["id"] != vlan_id:
                        raise DeviceConfigError("O ID da VLAN precisa permanecer igual durante a edição.")
            if after is not None:
                _available_untagged(after, existing.values())
            if preview:
                return {"revision": revision, "operation": operation, "before": before, "after": after}

            if after is None:
                del existing[vlan_id]
            else:
                existing[vlan_id] = after
            current.update(revision=revision + 1, vlans=[existing[key] for key in sorted(existing)])
            write_json_atomic(self._path(current["node_id"]), {
                "revision": current["revision"], "vlans": current["vlans"],
            })
            return current
