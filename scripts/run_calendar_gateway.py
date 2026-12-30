"""Linux-only, one-shot managed calendar worker. No command-line activation."""

from __future__ import annotations

import json
import os
import socket
import stat
import sys
from argparse import ArgumentParser
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, BinaryIO, cast
from uuid import UUID

from scripts.calendar_gateway_task import CONTROL, peer_uid, read_line, send_line

if TYPE_CHECKING:
    import psycopg

    from apps.data_center.infrastructure.calendar_close_controller import CalendarRound
    from apps.data_center.infrastructure.calendar_close_delivery import CalendarDelivery
    from apps.data_center.infrastructure.calendar_close_journal import CalendarJournal


def _object(value: object) -> dict[str, object]:
    if type(value) is not dict:
        raise ValueError("invalid calendar input")
    return cast(dict[str, object], value)


def _array(value: object) -> list[object]:
    if type(value) is not list:
        raise ValueError("invalid calendar input")
    return cast(list[object], value)


def _str(value: object) -> str:
    if type(value) is not str or not value:
        raise ValueError("invalid calendar input")
    return value


def _int(value: object) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError("invalid calendar input")
    return value


def _round(text: str) -> CalendarRound:
    from apps.data_center.application.calendar_dispatch import CalendarBinding
    from apps.data_center.application.calendar_readback import (
        CalendarPointer,
        CalendarReadbackTarget,
    )
    from apps.data_center.domain.egress_routing import EgressRequestContext
    from apps.data_center.infrastructure.calendar_close_controller import CalendarRound
    from apps.data_center.infrastructure.calendar_close_journal import canonical, unavailable

    raw = _object(json.loads(text))
    t = _object(raw["target"])
    target = CalendarReadbackTarget(
        _str(t["instance_id"]),
        _str(t["system_identifier"]),
        _str(t["database_name"]),
        _str(t["reader_role"]),
        _int(t["database_oid"]),
        (),
    )
    binds = []
    for element in _array(raw["bindings"]):
        b = _object(element)
        ctx = _object(b["context"])
        binds.append(
            CalendarBinding(
                date.fromisoformat(_str(b["day"])),
                _str(b["binding_sha256"]),
                _str(b["intent_sha256"]),
                _str(b["exchange"]),
                date.fromisoformat(_str(b["start"])),
                date.fromisoformat(_str(b["end"])),
                EgressRequestContext(
                    _int(ctx["provider_id"]),
                    _str(ctx["dataset_key"]),
                    _str(ctx["target_url"]),
                    _str(ctx["deployment_region"]),
                ),
            )
        )
    if len(binds) != 2:
        raise unavailable()
    pointers = []
    for element in _array(raw["pointers"]):
        p = _object(element)
        pointers.append(
            CalendarPointer(
                _str(p["dataset_key"]),
                _str(p["publication_key"]),
                _str(p["activation_id"]),
                UUID(_str(p["publication_id"])),
                _str(p["publication_hash"]),
                UUID(_str(p["pointer_id"])),
                datetime.fromisoformat(_str(p["updated_at"])),
            )
        )
    scope = CalendarRound(
        generation=UUID(_str(raw["generation"])),
        worker_instance_id=UUID(_str(raw["worker_instance_id"])),
        capture_url=_str(raw["capture_url"]),
        actor_id=_str(raw["actor_id"]),
        actor_sha256=_str(raw["actor_sha256"]),
        authority_sha256=_str(raw["authority_sha256"]),
        bindings=(binds[0], binds[1]),
        cutoff=datetime.fromisoformat(_str(raw["cutoff"])),
        valid_until=datetime.fromisoformat(_str(raw["valid_until"])),
        pointers=tuple(pointers),
        target=target,
        prior_head=_str(raw["prior_head"]),
        request_limit=_int(raw["request_limit"]),
    )
    if canonical(asdict(scope)) != text:
        raise unavailable()
    return scope


def _challenge(stream: BinaryIO, instance_id: UUID) -> str:
    send_line(stream, str(instance_id))
    return read_line(stream)


