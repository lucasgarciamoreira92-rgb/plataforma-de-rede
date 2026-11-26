"""Prepare an SSH configuration snapshot for local display and storage."""

import re
from collections import Counter

from router_ssh import ROUTEROS_INTERFACE_NAME


class SnapshotError(ValueError):
    """The SSH response did not contain a usable configuration."""


TERMINAL_ESCAPE = re.compile(
    r"(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)"
    r"|(?:\x1b[PX^_]|[\x90\x98\x9e\x9f])[^\x1b\x9c]*(?:\x1b\\|\x9c)"
    r"|(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]"
    r"|\x1b[ -/]*[@-Z\\-_]"
)
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]|\r(?!\n)")

ROUTEROS_HEADER = re.compile(r"^#.*\bby\s+RouterOS\b", re.I)
ROUTEROS_PARTIAL = re.compile(r"^[ \t]*#[ \t]*error[ \t]+exporting\b", re.I | re.M)
ROUTEROS_PATH = re.compile(r"^/([\w-]+(?:[ /]+[\w-]+)*)(?:\s|$)")
ROUTEROS_ACTIONS = {"add", "set", "remove", "enable", "disable", "rename", "move"}
ROUTEROS_SECTIONS = (
    ("Entradas de VLAN", re.compile(r"^interface (?:vlan|bridge vlan)$")),
    ("Entradas de interfaces", re.compile(r"^interface(?:\s|$)")),
    ("Endereços IP", re.compile(r"^ip(?:v6)? address$")),
    ("Rotas estáticas", re.compile(r"^ip(?:v6)? route$")),
    ("Entradas de BGP", re.compile(r"^routing bgp(?:\s|$)")),
    ("Entradas de OSPF", re.compile(r"^routing ospf(?:-v3)?(?:\s|$)")),
    ("Regras de firewall", re.compile(r"^ip(?:v6)? firewall (?:filter|nat|mangle|raw)$")),
    ("Entradas de DHCP", re.compile(r"^ip(?:v6)? dhcp-[\w-]+(?:\s|$)")),
)

HUAWEI_BANNER = re.compile(r"^(?:header|banner)\s+(?:login|shell)\s+information\s+(.)(.*)$", re.I)
HUAWEI_APPLIED = re.compile(r"^([ \t]*)~(?=[a-z])", re.I)
HUAWEI_PEER_KEY = re.compile(r"^(?:rsa|dsa|ecc) peer-public-key\s+(?!end\b)", re.I)
HUAWEI_KEY_BLOCK = re.compile(
    r"^(?:public-key-code begin\b|pki (?:certificate|import-certificate)\s|ssh (?:public-key|private-key)\s)", re.I
)
HUAWEI_KEY_END = re.compile(r"^(?:(?:public-key-code|certificate|certification-code) end|quit)\b", re.I)
PEM_START = re.compile(r"-----BEGIN [A-Z0-9 ]+-----")
PEM_END = re.compile(r"-----END [A-Z0-9 ]+-----")
HUAWEI_MARKER = re.compile(
    r"^(?:\[(?:V\d+[A-Z\d.-]+|(?:MA|EA)\d+[\w.: -]*|[a-z][\w-]*-config)\](?:\s|$)"
    r"|!\s*(?:Software )?Version\b|(?:sysname|interface|vlan(?:if)?|aaa|bgp|ospf|"
    r"acl|dhcp|ipv6? route-static|service-port|ont-lineprofile|ont-srvprofile|"
    r"return)\b)",
    re.I,
)
HUAWEI_SECTIONS = (
    ("Entradas de VLAN", re.compile(r"^vlan\s+(?:batch\s+)?\d", re.I)),
    ("Entradas de interfaces", re.compile(r"^interface\s+", re.I)),
    ("Endereços IP", re.compile(r"^(?:ip|ipv6) address\s+", re.I)),
    ("Rotas estáticas", re.compile(r"^(?:ip|ipv6) route-static\s+", re.I)),
    ("Instâncias de BGP", re.compile(r"^bgp\s+\d", re.I)),
    ("Instâncias de OSPF", re.compile(r"^ospf(?:v3)?(?:\s+\d|$)", re.I)),
    ("ACLs e políticas de firewall", re.compile(r"^(?:acl\s|security-policy\b)", re.I)),
    ("Entradas de DHCP", re.compile(r"^(?:dhcp\b|ip pool\s)", re.I)),
    ("ONTs cadastradas", re.compile(r"^ont (?:add|confirm)\s+\d", re.I)),
    ("Portas de serviço", re.compile(r"^service-port\s+", re.I)),
    ("Perfis de OLT", re.compile(r"^(?:ont-lineprofile|ont-srvprofile|dba-profile)\s+", re.I)),
)


