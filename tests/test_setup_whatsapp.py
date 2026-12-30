"""Render setup pairs the deployed device, never a local one."""

import io
import json
from unittest.mock import Mock

import httpx
import pytest
import segno
from rich.console import Console

from aether.setup import cli, whatsapp
from aether.setup.plan import SetupPlan, write_answers, write_secrets

URL = "https://aether-test.onrender.com"
PATH = "/api/whatsapp"
ATTEMPT = "a" * 32
STEP = f"{PATH}/pair/{ATTEMPT}"
START = {"attempt": ATTEMPT, "secret": "only-this-attempt", "qr": "first private payload"}
UNLINKED = {"linked": False, "pairing_available": True}
SCANNED = {"account": "Ending in 1234", "qr": "", "challenge": ""}


class Terminal(io.StringIO):
    encoding = "utf-8"

    def isatty(self):
        return True


@pytest.fixture
def terminal(monkeypatch):
    for name in ("NO_COLOR", "AETHER_ASCII"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setattr(whatsapp, "select_one", Mock(side_effect=[0, 1]))
    monkeypatch.setattr(whatsapp, "ask_secret", Mock(side_effect=["invalid", "+1 415 555 0123"]))
    monkeypatch.setattr(whatsapp.sys, "stdin", Terminal())
    monkeypatch.setattr(whatsapp.time, "sleep", lambda delay: None)
    return Console(file=Terminal(), width=92, height=48, color_system="truecolor")


@pytest.fixture
def service(monkeypatch):
    requests, responses = [], []

    def handle(request):
        requests.append((request.method, request.url.path))
        assert str(request.url) == URL + request.url.path
        assert request.headers["x-aether-token"] == "api-token"
        assert request.headers.get("x-aether-attempt") == (
            START["secret"] if request.url.path.startswith(STEP) else None
        )
        response = responses.pop(0)
        if callable(response):
            response = response(request)
        if isinstance(response, int):
            return httpx.Response(response, headers={"Location": "https://other.onrender.com/"})
        return httpx.Response(200, json=response)

    client = httpx.Client
    monkeypatch.setattr(
        whatsapp.httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(handle), **kw)
    )
    return requests, responses


def test_qr_half_cells_reproduce_every_module_including_quiet_zone():
    payload = "sample,enrollment," * 14
    expected = list(segno.make_qr(payload, error="L").matrix_iter(border=4))
    decoded = []
    for line in whatsapp._qr(payload).plain.splitlines():
        decoded.extend([tuple(c in "▀█" for c in line), tuple(c in "▄█" for c in line)])
    assert decoded[:-1] == expected
    assert not any(decoded[-1])


@pytest.mark.parametrize("mode", ["personal", "dedicated"])
def test_pair_remote_account_with_rotating_qr(terminal, service, mode):
    calls, responses = service
    dedicated = mode == "dedicated"

    def start(request):
        assert json.loads(request.content) == {
            "mode": mode,
            "owner": "+14155550123" if dedicated else "",
        }
        return START

    challenge = "0a1b2c3d4e5f6789"
    responses.extend([503, UNLINKED, start, {"qr": "updated private payload"}, SCANNED])
    if dedicated:
        responses.append({**SCANNED, "challenge": challenge})
    responses.extend(
        [{"linked": True}, {"linked": True, "ready": dedicated, "confirm_scope": not dedicated}]
    )
    whatsapp.link_whatsapp(terminal, URL, "api-token", mode)
    assert calls == [
        ("GET", PATH),
        ("GET", PATH),
        ("POST", PATH + "/pair"),
        ("GET", STEP),
        ("GET", STEP),
        ("POST", STEP + "/confirm"),
    ] + ([("GET", STEP)] if dedicated else []) + [("GET", PATH)]
    output = terminal.file.getvalue()
    assert output.count("Link a device") == 2
    assert "Ending in 1234" in whatsapp.select_one.call_args.args[1]
    assert not terminal.is_alt_screen
    assert all(
        secret not in output
        for secret in ("api-token", "private payload", START["secret"], "+14155550123")
    )
    if dedicated:
        assert whatsapp.ask_secret.call_count == 2
        assert output.index(challenge) < output.rindex("\x1b[?1049l")
        assert "WhatsApp connected" in output
    else:
        assert "Review chat access" in output


