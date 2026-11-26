"""Plan and verify two explicit interface changes on enrolled SSH equipment."""

import ipaddress
import json
import re
from hashlib import sha256

from router_snapshot import _huawei_commands, _routeros_commands, routeros_export_partial
from router_ssh import (
    ROUTEROS_INTERFACE_NAME, RouterSSHError, _COMMAND_REJECTED, _VRP_PROMPT,
    _connected, _execute, _huawei_config, _open_session, _read_huawei, _routeros_config,
)


_OPERATIONS = ("set_interface_description", "add_ip_address")
_FAMILIES = {"routeros": (4, 6), "vrp": (4,)}
_HIDDEN = "[omitido]"
_ROS_MARKER = "# Interface SSH: "
_LEGACY_DESCRIPTION = re.compile(r"[\w .,:@()/_+-]{1,80}")
_LEGACY_PRIVATE_WORD = re.compile(r"\b(?:password|passwords|secret|psk|token|credential|senha|credencial)\b", re.I)
_ROS_PATH = re.compile(r"(/[A-Za-z0-9/ -]+?)(?:(?:\s+|/)(add|set)\s+(.+)|\s*$)", re.S)
_ROS_VALUES = re.compile(r'(?:^|\s)([\w-]+)=(?:"((?:[^"\\]|\\.)*)"|([^\s\]]+))', re.S)
_ROS_SELECTOR = re.compile(r"^\[\s*find\b(.*?)\]\s*(.*)$", re.S)
_ROS_ESCAPE = re.compile(r"\\(?:([0-9a-fA-F]{2})|(.))", re.S)
_VRP_NAME = re.compile(r"[A-Za-z][A-Za-z0-9-]{0,59}(?: ?[0-9][A-Za-z0-9./:-]{0,39})?")
_VRP_INTERFACE = re.compile(r"^interface (.+)$", re.I)
_VRP_IP = re.compile(r"^ip address ([0-9.]+) ([0-9.]+)(?:\s+(.*))?$", re.I)
_VRP_IPV6 = re.compile(r"^ipv6 address ([0-9a-fA-F:.]+)(?:/|\s+)([0-9]+)(?:\s|$)", re.I)
_CLI_DENIAL = re.compile(r"^\s*(?:permission denied|no such item|input does not match|"
                         r"invalid value|already have such|parameter error|too many parameters)\b", re.I | re.M)


class RouterChangeError(ValueError):
    """An unsupported or invalid visual change."""

    code = "invalid_change"


def _unescape_routeros(text):
    parts = bytearray()
    offset = 0
    for escape in _ROS_ESCAPE.finditer(text):
        parts.extend(text[offset:escape.start()].encode("utf-8"))
        if escape[1]:
            parts.append(int(escape[1], 16))
        else:
            value = {"n": "\n", "r": "\r", "t": "\t"}.get(escape[2], escape[2])
            parts.extend(value.encode("utf-8"))
        offset = escape.end()
    parts.extend(text[offset:].encode("utf-8"))
    return parts.decode("utf-8", "replace")


def _ros_values(text):
    return {match[1]: _unescape_routeros(match[2]) if match[2] is not None else match[3]
            for match in _ROS_VALUES.finditer(text)}


def _remember_address(addresses, interface, value, secondary=False):
    try:
        address = ipaddress.ip_interface(value)
    except ValueError:
        return
    addresses.add((interface, str(address), secondary))


