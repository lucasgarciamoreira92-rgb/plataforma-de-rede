"""Prepare an SSH configuration snapshot for local display and storage."""

import re
from collections import Counter

from router_ssh import ROUTEROS_INTERFACE_NAME


class SnapshotError(ValueError):
    """The SSH response did not contain a usable configuration."""


REDACTED = "[… conteúdo sensível omitido …]"
TERMINAL_ESCAPE = re.compile(
    r"(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)"
    r"|(?:\x1b[PX^_]|[\x90\x98\x9e\x9f])[^\x1b\x9c]*(?:\x1b\\|\x9c)"
    r"|(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]"
    r"|\x1b[ -/]*[@-Z\\-_]"
)
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
PEM_START = re.compile(r"-----BEGIN [A-Z0-9 ]+-----")
PEM_END = re.compile(r"-----END [A-Z0-9 ]+-----")
URL_CREDENTIALS = re.compile(r"\b[\w+.-]+://[^/\s@]+:[^/\s@]+@", re.I)

ROUTEROS_HEADER = re.compile(r"^#.*\bby\s+RouterOS\s+([\w.\-]+)", re.I)
ROUTEROS_INTERFACE_MARKER = "# Interface SSH: "
ROUTEROS_PATH = re.compile(r"^/([\w-]+(?:[ /]+[\w-]+)*)(?:\s|$)")
ROUTEROS_PRIVATE_MENU = re.compile(
    r"^(?:user(?:\s+ssh-keys)?|ppp secret|snmp community|ip smb users|"
    r"system script|system scheduler|tool netwatch|tool e-mail|tool sms|"
    r"ip hotspot user|routing filter script|certificate|radius|container envs|"
    r"system ntp key|socks users|zerotier)(?:\s|$)"
)
ROUTEROS_PRIVATE = re.compile(
    r"\b(?:[\w-]*(?:password|passphrase|passwd|secret|community|credential|"
    r"pre-?shared-key|private-key|authentication-key|encryption-key|auth-key|"
    r"key-passphrase|access-token|api-key|client-key|enc-key|md5-key|"
    r"management-protection-key|static-key-\d)[\w-]*|"
    r"key|key-val|token|pin|psk|cak|source|on-event|script|show-client-config|"
    r"xauth-user)\s*=",
    re.I,
)
ROUTEROS_COMMENT = re.compile(
    r'\b(comment\s*=\s*)("(?:\\[\s\S]|[^"\\])*"|(?:\\[\s\S]|[^\s\\])+)',
    re.I,
)
ROUTEROS_DESCRIPTION = re.compile(r"[\w .,:@()/_+-]{1,80}")
DESCRIPTION_SECRET_WORD = re.compile(r"\b(?:password|passwords|secret|psk|token|credential|senha|credencial)\b", re.I)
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

