#!/usr/bin/env python3
"""One-shot scraper for external SimpleX crawler/directory bots.

Connects to the local SimpleX CLI WebSocket, sends /all, follows `Next page:`
pagination (/all 10, /all 20, ...), extracts SimpleX group links from received
messages and stores them through bot.save_submitted_link(). It never uses the
normal bot command handler and never sends user-facing maintenance prefixes.

Lifecycle/contract:
- Only the local loopback CLI WebSocket is allowed (validated by main()).
- Only direct chat items from the requested contact are processed; outgoing
  items and correlated command responses are ignored.
- The external bot's text is untrusted: only the extracted links (already
  filtered by bot.extract_simplex_links) and a normalized `/all <digits>`
  pagination command matched by compute_next() can affect state/commands.
- The contact id is intentionally NOT registered in the application database:
  SimpleX contact ids are local to a profile, so the scraper profile's id may
  collide with a different contact in the frontend profile.
- Structured JSON events are printed to stdout; link content is not logged on
  save errors (only a truncated SHA-256 prefix).
"""

import argparse
import asyncio
import json
import os
import re
import sqlite3
import time
from typing import Any

import websockets

# Import only pure helpers; bot.py's main is protected by __main__.
import bot
from config import ConfigError, validate_ws_url


def _chat_info_contact_id(item: dict[str, Any]) -> int | None:
    """Return the contactId for direct-chat CLI items, or None otherwise."""
    info = item.get("chatInfo", {}) or {}
    if info.get("type") != "direct":
        return None
    c = info.get("contact", {}) or {}
    cid = c.get("contactId")
    try:
        return int(cid) if cid is not None else None
    except (TypeError, ValueError):
        return None


def _item_text(item: dict[str, Any]) -> tuple[str, bool]:
    """Extract (text, is_sent) from a CLI chat item.

    Handles both SQLite/CLI shape variants for direction (``sent`` string or
    ``{"type": "sent"}`` object and ``sndMsgContent`` content type). Missing or
    malformed fields yield empty text; the sent flag still reflects direction.
    """
    ci = item.get("chatItem", {}) or {}
    content = ci.get("content", {}) or {}
    cdir = ci.get("chatDir", "")
    sent_dir = cdir == "sent" or (isinstance(cdir, dict) and cdir.get("type") == "sent")
    sent_content = content.get("type") == "sndMsgContent"
    mc = content.get("msgContent", {}) or {}
    text = mc.get("text", "") if isinstance(mc, dict) else ""
    return str(text or ""), bool(sent_dir or sent_content)


async def send_text(ws, contact_id: int, text: str, corr_id: str) -> None:
    """Send a text message command to contact_id through the local CLI WS."""
    payload = [{"msgContent": {"type": "text", "text": text}}]
    cmd = f"/_send @{contact_id} json {json.dumps(payload, separators=(',', ':'))}"
    await ws.send(json.dumps({"corrId": corr_id, "cmd": cmd}))


def compute_next(
    text: str, current_offset: int, page_size: int
) -> tuple[str | None, int, bool]:
    """Detect pagination in an external bot reply.

    Returns (next_command_or_None, next_offset, has_next). The literal marker
    ``Next page:`` is required. If the text contains ``/all <digits>``, only
    that normalized command is used (whitespace collapsed) and the returned
    offset advances by page_size; otherwise the fallback command is
    ``/all <current_offset>``. Remote text can never inject arbitrary commands.
    """
    if "Next page:" not in text:
        return None, current_offset, False
    m = re.search(r"Next page:\s*(/all\s+\d+)", text, flags=re.IGNORECASE)
    if m:
        cmd = re.sub(r"\s+", " ", m.group(1).strip())
        n = re.search(r"(\d+)", cmd)
        next_offset = (int(n.group(1)) + page_size) if n else current_offset + page_size
        return cmd, next_offset, True
    cmd = f"/all {current_offset}"
    return cmd, current_offset + page_size, True


