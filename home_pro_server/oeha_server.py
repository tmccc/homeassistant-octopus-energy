import hmac
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import ssl
from urllib.parse import parse_qsl, quote, urlsplit

import requests


HAN_HOST = os.getenv("HAN_API_HOST")
SCREEN_HOST = os.getenv("SCREEN_API_HOST")
AUTH_TOKEN = os.getenv("SERVER_AUTH_TOKEN")
APPLICATION_NAME = os.getenv("APPLICATION_NAME")
UPSTREAM_TIMEOUT = (3, 5)
CLIENT_TIMEOUT = 10
MAX_SCREEN_REQUEST = 16 * 1024
METER_ROUTES = {
  "/get_meter_consumption": "meter_consump",
  "/get_meter_status": "meter_status",
  "/get_meter_info": "meter_info",
}


class RequestHandler(BaseHTTPRequestHandler):
  def _authorized(self):
    presented_token = self.headers.get("Authorization", "")
    if AUTH_TOKEN and hmac.compare_digest(presented_token.encode("utf-8"), AUTH_TOKEN.encode("utf-8")):
      return True

    self.send_error(HTTPStatus.UNAUTHORIZED)
    return False

  def _send_json(self, payload):
    body = json.dumps(payload).encode("utf-8")
    self.send_response(HTTPStatus.OK)
    self.send_header("Content-Type", "application/json")
    self.send_header("Content-Length", str(len(body)))
    self.end_headers()
    self.wfile.write(body)

  def do_GET(self):
    if not self._authorized():
      return

    try:
      request_path = urlsplit(self.path)
      params = dict(parse_qsl(request_path.query, keep_blank_values=True, strict_parsing=True, max_num_fields=16))
    except ValueError:
      self.send_error(HTTPStatus.BAD_REQUEST, "Invalid meter request")
      return

    result_name = METER_ROUTES.get(request_path.path)
    if result_name is None:
      self.send_error(HTTPStatus.NOT_FOUND)
      return
    if not HAN_HOST:
      self.send_error(HTTPStatus.SERVICE_UNAVAILABLE, "Meter service unavailable")
      return

    try:
      response = requests.get(f"{HAN_HOST}{request_path.path}", json=params, timeout=UPSTREAM_TIMEOUT, allow_redirects=False)
      if not response.ok or response.is_redirect:
        self.send_error(HTTPStatus.BAD_GATEWAY, "Meter service rejected request")
        return
      raw_result = response.json()
      payload = {"Status": raw_result["Status"], result_name: json.loads(raw_result[result_name])}
    except (requests.RequestException, ValueError, KeyError, TypeError):
      self.send_error(HTTPStatus.BAD_GATEWAY, "Invalid response from meter service")
      return
    self._send_json(payload)

  def do_POST(self):
    if not self._authorized():
      return
    if self.path != "/screen":
      self.send_error(HTTPStatus.NOT_FOUND)
      return

    screen_auth_token = os.getenv("AUTH_TOKEN")
    if not screen_auth_token or not SCREEN_HOST or not APPLICATION_NAME:
      self.send_error(HTTPStatus.SERVICE_UNAVAILABLE, "Screen service unavailable")
      return

    try:
      length = int(self.headers.get("Content-Length", ""))
    except ValueError:
      self.send_error(HTTPStatus.LENGTH_REQUIRED)
      return
    if length < 1 or length > MAX_SCREEN_REQUEST:
      self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
      return

    try:
      payload = json.loads(self.rfile.read(length))
      if not isinstance(payload, dict):
        raise ValueError
    except (ValueError, TimeoutError):
      self.send_error(HTTPStatus.BAD_REQUEST, "Invalid screen request")
      return

    headers = {"Authorization": f"Basic {screen_auth_token}"}
    application = quote(APPLICATION_NAME, safe="")
    try:
      response = requests.get(
        f"{SCREEN_HOST}/api/v1/screen/application/{application}", headers=headers, timeout=UPSTREAM_TIMEOUT, allow_redirects=False,
      )
      if not response.ok or response.is_redirect:
        self.send_error(HTTPStatus.BAD_GATEWAY, "Screen service rejected lookup")
        return
      screen_id = quote(response.json()[0]["_id"], safe="")
      response = requests.patch(
        f"{SCREEN_HOST}/api/v1/screen/{screen_id}", headers=headers, json=payload, timeout=UPSTREAM_TIMEOUT, allow_redirects=False,
      )
      if not response.ok or response.is_redirect:
        self.send_error(HTTPStatus.BAD_GATEWAY, "Screen service rejected change")
        return
    except (requests.RequestException, ValueError, IndexError, KeyError, TypeError):
      self.send_error(HTTPStatus.BAD_GATEWAY, "Invalid response from screen service")
      return

    self.send_response(HTTPStatus.OK)
    self.send_header("Content-Length", "0")
    self.end_headers()


class RelayServer(HTTPServer):
  def get_request(self):
    connection, address = super().get_request()
    connection.settimeout(CLIENT_TIMEOUT)
    return connection, address


if __name__ == "__main__":
  if not AUTH_TOKEN:
    raise SystemExit("Set SERVER_AUTH_TOKEN before starting the Home Pro relay")
  bind_host = os.getenv("SERVER_BIND_HOST") or "127.0.0.1"
  certificate = os.getenv("SERVER_TLS_CERTIFICATE")
  private_key = os.getenv("SERVER_TLS_KEY")
  if bool(certificate) != bool(private_key):
    raise SystemExit("Set both SERVER_TLS_CERTIFICATE and SERVER_TLS_KEY to enable TLS")

  with RelayServer((bind_host, 8000), RequestHandler) as server:
    if certificate and private_key:
      tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
      tls.load_cert_chain(certificate, private_key)
      # Delay the TLS handshake until the accepted connection has a timeout.
      server.socket = tls.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    print(f"Home Pro relay listening at {bind_host}:8000", flush=True)
    server.serve_forever()