@pytest.mark.parametrize("reason", ["decline", "interrupt", "expired", "too_small"])
def test_cancel_only_this_attempt_and_restore_screen(terminal, service, reason):
    calls, responses = service
    whatsapp.select_one.side_effect = [0, 0]

    def poll(request):
        if reason == "interrupt":
            raise KeyboardInterrupt
        return 409 if reason == "expired" else SCANNED

    if reason == "too_small":
        terminal.height = 8
    responses.extend([UNLINKED, START, poll, {"cancelled": True}])
    whatsapp.link_whatsapp(terminal, URL, "api-token", "personal")
    assert calls[-1] == ("DELETE", STEP)
    assert not terminal.is_alt_screen
    assert "Apps & Permissions" in terminal.file.getvalue()
    if reason == "too_small":
        assert "Enlarge" in terminal.file.getvalue()
        assert "▀" not in terminal.file.getvalue()


@pytest.mark.parametrize(
    "status",
    [401, 307, {"linked": True, "ready": True}, {"linked": True, "ready": False}, UNLINKED],
)
def test_no_attempt_on_error_existing_link_or_skip(terminal, service, status):
    calls, responses = service
    whatsapp.select_one.side_effect = [1]
    responses.append(status)
    whatsapp.link_whatsapp(terminal, URL, "api-token", "personal")
    assert calls == [("GET", PATH)]
    assert whatsapp.select_one.call_count == int(status == UNLINKED)


def test_no_credentials_sent_for_redirected_output_or_untrusted_url(terminal, service):
    whatsapp.link_whatsapp(Console(file=io.StringIO()), URL, "api-token", "personal")
    whatsapp.link_whatsapp(terminal, URL + ".invalid", "api-token", "personal")
    assert not service[0]


@pytest.mark.parametrize(
    "interactive,channels,code,expected",
    [
        (True, ["telegram", "whatsapp"], 0, True),
        (True, ["telegram"], 0, False),
        (False, ["whatsapp"], 0, False),
        (True, ["whatsapp"], 1, False),
    ],
)
def test_only_after_successful_interactive_render_deploy(
    tmp_path, monkeypatch, interactive, channels, code, expected
):
    link = Mock()
    monkeypatch.setattr(cli, "link_whatsapp", link)
    monkeypatch.setattr(cli, "deploy_engine", lambda *args: (code, None))
    answers = tmp_path / "answers.env"
    answers.touch()
    (tmp_path / "state.env").write_text(f"SERVICE_URL={URL}\n")
    plan = SetupPlan(channels=channels, whatsapp_mode="personal")
    console = cli.build_console(io.StringIO())
    assert (
        cli._deploy(
            console, tmp_path, answers, tmp_path, plan=plan, token="saved", interactive=interactive
        )
        == code
    )
    if expected:
        link.assert_called_once_with(console, URL, "saved", "personal")
    else:
        link.assert_not_called()


@pytest.mark.parametrize("flags", [[], ["--yes"], ["--dry-run"]])
def test_update_uses_current_render_origin_only_when_interactive(monkeypatch, tmp_path, flags):
    write_answers(
        tmp_path / "answers.toml",
        SetupPlan(setup_target="render", channels=["whatsapp"], whatsapp_mode="dedicated"),
    )
    write_secrets(tmp_path / "secrets.env", {"AETHER_TOKEN": "saved"})
    (tmp_path / "state.env").write_text("SERVICE_URL=https://old.onrender.com\n")
    monkeypatch.setattr(cli, "update_render", lambda *args, **kwargs: URL)
    link = Mock()
    monkeypatch.setattr(cli, "link_whatsapp", link)
    assert cli.main(["--state-dir", str(tmp_path), *flags], stream=io.StringIO()) == 0
    if flags:
        link.assert_not_called()
    else:
        assert link.call_args.args[1:] == (URL, "saved", "dedicated")
