"""Work host only. Read one private address JSON, never print paths or images."""

import argparse
import json
import os
import tempfile
from pathlib import Path
from uuid import UUID

from work import (
    Address,
    Approval,
    Fingerprint,
    approvals,
    approvals_path,
    digest,
    image,
    manifest,
    matches,
    is_as_built,
    parameters,
    query,
    read_file,
    source,
    source_image,
)


def save(entries: dict[UUID, Approval]) -> None:
    path = approvals_path()
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as fp:
        fp.write(manifest.dump_json(entries, indent=2))
    os.replace(fp.name, path)


def review(address: Address, args: argparse.Namespace) -> None:
    params = parameters(address)
    if not params:
        raise SystemExit("needs_address")
    entries = approvals()
    groups: list[Fingerprint] = []
    hashes = {}
    rows = query(params)
    for row in rows:
        file_id = row["file_id"]
        if not file_id or not matches(row, params) or not is_as_built(row):
            continue
        if args.command == "approve" and args.file_id != file_id:
            continue
        try:
            kind, raw = source(row)
            sha = digest(raw)
            fp = Fingerprint.of(source_image(raw))
        except (ValueError, OSError):
            print(json.dumps({"file_id": str(file_id), "unreadable": True}))
            continue
        if args.command == "approve":
            if args.sha256 != sha:
                raise SystemExit("source changed")
            masked = read_file(args.masked.parent, args.masked.name)
            image(masked)
            key = digest(masked)
            if key == sha:
                raise SystemExit("refusing original bytes")
            out = approvals_path().parent / "masked"
            out.mkdir(exist_ok=True, mode=0o700)
            dest = out / (key + ".jpg")
            if not dest.exists():
                with dest.open("xb") as handle:
                    handle.write(masked)
            if digest(read_file(out, dest.name)) != key:
                raise SystemExit("derivative mismatch")
            entries[file_id] = Approval(case_id=row["case_id"], source=sha, masked=key)
            save(entries)
            (approvals_path().parent / "blocked" / str(file_id)).unlink(missing_ok=True)
            return
        group = next((i for i, old in enumerate(groups) if old.close(fp)), len(groups))
        if group == len(groups):
            groups.append(fp)
        print(
            json.dumps(
                {
                    "file_id": str(file_id),
                    "sha256": sha,
                    "kind": kind,
                    "exact_duplicate": sha in hashes,
                    "visual_group": group + 1,
                    "source_approved": file_id in entries
                    and entries[file_id].case_id == row["case_id"]
                    and entries[file_id].source == sha,
                }
            )
        )
        hashes[sha] = group
    if args.command == "approve":
        raise SystemExit("eligible file not found")
    if len(rows) == 257:
        print("Result may be truncated")


def main() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list").add_argument("address", type=Path)
    approve = commands.add_parser("approve")
    approve.add_argument("address", type=Path)
    approve.add_argument("file_id", type=UUID)
    approve.add_argument("sha256")
    approve.add_argument("masked", type=Path)
    approve.add_argument("--confirm-reviewed", action="store_true", required=True)
    commands.add_parser("revoke").add_argument("file_id", type=UUID)
    args = parser.parse_args()
    if args.command == "revoke":
        entries = approvals()
        directory = approvals_path().parent / "blocked"
        directory.mkdir(mode=0o700, exist_ok=True)
        (directory / str(args.file_id)).touch(mode=0o600)
        entries.pop(args.file_id, None)
        save(entries)
        return
    review(Address.model_validate_json(args.address.read_bytes()), args)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit(type(exc).__name__) from None
