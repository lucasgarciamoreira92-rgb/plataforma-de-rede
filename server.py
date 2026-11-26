"""Local network map with a manually edited layout and read-only Zabbix data."""

import argparse
import getpass
import json
import math
import os
import re
import subprocess
import sys
import threading
import webbrowser
from datetime import datetime, timezone
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from device_config import DeviceConfigConflict, DeviceConfigError, DeviceConfigNotFound, DeviceConfigStore, write_json_atomic
from router_changes import RouterChangeError
from router_connections import (
    RouterConnectionConflict, RouterConnectionError, RouterConnectionMissing, RouterConnectionStore,
    RouterPasswordRequired,
)
from router_passwords import PasswordStoreError
from router_ssh import RouterHostKeyUnknown, RouterSSHError
from router_terminal import RouterTerminalStore, TerminalNotFound, TerminalRequestError
from zabbix_source import ZabbixError, ZabbixSource, check_result, pending_diagnostics


ROOT = Path(__file__).resolve().parent
STATIC_FILES = {
    "/": ("index.html", "text/html"),
    "/index.html": ("index.html", "text/html"),
    "/styles.css": ("styles.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
    "/router-host-key.js": ("router-host-key.js", "text/javascript"),
    "/device-config.js": ("device-config.js", "text/javascript"),
    "/device-config.css": ("device-config.css", "text/css"),
    "/router-change.js": ("router-change.js", "text/javascript"),
    "/router-change.css": ("router-change.css", "text/css"),
    "/router-terminal.js": ("router-terminal.js", "text/javascript"),
    "/router-terminal.css": ("router-terminal.css", "text/css"),
    "/xterm.js": ("vendor/xterm.js", "text/javascript"),
    "/xterm.css": ("vendor/xterm.css", "text/css"),
}
MAX_BODY = 1024 * 1024
SSH_ROUTE = "/api/device/ssh"
CHANGE_ROUTE = "/api/device/changes"
TERMINAL_ROUTE = "/api/device/terminal"
TERMINAL_POST = {f"{TERMINAL_ROUTE}/{verb}": verb for verb in ("open", "input", "resize", "close")}
IDENTIFIER = re.compile(r"[a-zA-Z0-9_.:-]{1,100}")
LEGACY_SEED_IDS = {
    "demo-edge", "demo-firewall", "demo-core", "demo-north", "demo-olt-n",
    "demo-sw-n", "demo-south", "demo-olt-s", "demo-ap", "demo-zabbix",
}


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class LayoutError(ValueError):
    """An error that can be shown in the editor."""


class LayoutConflict(LayoutError):
    """The current local layout differs from the one loaded by the editor."""


def layout_revision(layout):
    return sha256(json.dumps(layout, sort_keys=True).encode("utf-8")).hexdigest()


def text_value(value, caption, maximum, required=False):
    if not isinstance(value, str):
        raise LayoutError(f"{caption} precisa ser texto.")
    value = value.strip()
    if (required and not value) or len(value) > maximum:
        raise LayoutError(f"Confira {caption.lower()} e o limite de {maximum} caracteres.")
    return value


def identifier(value, caption):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise LayoutError(f"{caption} tem um identificador inválido.")
    return value


def dimension(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise LayoutError(f"As dimensões do mapa precisam estar entre {low} e {high} pixels.")
    return value


def position(value, limit):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= limit:
        raise LayoutError("A posição de um equipamento ficou fora do mapa.")
    return round(value, 2)


def normalized_layout(body):
    if not isinstance(body, dict) or not isinstance(body.get("map"), dict):
        raise LayoutError("Formato do mapa inválido.")
    raw_map = body["map"]
    width = dimension(raw_map.get("width"), 400, 6000)
    height = dimension(raw_map.get("height"), 260, 6000)
    name = text_value(raw_map.get("name"), "Nome do mapa", 120, required=True)
    nodes, links = body.get("nodes"), body.get("links")
    if not isinstance(nodes, list) or not isinstance(links, list):
        raise LayoutError("Equipamentos e conexões precisam ser listas.")
    if len(nodes) > 500 or len(links) > 2000:
        raise LayoutError("Este mapa comporta até 500 equipamentos e 2.000 conexões.")

    unique_nodes = {}
    for node in nodes:
        if not isinstance(node, dict):
            raise LayoutError("Um equipamento está em formato inválido.")
        node_id = identifier(node.get("id"), "Equipamento")
        if node_id in unique_nodes:
            raise LayoutError("Há dois equipamentos com o mesmo identificador.")
        clean = {
            "id": node_id,
            "name": text_value(node.get("name"), "Nome do equipamento", 140, required=True),
            "type": text_value(node.get("type", "Outro"), "Tipo", 50, required=True),
            "x": position(node.get("x"), width),
            "y": position(node.get("y"), height),
            "detail": text_value(node.get("detail", ""), "Descrição", 300),
        }
        if node.get("host_id"):
            clean["host_id"] = identifier(node["host_id"], "Host do Zabbix")
        for field, caption in (("vendor", "Fabricante"), ("model", "Modelo"), ("site", "Local")):
            if field in node:
                clean[field] = text_value(node[field], caption, 120)
        unique_nodes[node_id] = clean

    unique_links = {}
    for link in links:
        if not isinstance(link, dict):
            raise LayoutError("Uma conexão está em formato inválido.")
        link_id = identifier(link.get("id"), "Conexão")
        first = identifier(link.get("from"), "Origem")
        second = identifier(link.get("to"), "Destino")
        if link_id in unique_links or first == second or first not in unique_nodes or second not in unique_nodes:
            raise LayoutError("Confira os dois equipamentos de cada conexão.")
        clean = {
            "id": link_id, "from": first, "to": second,
            "label": text_value(link.get("label", ""), "Nome da conexão", 96),
        }
        for field, caption in (("from_port", "Porta de origem"), ("to_port", "Porta de destino")):
            if field in link:
                clean[field] = text_value(link[field], caption, 80)
        unique_links[link_id] = clean

    removed = {node_id for node_id, node in unique_nodes.items()
               if node_id in LEGACY_SEED_IDS and node.get("host_id") == node_id}
    return {
        "map": {"id": "local", "name": name, "width": width, "height": height, "editable": True},
        "nodes": [node for node_id, node in unique_nodes.items() if node_id not in removed],
        "links": [link for link in unique_links.values() if link["from"] not in removed and link["to"] not in removed],
    }


class LayoutStore:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()

    def _load(self):
        try:
            return normalized_layout(json.loads(self.path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return {"map": {"id": "local", "name": "Mapa geral", "width": 1100,
                            "height": 680, "editable": True},
                    "nodes": [], "links": []}
        except (OSError, ValueError) as error:
            raise LayoutError("O arquivo da rede não pôde ser lido. Confira a pasta de dados.") from error

    def load(self):
        with self.lock:
            return self._load()

    @staticmethod
    def _check_revision(layout, expected):
        if expected is not None and expected != layout_revision(layout):
            raise LayoutConflict("O inventário ou o mapa mudou em outra janela. Atualize os dados antes de salvar.")

    def save(self, body):
        value = normalized_layout(body)
        with self.lock:
            expected = body.get("layout_revision")
            if expected is not None:
                self._check_revision(self._load(), expected)
            write_json_atomic(self.path, value)
        return value

    def add_device(self, body):
        with self.lock:
            layout = self._load()
            self._check_revision(layout, body.get("layout_revision"))
            candidate = normalized_layout({"map": layout["map"], "nodes": [body], "links": []})["nodes"]
            if not candidate:
                raise LayoutError("Escolha um identificador diferente para o equipamento.")
            node = candidate[0]
            for current in layout["nodes"]:
                if current["id"] == node["id"]:
                    if current == node:
                        return layout
                    raise LayoutConflict("Este identificador já pertence a outro equipamento.")
            layout["nodes"].append(node)
            value = normalized_layout(layout)
            write_json_atomic(self.path, value)
        return value


class NetworkMap:
    def __init__(self, source, store, probe=None, device_configs=None, router_connections=None):
        self.source = source
        self.store = store
        self.probe = probe
        self.device_configs = device_configs
        self.router_connections = router_connections
        self.router_terminals = RouterTerminalStore(router_connections) if router_connections else None

    @property
    def source_name(self):
        return "zabbix" if self.source else "local"

    def maps(self):
        local = self.store.load()["map"]
        if self.source:
            try:
                return {"source": "zabbix", "maps": [local, *self.source.maps()]}
            except ZabbixError as error:
                return {"source": "zabbix", "maps": [local], "warning": str(error)}
        return {"source": "local", "maps": [local]}

    def hosts(self, ids=None):
        if self.source:
            return self.source.hosts(host_ids=ids)
        return []

    def config_ready(self, node_id):
        return self.device_configs is not None and self.device_configs.has_device(node_id)

    def diagnostics(self):
        lookup = self.source or self.probe
        return {"checks": lookup.diagnostics() if lookup else pending_diagnostics()}

    def local_topology(self, layout):
        ids = {node["host_id"] for node in layout["nodes"] if node.get("host_id")}
        query_ids = {host_id for host_id in ids if self.source and re.fullmatch(r"[0-9]+", host_id)}
        current = {}
        warning = None
        if query_ids:
            try:
                current = {host["id"]: host for host in self.hosts(sorted(query_ids))}
            except ZabbixError as error:
                warning = str(error)

        ssh_statuses = (self.router_connections.statuses({node["id"] for node in layout["nodes"]})
                        if self.router_connections else {})
        nodes = []
        for node in layout["nodes"]:
            host_id = node.get("host_id")
            host = current.get(host_id, {})
            detail = (
                host.get("detail") or "Host sem dados do Zabbix"
                if host_id
                else node["detail"] or "Equipamento manual"
            )
            verification = host.get("verification")
            if not verification:
                if warning and host_id in query_ids:
                    verification = [check_result("Host vinculado", "error", warning)]
                elif host_id:
                    verification = [check_result("Host vinculado", "warning", "Host indisponível na fonte atual. Confira o vínculo e as permissões.")]
                else:
                    verification = [check_result("Monitoramento", "pending", "Vincule este equipamento a um host do Zabbix para ver as verificações.")]
            nodes.append({**node, **ssh_statuses.get(node["id"], {}), "config_ready": self.config_ready(node["id"]),
                          "status": host.get("status", "unknown"), "detail": detail, "verification": verification})

        result = {
            "source": self.source_name,
            "map": layout["map"],
            "layout_revision": layout_revision(layout),
            "nodes": nodes,
            "links": [{**link, "status": "unknown"} for link in layout["links"]],
            "updated_at": now_iso(),
        }
        if warning:
            result["warning"] = warning
        return result

    def topology(self, map_id):
        identifier(map_id, "Mapa")
        if map_id == "local":
            return self.local_topology(self.store.load())
        if self.source:
            topology = self.source.topology(map_id)
            topology["nodes"] = [{**node, "config_ready": self.config_ready(node["id"])}
                                 for node in topology["nodes"]]
            return topology
        raise LayoutError("Este mapa não está disponível.")


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port, app):
        self.app = app
        super().__init__(("127.0.0.1", port), MapHandler)

    def server_close(self):
        try:
            if self.app.router_terminals is not None:
                self.app.router_terminals.close_all()
        finally:
            super().server_close()

    def valid_host(self, host):
        port = self.server_port
        return host in {f"127.0.0.1:{port}", f"localhost:{port}"}


class MapHandler(BaseHTTPRequestHandler):
    server_version = "MapaDeRede"

    def respond(self, status, body, media_type):
        self.send_response(status)
        self.send_header("Content-Type", f"{media_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def json(self, payload, status=200):
        self.respond(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                     "application/json")

    def error(self, message, status):
        self.json({"error": message}, status)

    def valid_request(self):
        if not self.server.valid_host(self.headers.get("Host", "")):
            self.error("Abra o mapa pelo endereço local do servidor.", 403)
            return False
        return True

    def same_origin(self):
        origin = self.headers.get("Origin")
        return (not origin or origin == f"http://{self.headers['Host']}") and self.headers.get("Sec-Fetch-Site") != "cross-site"

    def read_json(self):
        if self.headers.get_content_type() != "application/json":
            self.error("Envie os dados em JSON.", 415)
            return None
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BODY:
                self.error("O tamanho da requisição está fora do limite aceito.", 413)
                return None
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError
            return body
        except ValueError:
            self.error("O conteúdo JSON é inválido.", 400)
            return None

    def device_store(self):
        if not self.same_origin():
            self.error("Abra a configuração pelo mapa local.", 403)
            return None
        store = self.server.app.device_configs
        if store is None:
            self.error("A configuração de equipamentos está indisponível.", 404)
        return store

    def change_device_config(self, preview):
        store = self.device_store()
        if store is None:
            return
        body = self.read_json()
        if body is None:
            return
        try:
            self.json(store.change(body, preview))
        except DeviceConfigNotFound as error:
            self.error(str(error), 404)
        except DeviceConfigConflict as error:
            self.error(str(error), 409)
        except DeviceConfigError as error:
            self.error(str(error), 400)
        except OSError:
            self.error("Não foi possível abrir ou salvar a configuração do equipamento.", 500)

    def router_operation(self, operation, query=""):
        if not self.same_origin():
            self.error("Abra a gestão pela ficha do equipamento no inventário local.", 403)
            return
        store = self.server.app.router_connections
        if store is None:
            self.error("A conexão SSH está indisponível.", 404)
            return
        try:
            if operation in ("get", "options"):
                ids = parse_qs(query, keep_blank_values=True).get("node_id", [])
                node_id = identifier(ids[0] if len(ids) == 1 else None, "Equipamento")
                self.json(store.get(node_id) if operation == "get" else store.options(node_id))
                return
            body = self.read_json()
            if body is None:
                return
            node_id = identifier(body.get("node_id"), "Equipamento")
            if operation == "save":
                self.json(store.save(node_id, body))
            elif operation == "trust":
                self.json(store.trust_host_key(node_id, body.get("token")))
            elif operation == "forget-key":
                self.json(store.forget_host_key(node_id))
            elif operation == "forget-password":
                self.json(store.forget_password(node_id))
            elif operation == "preview":
                self.json(store.preview(node_id, body))
            elif operation == "apply":
                self.json(store.apply(node_id, body.get("token"), body.get("password")))
            else:
                self.json(store.perform(node_id, body.get("password"), collect=operation == "collect",
                                        remember_password=body.get("remember_password")))
        except RouterConnectionMissing as error:
            self.error(str(error), 404)
        except RouterConnectionConflict as error:
            self.error(str(error), 409)
        except RouterPasswordRequired as error:
            self.json({"error": str(error), "code": "password_required"}, 400)
        except (LayoutError, RouterConnectionError, RouterChangeError) as error:
            self.error(str(error), 400)
        except PasswordStoreError as error:
            self.error(str(error), 503)
        except RouterSSHError as error:
            self.ssh_error(error)
        except OSError:
            self.error("Não foi possível ler ou gravar os dados locais de SSH.", 500)

    def ssh_error(self, error):
        response = {"error": str(error), "code": error.code}
        if isinstance(error, RouterHostKeyUnknown) and getattr(error, "confirmation", None):
            response["host_key"] = error.confirmation
            self.json(response, 409)
            return
        status = {"dependency_missing": 503, "stale_config": 409, "unsupported_platform": 422}.get(error.code, 502)
        self.json(response, status)

    def terminal_operation(self, operation, query=""):
        if not self.same_origin():
            self.error("Abra o console SSH pela plataforma local.", 403)
            return
        terminals = self.server.app.router_terminals
        if terminals is None:
            self.error("O console SSH está indisponível.", 404)
            return
        try:
            if operation == "options":
                ids = parse_qs(query, keep_blank_values=True).get("node_id", [])
                self.json(terminals.options(identifier(ids[0] if len(ids) == 1 else None, "Equipamento")))
                return
            if operation == "output":
                params = parse_qs(query, keep_blank_values=True)
                sessions = params.get("session_id", [])
                offsets = params.get("offset", ["0"])
                if len(sessions) != 1 or len(offsets) != 1:
                    raise TerminalRequestError("Informe a sessão e a posição do console.")
                self.json(terminals.output(sessions[0], offsets[0]))
                return

            body = self.read_json()
            if body is None:
                return
            if operation == "open":
                node_id = identifier(body.get("node_id"), "Equipamento")
                session = terminals.open(node_id, body.get("password"), body.get("cols"), body.get("rows"),
                                         remember_password=body.get("remember_password"))
                try:
                    self.json(session, 201)
                except ConnectionError:
                    terminals.close(session["session_id"])
                return
            token = body.get("session_id")
            if operation == "input":
                terminals.send(token, body.get("data"))
            elif operation == "resize":
                terminals.resize(token, body.get("cols"), body.get("rows"))
            else:
                terminals.close(token)
            self.json({"ok": True})
        except (RouterConnectionMissing, TerminalNotFound) as error:
            self.error(str(error), 404)
        except RouterConnectionConflict as error:
            self.error(str(error), 409)
        except RouterPasswordRequired as error:
            self.json({"error": str(error), "code": "password_required"}, 400)
        except (LayoutError, RouterConnectionError, TerminalRequestError) as error:
            self.error(str(error), 400)
        except RouterSSHError as error:
            self.ssh_error(error)
        except ConnectionError:
            return
        except OSError:
            self.error("A sessão SSH foi interrompida.", 500)

    def add_device(self):
        if not self.same_origin():
            self.error("Cadastre o equipamento pelo inventário local.", 403)
            return
        request = self.read_json()
        if request is None:
            return
        try:
            app = self.server.app
            self.json(app.local_topology(app.store.add_device(request)), 201)
        except LayoutConflict as error:
            self.error(str(error), 409)
        except LayoutError as error:
            self.error(str(error), 400)
        except OSError:
            self.error("Não foi possível cadastrar o equipamento. Confira a pasta de dados.", 500)

    def do_GET(self):
        if not self.valid_request():
            return
        route = urlsplit(self.path)
        app = self.server.app
        try:
            if route.path in STATIC_FILES:
                filename, mime = STATIC_FILES[route.path]
                self.respond(200, (ROOT / "static" / filename).read_bytes(), mime)
            elif route.path == "/api/info":
                self.json({"source": app.source_name})
            elif route.path == "/api/maps":
                self.json(app.maps())
            elif route.path == "/api/hosts":
                self.json({"hosts": app.hosts()})
            elif route.path == SSH_ROUTE:
                self.router_operation("get", route.query)
            elif route.path == CHANGE_ROUTE:
                self.router_operation("options", route.query)
            elif route.path == TERMINAL_ROUTE:
                self.terminal_operation("options", route.query)
            elif route.path == f"{TERMINAL_ROUTE}/output":
                self.terminal_operation("output", route.query)
            elif route.path == "/api/device/config":
                store = self.device_store()
                if store is not None:
                    node_ids = parse_qs(route.query, keep_blank_values=True).get("node_id", [])
                    if len(node_ids) != 1 or not node_ids[0]:
                        self.error("Informe o equipamento.", 400)
                    else:
                        self.json(store.get(node_ids[0]))
            elif route.path == "/api/diagnostics/zabbix":
                if not self.same_origin():
                    self.error("Abra o diagnóstico pelo mapa local.", 403)
                elif route.query:
                    self.error("Configure o endereço do Zabbix na inicialização do mapa.", 400)
                else:
                    self.json(app.diagnostics())
            elif route.path == "/api/topology":
                query = parse_qs(route.query)
                self.json(app.topology(query.get("map_id", ["local"])[0]))
            else:
                self.error("Endereço não encontrado.", 404)
        except FileNotFoundError:
            self.error("Arquivo da interface não encontrado.", 404)
        except LayoutError as error:
            self.error(str(error), 400)
        except DeviceConfigNotFound as error:
            self.error(str(error), 404)
        except ZabbixError as error:
            self.error(str(error), 502)
        except OSError:
            self.error("Não foi possível ler os dados locais.", 500)

    def do_POST(self):
        if not self.valid_request():
            return
        route = urlsplit(self.path).path
        if route == "/api/device/config/preview":
            self.change_device_config(preview=True)
        elif route == f"{SSH_ROUTE}/test":
            self.router_operation("test")
        elif route == f"{SSH_ROUTE}/collect":
            self.router_operation("collect")
        elif route == f"{SSH_ROUTE}/trust":
            self.router_operation("trust")
        elif route == f"{SSH_ROUTE}/forget-key":
            self.router_operation("forget-key")
        elif route == f"{SSH_ROUTE}/forget-password":
            self.router_operation("forget-password")
        elif route == f"{CHANGE_ROUTE}/preview":
            self.router_operation("preview")
        elif route == f"{CHANGE_ROUTE}/apply":
            self.router_operation("apply")
        elif route in TERMINAL_POST:
            self.terminal_operation(TERMINAL_POST[route])
        elif route == "/api/devices":
            self.add_device()
        else:
            self.error("Endereço não encontrado.", 404)

    def do_PUT(self):
        if not self.valid_request():
            return
        route = urlsplit(self.path).path
        if route == "/api/device/config":
            self.change_device_config(preview=False)
            return
        if route == SSH_ROUTE:
            self.router_operation("save")
            return
        if route != "/api/layout":
            self.error("Endereço não encontrado.", 404)
            return
        if not self.same_origin():
            self.error("A edição deve ser feita pelo mapa local.", 403)
            return
        request = self.read_json()
        if request is None:
            return
        try:
            app = self.server.app
            self.json(app.local_topology(app.store.save(request)))
        except LayoutConflict as error:
            self.error(str(error), 409)
        except LayoutError as error:
            self.error(str(error), 400)
        except OSError:
            self.error("Não foi possível gravar o mapa. Confira a pasta de dados.", 500)

    def log_message(self, _format, *_args):
        pass


def open_local_page(url):
    try:
        if sys.platform == "darwin":
            subprocess.run(["/usr/bin/open", url], check=True, timeout=8,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        if webbrowser.open(url):
            return
    except (OSError, subprocess.SubprocessError, webbrowser.Error):
        pass
    print(f"Abra {url} no navegador.", file=sys.stderr, flush=True)


def install_ssh():
    import venv

    directory = ROOT / ".venv"
    executable = directory / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not executable.is_file():
        venv.EnvBuilder(with_pip=True).create(directory)
    subprocess.run([str(executable), "-m", "pip", "install", "-r", str(ROOT / "requirements.txt")],
                   check=True)


def main():
    parser = argparse.ArgumentParser(description="Mapa de rede local com leitura do Zabbix.")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--data-dir", type=Path, default=ROOT / ".data")
    parser.add_argument("--open-browser", action="store_true", help="Abre o mapa no navegador depois de iniciar.")
    parser.add_argument("--install-ssh", action="store_true", help="Instala a dependência de SSH no ambiente local.")
    parser.add_argument("--zabbix-url")
    parser.add_argument("--zabbix-probe-url", help="Testa apenas a versão da API do Zabbix pelo diagnóstico, sem token.")
    args = parser.parse_args()

    if args.install_ssh:
        try:
            install_ssh()
        except (OSError, subprocess.SubprocessError) as error:
            parser.exit(1, f"Não foi possível instalar a dependência de SSH. {error}\n")
        print("Dependência SSH instalada. Reabra a plataforma pelo lançador.")
        return

    source = None
    probe = None
    if args.zabbix_url:
        token = os.environ.get("ZABBIX_API_TOKEN") or getpass.getpass("Token de API do Zabbix: ")
        if not token.strip():
            parser.error("Informe um token de API do Zabbix para conectar.")
        try:
            source = ZabbixSource(args.zabbix_url, token.strip())
        except ZabbixError as error:
            parser.error(str(error))
    if source is None and args.zabbix_probe_url:
        try:
            probe = ZabbixSource(args.zabbix_probe_url, None)
        except ZabbixError as error:
            parser.error(str(error))

    layout = LayoutStore(args.data_dir / "layout.json")
    device_configs = DeviceConfigStore(args.data_dir / "device-config")
    router_connections = RouterConnectionStore(args.data_dir / "router-ssh", layout)
    app = NetworkMap(source, layout, probe, device_configs, router_connections)
    with LocalServer(args.port, app) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(f"Mapa de rede disponível em {url}", flush=True)
        if args.open_browser:
            threading.Thread(target=open_local_page, args=(url,), daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