def _routeros_state(config, interface_names):
    reported = getattr(config, "interfaces", interface_names)
    names = {name: "" for name in reported
             if isinstance(name, str) and ROUTEROS_INTERFACE_NAME.fullmatch(name)} if isinstance(reported, (list, tuple)) else {}
    interfaces = {}
    entries = set()
    references = set()
    addresses = set()
    menu = ""
    for command in _routeros_commands(config.splitlines()):
        line = command.strip().replace("\\\n", " ")
        if line.startswith(_ROS_MARKER) and ROUTEROS_INTERFACE_NAME.fullmatch(line[len(_ROS_MARKER):]):
            names.setdefault(line[len(_ROS_MARKER):], "")
        if line.startswith("/"):
            match = _ROS_PATH.fullmatch(line)
            if not match:
                menu = ""
                continue
            menu = " ".join(re.split(r"[/ ]+", match[1].strip(" /")))
            action, arguments = match.group(2, 3)
        else:
            action, _, arguments = line.partition(" ")
        if action not in {"add", "set"} or not arguments:
            continue
        selector = _ROS_SELECTOR.fullmatch(arguments)
        values = _ros_values(selector[2] if selector else arguments)
        target = _ros_values(selector[1]) if selector else {}
        reference = values.get("interface", "")
        if ROUTEROS_INTERFACE_NAME.fullmatch(reference) and reference not in {"all", "none", "static", "dynamic", "slave"}:
            references.add(reference)
        if menu in {"ip address", "ipv6 address"} and action == "add" and reference:
            _remember_address(addresses, reference, values.get("address", ""))
        if menu == "interface" or (menu.startswith("interface ") and menu.count(" ") == 1 and menu != "interface list"):
            name = values.get("name") or target.get("name") or target.get("default-name") or ""
            if ROUTEROS_INTERFACE_NAME.fullmatch(name):
                if "comment" in values:
                    interfaces[name] = values["comment"]
                entries.add(name)
    # Exact live inventory supersedes references to removed or logical list names.
    for name in names or dict.fromkeys(references | entries):
        names[name] = interfaces.get(name, "")
    return names, addresses


def _vrp_state(config):
    interfaces = {}
    addresses = set()
    active = None
    for line in _huawei_commands(config):
        if not line.strip():
            continue
        if not line[0].isspace():
            match = _VRP_INTERFACE.fullmatch(line.rstrip())
            active = match[1].replace(" ", "") if match and _VRP_NAME.fullmatch(match[1]) else None
            if active:
                interfaces.setdefault(active, "")
            continue
        if not active:
            continue
        value = line.strip()
        if value.lower().startswith("description "):
            interfaces[active] = value.split(maxsplit=1)[1]
        elif match := _VRP_IP.fullmatch(value):
            _remember_address(addresses, active, f"{match[1]}/{match[2]}", "sub" in (match[3] or "").lower().split())
        elif match := _VRP_IPV6.match(value):
            _remember_address(addresses, active, f"{match[1]}/{match[2]}")
    return interfaces, addresses


def _state(platform, config, interface_names=()):
    if not isinstance(config, str):
        return {}, set()
    if platform == "routeros":
        return _routeros_state(config, interface_names)
    if platform in {"vrp", "huawei-olt"}:
        return _vrp_state(config)
    return {}, set()


def change_options(platform, config, *, interface_names=()):
    interfaces, addresses = _state(platform, config, interface_names)
    families = _FAMILIES.get(platform, ())
    options = {
        "interfaces": [{"name": name, "description": description} for name, description in sorted(interfaces.items())],
        "addresses": [{"interface": name, "address": address} for name, address, _ in sorted(addresses)],
        "operations": list(_OPERATIONS) if families else [], "address_families": list(families),
    }
    if platform == "routeros" and isinstance(config, str) and routeros_export_partial(config):
        options["operations"] = []
        options["message"] = "A coleta está parcial. Faça uma nova leitura antes de editar."
    elif platform == "huawei-olt":
        options["message"] = "A OLT Huawei está disponível para consulta. As alterações de interfaces ainda não são suportadas neste perfil."
    return options


def change_state_digest(platform, config):
    interfaces, addresses = _state(platform, config)
    data = json.dumps([sorted(interfaces.items()), sorted(addresses)], ensure_ascii=False).encode("utf-8")
    return sha256(data).hexdigest()


def _description(value):
    if (not isinstance(value, str) or len(value.encode("utf-8", "surrogatepass")) > 80
            or any(not (char.isalnum() or char in " .,:_/@()-+") for char in value)):
        raise RouterChangeError("Use até 80 bytes de letras, números, espaços ou pontuação simples na descrição.")
    return value.strip()


def _legacy_routeros_description(value):
    if not value or (_LEGACY_DESCRIPTION.fullmatch(value) and not _LEGACY_PRIVATE_WORD.search(value)):
        return value
    return _HIDDEN