HUAWEI_PRIVATE_BLOCK = re.compile(
    r"^(?:(?:rsa|dsa|ecc) peer-public-key\s+(?!end\b)|public-key-code begin\b|"
    r"pki (?:certificate|import-certificate)\s|ssh (?:public-key|private-key)\s)",
    re.I,
)
HUAWEI_PRIVATE_BLOCK_END = re.compile(
    r"^(?:(?:peer-public-key|public-key-code|certificate|certification-code) end|quit)\b", re.I
)
HUAWEI_BANNER = re.compile(r"^(?:header|banner)\s+(?:login|shell)\s+information\s+(.)(.*)$", re.I)
HUAWEI_PRIVATE = re.compile(
    r"\b(?:[\w-]*(?:password|passphrase|passwd|secret|pre-shared-key|private-key|"
    r"authentication-key|encryption-key|auth-key|credential|access-token|api-key)[\w-]*|"
    r"irreversible-cipher|cipher|securityname|community|keystring|key-string|"
    r"lo-id|loid(?:-auth)?|sn-auth|mac-auth|key|token)\b|"
    r"^(?:local-user|snmp-agent (?:usm-user|target-host)|ssh user|"
    r"terminal user|ont (?:tr069-server-profile|pppoe|ipconfig)|ppp (?:chap|pap))\b",
    re.I,
)
HUAWEI_MARKER = re.compile(
    r"^(?:\[(?:V\d+[A-Z\d.-]+|(?:MA|EA)\d+[\w.: -]*|[a-z][\w-]*-config)\]"
    r"|!\s*(?:Software )?Version\b|(?:sysname|interface|vlan(?:if)?|aaa|bgp|ospf|"
    r"acl|dhcp|ipv6? route-static|service-port|ont-lineprofile|ont-srvprofile|"
    r"return)\b)",
    re.I,
)
HUAWEI_SECTION_MARKER = re.compile(r"^(?:\[(?:gpon|epon|[\w-]+-config)\]|<[\w/-]+-config>)$", re.I)
HUAWEI_PROMPT = re.compile(
    r"^(?:[<\[][\w.~*:-]+[>\]]|[\w.-]+(?:\([^()]+\))?#)"
    r"(?:\s*(?:display current-configuration|screen-length 0 temporary|enable|quit))?$",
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


def _terminal_lines(raw):
    raw = raw.replace("\r\n", "\n")
    raw = TERMINAL_ESCAPE.sub("", raw)
    return [CONTROL.sub("", line).rstrip() for line in raw.split("\n")]


def _without_pem(lines):
    inside = False
    for line in lines:
        if not inside and PEM_START.search(line):
            yield REDACTED
            inside = True
        if inside:
            inside = not bool(PEM_END.search(line))
        else:
            yield line


def _routeros_commands(lines):
    """Keep a continued or quoted CLI statement together before inspecting it."""
    pending = []
    in_quote = False
    for line in lines:
        if not pending and line.lstrip().startswith("#"):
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
        if not escaped and not in_quote:
            yield "\n".join(pending)
            pending.clear()
    if pending:
        # A truncated quoted statement cannot be inspected reliably.
        yield REDACTED


def _count_section(sections, patterns, text):
    for name, pattern in patterns:
        if pattern.search(text):
            sections[name] += 1
            return


def routeros_public_description(value):
    if not value or (ROUTEROS_DESCRIPTION.fullmatch(value) and not DESCRIPTION_SECRET_WORD.search(value)):
        return value
    return "[omitido]"


def _routeros_comment(match, menu):
    value = match[2].strip('"')
    if (menu == "interface" or menu.startswith("interface ")) and routeros_public_description(value) == value:
        return match[0]
    return match[1] + '"[omitido]"'


def _routeros(lines):
    visible = []
    sections = Counter()
    current_menu = ""
    private_menu = False
    saw_header = False
    saw_menu = False
    partial = False
    for command in _routeros_commands(lines):
        command_text = command.strip()
        if command_text.startswith("#"):
            header = ROUTEROS_HEADER.match(command_text)
            if header:
                saw_header = True
                visible.append(f"# RouterOS {header[1]}")
            if command_text.startswith(ROUTEROS_INTERFACE_MARKER):
                name = command_text[len(ROUTEROS_INTERFACE_MARKER):]
                if ROUTEROS_INTERFACE_NAME.fullmatch(name):
                    visible.append(command_text)
            partial |= command_text.lower().startswith("#error exporting")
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
            saw_menu |= bool(current_menu)
            is_private = ROUTEROS_PRIVATE_MENU.match(current_menu) is not None
            if is_private:
                if not private_menu:
                    visible.append(REDACTED)
                private_menu = True
                continue
            private_menu = False
        elif not private_menu and current_menu:
            has_action = command_text.split(maxsplit=1)[0].lower() in ROUTEROS_ACTIONS
        elif command_text != REDACTED:
            # Login banners, prompt echoes and statements outside a menu are not export data.
            continue
        if has_action:
            _count_section(sections, ROUTEROS_SECTIONS, current_menu)
        if private_menu:
            continue
        command = ROUTEROS_COMMENT.sub(lambda match: _routeros_comment(match, current_menu), command)
        sensitive = ROUTEROS_PRIVATE.search(command) or URL_CREDENTIALS.search(command)
        visible.append(REDACTED if sensitive else command)
    if not (saw_menu or saw_header) or (partial and not saw_menu):
        raise SnapshotError("A resposta SSH não trouxe uma configuração legível do RouterOS.")
    if partial:
        visible.append("# O roteador informou que parte da configuração não pôde ser exportada.")
    return visible, sections


def _huawei(lines):
    visible = []
    sections = Counter()
    recognized = False
    private_block = False
    banner_delimiter = ""
    omitted_indent = None
    for line in lines:
        text = line.strip()
        if not text:
            continue
        if banner_delimiter:
            if text.endswith(banner_delimiter):
                banner_delimiter = ""
            continue
        if private_block:
            if text == "#" or HUAWEI_PRIVATE_BLOCK_END.match(text):
                private_block = False
            continue
        if HUAWEI_PROMPT.fullmatch(text) and not HUAWEI_SECTION_MARKER.fullmatch(text):
            continue
        if text.startswith("display current-configuration"):
            continue
        recognized |= HUAWEI_MARKER.match(text) is not None
        _count_section(sections, HUAWEI_SECTIONS, text)
        indent = len(line) - len(line.lstrip())
        if omitted_indent is not None and indent > omitted_indent:
            continue
        omitted_indent = None
        if HUAWEI_PRIVATE_BLOCK.match(text):
            visible.append(REDACTED)
            private_block = True
        elif banner := HUAWEI_BANNER.match(text):
            visible.append(REDACTED)
            if not banner[2].rstrip().endswith(banner[1]):
                banner_delimiter = banner[1]
        elif HUAWEI_PRIVATE.search(text) or URL_CREDENTIALS.search(text):
            visible.append(REDACTED)
            omitted_indent = indent
        elif text.startswith("!") and not HUAWEI_MARKER.match(text):
            continue
        else:
            visible.append(line)
    if not recognized:
        raise SnapshotError("A resposta SSH não trouxe uma configuração legível da Huawei.")
    return visible, sections


def build_snapshot(platform, raw, collected_at):
    lines = _without_pem(_terminal_lines(raw))
    if platform == "routeros":
        visible, counts = _routeros(lines)
        patterns = ROUTEROS_SECTIONS
    elif platform in {"vrp", "huawei-olt"}:
        visible, counts = _huawei(lines)
        patterns = HUAWEI_SECTIONS
    else:
        raise SnapshotError("O perfil SSH selecionado não é compatível.")
    config = "\n".join(visible)
    return {
        "collected_at": collected_at,
        "config": config,
        "summary": {
            "lines": len(config.splitlines()),
            "sections": [{"name": name, "count": counts[name]}
                         for name, _ in patterns if counts[name]],
        },
    }
