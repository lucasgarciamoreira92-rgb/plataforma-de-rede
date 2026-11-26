"""Pinned SSH sessions for explicitly enrolled devices."""

import base64
import binascii
import hashlib
import hmac
import ipaddress
import re
from contextlib import contextmanager
from threading import Event, Lock, Timer
from time import monotonic, sleep


COLLECTION_PLATFORMS = frozenset({"routeros", "vrp", "huawei-olt"})
SUPPORTED_PLATFORMS = COLLECTION_PLATFORMS | {"generic"}
MAX_CONFIG_BYTES = 2 * 1024 * 1024
CONNECT_TIMEOUT = 7
OPERATION_TIMEOUT = 30
TERMINAL_MAX_COLS = 1000
TERMINAL_MAX_ROWS = 500
_DISPLAY_CONFIG = "display current-configuration"
_TERMINAL_ESCAPE = re.compile(rb"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))")
_PAGER = re.compile(rb"-{2,}[ \t]*More(?:[ \t]*\([^\r\n)]*\))?[ \t]*-{2,}", re.I)
_HUAWEI_OPTION = re.compile(rb"\{[ \t]*<cr>[^{}\r\n]{0,240}\}[ \t]*:[ \t]*$", re.I)
_VRP_PROMPT = re.compile(rb"(?:<[-\w./]+>|\[[~*]?[-\w./]+\])")
_OLT_PROMPT = re.compile(rb"[\w.:-]+(?:\([^()\r\n]+\))?[>#]")
_COMMAND_REJECTED = re.compile(
    r"^\s*(?:error\s*:|failure\s*:|%\s*(?:error|invalid|unrecognized)|bad command name|"
    r"syntax error|expected end of command|not enough permissions|permission denied|"
    r"unrecognized command|unknown command|incomplete command|command is not available)", re.I | re.M,
)
_ROUTEROS_EXPORT = re.compile(r"^(?:#.*\bRouterOS\b|/[\w-]+(?:\s|$))", re.I | re.M)
_ROUTEROS_OPTION_REJECTED = re.compile(
    r"^\s*(?:expected end of command|syntax error|unknown argument)", re.I | re.M,
)
ROUTEROS_INTERFACE_NAME = re.compile(r"\w(?:[\w.:/() -]{0,78}[\w.:/()-])?")
_ROUTEROS_INTERFACE_INVENTORY = ':foreach entry in=[/interface find] do={ :put ("Interface SSH: " . [/interface get $entry name]) }'


