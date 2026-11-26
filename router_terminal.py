"""In-memory bridge from the local browser to an enrolled device's SSH terminal."""

import base64
import binascii
import re
import secrets
import threading
from time import monotonic, sleep

from router_ssh import RouterHostKeyUnknown, RouterSSHError, open_terminal


MAX_INPUT = 32 * 1024
OUTPUT_CHUNK = 64 * 1024
OUTPUT_HISTORY = 1024 * 1024
POLL_TIMEOUT = 12
BROWSER_TIMEOUT = 90
ENDED_LIMIT = 12
SESSION_ID = re.compile(r"[A-Za-z0-9_-]{43}")


class TerminalRequestError(ValueError):
    """Invalid browser terminal request."""


class TerminalNotFound(TerminalRequestError):
    """A terminal session is unavailable."""


def terminal_size(cols, rows):
    if type(cols) is not int or type(rows) is not int or not 20 <= cols <= 320 or not 5 <= rows <= 160:
        raise TerminalRequestError("Confira o tamanho do console SSH.")
    return cols, rows


def terminal_input(data):
    if not isinstance(data, str) or not 1 <= len(data) <= 4 * ((MAX_INPUT + 2) // 3):
        raise TerminalRequestError("Os dados de entrada do console são inválidos.")
    try:
        value = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise TerminalRequestError("Os dados de entrada do console são inválidos.") from None
    if not 1 <= len(value) <= MAX_INPUT:
        raise TerminalRequestError("Os dados de entrada do console são inválidos.")
    return value


class TerminalSession:
    def __init__(self, channel, release):
        self.channel = channel
        self.release = release
        self.condition = threading.Condition()
        self.input_lock = threading.Lock()
        self.buffer = bytearray()
        self.first = 0
        self.last_seen = monotonic()
        self.ended_at = None
        self.message = None

    def start(self):
        threading.Thread(target=self.read_channel, daemon=True).start()

    def read_channel(self):
        message = "Sessão SSH encerrada pelo equipamento."
        try:
            while True:
                with self.condition:
                    if self.ended_at is not None:
                        return
                    if monotonic() - self.last_seen > BROWSER_TIMEOUT:
                        message = "Sessão SSH encerrada porque o navegador deixou de responder."
                        break
                if self.channel.recv_ready():
                    data = self.channel.recv(OUTPUT_CHUNK)
                    if not data:
                        break
                    with self.condition:
                        self.buffer.extend(data)
                        excess = len(self.buffer) - OUTPUT_HISTORY
                        if excess > 0:
                            del self.buffer[:excess]
                            self.first += excess
                        self.condition.notify_all()
                elif self.channel.closed:
                    break
                else:
                    sleep(0.025)
        except RouterSSHError as error:
            message = str(error)
        except OSError:
            message = "A conexão SSH foi interrompida."
        finally:
            self.close(message)

    def output(self, offset):
        with self.condition:
            if offset > self.first + len(self.buffer):
                raise TerminalRequestError("A posição da leitura do console é inválida.")
            self.last_seen = monotonic()
            self.condition.wait_for(
                lambda: self.ended_at is not None or offset < self.first + len(self.buffer),
                timeout=POLL_TIMEOUT,
            )
            start = max(offset - self.first, 0)
            data = bytes(self.buffer[start:start + OUTPUT_CHUNK])
            current = self.first + start + len(data)
            closed = self.ended_at is not None and current >= self.first + len(self.buffer)
            response = {
                "offset": current, "output": base64.b64encode(data).decode("ascii"),
                "closed": closed, "lost": offset < self.first,
            }
            if closed:
                response["message"] = self.message
            return response

    def _browser_action(self):
        with self.condition:
            if self.ended_at is not None:
                raise TerminalNotFound("A sessão SSH foi encerrada. Abra o console novamente.")
            self.last_seen = monotonic()

    def send(self, data):
        with self.input_lock:
            self._browser_action()
            self.channel.sendall(data)

    def resize(self, cols, rows):
        with self.input_lock:
            self._browser_action()
            self.channel.resize(cols, rows)

    def close(self, message="Sessão SSH encerrada."):
        with self.condition:
            if self.ended_at is not None:
                return
            self.ended_at = monotonic()
            self.message = message
            self.condition.notify_all()
        try:
            self.channel.close()
        finally:
            self.release()


class RouterTerminalStore:
    def __init__(self, connections):
        self.connections = connections
        self.lock = threading.Lock()
        self.sessions = {}
        self.stopped = False

    def options(self, node_id):
        return self.connections.terminal_options(node_id)

    def _trim_ended(self):
        ended = sorted((session.ended_at, token) for token, session in self.sessions.items()
                       if session.ended_at is not None)
        expired = monotonic() - BROWSER_TIMEOUT
        for index, (ended_at, token) in enumerate(ended):
            if ended_at < expired or index < len(ended) - ENDED_LIMIT:
                self.sessions.pop(token)

    def open(self, node_id, password, cols, rows, *, remember_password=False):
        cols, rows = terminal_size(cols, rows)
        with self.lock:
            if self.stopped:
                raise TerminalNotFound("O servidor local está encerrando.")
        settings = self.connections.reserve_terminal(node_id, password)

        def release():
            self.connections.release_terminal(node_id)

        channel = None
        try:
            channel = open_terminal(**settings, cols=cols, rows=rows)
            warning = self.connections.remember_authenticated_password(node_id, password, remember_password)
        except BaseException as error:
            try:
                if channel is not None:
                    channel.close()
                elif isinstance(error, RouterHostKeyUnknown):
                    error.confirmation = self.connections.offer_host_key(node_id, error)
            finally:
                release()
            raise
        session = TerminalSession(channel, release)
        token = secrets.token_urlsafe(32)
        try:
            with self.lock:
                if self.stopped:
                    session.close()
                    raise TerminalNotFound("O servidor local está encerrando.")
                self._trim_ended()
                self.sessions[token] = session
                session.start()
        except RuntimeError:
            self.close(token)
            raise TerminalRequestError("Não foi possível iniciar a leitura do console SSH.") from None
        return {"session_id": token, **({"warning": warning} if warning else {})}

    def _session(self, token):
        if not isinstance(token, str) or not SESSION_ID.fullmatch(token):
            raise TerminalNotFound("A sessão SSH não está disponível.")
        with self.lock:
            self._trim_ended()
            session = self.sessions.get(token)
        if session is None:
            raise TerminalNotFound("A sessão SSH foi encerrada. Abra o console novamente.")
        return session

    def output(self, token, offset):
        if not isinstance(offset, str) or not 1 <= len(offset) <= 16 or not offset.isascii() or not offset.isdecimal():
            raise TerminalRequestError("A posição da leitura do console é inválida.")
        return self._session(token).output(int(offset))

    def send(self, token, data):
        self._session(token).send(terminal_input(data))

    def resize(self, token, cols, rows):
        self._session(token).resize(*terminal_size(cols, rows))

    def close(self, token):
        if not isinstance(token, str) or not SESSION_ID.fullmatch(token):
            raise TerminalNotFound("A sessão SSH não está disponível.")
        with self.lock:
            session = self.sessions.pop(token, None)
        if session is not None:
            session.close()

    def close_all(self):
        with self.lock:
            self.stopped = True
            sessions = list(self.sessions.values())
            self.sessions.clear()
        for session in sessions:
            session.close()
