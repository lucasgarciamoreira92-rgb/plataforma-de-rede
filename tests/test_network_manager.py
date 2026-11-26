import base64
import json
import tempfile
import threading
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from router_connections import RouterConnectionStore
from router_ssh import RouterHostKeyUnknown, RouterSSHError
from server import LayoutStore, LocalServer, NetworkMap, TERMINAL_ROUTE


CURRENT_CONFIG = """# 2026-11-26 by RouterOS 7.18
# Interface SSH: ether1
# Interface SSH: ether2
# Interface SSH: sfp1 Sala Norte
/interface ethernet set [ find default-name=ether1 ] comment="Uplink Norte"
/ip address add address=192.0.2.1/24 interface=ether1
/ppp secret add name=sample password=discard-me
"""
NEW_IP = "198.51.100.1/24"
UPDATED_CONFIG = CURRENT_CONFIG + f'/ip address add address={NEW_IP} interface=ether1\n'
HOST_FINGERPRINT = "SHA256:" + "A" * 43


def device(node_id, x):
    return {"id": node_id, "name": node_id, "type": "Roteador", "x": x, "y": 90}


class SimulatedTerminal:
    def __init__(self, *output):
        self.output = deque(output)
        self.input = []
        self.sizes = []
        self.disconnected = threading.Event()
        self.closed = False

    def sendall(self, data):
        self.input.append(data)

    def recv_ready(self):
        return bool(self.output)

    def recv(self, maximum):
        data = self.output.popleft()
        if len(data) > maximum:
            self.output.appendleft(data[maximum:])
        return data[:maximum]

    def resize(self, cols, rows):
        self.sizes.append((cols, rows))

    def close(self):
        self.closed = True
        self.disconnected.set()


class NetworkManagerTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name)
        layout = LayoutStore(path / "layout.json")
        layout.save({
            "map": {"name": "Rede de teste", "width": 1100, "height": 680},
            "nodes": [device("first", 50), device("second", 150)],
            "links": [{"id": "link", "from": "first", "to": "second"}],
        })
        self.ssh_directory = path / "ssh"
        router_connections = RouterConnectionStore(self.ssh_directory, layout)
        server = LocalServer(0, NetworkMap(None, layout, router_connections=router_connections))
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_port}"

    def request(self, route, method="GET", body=None, origin=None):
        headers = {"Content-Type": "application/json"} if body is not None else {}
        if origin:
            headers["Origin"] = origin
        encoded = json.dumps(body).encode() if body is not None else None
        request = Request(self.base + route, data=encoded, method=method, headers=headers)
        try:
            response = urlopen(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            return response.code, json.load(response)

    def configure_and_collect(self):
        status, _ = self.request("/api/device/ssh", "PUT", {
            "node_id": "first", "host": "192.0.2.10", "port": 22, "username": "test",
            "platform": "routeros", "auth": "password", "fingerprint": "SHA256:" + "A" * 43,
        })
        self.assertEqual(status, 200)
        with patch("router_connections.collect_config", return_value=CURRENT_CONFIG):
            status, data = self.request("/api/device/ssh/collect", "POST", {"node_id": "first", "password": "login-only"})
        self.assertEqual(status, 200)
        self.assertNotIn("discard-me", data["snapshot"]["config"])
        self.assertNotIn("change_state_digest", data["snapshot"])

    def preview_ip(self):
        status, review = self.request("/api/device/changes/preview", "POST", {
            "node_id": "first", "operation": "add_ip_address", "interface": "ether1", "address": NEW_IP,
        })
        self.assertEqual(status, 200)
        self.assertEqual(review["after"], {"interface": "ether1", "address": NEW_IP})
        return review["token"]

    def test_inventory_registration_preserves_links_and_detects_stale_map(self):
        _, before = self.request("/api/topology")
        status, updated = self.request("/api/devices", "POST", device("third", 250))
        self.assertEqual(status, 201)
        self.assertEqual([node["id"] for node in updated["nodes"]], ["first", "second", "third"])
        self.assertEqual(updated["links"], before["links"])
        self.assertEqual(self.request("/api/devices", "POST", device("third", 250))[0], 201)
        self.assertEqual(self.request("/api/devices", "POST", device("third", 300))[0], 409)
        self.assertEqual(self.request("/api/layout", "PUT", before)[0], 409)
        self.assertEqual(self.request("/api/devices", "POST", device("blocked", 300), "http://other.invalid")[0], 403)

    def test_visual_change_is_scoped_to_device_and_cannot_be_replayed(self):
        self.configure_and_collect()
        _, options = self.request("/api/device/changes?node_id=first")
        self.assertEqual([item["name"] for item in options["interfaces"]], ["ether1", "ether2", "sfp1 Sala Norte"])
        token = self.preview_ip()
        with patch("router_connections.apply_change", return_value=UPDATED_CONFIG) as apply:
            for body, expected in (
                ({"node_id": "second", "token": token, "password": "login-only"}, 409),
                ({"node_id": "first", "token": token}, 400),
            ):
                self.assertEqual(self.request("/api/device/changes/apply", "POST", body)[0], expected)
            apply.assert_not_called()
            body = {"node_id": "first", "token": token, "password": "login-only"}
            self.assertEqual(self.request("/api/device/changes/apply", "POST", body, "http://other.invalid")[0], 403)
            status, applied = self.request("/api/device/changes/apply", "POST", body)
            self.assertEqual(status, 200)
            self.assertEqual(self.request("/api/device/changes/apply", "POST", body)[0], 409)
            apply.assert_called_once()
        self.assertIn({"interface": "ether1", "address": NEW_IP}, applied["options"]["addresses"])
        self.assertIn({"interface": "ether1", "address": "192.0.2.1/24"}, applied["options"]["addresses"])
        _, topology = self.request("/api/topology")
        self.assertTrue(topology["nodes"][0]["ssh_configured"])
        self.assertTrue(topology["nodes"][0]["ssh_collected_at"])
        stored = next(self.ssh_directory.glob("*.json")).read_text(encoding="utf-8")
        self.assertNotIn("login-only", stored)
        self.assertNotIn("discard-me", stored)

    def test_remote_conflict_preserves_snapshot(self):
        self.configure_and_collect()
        token = self.preview_ip()
        failure = RouterSSHError("stale_config", "Colete novamente.")
        with patch("router_connections.apply_change", side_effect=failure):
            status, response = self.request("/api/device/changes/apply", "POST", {
                "node_id": "first", "token": token, "password": "login-only",
            })
        self.assertEqual(status, 409)
        self.assertEqual(response["code"], "stale_config")
        _, data = self.request("/api/device/ssh?node_id=first")
        self.assertNotIn(NEW_IP, data["snapshot"]["config"])

    def open_terminal(self, channel, platform="routeros"):
        body = {"node_id": "first", "cols": 100, "rows": 34, "password": "login-only"}
        with patch("router_terminal.open_terminal", return_value=channel) as transport:
            status, data = self.request(TERMINAL_ROUTE + "/open", "POST", body)
            self.assertEqual(status, 201, data)
            self.assertEqual(transport.call_args.kwargs["password"], "login-only")
            self.assertEqual(transport.call_args.kwargs["host"], "192.0.2.10")
            self.assertEqual(transport.call_args.kwargs["platform"], platform)
        return data["session_id"]

    def test_terminal_round_trip_reuses_saved_ssh_and_closes(self):
        _, info = self.request(TERMINAL_ROUTE + "?node_id=first")
        self.assertFalse(info["configured"])
        self.configure_and_collect()
        _, info = self.request(TERMINAL_ROUTE + "?node_id=first")
        self.assertEqual(info, {"configured": True, "auth": "password", "platform": "routeros"})
        self.assertEqual(self.request(TERMINAL_ROUTE + "/open", "POST",
                                      {"node_id": "first", "cols": 100, "rows": 34})[0], 400)

        banner = "\x1b[32mRoteador de teste>\x1b[0m".encode()
        terminal = SimulatedTerminal(banner)
        token = self.open_terminal(terminal)
        output = f"{TERMINAL_ROUTE}/output?session_id={token}"
        body = {"session_id": token}
        self.assertEqual(self.request(output, origin="http://other.invalid")[0], 403)
        status, data = self.request(output + "&offset=0")
        self.assertEqual(status, 200)
        self.assertEqual(base64.b64decode(data["output"]), banner)
        self.assertEqual(data["offset"], len(banner))
        self.assertFalse(data["closed"])
        self.assertEqual(terminal.input, [])

        input_route = TERMINAL_ROUTE + "/input"
        keys = b"\x1b[A\t\x03\r\xff"
        self.assertEqual(self.request(input_route, "POST", {**body, "data": "not base64"})[0], 400)
        self.assertEqual(self.request(input_route, "POST", {
            **body, "data": base64.b64encode(keys).decode(),
        })[0], 200)
        self.assertEqual(terminal.input, [keys])
        resize = TERMINAL_ROUTE + "/resize"
        self.assertEqual(self.request(resize, "POST", {**body, "cols": 500, "rows": 45})[0], 400)
        self.assertEqual(self.request(resize, "POST", {**body, "cols": 145, "rows": 42})[0], 200)
        self.assertEqual(terminal.sizes, [(145, 42)])
        self.assertEqual(self.request("/api/device/ssh/collect", "POST",
                                      {"node_id": "first", "password": "login-only"})[0], 409)
        self.assertEqual(self.request(TERMINAL_ROUTE + "/close", "POST", body)[0], 200)
        self.assertTrue(terminal.disconnected.wait(1))
        self.assertEqual(self.request(TERMINAL_ROUTE + "/close", "POST", body)[0], 200)
        self.assertEqual(self.request(output)[0], 404)
        self.open_terminal(SimulatedTerminal())

    def test_terminal_drains_output_after_remote_close(self):
        self.configure_and_collect()
        terminal = SimulatedTerminal(b"abc", b"def")
        with patch("router_terminal.OUTPUT_CHUNK", 3), patch("router_terminal.OUTPUT_HISTORY", 4):
            terminal.closed = True
            token = self.open_terminal(terminal)
            self.assertTrue(terminal.disconnected.wait(1))
            output = f"{TERMINAL_ROUTE}/output?session_id={token}"
            _, first = self.request(output + "&offset=0")
            self.assertTrue(first["lost"])
            self.assertFalse(first["closed"])
            self.assertEqual(base64.b64decode(first["output"]), b"cde")
            _, last = self.request(output + f"&offset={first['offset']}")
            self.assertEqual(base64.b64decode(last["output"]), b"f")
            self.assertTrue(last["closed"])

    def test_terminal_closes_if_browser_disappears(self):
        self.configure_and_collect()
        terminal = SimulatedTerminal()
        with patch("router_terminal.BROWSER_TIMEOUT", 0.05):
            self.open_terminal(terminal)
            self.assertTrue(terminal.disconnected.wait(1))
        self.open_terminal(SimulatedTerminal())

    def test_generic_profile_opens_terminal_without_vendor_specific_collection(self):
        status, _ = self.request("/api/device/ssh", "PUT", {
            "node_id": "first", "host": "192.0.2.10", "port": 22, "username": "test",
            "platform": "generic", "auth": "password", "fingerprint": "SHA256:" + "A" * 43,
        })
        self.assertEqual(status, 200)
        _, info = self.request(TERMINAL_ROUTE + "?node_id=first")
        self.assertEqual(info["platform"], "generic")
        status, problem = self.request("/api/device/ssh/collect", "POST",
                                       {"node_id": "first", "password": "login-only"})
        self.assertEqual((status, problem["code"]), (422, "unsupported_platform"))
        _, topology = self.request("/api/topology")
        self.assertEqual(topology["nodes"][0]["ssh_platform"], "generic")
        self.open_terminal(SimulatedTerminal(), platform="generic")

    @staticmethod
    def connection_settings(node_id="first", port=22):
        return {"node_id": node_id, "host": "192.0.2.10", "port": port, "username": "test",
                "platform": "routeros", "auth": "password"}

    def test_first_console_connection_claims_observed_host_key_only_after_confirmation(self):
        settings_route = "/api/device/ssh"
        trust_route = settings_route + "/trust"
        settings = self.connection_settings()
        status, stored = self.request(settings_route, "PUT", {**settings, "password": "login-only"})
        self.assertEqual(status, 200)
        self.assertIsNone(stored["connection"]["fingerprint"])
        self.assertNotIn("password", stored["connection"])

        terminal = SimulatedTerminal(b"Fixture> ")
        open_request = {"node_id": "first", "cols": 100, "rows": 34, "password": "login-only"}

        def ssh_transport(**kwargs):
            if kwargs["fingerprint"] is None:
                raise RouterHostKeyUnknown(HOST_FINGERPRINT, "ssh-ed25519")
            self.assertEqual(kwargs["fingerprint"], HOST_FINGERPRINT)
            return terminal

        with patch("router_terminal.open_terminal", side_effect=ssh_transport):
            status, response = self.request(TERMINAL_ROUTE + "/open", "POST", open_request)
            self.assertEqual((status, response["code"]), (409, "host_key_untrusted"))
            offer = response["host_key"]
            self.assertEqual(offer["fingerprint"], HOST_FINGERPRINT)
            self.assertEqual(offer["algorithm"], "ssh-ed25519")
            _, before = self.request(settings_route + "?node_id=first")
            self.assertIsNone(before["connection"]["fingerprint"])
            trust = {"node_id": "first", "token": offer["token"]}
            self.assertEqual(self.request(trust_route, "POST", {**trust, "node_id": "second"})[0], 409)
            self.assertEqual(self.request(trust_route, "POST", {**trust, "token": "z" * 32})[0], 409)
            self.assertEqual(self.request(trust_route, "POST", trust, "http://other.invalid")[0], 403)
            status, accepted = self.request(trust_route, "POST", trust)
            self.assertEqual(status, 200)
            self.assertEqual(accepted["connection"]["fingerprint"], HOST_FINGERPRINT)
            self.assertEqual(self.request(trust_route, "POST", trust)[0], 409)
            status, session = self.request(TERMINAL_ROUTE + "/open", "POST", open_request)
            self.assertEqual(status, 201)
            self.assertEqual(self.request(TERMINAL_ROUTE + "/close", "POST", session)[0], 200)

        status, updated = self.request(settings_route, "PUT", {**settings, "username": "other"})
        self.assertEqual(status, 200)
        self.assertEqual(updated["connection"]["fingerprint"], HOST_FINGERPRINT)
        with patch("router_terminal.open_terminal", side_effect=RouterSSHError("host_key_mismatch", "Chave divergente.")):
            status, problem = self.request(TERMINAL_ROUTE + "/open", "POST", open_request)
        self.assertEqual((status, problem["code"]), (502, "host_key_mismatch"))
        self.assertNotIn("host_key", problem)
        cached = next(self.ssh_directory.glob("*.json")).read_text(encoding="utf-8")
        self.assertNotIn("login-only", cached)
        self.assertNotIn(offer["token"], cached)
        status, cleared = self.request(settings_route + "/forget-key", "POST", {"node_id": "first"})
        self.assertEqual(status, 200)
        self.assertIsNone(cleared["connection"]["fingerprint"])

    def test_test_and_collect_share_the_key_confirmation_flow(self):
        route = "/api/device/ssh"
        self.assertEqual(self.request(route, "PUT", self.connection_settings())[0], 200)
        auth = {"node_id": "first", "password": "login-only"}
        with patch("router_connections.test_connection", side_effect=RouterHostKeyUnknown(HOST_FINGERPRINT, "ssh-rsa")):
            status, response = self.request(route + "/test", "POST", auth)
        self.assertEqual(status, 409)
        stale_token = response["host_key"]["token"]
        self.assertEqual(self.request(route, "PUT", self.connection_settings(port=2200))[0], 200)
        self.assertEqual(self.request(route + "/trust", "POST", {"node_id": "first", "token": stale_token})[0], 409)

        with patch("router_connections.collect_config",
                   side_effect=[RouterHostKeyUnknown(HOST_FINGERPRINT, "ssh-rsa"), CURRENT_CONFIG]) as collect:
            status, response = self.request(route + "/collect", "POST", auth)
            self.assertEqual(status, 409)
            offer = response["host_key"]
            self.assertEqual(offer["port"], 2200)
            self.assertEqual(self.request(route + "/trust", "POST", {"node_id": "first", "token": offer["token"]})[0], 200)
            status, collected = self.request(route + "/collect", "POST", auth)
        self.assertEqual(status, 200)
        self.assertIsNotNone(collected["snapshot"])
        self.assertIsNone(collect.call_args_list[0].kwargs["fingerprint"])
        self.assertEqual(collect.call_args_list[1].kwargs["fingerprint"], HOST_FINGERPRINT)


if __name__ == "__main__":
    unittest.main()
