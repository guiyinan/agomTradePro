"""Read-only DATA-02 preflight after release. Start with the independently pinned checker.

Run from the isolated observation directory under -IBS. The supervisor authenticates
the checker bytes before execution and supplies the release and daily evidence pins.
The trusted parent verifies and unseals the inputs in memory, then sends one UTF-8
coverage document through a private pipe. --coverage pins the exact bytes before EOF.
Only the frozen checkout provides project imports. Never execute the close driver.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, reset_tzpath


def _require(ok: bool, label: str) -> None:
    if not ok:
        raise ValueError(label)


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    record = dict(pairs)
    _require(len(record) == len(pairs), "ambiguous evidence")
    return record


def _checkout(root: Path, commit: str) -> str:
    """Check the detached worktree before importing even a single project helper."""
    git = root / ".git"
    _require(
        re.fullmatch("[0-9a-f]{40}", commit) is not None
        and git.resolve(strict=True) == git
        and git.is_dir()
        and not (git / "commondir").exists()
        and not (git / "objects/info/alternates").exists()
        and (git / "HEAD").read_text("ascii").strip() == commit,
        "checkout",
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_NO_LAZY_FETCH="1",
        GIT_ALLOW_PROTOCOL="",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
    )

    def query(*args: str) -> bytes:
        result = subprocess.run(
            [
                "git",
                "--no-replace-objects",
                "--no-optional-locks",
                "-c",
                "core.fsmonitor=false",
                "-c",
                "core.longpaths=true",
                *args,
            ],
            cwd=root,
            env=env,
            stdin=subprocess.DEVNULL,
            check=True,
            capture_output=True,
            timeout=30,
        )
        _require(not result.stderr, "git diagnostics")
        return result.stdout

    _require(not query("ls-files", "--deleted", "-z"), "missing tracked files")
    # An excluded or hidden file could shadow a frozen import, including via a .pyc.
    _require(
        not query(
            "status",
            "--porcelain=v1",
            "--ignored=matching",
            "--untracked-files=all",
            "--ignore-submodules=none",
        ),
        "unclean checkout",
    )
    _require(
        all(
            row.startswith((b"H 100644 ", b"H 100755 "))
            for row in query("ls-files", "-v", "--stage", "-z").split(b"\0")
            if row
        ),
        "hidden index entries",
    )
    return query("rev-parse", "--verify", "HEAD^{tree}").decode("ascii").strip()


def _review(args: argparse.Namespace) -> dict[str, object]:
    _require(
        sys.stdin is not None
        and not sys.stdin.isatty()
        and stat.S_ISFIFO(os.fstat(sys.stdin.fileno()).st_mode),
        "private pipe required",
    )
    limit = 16 * 1024 * 1024
    with sys.stdin.buffer as stream:
        raw = stream.read(limit + 1)
    _require(
        0 < len(raw) <= limit and hashlib.sha256(raw).hexdigest() == args.coverage,
        "protected input",
    )
    payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    _require(isinstance(payload, dict), "coverage input")

    case = Path.cwd()
    root = case / "checkout"
    evidence = case / "evidence"
    _require(not (evidence / "coverage.json").exists(), "unprotected input")
    # Authenticate the original packet before the checkout can provide any code.
    ticket = evidence / "candidate.json"
    _require(
        ticket.resolve(strict=True) == ticket
        and ticket.is_file()
        and ticket.stat().st_size <= 1024 * 1024,
        "packet",
    )
    raw_packet = ticket.read_bytes()
    _require(hashlib.sha256(raw_packet).hexdigest() == args.packet, "release packet")
    packet = json.loads(raw_packet, object_pairs_hook=_unique)
    tree = _checkout(root, args.candidate)
    _require(
        packet["candidate"] == args.candidate
        and packet["source"] == tree
        and packet["immutable"] == args.image
        and packet["requires_separate_instance_decision"] is True
        and packet["reviews_only"] is True
        and packet["day_included"] is False,
        "release scope",
    )
    os.chdir(root)
    sys.path.append(str(root))
    from scripts.rehearsal_checkpoint import tree_digest
    from shared.release_rehearsal_file_io import read_regular_file

    _require(
        tree_digest(evidence) == args.evidence
        and read_regular_file(evidence, "candidate.json", 1024 * 1024) == raw_packet,
        "daily evidence",
    )

    def document(name: str, pin: str | None = None) -> dict[str, Any]:
        raw = read_regular_file(evidence, name, 16 * 1024 * 1024)
        _require(pin is None or hashlib.sha256(raw).hexdigest() == pin, "artifact")
        value = json.loads(raw, object_pairs_hook=_unique)
        if not isinstance(value, dict):
            raise ValueError("invalid observation")
        return value

    driver = packet["driver"]
    _require(
        re.fullmatch(r"[a-zA-Z0-9_]+\.py", driver) is not None
        and hashlib.sha256(read_regular_file(evidence, driver, 1024 * 1024)).hexdigest()
        == packet["script"],
        "driver",
    )
    # Private L1 has a build-only receipt. The public site's manifest is unrelated.
    build = document("observed.json", args.build)
    (name,) = [k for k in build if k.startswith("remote-build-report-") and k.endswith(".json")]
    report = build[name]["value"]
    verified = build["verified-after.json"]["value"]
    tag = report["release_tag"]
    _require(
        type(report["version"]) is int
        and report["version"] == 1
        and re.fullmatch(r"[0-9]{14}", tag) is not None
        and re.fullmatch(rf"remote-build-report-{tag}-[a-f0-9]{{32}}\.json", name) is not None
        and report["deployed"] is False
        and re.fullmatch("sha256:[a-f0-9]{64}", args.image) is not None
        and build["head"] == report["source_commit"] == verified["revision"] == args.candidate
        and build["tree"] == tree
        and build["image"] == report["image_id"] == verified["image_id"] == args.image
        and re.fullmatch("[a-f0-9]{64}", build[name]["digest"]) is not None
        and build[name]["digest"] == verified["sha256"][name],
        "private build",
    )
    # The approved baseline exists only as a digest. Bind actual policy bytes to
    # the independent two-role receipt without executing the in-memory builder.
    programs = packet["programs"]
    runtime = document("runtime.json", args.runtime)
    _require(
        runtime["candidate"] == args.candidate
        and runtime["image"] == args.image
        and runtime["site_after"] == runtime["site_before"] == programs["site"]
        and runtime["phase"] == "done"
        and all(runtime[k] is True for k in ("pass_all", "clean", "db_retained")),
        "runtime scope",
    )
    for role in ("ordinary", "capture"):
        receipt = runtime["receipts"][role]
        app = receipt["application"]
        _require(
            receipt["phase"] == "verified"
            and receipt["rc"] == receipt["stderr_size"] == 0
            and app["pass"] is True
            and app["role_valid"] is True
            and app["audit"]["valid_until"] == programs["v5"],
            "role evidence",
        )
    policy = runtime["receipts"]["ordinary"]["application"]["policy"]
    config = read_regular_file(evidence, "provider-settings.json", 16 * 1024 * 1024)
    _require(
        hashlib.sha256(config).hexdigest() == policy["sha"]
        and isinstance(policy["snapshot"], str)
        and policy["snapshot"].encode("utf-8") == config,
        "controlled configuration",
    )

    day = date.fromisoformat(args.session)
    binding = document(f"binding-{day:%Y%m%d}.json")
    _require(
        day.isoformat() == args.session == binding["day"]
        and binding["candidate"] == args.candidate
        and binding["tree"] == tree
        and binding["image"] == args.image,
        "bound candidate",
    )
    approval = document("daily-lease-decision.json", binding["approval_sha256"])
    authorization = document("release-authorization.json", binding["release"])
    acceptance = authorization["acceptance"]
    reviewers = approval["evidence"]
    _require(
        authorization["revocable"] is True
        and approval["preserve_revocation"] is True
        and isinstance(reviewers, dict)
        and set(reviewers) == {"A", "B", "C"}
        and len(set(reviewers.values())) == 3
        and all(re.fullmatch("[a-f0-9]{64}", pin) for pin in reviewers.values()),
        "independent review",
    )
    _require(
        acceptance["release_scope"] == args.packet
        and acceptance["program"] == packet["script"]
        and acceptance["reopen"] == packet["programs"]["entry"]
        and re.fullmatch("[a-f0-9]{64}", programs["baseline"]) is not None
        and acceptance["application"] == programs["baseline"]
        and all(
            isinstance(binding[k], str) and binding[k] and approval[k] == binding[k]
            for k in ("release", "lease", "scope", "worker")
        ),
        "daily binding",
    )

    # These three records refer to the same challenge, pre-request listener and binding.
    instance = document("instance-review.json", approval["review"])
    live = document("serving-lease.json", args.serving)
    claim = live["claim"]
    _require(
        binding["serving"] == args.serving
        and instance["candidate"] == args.candidate
        and instance["tree"] == tree
        and instance["image"] == args.image
        and instance["grant"] is False
        and instance["claims"] == instance["requests"] == live["requests"] == live["slots"] == 0
        and live["refuses_retries"] is True
        and live["day"] == args.session
        and instance["worker"] == live["worker"] == binding["worker"]
        and instance["challenge"] == live["challenge"] == binding["challenge"]
        and binding["challenge"]
        and instance["release"] == live["application"] == claim["release"] == binding["release"]
        and instance["stored_scope"] == live["lease"] == claim["lease"] == binding["lease"]
        and instance["application"] == claim["scope"] == binding["scope"]
        and instance["authority"] == approval["seal"] == live["scope"]
        and claim["review"] == binding["approval_sha256"]
        and live["listener"]["pid"] == instance["pid"]
        and live["listener"]["uid"] == 48132
        and live["listener"]["port"] == 18444,
        "serving instance",
    )

    # Do not fall back to system or development timezone files on Windows.
    read_regular_file(evidence, "zoneinfo/Asia/Shanghai", 1024 * 1024)
    reset_tzpath([str(evidence / "zoneinfo")])
    from scripts.review_personal_daily_coverage import review_coverage

    _require(
        Path(review_coverage.__code__.co_filename).resolve(strict=True)
        == root / "scripts/review_personal_daily_coverage.py",
        "review origin",
    )

    def canonical(value: object) -> bytes:
        return json.dumps(
            value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False
        ).encode("ascii")

    metadata = document("metadata.json")
    _require(
        metadata["qualification"] is False
        and type(metadata["credit"]) is int
        and metadata["credit"] == 0
        and metadata["observed"] == payload["observed_at"]
        and canonical(metadata["scope"]) == canonical(payload["pointers"])
        and metadata["protected"]["original"]
        == hashlib.sha256(canonical(payload["records"])).hexdigest(),
        "sealed coverage metadata",
    )
    stamp = datetime.fromisoformat(payload["observed_at"])
    _require(
        payload["session"] == args.session
        and stamp.utcoffset() is not None
        and stamp.astimezone(ZoneInfo("Asia/Shanghai")).date() == day,
        "daily metadata",
    )
    for members in (payload["stocks"], payload["funds"]):
        _require(type(members) is list and len(set(members)) == len(members), "invalid scope")
    result = review_coverage(
        stocks=frozenset(payload["stocks"]),
        funds=frozenset(payload["funds"]),
        fields=payload["fields"],
        observed_at=stamp,
        session=day,
        pointers=payload["pointers"],
        records=payload["records"],
    )
    _require(canonical(metadata["review"]) == canonical(result), "coverage result")
    _require(
        tree_digest(evidence) == args.evidence and _checkout(root, args.candidate) == tree,
        "observation changed",
    )
    return {
        "candidate": args.candidate,
        "tree": tree,
        "session": args.session,
        "evidence": args.evidence,
        "coverage_sha256": args.coverage,
        "coverage": {
            "required_cells": result["required_cells"],
            "metadata_holds": result["metadata_holds"],
            "days_credited": 0,
        },
    }


def main() -> int:
    """Check one independently authorized observation without assigning research credit."""
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in (
        "candidate",
        "packet",
        "build",
        "runtime",
        "serving",
        "session",
        "image",
        "evidence",
        "coverage",
    ):
        parser.add_argument("--" + key, required=True)
    args = parser.parse_args()
    try:
        _require(
            sys.flags.isolated == 1
            and sys.flags.no_site == 1
            and sys.flags.dont_write_bytecode == 1
            and sys.argv[0] == "-c",
            "isolated launcher",
        )
        summary = _review(args)
    except (
        ValueError,
        TypeError,
        OSError,
        LookupError,
        AttributeError,
        OverflowError,
        RecursionError,
        ImportError,
        subprocess.SubprocessError,
    ):
        print("Daily candidate or observation unverified", file=sys.stderr)
        return 1
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
