from http import HTTPStatus
from unittest.mock import Mock

import pytest

pytest.importorskip("requests")

from home_pro_server import oeha_server


def handler(method, path, token=None):
  request = object.__new__(oeha_server.RequestHandler)
  request.path = path
  request.headers = {"Authorization": token} if token else {}
  request.send_error = Mock()
  request._send_json = Mock()
  getattr(request, f"do_{method}")()
  return request


def test_relay_requires_authentication_before_processing_meter_requests(monkeypatch):
  monkeypatch.setattr(oeha_server, "AUTH_TOKEN", "test-token")
  upstream = Mock()
  monkeypatch.setattr(oeha_server.requests, "get", upstream)

  request = handler("GET", "/get_meter_status")

  request.send_error.assert_called_once_with(HTTPStatus.UNAUTHORIZED)
  upstream.assert_not_called()


def test_relay_reports_missing_screen_configuration(monkeypatch):
  monkeypatch.setattr(oeha_server, "AUTH_TOKEN", "test-token")
  monkeypatch.delenv("AUTH_TOKEN", raising=False)

  request = handler("POST", "/screen", "test-token")

  assert request.send_error.call_args.args[0] == HTTPStatus.SERVICE_UNAVAILABLE


def test_relay_only_returns_success_after_valid_meter_response(monkeypatch):
  monkeypatch.setattr(oeha_server, "AUTH_TOKEN", "test-token")
  monkeypatch.setattr(oeha_server, "HAN_HOST", "http://127.0.0.1:3000")
  upstream = Mock(return_value=Mock(ok=True, is_redirect=False))
  upstream.return_value.json.return_value = {"Status": "success", "meter_status": '{"connected": true}'}
  monkeypatch.setattr(oeha_server.requests, "get", upstream)

  request = handler("GET", "/get_meter_status?meter_type=elec", "test-token")

  request._send_json.assert_called_once_with({"Status": "success", "meter_status": {"connected": True}})
  assert upstream.call_args.kwargs["timeout"] == oeha_server.UPSTREAM_TIMEOUT
  assert upstream.call_args.kwargs["allow_redirects"] is False

  upstream.return_value.ok = False
  request = handler("GET", "/get_meter_status?meter_type=elec", "test-token")

  assert request.send_error.call_args.args[0] == HTTPStatus.BAD_GATEWAY
  request._send_json.assert_not_called()