def _new_address(value, platform, name, addresses):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F:.]+/[0-9]{1,3}", value.strip()):
        raise RouterChangeError("Informe um endereço IP com prefixo CIDR.")
    try:
        address = ipaddress.ip_interface(value.strip())
    except ValueError:
        raise RouterChangeError("Informe um endereço IP com prefixo CIDR válido.") from None
    if address.version not in _FAMILIES[platform]:
        raise RouterChangeError("Este perfil permite adicionar apenas IPv4.")
    if address.ip.is_unspecified or address.ip.is_multicast or (
        address.version == 4 and (int(address.ip) == 2**32 - 1 or
        (address.network.prefixlen < 31 and address.ip in {address.network.network_address, address.network.broadcast_address}))
    ):
        raise RouterChangeError("Informe um endereço que possa ser atribuído a uma interface.")
    existing = [(interface, ipaddress.ip_interface(current), secondary)
                for interface, current, secondary in addresses]
    if any(assigned.ip == address.ip for _, assigned, _ in existing):
        raise RouterChangeError("Este endereço IP já aparece na configuração do equipamento.")
    if platform == "vrp":
        current = [(assigned, secondary) for interface, assigned, secondary in existing if interface == name and assigned.version == 4]
        if not any(not secondary for _, secondary in current):
            raise RouterChangeError("Para adicionar um IPv4 secundário no Huawei VRP, a interface precisa ter um IPv4 principal já configurado.")
        if any(assigned.network.overlaps(address.network) for assigned, _ in current):
            raise RouterChangeError("No Huawei VRP, o IPv4 secundário precisa estar em uma rede diferente dos endereços da interface.")
    return str(address)


def plan_change(platform, config, request, *, state_digest=None, interface_names=(), complete=False):
    if platform not in _FAMILIES:
        raise RouterChangeError("Este perfil SSH ainda não aceita alterações de interfaces.")
    if not isinstance(request, dict) or request.get("operation") not in _OPERATIONS:
        raise RouterChangeError("Selecione uma alteração válida.")
    if platform == "routeros" and isinstance(config, str) and routeros_export_partial(config):
        raise RouterChangeError("Faça uma nova leitura da configuração antes de editar uma coleta parcial.")
    operation = request["operation"]
    name = request.get("interface")
    interfaces, addresses = _state(platform, config, interface_names)
    if not isinstance(name, str) or name not in interfaces:
        raise RouterChangeError("Selecione uma interface encontrada na configuração coletada.")
    if operation == "set_interface_description":
        description = _description(request.get("description"))
        old = interfaces[name]
        if platform == "routeros" and not complete:
            old = _legacy_routeros_description(old)
        if old == description:
            raise RouterChangeError("A interface já tem essa descrição.")
        if platform == "routeros" and not complete and old == _HIDDEN and state_digest is None:
            raise RouterChangeError("Colete novamente a configuração antes de alterar este comentário.")
        before = {"interface": name, "description": old}
        after = {"interface": name, "description": description}
    else:
        before = {"interface": name, "address": None}
        after = {"interface": name, "address": _new_address(request.get("address"), platform, name, addresses)}
    return {"operation": operation, "request": {"operation": operation, **after}, "before": before,
            "after": after, "state_digest": state_digest, "complete": complete}


def _rejected(message="O equipamento recusou a alteração SSH."):
    return RouterSSHError("change_rejected", message)


def _uncertain():
    return RouterSSHError("change_uncertain", "A alteração pode ter sido aplicada. Colete novamente e confira o equipamento antes de tentar outra vez.")


def _routeros_write(client, deadline, plan):
    after = plan["after"]
    interface = after["interface"]
    if plan["operation"] == "set_interface_description":
        command = f'/interface set [find where name="{interface}"] comment="{after["description"]}"'
    else:
        address = ipaddress.ip_interface(after["address"])
        menu = "/ip address" if address.version == 4 else "/ipv6 address"
        extra = " advertise=no" if address.version == 6 else ""
        command = f'{menu} add address={address} interface="{interface}"{extra}'
    output, errors, status = _execute(client, command, deadline)
    response = output + "\n" + errors
    if _COMMAND_REJECTED.search(response) or _CLI_DENIAL.search(response):
        raise _rejected()
    if status not in (0, -1):
        raise _uncertain()


