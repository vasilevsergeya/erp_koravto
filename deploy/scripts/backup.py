#!/usr/bin/env python3
import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit
from zoneinfo import ZoneInfo

ROOT = Path("/backups")
FILES = Path("/files")
PAYLOADS = ("database.dump", "attachments.tar.gz")


def pg_environment():
    parsed = urlsplit(os.environ["DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://", 1))
    env = os.environ.copy()
    env.update({"PGHOST": parsed.hostname or "postgres", "PGPORT": str(parsed.port or 5432),
                "PGUSER": unquote(parsed.username or "crm"), "PGPASSWORD": unquote(parsed.password or ""),
                "PGDATABASE": unquote(parsed.path.lstrip("/")), "PGCONNECT_TIMEOUT": "10"})
    return env


def run(args, env):
    result = subprocess.run(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if result.returncode:
        raise RuntimeError(f"{Path(args[0]).name}_failed")
    return result.stdout


def digest(path):
    with open(path, "rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def log(event, **fields):
    print(json.dumps({"time": datetime.now(timezone.utc).isoformat(), "event": event, **fields}), flush=True)


def s3_client():
    import boto3
    return boto3.client("s3", endpoint_url=os.getenv("S3_ENDPOINT_URL") or None,
                        region_name=os.getenv("S3_REGION") or None,
                        aws_access_key_id=os.getenv("S3_ACCESS_KEY_ID") or None,
                        aws_secret_access_key=os.getenv("S3_SECRET_ACCESS_KEY") or None)


def s3_key(snapshot, filename):
    prefix = os.getenv("BACKUP_S3_PREFIX", "crm").strip("/")
    return "/".join(filter(None, (prefix, snapshot.name, filename)))


def verify_remote_payloads(client, bucket, snapshot):
    manifest = json.loads((snapshot / "manifest.json").read_bytes())
    for filename in PAYLOADS:
        body = client.get_object(Bucket=bucket, Key=s3_key(snapshot, filename))["Body"]
        checksum = hashlib.sha256()
        try:
            for block in iter(lambda: body.read(1024 * 1024), b""):
                checksum.update(block)
        finally:
            body.close()
        if checksum.hexdigest() != manifest["sha256"][filename]:
            raise ValueError(f"S3 checksum mismatch for {snapshot.name}/{filename}")


def remote_manifest(client, bucket, snapshot):
    from botocore.exceptions import ClientError
    try:
        body = client.get_object(Bucket=bucket, Key=s3_key(snapshot, "manifest.json"))["Body"]
    except ClientError as error:
        if error.response["Error"]["Code"] in ("NoSuchKey", "404"):
            return None
        raise
    try:
        return body.read()
    finally:
        body.close()


def publish_snapshot(client, bucket, snapshot):
    from boto3.s3.transfer import TransferConfig
    manifest = (snapshot / "manifest.json").read_bytes()
    existing = remote_manifest(client, bucket, snapshot)
    if existing is not None and existing != manifest:
        raise ValueError(f"A different manifest exists for {snapshot.name}")
    if existing is None:
        transfer = TransferConfig(max_concurrency=2)
        for filename in PAYLOADS:
            client.upload_file(str(snapshot / filename), bucket, s3_key(snapshot, filename), Config=transfer)
    verify_remote_payloads(client, bucket, snapshot)
    if existing is None:
        client.put_object(Bucket=bucket, Key=s3_key(snapshot, "manifest.json"), Body=manifest)
    if remote_manifest(client, bucket, snapshot) != manifest:
        raise ValueError(f"S3 manifest mismatch for {snapshot.name}")


def prune_local(client, bucket, keep):
    snapshots = sorted(path for path in ROOT.glob("crm-*")
                       if re.fullmatch(r"crm-\d{8}-\d{6}", path.name) and not path.is_symlink() and path.is_dir())
    if keep is None:
        cutoff = time.time() - 30 * 86400
        expired = [path for path in snapshots if path.stat().st_mtime < cutoff]
    else:
        expired = snapshots[:-keep]
    for path in expired:
        if bucket:
            if {p.name for p in path.iterdir()} != {*PAYLOADS, "manifest.json"}:
                continue
            if any(not p.is_file() or p.is_symlink() for p in path.iterdir()):
                continue
            manifest = (path / "manifest.json").read_bytes()
            if remote_manifest(client, bucket, path) != manifest:
                continue
            checksums = json.loads(manifest)["sha256"]
            if any(digest(path / file) != checksums[file] for file in PAYLOADS):
                continue
            verify_remote_payloads(client, bucket, path)
        shutil.rmtree(path)


def backup(name=None):
    os.umask(0o077)
    ROOT.mkdir(parents=True, exist_ok=True)
    with open(ROOT / ".backup.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if name is None:
            name = datetime.now(ZoneInfo(os.getenv("TZ", "Asia/Seoul"))).strftime("crm-%Y%m%d-%H%M%S")
        snapshot = ROOT / name
        bucket = os.getenv("BACKUP_S3_BUCKET")
        keep = int(os.environ["BACKUP_LOCAL_COPIES"]) if os.getenv("BACKUP_LOCAL_COPIES") else None
        if keep is not None and (keep < 1 or not bucket):
            raise ValueError("BACKUP_LOCAL_COPIES requires S3 and at least one local copy")
        if not snapshot.exists():
            create_snapshot(snapshot)
        client = s3_client() if bucket else None
        if bucket:
            publish_snapshot(client, bucket, snapshot)
        prune_local(client, bucket, keep)
        metadata = json.loads((snapshot / "manifest.json").read_bytes())
        (ROOT / "status.json").write_text(json.dumps({"last_success": metadata["created_at"], "snapshot": name}))
        log("backup.complete", snapshot=name, bytes=(snapshot / "database.dump").stat().st_size)


def create_snapshot(snapshot):
    name = snapshot.name
    work = ROOT / (".partial-" + name)
    work.mkdir()
    try:
        env = pg_environment()
        dump = work / "database.dump"
        run(["pg_dump", "--format=custom", "--no-owner", "--no-acl", "--file", str(dump)], env)
        run(["pg_restore", "--list", str(dump)], env)
        archive = work / "attachments.tar.gz"
        with tarfile.open(archive, "w:gz", dereference=True) as output:
            # Files are immutable UUID objects. Database snapshot precedes files snapshot.
            for file in FILES.rglob("*"):
                if file.is_file() and not file.is_symlink():
                    output.add(file, arcname=file.relative_to(FILES), recursive=False)
        metadata = {"created_at": datetime.now(timezone.utc).isoformat(),
                    "database": env["PGDATABASE"], "files_backend": "local-volume",
                    "master_key_included": False,
                    "sha256": {file.name: digest(file) for file in (dump, archive)}}
        (work / "manifest.json").write_text(json.dumps(metadata, indent=2))
        work.rename(snapshot)
    except Exception:
        shutil.rmtree(work, ignore_errors=True)
        raise


def restore(snapshot, database):
    if not re.fullmatch(r"crm_restore_[a-zA-Z0-9_]{1,40}", database):
        raise ValueError("Target must be a NEW database named crm_restore_<name>")
    snapshot = Path(snapshot).resolve(strict=True)
    manifest = json.loads((snapshot / "manifest.json").read_text())
    for name in ("database.dump", "attachments.tar.gz"):
        if digest(snapshot / name) != manifest["sha256"][name]:
            raise ValueError("Backup checksum mismatch")
    env = pg_environment()
    # createdb refuses an existing target. Production databases are never dropped here.
    run(["createdb", database], env)
    try:
        run(["pg_restore", "--exit-on-error", "--single-transaction", "--no-owner", "--no-acl", "--dbname", database, str(snapshot / "database.dump")], env)
        log("restore.complete", database=database)
    except Exception:
        log("restore.failed", database=database, action="Inspect the new target; source database was not changed")
        raise


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["once", "schedule", "restore"])
    parser.add_argument("snapshot", nargs="?")
    parser.add_argument("--database")
    args = parser.parse_args()
    if args.action == "once":
        backup()
    elif args.action == "restore":
        if not args.snapshot or not args.database:
            parser.error("restore requires SNAPSHOT --database crm_restore_NAME")
        restore(args.snapshot, args.database)
    else:
        zone = ZoneInfo(os.getenv("TZ", "Asia/Seoul"))
        while True:
            current = datetime.now(zone)
            target = current.replace(hour=3, minute=0, second=0, microsecond=0)
            if target <= current:
                target += timedelta(days=1)
            log("backup.scheduled", next_run=target.isoformat())
            while datetime.now(zone) < target:
                time.sleep(min(60, max(0, (target - datetime.now(zone)).total_seconds())))
            name = datetime.now(zone).strftime("crm-%Y%m%d-%H%M%S")
            for attempt in range(3):
                try:
                    backup(name)
                    break
                except Exception as error:
                    log("backup.failed", error_type=type(error).__name__, attempt=attempt + 1)
                    time.sleep(60)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        log("backup.command_failed", error_type=type(error).__name__)
        raise SystemExit(1) from None
