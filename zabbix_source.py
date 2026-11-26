"""Read host groups, hosts and active alarms from the Zabbix JSON-RPC API."""

import errno
import json
import re
import ssl
from datetime import datetime, timezone
from http.client import HTTPException
from math import ceil, sqrt
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener


class ZabbixError(Exception):
    """A Zabbix request could not be completed."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _api_url(url):
    try:
        parsed = urlsplit(url.strip())
        parsed.port  # Validate ports before sending credentials.
    except (AttributeError, ValueError):
        raise ZabbixError("Informe um endereço válido para o Zabbix.") from None
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.query
        or parsed.fragment
        or "\\" in url
    ):
        raise ZabbixError("Informe o endereço HTTP ou HTTPS do Zabbix, sem credenciais ou parâmetros.")

    path = parsed.path.rstrip("/")
    if path.endswith(("/index.php", "/zabbix.php")):
        path = path.rsplit("/", 1)[0]
    if not path.endswith("/api_jsonrpc.php"):
        path += "/api_jsonrpc.php"
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _numeric_id(value, label):
    value = str(value)
    if not re.fullmatch(r"[0-9]+", value):
        raise ZabbixError(f"Identificador de {label} inválido.")
    return value


def _http_error(status):
    if 300 <= status < 400:
        return "O Zabbix redirecionou a requisição. Informe o endereço final da API."
    if status in {401, 403}:
        return "O Zabbix recusou o acesso. Confira o token e as permissões de leitura."
    if status == 404:
        return "A API do Zabbix não foi encontrada. Confira o endereço configurado."
    return f"O servidor Zabbix respondeu com erro HTTP {status}."


def check_result(title, state, detail):
    return {"title": title, "state": state, "detail": detail}


def pending_diagnostics():
    return [
        check_result("API e versão", "pending", "Configure o endereço do Zabbix conforme o LEIA-ME.md."),
        check_result("Token e grupos", "pending", "Aguardando a conexão e o token de leitura."),
        check_result("Hosts visíveis", "pending", "Aguardando a verificação do token e dos grupos."),
        check_result("Consulta de alarmes", "pending", "Aguardando hosts visíveis para verificar a consulta."),
    ]


def _monitoring_check(status):
    title = "Monitoramento no Zabbix"
    if status == "0":
        return check_result(title, "ok", "Host habilitado para monitoramento no Zabbix.")
    if status == "1":
        return check_result(title, "warning", "Host desativado no Zabbix.")
    return check_result(title, "pending", "Estado de monitoramento indisponível.")


_INTERFACE_TYPES = {"1": "Agente Zabbix", "2": "SNMP", "3": "IPMI", "4": "JMX"}
_INTERFACE_FIELDS = ["type", "available", "useip", "ip", "dns", "port"]


def _interface_checks(interfaces):
    title = "Interfaces de monitoramento"
    if not isinstance(interfaces, list):
        return [check_result(title, "pending", "Informações de interface indisponíveis pela API.")]
    if not interfaces:
        return [check_result(title, "pending", "O Zabbix não retornou interfaces. O host pode usar verificações sem interface.")]

    checks = []
    for interface in interfaces[:12]:
        if not isinstance(interface, dict):
            checks.append(check_result(title, "pending", "A API retornou uma interface com dados incompletos."))
            continue
        kind = _INTERFACE_TYPES.get(str(interface.get("type")))
        availability = str(interface.get("available"))
        state, detail = {
            "1": ("ok", "Disponível segundo o Zabbix."),
            "2": ("error", "Indisponível segundo o Zabbix."),
        }.get(availability, ("pending", "Disponibilidade ainda desconhecida no Zabbix."))

        address_field = {"0": "dns", "1": "ip"}.get(str(interface.get("useip")))
        address = str(interface.get(address_field) or "") if address_field else ""
        port = str(interface.get("port") or "")
        if re.fullmatch(r"[A-Za-z0-9_.:%${}-]{1,200}", address):
            if re.fullmatch(r"[A-Za-z0-9_.${}-]{1,64}", port):
                if ":" in address:
                    address = f"[{address}]"
                address += f":{port}"
            detail += f" Endereço configurado {address}."
        checks.append(check_result(f"Interface {kind}" if kind else "Interface de monitoramento", state, detail))
    if len(interfaces) > 12:
        checks.append(check_result(title, "pending", f"Exibindo 12 das {len(interfaces)} interfaces retornadas."))
    return checks


class ZabbixSource:
    def __init__(self, url, token):
        self._url = _api_url(url)
        if token is not None and (
            not isinstance(token, str) or not token.strip() or "\r" in token or "\n" in token
        ):
            raise ZabbixError("Informe um token válido da API do Zabbix.")
        self._token = token.strip() if token is not None else None
        self._version = None
        self._opener = build_opener(
            ProxyHandler({}), HTTPSHandler(context=ssl.create_default_context()), _NoRedirect()
        )

    def version(self):
        version = self._request("apiinfo.version", {}, authenticated=False)
        match = re.match(r"^([0-9]{1,3})\.([0-9]{1,3})(?:\.([0-9]{1,5}))?", str(version))
        if not isinstance(version, str) or not match:
            raise ZabbixError("A API do Zabbix não retornou uma versão reconhecida.")
        self._version = (int(match.group(1)), int(match.group(2)))
        return ".".join(part for part in match.groups() if part is not None)

    def _request(self, method, params, authenticated=True):
        envelope = {"jsonrpc": "2.0", "method": method, "params": params, "id": 1}
        headers = {"Accept": "application/json", "Content-Type": "application/json-rpc"}
        if authenticated:
            if self._token is None:
                raise ZabbixError("Configure um token de leitura do Zabbix para esta consulta.")
            if self._version is None:
                self.version()
            if self._version >= (6, 4):
                headers["Authorization"] = f"Bearer {self._token}"
            else:
                envelope["auth"] = self._token

        request = Request(self._url, json.dumps(envelope).encode("utf-8"), headers, method="POST")
        try:
            with self._opener.open(request, timeout=10) as response:
                limit = 16 * 1024 * 1024
                data = response.read(limit + 1)
        except HTTPError as exc:
            exc.close()
            raise ZabbixError(_http_error(exc.code)) from None
        except URLError as exc:
            reason = exc.reason
            if isinstance(reason, ssl.SSLCertVerificationError):
                raise ZabbixError("O certificado HTTPS do Zabbix não pôde ser validado.") from None
            if isinstance(reason, TimeoutError):
                raise ZabbixError("O Zabbix não respondeu no tempo limite.") from None
            if (isinstance(reason, ConnectionRefusedError)
                    or getattr(reason, "errno", None) == errno.ECONNREFUSED
                    or getattr(reason, "winerror", None) == 10061):
                raise ZabbixError(
                    "Conexão recusada. Confira o protocolo e a porta do serviço web do Zabbix."
                ) from None
            raise ZabbixError("Não foi possível conectar ao Zabbix. Confira o endereço e a rede.") from None
        except TimeoutError:
            raise ZabbixError("O Zabbix não respondeu no tempo limite.") from None
        except (HTTPException, OSError):
            raise ZabbixError("A conexão com a API do Zabbix foi interrompida.") from None

        if len(data) > limit:
            raise ZabbixError("A resposta do Zabbix excedeu o tamanho suportado.")
        try:
            payload = json.loads(data)
        except (ValueError, UnicodeError):
            raise ZabbixError("O endereço configurado não retornou uma resposta JSON da API do Zabbix.") from None

        if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            error_text = str(payload["error"]).casefold()
            if any(term in error_text for term in ("authoriz", "permission", "token", "session terminated")):
                raise ZabbixError("O Zabbix recusou o acesso. Confira o token e as permissões de leitura.")
            raise ZabbixError(f"O Zabbix não aceitou a consulta de leitura ({method}).")
        if not isinstance(payload, dict) or "result" not in payload:
            raise ZabbixError("A API do Zabbix retornou uma resposta inesperada.")
        return payload["result"]

    def _rows(self, method, params):
        rows = self._request(method, params)
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ZabbixError(f"O Zabbix retornou dados inesperados para {method}.")
        return rows

    def _count(self, method, params):
        value = self._request(method, {**params, "countOutput": True})
        if not re.fullmatch(r"[0-9]{1,16}", str(value)):
            raise ZabbixError(f"O Zabbix não retornou uma contagem válida para {method}.")
        return int(value)

    def diagnostics(self):
        checks = pending_diagnostics()
        phase = 0
        try:
            version = self.version()
            checks[phase].update(state="ok", detail=f"API acessível. Versão do Zabbix {version}.")
            phase = 1
            if self._token is None:
                checks[phase]["detail"] = "Inicie o mapa com um token de leitura para verificar os grupos. Veja o LEIA-ME.md."
                return checks

            groups = self._count("hostgroup.get", {})
            checks[phase].update(
                state="ok" if groups else "warning",
                detail=(f"Token aceito. Grupos visíveis {groups}." if groups else
                        "Token aceito. A API retornou zero grupos visíveis. Confira as permissões de leitura."),
            )
            phase = 2
            hosts = self._count("host.get", {})
            checks[phase].update(
                state="ok" if hosts else "warning",
                detail=(f"Consulta autorizada. Hosts visíveis {hosts}." if hosts else
                        "Consulta autorizada. A API retornou zero hosts visíveis. Confira o cadastro e as permissões."),
            )
            phase = 3
            if not hosts:
                return checks

            alarms = self._count("trigger.get", {"filter": {"value": 1}, "monitored": True})
            checks[phase].update(state="ok", detail=f"Consulta autorizada. Alarmes ativos visíveis {alarms}.")
        except ZabbixError as error:
            checks[phase].update(state="error", detail=str(error))
        return checks

    def _groups(self, group_id=None):
        params = {"output": ["groupid", "name"], "sortfield": "name"}
        if group_id is not None:
            params["groupids"] = [group_id]
        groups = []
        for row in self._rows("hostgroup.get", params):
            identifier = _numeric_id(row.get("groupid"), "grupo")
            groups.append({"id": f"group:{identifier}", "name": str(row.get("name") or f"Grupo {identifier}")})
        return groups

    def maps(self):
        return self._groups()

    def _alarms(self, host_ids):
        alarms = {host_id: [] for host_id in host_ids}
        triggers = self._rows("trigger.get", {
            "output": ["priority"],
            "hostids": host_ids,
            "filter": {"value": 1},
            "monitored": True,
            "selectHosts": ["hostid"],
        })
        for trigger in triggers:
            hosts = trigger.get("hosts")
            if not isinstance(hosts, list) or not hosts or any(not isinstance(host, dict) for host in hosts):
                raise ZabbixError("O Zabbix não informou quais hosts têm os alarmes ativos.")
            try:
                severity = int(trigger.get("priority", 0))
            except (ValueError, TypeError):
                severity = 0
            for host in hosts:
                host_id = _numeric_id(host.get("hostid"), "host")
                if host_id in alarms:
                    alarms[host_id].append(severity)
        return alarms

    def hosts(self, host_ids=None, group_id=None):
        params = {"output": ["hostid", "name", "host", "status"], "sortfield": "name",
                  "selectInterfaces": _INTERFACE_FIELDS}
        if host_ids is not None:
            if isinstance(host_ids, (int, str)):
                host_ids = [host_ids]
            params["hostids"] = [_numeric_id(value, "host") for value in host_ids]
            if not params["hostids"]:
                return []
        if group_id is not None:
            params["groupids"] = [_numeric_id(group_id, "grupo")]

        records = []
        monitored_ids = []
        for row in self._rows("host.get", params):
            host_id = _numeric_id(row.get("hostid"), "host")
            monitoring = _monitoring_check(str(row.get("status")))
            monitored = monitoring["state"] == "ok"
            if monitored:
                monitored_ids.append(host_id)
            records.append(({
                "id": host_id,
                "name": str(row.get("name") or row.get("host") or f"Host {host_id}"),
                "type": "host",
                "status": "unknown",
                "detail": monitoring["detail"],
                "verification": [monitoring, *_interface_checks(row.get("interfaces"))],
            }, monitored))

        alarms, alarm_error = {}, None
        if monitored_ids:
            try:
                alarms = self._alarms(monitored_ids)
            except ZabbixError as exc:
                alarm_error = str(exc)
        for host, monitored in records:
            if not monitored:
                host["verification"].append(check_result("Consulta de alarmes", "pending", "Aguardando o monitoramento do host."))
                continue
            if alarm_error:
                host["detail"] = f"Alarmes indisponíveis. {alarm_error}"
            elif alarms[host["id"]]:
                severities = alarms[host["id"]]
                host["status"] = "critical" if max(severities) >= 4 else "warning"
                count = len(severities)
                host["detail"] = f"{count} alarme ativo no Zabbix." if count == 1 else f"{count} alarmes ativos no Zabbix."
            else:
                host["status"] = "ok"
                host["detail"] = "Monitorado, sem alarmes ativos retornados pelo Zabbix."
            host["verification"].append(check_result(
                "Consulta de alarmes", "error" if alarm_error else "ok", host["detail"]
            ))
        return [host for host, _ in records]

    def topology(self, map_id):
        match = re.fullmatch(r"group:([0-9]+)", str(map_id))
        if match is None:
            raise ZabbixError("Selecione um grupo de hosts do Zabbix.")
        group_id = match.group(1)
        group = next((group for group in self._groups(group_id) if group["id"] == map_id), None)
        if group is None:
            raise ZabbixError("O grupo não foi encontrado ou o token não tem acesso a ele.")

        hosts = self.hosts(group_id=group_id)
        columns = max(1, min(6, ceil(sqrt(len(hosts)))))
        rows = ceil(len(hosts) / columns)
        gap_x, gap_y = 210, 135
        width = max(780, columns * gap_x)
        height = max(440, rows * gap_y)
        margin_x = (width - (columns - 1) * gap_x) // 2
        margin_y = (height - (max(1, rows) - 1) * gap_y) // 2
        nodes = []
        for index, host in enumerate(hosts):
            host_id = host["id"]
            nodes.append({
                **host,
                "id": f"host:{host_id}",
                "host_id": host_id,
                "x": margin_x + index % columns * gap_x,
                "y": margin_y + index // columns * gap_y,
            })

        return {
            "source": "zabbix",
            "map": {**group, "width": width, "height": height, "editable": False},
            "nodes": nodes,
            "links": [],
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        }