class RouterSSHError(Exception):
    """A safe message about an SSH operation that could not finish."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class RouterHostKeyUnknown(RouterSSHError):
    """An SSH host key that requires confirmation before authentication."""

    def __init__(self, fingerprint, algorithm):
        super().__init__("host_key_untrusted", "Confirme a chave SSH do equipamento antes de conectar.")
        self.fingerprint = fingerprint
        self.algorithm = algorithm


def normalize_fingerprint(value):
    if isinstance(value, str):
        match = re.fullmatch(r"SHA256:([A-Za-z0-9+/]{43})=?", value.strip())
        if match:
            try:
                digest = base64.b64decode(match[1] + "=", validate=True)
                normalized = base64.b64encode(digest).decode("ascii").rstrip("=")
                if len(digest) == 32 and match[1] == normalized:
                    return "SHA256:" + normalized
            except binascii.Error:
                pass
    raise RouterSSHError("invalid_settings", "Informe a impressão digital da chave SSH no formato SHA256:…")


def _check_settings(host, port, username, platform, password):
    if not isinstance(platform, str) or platform not in SUPPORTED_PLATFORMS:
        raise RouterSSHError("unsupported_platform", "A coleta SSH ainda não está disponível para esta plataforma.")
    if not isinstance(host, str) or not host or len(host) > 253:
        raise RouterSSHError("invalid_settings", "Informe um endereço IP ou nome de host válido.")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        labels = host.rstrip(".").split(".")
        if not all(re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label) for label in labels):
            raise RouterSSHError("invalid_settings", "Informe um endereço IP ou nome de host válido.") from None
    if type(port) is not int or not 1 <= port <= 65535:
        raise RouterSSHError("invalid_settings", "Informe uma porta SSH de 1 a 65535.")
    if not isinstance(username, str) or not 1 <= len(username) <= 128 or not username.isprintable() or not username.strip():
        raise RouterSSHError("invalid_settings", "Informe o usuário SSH.")
    if password is not None and (not isinstance(password, str) or not 1 <= len(password) <= 1024):
        raise RouterSSHError("invalid_settings", "Informe a senha SSH.")


def _expired():
    return RouterSSHError("timeout", "O equipamento não concluiu a operação SSH no tempo limite.")


@contextmanager
def _connected(host, port, username, platform, fingerprint, password, *, keep_open=False):
    _check_settings(host, port, username, platform, password)
    expected = None if fingerprint is None else normalize_fingerprint(fingerprint)
    try:
        import paramiko
    except ImportError:
        raise RouterSSHError(
            "dependency_missing",
            "Execute o lançador com --install-ssh e reabra a plataforma. Veja o LEIA-ME.",
        ) from None

    class PinnedHostKey(paramiko.MissingHostKeyPolicy):
        def missing_host_key(self, client, hostname, key):
            digest = hashlib.sha256(key.asbytes()).digest()
            received = "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")
            if expected is None:
                raise RouterHostKeyUnknown(received, key.get_name())
            if not hmac.compare_digest(expected, received):
                raise RouterSSHError("host_key_mismatch", "A chave SSH do equipamento mudou. Confirme a troca antes de redefinir a chave na ficha.")

    # Keep this client’s known-host lists empty so every connection checks the saved pin.
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(PinnedHostKey())
    expired = Event()

    def abort():
        expired.set()
        transport = client.get_transport()
        if transport is not None:
            transport.close()

    timer = Timer(OPERATION_TIMEOUT, abort)
    timer.daemon = True
    deadline = monotonic() + OPERATION_TIMEOUT
    timer.start()
    handoff = False
    try:
        client.connect(
            hostname=host, port=port, username=username, password=password,
            allow_agent=password is None, look_for_keys=password is None,
            timeout=CONNECT_TIMEOUT, banner_timeout=CONNECT_TIMEOUT,
            auth_timeout=CONNECT_TIMEOUT, channel_timeout=CONNECT_TIMEOUT,
        )
        if expired.is_set():
            raise _expired()
        yield client, deadline
        if keep_open:
            timer.cancel()
            timer.join()
        if expired.is_set():
            raise _expired()
        handoff = keep_open
    except RouterSSHError:
        raise
    except paramiko.AuthenticationException:
        if expired.is_set():
            raise _expired() from None
        raise RouterSSHError("authentication_failed", "A autenticação SSH falhou. Confira o usuário e a senha ou chave local.") from None
    except TimeoutError:
        raise _expired() from None
    except (OSError, EOFError, paramiko.SSHException):
        if expired.is_set():
            raise _expired() from None
        raise RouterSSHError("connection_failed", "Não foi possível concluir a sessão SSH. Confira a rede de gerência e o serviço SSH do equipamento.") from None
    finally:
        timer.cancel()
        if not handoff:
            client.close()


def _append(output, chunk):
    if len(output) + len(chunk) > MAX_CONFIG_BYTES:
        raise RouterSSHError("output_limit", "A resposta SSH excedeu o limite de 2 MiB.")
    output.extend(chunk)


def _open_session(client):
    channel = client.get_transport().open_session(timeout=CONNECT_TIMEOUT)
    channel.settimeout(CONNECT_TIMEOUT)
    return channel


def _terminal_size(cols, rows):
    if (type(cols) is not int or not 1 <= cols <= TERMINAL_MAX_COLS
            or type(rows) is not int or not 1 <= rows <= TERMINAL_MAX_ROWS):
        raise RouterSSHError("invalid_terminal_size", "Informe um tamanho válido para o terminal SSH.")


class SSHTerminal:
    """An interactive SSH byte stream that owns its SSH client and channel."""

    def __init__(self, client, channel, ssh_exception):
        self._client = client
        self._channel = channel
        self._ssh_exception = ssh_exception
        self._closed = False
        self._close_lock = Lock()

    @property
    def closed(self):
        return self._closed or self._channel.closed or bool(self._channel.eof_received)

    def recv_ready(self):
        return not self._closed and self._channel.recv_ready()

    def _io(self, operation, *args, **kwargs):
        try:
            return operation(*args, **kwargs)
        except TimeoutError:
            raise _expired() from None
        except (OSError, EOFError, self._ssh_exception):
            if self.closed:
                raise RouterSSHError("terminal_closed", "A sessão do terminal SSH foi encerrada.") from None
            raise RouterSSHError("terminal_io_failed", "Não foi possível comunicar com o terminal SSH.") from None

    def _require_open(self):
        if self.closed:
            raise RouterSSHError("terminal_closed", "A sessão do terminal SSH foi encerrada.")

    def sendall(self, data):
        self._require_open()
        self._io(self._channel.sendall, data)

    def recv(self, nbytes):
        if self.closed and not self.recv_ready():
            return b""
        return self._io(self._channel.recv, nbytes)

    def resize(self, cols, rows):
        _terminal_size(cols, rows)
        self._require_open()
        self._io(self._channel.resize_pty, width=cols, height=rows)

    def close(self):
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
        try:
            self._channel.close()
        finally:
            self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()


def open_terminal(*, host, port, username, platform, fingerprint=None, password=None, cols, rows):
    """Authenticate, start a native xterm shell and transfer ownership to its caller."""
    _terminal_size(cols, rows)
    with _connected(host, port, username, platform, fingerprint, password, keep_open=True) as (client, _):
        from paramiko import SSHException

        channel = _open_session(client)
        channel.get_pty(term="xterm", width=cols, height=rows)
        channel.set_combine_stderr(True)
        channel.invoke_shell()
        terminal = SSHTerminal(client, channel, SSHException)
    return terminal


def _execute(client, command, deadline):
    output = bytearray()
    errors = bytearray()
    with _open_session(client) as channel:
        channel.exec_command(command)
        while monotonic() < deadline:
            if channel.recv_ready():
                _append(output, channel.recv(32768))
            if channel.recv_stderr_ready():
                _append(errors, channel.recv_stderr(32768))
            if not channel.recv_ready() and not channel.recv_stderr_ready():
                if channel.closed or channel.eof_received:
                    while not channel.exit_status_ready() and monotonic() < deadline:
                        sleep(0.02)
                    if channel.exit_status_ready():
                        return output.decode("utf-8", "replace"), errors.decode("utf-8", "replace"), channel.recv_exit_status()
                    break
                sleep(0.02)
    raise _expired()


def _routeros_config(client, deadline):
    output, errors, status = _execute(client, "/export terse hide-sensitive", deadline)
    if not _ROUTEROS_EXPORT.search(output) and _ROUTEROS_OPTION_REJECTED.search(output + "\n" + errors):
        # Newer RouterOS hides recognized secrets by default and rejects the older switch.
        output, errors, status = _execute(client, "/export terse", deadline)
    if status not in (0, -1) or _COMMAND_REJECTED.search(output + "\n" + errors) or not _ROUTEROS_EXPORT.search(output):
        raise RouterSSHError("command_rejected", "O RouterOS não retornou a exportação. Confira a permissão de leitura do usuário SSH.")
    if deadline - monotonic() > CONNECT_TIMEOUT:
        from paramiko import SSHException

        try:
            inventory, _, inventory_status = _execute(client, _ROUTEROS_INTERFACE_INVENTORY, deadline)
            if inventory_status in (0, -1):
                interfaces = []
                for line in inventory.splitlines():
                    prefix, name = line[:15], line[15:]
                    if prefix == "Interface SSH: " and ROUTEROS_INTERFACE_NAME.fullmatch(name):
                        interfaces.append("# Interface SSH: " + name)
                if interfaces:
                    output = "\n".join((*interfaces, output.strip()))
        except (OSError, EOFError, SSHException, RouterSSHError):
            # An inventory restriction does not prevent collecting the regular export.
            pass
    return output.strip()


def _clean_terminal(data):
    return _TERMINAL_ESCAPE.sub(b"", data).replace(b"\x08", b"").replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def _read_huawei(channel, deadline, prompt_pattern, prompt=None, *, include_response=False):
    output = bytearray()
    last_pager = 0
    continued = False
    while monotonic() < deadline:
        if not channel.recv_ready():
            if channel.closed or channel.eof_received:
                break
            sleep(0.02)
            continue

        chunk = channel.recv(32768)
        if not chunk:
            break
        _append(output, chunk)
        start = max(0, len(output) - 512)
        tail = bytes(output[start:])
        for marker in _PAGER.finditer(tail):
            if start + marker.end() > last_pager:
                channel.sendall(b" ")
                last_pager = start + marker.end()

        last_line = _clean_terminal(tail).rstrip().rsplit(b"\n", 1)[-1].strip()
        if _HUAWEI_OPTION.search(last_line) and not continued:
            channel.sendall(b"\n")
            continued = True
        elif (prompt is None and prompt_pattern.fullmatch(last_line)) or (prompt is not None and last_line == prompt):
            if prompt is None and not include_response:
                return last_line
            text = _PAGER.sub(b"", _clean_terminal(output)).decode("utf-8", "replace")
            return (last_line, text) if include_response else text

    if monotonic() >= deadline:
        raise _expired()
    raise RouterSSHError("incomplete_output", "A sessão SSH terminou antes de retornar a configuração completa.")


def _huawei_config(client, platform, deadline):
    prompt_pattern = _OLT_PROMPT if platform == "huawei-olt" else _VRP_PROMPT
    with _open_session(client) as channel:
        channel.get_pty(term="vt100", width=511, height=24)
        channel.invoke_shell()
        prompt = _read_huawei(channel, deadline, prompt_pattern)
        channel.sendall((_DISPLAY_CONFIG + "\n").encode("ascii"))
        output = _read_huawei(channel, deadline, prompt_pattern, prompt)
    lines = [line for line in output.splitlines() if line.strip()]
    prompt_text = prompt.decode("utf-8", "replace")
    lines = [line for line in lines if line.strip() not in {
        prompt_text, _DISPLAY_CONFIG, prompt_text + _DISPLAY_CONFIG, "Command:",
    } and not _HUAWEI_OPTION.search(line.encode("utf-8"))]
    text = "\n".join(lines).strip()
    if not text or _COMMAND_REJECTED.search(text) or not re.search(r"^\s*(?:#\s*$|return\s*$|\[[^\]\n]+\]\s*$)", text, re.I | re.M):
        raise RouterSSHError("command_rejected", "O equipamento Huawei não retornou a configuração. Confira o perfil e se a conta permite consultar a configuração ativa.")
    return text


def test_connection(*, host, port, username, platform, fingerprint=None, password=None):
    """Verify the pinned host and credentials without opening a CLI channel."""
    with _connected(host, port, username, platform, fingerprint, password):
        pass


def collect_config(*, host, port, username, platform, fingerprint=None, password=None):
    """Return the raw running configuration from the platform’s fixed read command."""
    if platform not in COLLECTION_PLATFORMS:
        raise RouterSSHError("unsupported_platform", "Use o Console SSH para consultar a configuração deste equipamento.")
    with _connected(host, port, username, platform, fingerprint, password) as (client, deadline):
        if platform == "routeros":
            return _routeros_config(client, deadline)
        return _huawei_config(client, platform, deadline)
