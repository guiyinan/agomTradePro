"""Original task side of a single, private, local calendar worker session."""

from __future__ import annotations

import os
import socket
import stat
import struct
import sys
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO, cast
from uuid import UUID

if TYPE_CHECKING:
    from apps.data_center.calendar_close_composition import (
        CalendarCloseHandoff,
        CalendarDeliveryReader,
    )
    from apps.data_center.infrastructure.calendar_close_controller import CalendarRound
    from apps.data_center.infrastructure.calendar_close_journal import JournalIdentity

CONTROL = Path("/run/calendar-control/task.sock")
LIMIT = 1024 * 1024


def peer_uid(channel: socket.socket) -> int:
    """Require a connected Linux Unix stream and identify its peer using the kernel."""
    if (
        not sys.platform.startswith("linux")
        or channel.family != socket.AF_UNIX
        or channel.type != socket.SOCK_STREAM
        or not hasattr(socket, "SO_PEERCRED")
    ):
        raise PermissionError("local calendar peer required")
    _, uid, _ = struct.unpack(
        "iII", channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("iII"))
    )
    if type(uid) is not int or uid in (0, 65534, os.getuid()):
        raise PermissionError("separate mapped calendar identities required")
    return uid


def read_line(stream: BinaryIO) -> str:
    """Reject EOF, partial messages and unbounded data on the private channel."""
    line = stream.readline(LIMIT + 1)
    if not line.endswith(b"\n") or len(line) > LIMIT:
        raise EOFError("calendar control interrupted")
    return line[:-1].decode("ascii")


def send_line(stream: BinaryIO, value: str) -> None:
    """Send a single bounded ASCII record without logging its contents."""
    if not value or "\n" in value or len(value) >= LIMIT:
        raise ValueError("invalid calendar control record")
    data = (value + "\n").encode("ascii")
    if stream.write(data) != len(data):
        raise EOFError("calendar control interrupted")
    stream.flush()


def accept_worker(*, worker_uid: int, timeout: int) -> socket.socket:
    """Accept one peer in a fresh task-owned directory. Never replace an old endpoint."""
    if (
        not sys.platform.startswith("linux")
        or os.getuid() in (0, worker_uid)
        or os.getuid() != os.geteuid()
    ):
        raise PermissionError("dedicated Linux task required")
    parent = CONTROL.parent.lstat()
    if (
        not stat.S_ISDIR(parent.st_mode)
        or parent.st_uid != os.getuid()
        or parent.st_gid != os.getgid()
        or stat.S_IMODE(parent.st_mode) != 0o750
        or type(timeout) is not int
        or timeout <= 0
    ):
        raise PermissionError("private task directory required")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.settimeout(timeout)
        listener.bind(str(CONTROL))
        CONTROL.chmod(0o660)
        listener.listen(1)
        link, _ = listener.accept()
    try:
        if peer_uid(link) != worker_uid:
            raise PermissionError("unexpected calendar worker")
        link.settimeout(timeout)
        return link
    except (OSError, ValueError, OverflowError):
        link.close()
        raise


def serve_task_peer(
    channel: socket.socket,
    *,
    worker_uid: int,
    store: JournalIdentity,
    independent: JournalIdentity,
    listener_ip: str,
    listener_port: int,
    gateway_ip: str,
    capture_url: str,
    approve: Callable[[UUID], CalendarCloseHandoff],
    reopen_guard: Callable[[], CalendarRound],
    originals: CalendarDeliveryReader,
    clock: Callable[[], datetime],
) -> None:
    """Handle one independently identified worker. The original task owns approval and retention.

    Run in a dedicated control thread of the original task, separate from its POSTs.
    The callback must verify this instance and both leases and retain its task-side
    handoff for the task's existing capture_post and accept_response calls.
    """
    from apps.data_center.calendar_close_composition import CalendarCloseHandoff
    from apps.data_center.infrastructure.calendar_close_journal import canonical, unavailable

    with channel:
        if (
            not sys.platform.startswith("linux")
            or os.getuid() == 0
            or type(worker_uid) is not int
            or peer_uid(channel) != worker_uid
            or not stat.S_ISSOCK(os.fstat(channel.fileno()).st_mode)
        ):
            raise PermissionError("calendar worker identity mismatch")
        with cast(BinaryIO, channel.makefile("rwb")) as stream:
            send_line(
                stream,
                canonical(
                    (
                        listener_ip,
                        listener_port,
                        gateway_ip,
                        capture_url,
                        asdict(store),
                        asdict(independent),
                    )
                ),
            )
            challenge = read_line(stream)
            worker_id = UUID(challenge)
            if str(worker_id) != challenge or worker_id.version != 4:
                raise unavailable()
            task = approve(worker_id)
            if type(task) is not CalendarCloseHandoff:
                raise unavailable()
            scope = task.controller.scope
            if (
                scope.worker_instance_id != worker_id
                or scope.capture_url != capture_url
                or reopen_guard() != scope
            ):
                raise unavailable()
            send_line(stream, canonical(asdict(scope)))
            while True:
                query = read_line(stream)
                if reopen_guard() != scope:
                    raise unavailable()
                if query == "guard":
                    reply = canonical(asdict(scope))
                elif query == "clock":
                    reply = clock().isoformat()
                elif query in {b.intent_sha256 for b in scope.bindings}:
                    rows = originals.reopen(scope.generation, query)
                    if type(rows) is not tuple or len(rows) > 1:
                        raise unavailable()
                    if not rows:
                        reply = "[]"
                    else:
                        item = rows[0]
                        if item.generation != scope.generation or item.intent_sha256 != query:
                            raise unavailable()
                        reply = canonical(asdict(item) | {"body": item.body.hex()})
                else:
                    raise unavailable()
                send_line(stream, reply)