async def scrape(
    contact_id: int,
    ws_url: str,
    page_size: int,
    max_pages: int,
    idle_done_seconds: int,
    source: str,
):
    """Scrape one external crawler contact until the catalogue idles out.

    Sends an initial ``/all``, consumes incoming CLI chat-item notifications,
    saves extracted group links through bot.save_submitted_link with source
    ``external_crawler:<contact_id>``, and follows ``Next page:`` commands
    with a one-second delay while respecting ``max_pages`` (0 = unlimited).
    Stops after idle_done_seconds without a new page request/response (also
    used to drain after max_pages is reached). The ``source`` argument is
    accepted for interface compatibility but the saved source tag currently
    uses the contact id.
    """
    stats = {
        "messages": 0,
        "links_seen": 0,
        "links_new": 0,
        "pages_sent": 0,
        "last_cmd": None,
    }
    next_offset = page_size
    pending_since = None
    done = False

    # Intentionally do NOT register this contact_id in app DB: contact ids are local per SimpleX profile.
    # The scraper profile contact #5 is not the frontend profile contact #5.

    async with websockets.connect(
        ws_url,
        ping_interval=30,
        ping_timeout=10,
        max_size=20 * 1024 * 1024,
        open_timeout=15,
    ) as ws:
        first = "/all"
        await send_text(ws, contact_id, first, "external_crawler_all_0")
        stats["pages_sent"] += 1
        stats["last_cmd"] = first
        pending_since = time.time()
        print(
            json.dumps({"event": "sent", "cmd": first, "contact_id": contact_id}),
            flush=True,
        )

        while not done:
            if (
                max_pages
                and stats["pages_sent"] >= max_pages
                and pending_since
                and time.time() - pending_since > idle_done_seconds
            ):
                print(json.dumps({"event": "max_pages_idle_stop", **stats}), flush=True)
                break
            if pending_since and time.time() - pending_since > idle_done_seconds:
                # No Next page arrived after the last command: assume catalogue ended or bot stopped responding.
                print(json.dumps({"event": "idle_stop", **stats}), flush=True)
                break
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=10)
            except TimeoutError:
                continue
            msg = json.loads(raw)
            resp = msg.get("resp", {}) or {}
            rtype = resp.get("type")

            # Correlated command acknowledgements/errors are not chat items.
            if msg.get("corrId"):
                if msg.get("corrId", "").startswith("external_crawler"):
                    print(
                        json.dumps(
                            {
                                "event": "corr",
                                "corrId": msg.get("corrId"),
                                "type": rtype,
                            }
                        ),
                        flush=True,
                    )
                continue

            items = []
            if rtype == "newChatItems":
                items = resp.get("chatItems", []) or []
            elif rtype in ("chatItemUpdated", "sent", "itemSent"):
                items = [resp]
            elif rtype in ("chatCmdError", "chatError"):
                print(
                    json.dumps(
                        {
                            "event": "cli_error",
                            "resp": bot.redact_sensitive_text(str(resp), 300),
                        }
                    ),
                    flush=True,
                )
                continue
            else:
                continue

            for item in items:
                cid = _chat_info_contact_id(item)
                if cid != contact_id:
                    continue
                text, is_sent = _item_text(item)
                if not text or is_sent:
                    continue
                stats["messages"] += 1
                links = bot.extract_simplex_links(text)
                if links:
                    stats["links_seen"] += len(links)
                    new = 0
                    for link in links:
                        try:
                            if bot.save_submitted_link(
                                link, f"external_crawler:{contact_id}"
                            ):
                                new += 1
                        except (sqlite3.Error, OSError, ValueError) as e:
                            import hashlib as _hashlib

                            # Log only a short hash prefix, never the link text.
                            print(
                                json.dumps(
                                    {
                                        "event": "save_error",
                                        "error": bot.redact_sensitive_text(str(e), 300),
                                        "link_sha256": _hashlib.sha256(
                                            link.encode()
                                        ).hexdigest()[:10],
                                    }
                                ),
                                flush=True,
                            )
                    stats["links_new"] += new
                    print(
                        json.dumps({"event": "links", "seen": len(links), "new": new}),
                        flush=False,
                    )

                next_cmd, next_offset, has_next = compute_next(
                    text, next_offset, page_size
                )
                if has_next and next_cmd:
                    if max_pages and stats["pages_sent"] >= max_pages:
                        print(
                            json.dumps({"event": "max_pages_reached", **stats}),
                            flush=True,
                        )
                        pending_since = time.time()
                        continue
                    await asyncio.sleep(1.0)
                    await send_text(
                        ws,
                        contact_id,
                        next_cmd,
                        f"external_crawler_all_{stats['pages_sent']}",
                    )
                    stats["pages_sent"] += 1
                    stats["last_cmd"] = next_cmd
                    pending_since = time.time()
                    print(
                        json.dumps({"event": "sent", "cmd": next_cmd, **stats}),
                        flush=True,
                    )

    return stats


def main():
    """Parse/validate CLI flags and run one scrape session.

    Rejects non-loopback/non-ws URLs and out-of-range contact/page/timeout
    values before connecting, then prints a final JSON ``done`` summary.
    """
    ap = argparse.ArgumentParser()
    ap.add_argument("--contact-id", type=int, required=True)
    ap.add_argument(
        "--ws-url", default=os.environ.get("SIMPLEX_WS_URL", "ws://127.0.0.1:5225")
    )
    ap.add_argument("--page-size", type=int, default=10)
    ap.add_argument("--max-pages", type=int, default=0, help="0 = unlimited")
    ap.add_argument("--idle-done-seconds", type=int, default=90)
    ap.add_argument("--source", default="external SimpleX crawler")
    args = ap.parse_args()
    if args.contact_id <= 0:
        raise SystemExit("--contact-id must be positive")
    if args.page_size < 1 or args.page_size > 50:
        raise SystemExit("--page-size must be between 1 and 50")
    if args.max_pages < 0 or args.max_pages > 10000:
        raise SystemExit("--max-pages must be between 0 and 10000")
    if not (5 <= args.idle_done_seconds <= 3600):
        raise SystemExit("--idle-done-seconds must be between 5 and 3600")
    try:
        validate_ws_url(args.ws_url)
    except ConfigError as exc:
        raise SystemExit(f"Invalid --ws-url: {exc}")
    stats = asyncio.run(
        scrape(
            args.contact_id,
            args.ws_url,
            args.page_size,
            args.max_pages,
            args.idle_done_seconds,
            args.source,
        )
    )
    print(json.dumps({"event": "done", **stats}), flush=True)


if __name__ == "__main__":
    main()