def _terminal_text(raw):
    return CONTROL.sub("", TERMINAL_ESCAPE.sub("", raw.replace("\r\n", "\n")))


def _routeros_commands(lines):
    """Keep a continued or quoted CLI statement together before inspecting it."""
    pending = []
    in_quote = False
    brace_depth = 0
    for line in lines:
        if not in_quote and line.lstrip().startswith("#"):
            if pending:
                pending.append(line)
            else:
                yield line
            continue
        pending.append(line)
        escaped = False
        for char in line:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_quote = not in_quote
            elif not in_quote and char == "{":
                brace_depth += 1
            elif not in_quote and char == "}" and brace_depth:
                brace_depth -= 1
        if not escaped and not in_quote and not brace_depth:
            yield "\n".join(pending)
            pending.clear()
    if pending:
        yield "\n".join(pending)


def _count_section(sections, patterns, text):
    for name, pattern in patterns:
        if pattern.search(text):
            sections[name] += 1
            return


def _routeros_summary(lines):
    sections = Counter()
    current_menu = ""
    recognized = False
    for command in _routeros_commands(lines):
        command_text = command.strip()
        if command_text.startswith("#"):
            recognized |= ROUTEROS_HEADER.match(command_text) is not None
            continue
        if not command_text:
            continue
        path = ROUTEROS_PATH.match(command_text)
        has_action = False
        if path:
            words = path[1].replace("/", " ").lower().split()
            action_index = next((index for index, word in enumerate(words)
                                 if word in ROUTEROS_ACTIONS), len(words))
            current_menu = " ".join(words[:action_index])
            has_action = action_index < len(words)
            recognized |= bool(current_menu)
        elif current_menu:
            has_action = command_text.split(maxsplit=1)[0].lower() in ROUTEROS_ACTIONS
        if has_action:
            _count_section(sections, ROUTEROS_SECTIONS, current_menu)
    if not recognized:
        raise SnapshotError("A resposta SSH não trouxe uma configuração legível do RouterOS.")
    return sections


def routeros_export_partial(config):
    return bool(getattr(config, "partial", False) or ROUTEROS_PARTIAL.search(config))


def _huawei_commands(config):
    """Inspect CLI lines without interpreting free-form block contents as commands."""
    banner_delimiter = ""
    in_pem = False
    key_block = ""
    for line in config.splitlines():
        line = HUAWEI_APPLIED.sub(r"\1", line)
        text = line.strip()
        if banner_delimiter:
            if text.endswith(banner_delimiter):
                banner_delimiter = ""
            continue
        if in_pem:
            in_pem = PEM_END.search(text) is None
            continue
        if key_block:
            if (text == "#" or (key_block == "peer" and text.lower().startswith("peer-public-key end"))
                    or (key_block == "code" and HUAWEI_KEY_END.match(text))):
                key_block = ""
            continue
        if banner := HUAWEI_BANNER.match(text):
            if not banner[2].rstrip().endswith(banner[1]):
                banner_delimiter = banner[1]
        elif PEM_START.search(text):
            in_pem = PEM_END.search(text) is None
        elif HUAWEI_PEER_KEY.match(text):
            key_block = "peer"
        elif HUAWEI_KEY_BLOCK.match(text):
            key_block = "code"
        else:
            yield line
            continue
        yield "#"


def _huawei_summary(config):
    sections = Counter()
    recognized = False
    for line in _huawei_commands(config):
        text = line.strip()
        recognized |= HUAWEI_MARKER.match(text) is not None
        _count_section(sections, HUAWEI_SECTIONS, text)
    if not recognized:
        raise SnapshotError("A resposta SSH não trouxe uma configuração legível da Huawei.")
    return sections


def build_snapshot(platform, raw, collected_at):
    config = _terminal_text(raw)
    metadata = {}
    if platform == "routeros":
        counts = _routeros_summary(config.splitlines())
        patterns = ROUTEROS_SECTIONS
        if getattr(raw, "partial", False) or routeros_export_partial(config):
            metadata["partial"] = True
        names = [name for name in getattr(raw, "interfaces", ())
                 if isinstance(name, str) and ROUTEROS_INTERFACE_NAME.fullmatch(name)]
        if names:
            metadata["interface_names"] = list(dict.fromkeys(names))
    elif platform in {"vrp", "huawei-olt"}:
        counts = _huawei_summary(config)
        patterns = HUAWEI_SECTIONS
    else:
        raise SnapshotError("O perfil SSH selecionado não é compatível.")
    return {
        "collected_at": collected_at,
        "config": config,
        "complete": True,
        **metadata,
        "summary": {
            "lines": len(config.splitlines()),
            "sections": [{"name": name, "count": counts[name]}
                         for name, _ in patterns if counts[name]],
        },
    }
