"""Link the deployed WhatsApp device without putting pairing material in setup state."""

from __future__ import annotations

import re
import sys
import time
from contextlib import suppress

import httpx
from rich.console import Console
from rich.text import Text

from ..whatsapp_identity import phone
from .capabilities import color_enabled, glyphs, stdout_is_tty
from .prompts import UI, Cancelled, GoBack, ask_secret, select_one

_PANEL = "In the panel, open Apps & Permissions > WhatsApp to finish setup."


def _qr(value: str) -> Text:
    import segno

    # One terminal cell is roughly twice as tall as it is wide. Keep the full
    # four-module quiet zone, including the odd final row of the matrix.
    matrix = iter(segno.make_qr(value, error="L").matrix_iter(border=4))
    rows = []
    for top in matrix:
        top = tuple(top)
        bottom = next(matrix, [0] * len(top))
        rows.append("".join(" ▄▀█"[2 * a + b] for a, b in zip(top, bottom, strict=True)))
    return Text("\n".join(rows), style="#000000 on #ffffff", no_wrap=True)


def _observe(console, client, path, view, deadline):
    if not (view.get("qr") or view.get("challenge")):
        return view
    # The alternate screen is restored on scan, cancellation and exceptions.
    # Never print QR data or the private verification message in scrollback.
    previous = None
    with console.screen() as screen:
        if not console.is_alt_screen:
            raise ValueError
        while view.get("qr") or view.get("challenge"):
            if time.monotonic() >= deadline:
                raise TimeoutError
            qr, code = view.get("qr"), view.get("challenge")
            current = (qr, code, console.size)
            if current != previous:
                if qr:
                    image = _qr(qr)
                    height = image.plain.count("\n") + 1
                    width = image.plain.index("\n")
                    if console.width <= width or console.height < height + 2:
                        screen.update(
                            Text(
                                f"Enlarge this terminal to {width + 1} columns and {height + 2} rows, or zoom out. Ctrl+C to skip."
                            )
                        )
                    else:
                        screen.update(
                            Text("WhatsApp > Linked devices > Link a device. Ctrl+C to skip."),
                            image,
                        )
                elif re.fullmatch(r"[a-f0-9]{16}", code):
                    screen.update(
                        Text(
                            "Send this code privately from your other number to the linked account.\n"
                            + code
                            + "\nWaiting for verification. Ctrl+C to skip."
                        )
                    )
                else:
                    raise ValueError
                previous = current
            time.sleep(1.5)
            view = client.get(path).raise_for_status().json()
    return view


def _pair(console, client, mode):
    console.print("WhatsApp may restrict accounts that use unofficial clients.")
    if mode == "dedicated":
        console.print("Separate number: Aether can read every chat and group on this number.")
    else:
        console.print(
            "Personal account: review access in Contacts. Filtering off includes all chats."
        )
    ui = UI(console, glyphs(console.file), color=True)
    if select_one(ui, "Link WhatsApp?", ["Show QR code here", "Skip for now"]) != 0:
        return False
    owner = ""
    if mode == "dedicated":
        while not owner:
            value = ask_secret(ui, "Your other WhatsApp number with country code (Enter to skip)")
            if not value.strip():
                return False
            owner = phone(value)
            if not owner:
                console.print("Include + and your country code, for example +14155550123.")

    deadline = time.monotonic() + 180
    view = (
        client.post("/api/whatsapp/pair", json={"mode": mode, "owner": owner})
        .raise_for_status()
        .json()
    )
    attempt = view["attempt"]
    if not re.fullmatch(r"[a-f0-9]{32}", attempt):
        raise ValueError
    path = f"/api/whatsapp/pair/{attempt}"
    client.headers["X-Aether-Attempt"] = view["secret"]
    linked = False
    try:
        view = _observe(console, client, path, view, deadline)
        account = view.get("account")
        if not account or not re.fullmatch(r"Ending in [0-9]{4}", account):
            raise ValueError
        choice = select_one(
            ui, f"{account}. Is this your WhatsApp account?", ["Cancel", "Confirm account"]
        )
        if choice != 1 or time.monotonic() >= deadline:
            return False
        view = client.post(path + "/confirm").raise_for_status().json()
        if mode == "dedicated":
            view = _observe(console, client, path, view, deadline)
        linked = view.get("linked") is True
        return linked
    finally:
        if not linked:
            with suppress(httpx.HTTPError, KeyboardInterrupt):
                client.delete(path, timeout=4)
        del client.headers["X-Aether-Attempt"]


def _status(client):
    # A new instance may still be starting. Only retry the read, never enrollment.
    for wait in (0, 2, 4):
        if wait:
            time.sleep(wait)
        try:
            response = client.get("/api/whatsapp")
        except httpx.TransportError:
            continue
        if response.status_code not in (502, 503, 504):
            return response.raise_for_status().json()
    raise TimeoutError


def link_whatsapp(console: Console, url: str, token: str, mode: str) -> None:
    """An optional post-deploy step. Skipping or timing out never fails deployment."""
    if not (
        stdout_is_tty(sys.stdin)
        and glyphs(console.file).unicode
        and color_enabled(console.file)
        and not console.legacy_windows
        and not console.is_dumb_terminal
    ):
        console.print(_PANEL)
        return
    if not token or not re.fullmatch(r"https://[a-z0-9-]+\.onrender\.com/?", url):
        console.print(_PANEL)
        return
    console.print("Checking WhatsApp on the deployed service...")
    try:
        with httpx.Client(
            base_url=url,
            headers={"X-Aether-Token": token},
            follow_redirects=False,
            timeout=25,
        ) as client:
            status = _status(client)
            if status.get("linked") is False and status.get("pairing_available") is True:
                mode = status.get("mode") or mode
                if mode not in ("personal", "dedicated") or not _pair(console, client, mode):
                    console.print(_PANEL)
                    return
                status = _status(client)
            if status.get("linked"):
                if status.get("confirm_scope"):
                    console.print(
                        f"WhatsApp linked. Review chat access in Contacts: {url.rstrip('/')}/#/contacts"
                    )
                elif status.get("ready"):
                    console.print("WhatsApp connected.")
                else:
                    console.print(
                        "WhatsApp is linked but not ready. Check Apps & Permissions in the panel."
                    )
                return
    except (Cancelled, GoBack, EOFError, KeyboardInterrupt):
        console.print("\nSkipped WhatsApp setup.")
    except (httpx.HTTPError, OSError, ValueError, TypeError, KeyError, AttributeError, ImportError):
        console.print("Couldn't verify the WhatsApp connection. Your deployment is unchanged.")
    console.print(_PANEL)