class _Originals:
    def __init__(self, stream: BinaryIO) -> None:
        self._stream = stream
        self._lock = Lock()
        self._approved: CalendarRound | None = None
        self._failed = False

    def approve(self, instance_id: UUID) -> CalendarRound:
        """Pass only the live public challenge to the original task."""
        if self._approved is not None or self._failed:
            raise PermissionError("calendar challenge consumed")
        self._failed = True
        scope = _round(_challenge(self._stream, instance_id))
        if scope.worker_instance_id != instance_id:
            raise PermissionError("calendar challenge mismatch")
        self._approved = scope
        self._failed = False
        return scope

    def _read(self, query: str) -> str:
        with self._lock:
            if self._failed or self._approved is None:
                raise PermissionError("inactive calendar channel")
            self._failed = True
            send_line(self._stream, query)
            response = read_line(self._stream)
            self._failed = False
            return response

    def guard(self) -> CalendarRound:
        """The original task must actively reauthenticate this round on every reopen."""
        from apps.data_center.infrastructure.calendar_close_journal import canonical, unavailable

        if self._approved is None or self._read("guard") != canonical(asdict(self._approved)):
            raise unavailable()
        return self._approved

    def clock(self) -> datetime:
        """Use the original task's independently checked UTC clock."""
        return datetime.fromisoformat(self._read("clock"))

    def reopen(self, generation: UUID, intent_sha256: str) -> tuple[CalendarDelivery, ...]:
        """Read one protected original or explicit absence. Never infer absence on error."""
        from apps.data_center.infrastructure.calendar_close_delivery import CalendarDelivery
        from apps.data_center.infrastructure.calendar_close_journal import canonical, unavailable

        scope = self._approved
        if (
            scope is None
            or scope.generation != generation
            or intent_sha256 not in {b.intent_sha256 for b in scope.bindings}
        ):
            raise unavailable()
        text = self._read(intent_sha256)
        if text == "[]":
            return ()
        row = _object(json.loads(text))
        reply = CalendarDelivery(
            generation,
            intent_sha256,
            _str(row["receipt_sha256"]),
            bytes.fromhex(_str(row["body"])),
            datetime.fromisoformat(_str(row["received_at"])),
            scope.capture_url,
            scope.capture_protocol,
        )
        if canonical(asdict(reply) | {"body": reply.body.hex()}) != text:
            raise unavailable()
        return (reply,)


def _journal(value: object, service: str) -> CalendarJournal:
    import psycopg

    from apps.data_center.infrastructure.calendar_close_journal import (
        CalendarJournal,
        JournalIdentity,
    )

    row = _object(value)
    identity = JournalIdentity(
        _str(row["system_identifier"]),
        _str(row["database"]),
        _int(row["database_oid"]),
        _str(row["writer"]),
        _str(row["reader"]),
    )

    def connect(role: str) -> psycopg.Connection[tuple[object, ...]]:
        return psycopg.connect(service=service + "_" + role, sslmode="verify-full", autocommit=True)

    return CalendarJournal(identity, lambda: connect("writer"), lambda: connect("reader"))


def _launch(stream: BinaryIO) -> None:
    from apps.data_center.calendar_close_composition import serve_calendar_gateway
    from apps.data_center.infrastructure.calendar_close_journal import canonical, unavailable

    header = read_line(stream)
    listener, port, gateway, url, left, right = _array(json.loads(header))
    store = _journal(left, "calendar_store")
    independent = _journal(right, "calendar_independent")
    if (
        canonical(
            (listener, port, gateway, url, asdict(store.identity), asdict(independent.identity))
        )
        != header
    ):
        raise unavailable()
    channel = _Originals(stream)
    serve_calendar_gateway(
        listener_ip=_str(listener),
        listener_port=_int(port),
        gateway_ip=_str(gateway),
        capture_url=_str(url),
        store=store,
        independent=independent,
        await_approval=channel.approve,
        reopen_guard=channel.guard,
        clock=channel.clock,
        originals=channel,
    )


def main() -> None:
    """Run once behind a managed private Unix socket, outside the normal Web entrypoint."""
    if (
        not sys.platform.startswith("linux")
        or os.getuid() == 0
        or os.geteuid() != os.getuid()
        or "django" in sys.modules
        or any(name == "core" or name.startswith(("core.", "apps.")) for name in sys.modules)
    ):
        raise PermissionError("dedicated Linux launch required")
    parser = ArgumentParser(allow_abbrev=False)
    parser.add_argument("--task-uid", type=int, required=True)
    parser.add_argument("--timeout", type=int, required=True)
    args = parser.parse_args()
    parent = CONTROL.parent.lstat()
    node = CONTROL.lstat()
    if (
        not stat.S_ISDIR(parent.st_mode)
        or not stat.S_ISSOCK(node.st_mode)
        or args.task_uid != parent.st_uid
        or args.timeout <= 0
        or parent.st_uid != node.st_uid
        or stat.S_IMODE(parent.st_mode) != 0o750
        or stat.S_IMODE(node.st_mode) != 0o660
        or parent.st_gid != node.st_gid
        or parent.st_gid != os.getgid()
        or not os.statvfs(CONTROL.parent).f_flag & os.ST_RDONLY
    ):
        raise PermissionError("private control mount required")
    services = Path("/run/calendar-services/pg_service.conf")
    service_stat = services.lstat()
    if (
        not stat.S_ISREG(service_stat.st_mode)
        or services.parent.is_symlink()
        or service_stat.st_uid not in (0, os.getuid())
        or service_stat.st_nlink != 1
        or stat.S_IMODE(service_stat.st_mode) & 0o037
        or not os.statvfs(services).f_flag & os.ST_RDONLY
    ):
        raise PermissionError("private calendar service file required")
    os.environ["DJANGO_SETTINGS_MODULE"] = "core.settings.calendar_capture"
    os.environ["PGSERVICEFILE"] = str(services)
    import django

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as link:
        link.settimeout(args.timeout)
        link.connect(str(CONTROL))
        if peer_uid(link) != node.st_uid:
            raise PermissionError("unexpected calendar owner")
        django.setup()
        with cast(BinaryIO, link.makefile("rwb")) as stream:
            _launch(stream)


if __name__ == "__main__":
    main()