def _vrp_command(channel, deadline, command, prompt=None):
    channel.sendall((command + "\n").encode("utf-8"))
    next_prompt, response = _read_huawei(channel, deadline, _VRP_PROMPT, prompt, include_response=True)
    if _COMMAND_REJECTED.search(response) or _CLI_DENIAL.search(response):
        raise _rejected()
    return next_prompt


def _vrp_write(client, deadline, plan, mark_sent):
    after = plan["after"]
    interface = after["interface"]
    with _open_session(client) as channel:
        channel.get_pty(term="vt100", width=511, height=24)
        channel.invoke_shell()
        user_prompt = _read_huawei(channel, deadline, _VRP_PROMPT)
        if not user_prompt.startswith(b"<"):
            raise _rejected("A sessão Huawei não iniciou no modo de usuário esperado.")
        system_prompt = _vrp_command(channel, deadline, "system-view")
        if system_prompt.startswith((b"[~", b"[*")):
            raise _rejected("Este Huawei usa configuração em duas etapas. O painel não executa alterações nesse modo.")
        if system_prompt != b"[" + user_prompt[1:-1] + b"]":
            raise _rejected("O equipamento não abriu o modo de configuração Huawei esperado.")
        interface_prompt = _vrp_command(channel, deadline, "interface " + interface)
        if interface_prompt.lower() != (system_prompt[:-1] + b"-" + interface.encode("ascii") + b"]").lower():
            raise _rejected("O equipamento não confirmou a interface selecionada no modo de configuração.")
        if plan["operation"] == "set_interface_description":
            description = after["description"]
            command = "description " + description if description else "undo description"
        else:
            address = ipaddress.IPv4Interface(after["address"])
            command = f"ip address {address.ip} {address.network.netmask} sub"
        mark_sent()
        _vrp_command(channel, deadline, command, interface_prompt)


def _verify(platform, previous, config, plan):
    if platform == "routeros" and routeros_export_partial(config):
        raise _uncertain()
    interfaces, addresses = _state(platform, config)
    after = plan["after"]
    if plan["operation"] == "set_interface_description":
        matches = interfaces.get(after["interface"]) == after["description"]
    else:
        _, previous_addresses = _state(platform, previous)
        previous_on_interface = {entry for entry in previous_addresses if entry[0] == after["interface"]}
        matches = ((after["interface"], after["address"], platform == "vrp") in addresses
                   and previous_on_interface.issubset(addresses))
    if not matches:
        raise _uncertain()


def apply_change(*, host, port, username, platform, fingerprint, password=None, plan):
    if platform not in _FAMILIES or not isinstance(plan, dict) or not isinstance(plan.get("request"), dict):
        raise RouterChangeError("Prepare novamente a alteração antes de aplicá-la.")
    sent = False

    def mark_sent():
        nonlocal sent
        sent = True

    try:
        with _connected(host, port, username, platform, fingerprint, password) as (client, deadline):
            def read_config():
                return _routeros_config(client, deadline) if platform == "routeros" else _huawei_config(client, "vrp", deadline)

            current = read_config()
            state_digest = plan.get("state_digest")
            current_digest = change_state_digest(platform, current)
            try:
                current_plan = plan_change(platform, current, plan["request"], state_digest=current_digest,
                                           complete=plan.get("complete", False))
            except RouterChangeError:
                current_plan = None
            if ((state_digest is not None and state_digest != current_digest) or current_plan is None or
                    any(plan.get(key) != current_plan[key] for key in ("operation", "request", "before", "after"))):
                raise RouterSSHError("stale_config", "A configuração mudou desde a coleta. Colete novamente e revise a alteração.")
            if platform == "routeros":
                mark_sent()
                _routeros_write(client, deadline, current_plan)
            else:
                _vrp_write(client, deadline, current_plan, mark_sent)
            updated = read_config()
            _verify(platform, current, updated, current_plan)
            return updated
    except RouterSSHError as error:
        if sent and error.code not in {"change_rejected", "change_uncertain"}:
            raise _uncertain() from None
        raise
