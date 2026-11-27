#!/usr/bin/env python3

import argparse
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

DB_NAME = "calendar_db"
DEFAULT_PORT = 5432
DEFAULT_VERSION = "v19.0"
USERNAME = "henninb"
REMOTE_DEST = "raspi:/home/pi/downloads/calendar-db-bkp/"

# pg_dump command. pg_dump refuses servers newer than itself, so when the local
# pg_dump is older than the server (and PG_DUMP is not set), select_pg_dump()
# switches to CONTAINER_PG_DUMP, which runs pg_dump from the postgres image.
# Set PG_DUMP to force a specific command.
PG_DUMP: list[str] = shlex.split(os.environ.get("PG_DUMP", "pg_dump"))
CONTAINER_PG_DUMP = Path(__file__).resolve().parent / "pg_dump-container.sh"



def setup_logging(log_file: Path) -> logging.Logger:
    logger = logging.getLogger("backup")
    logger.setLevel(logging.DEBUG)
    fmt = logging.Formatter("[%(asctime)s] %(levelname)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    for handler in (logging.FileHandler(log_file), logging.StreamHandler()):
        handler.setFormatter(fmt)
        logger.addHandler(handler)
    return logger


def check_dependencies(logger: logging.Logger) -> None:
    missing = [cmd for cmd in ("psql", PG_DUMP[0], "scp") if not shutil.which(cmd)]
    if missing:
        logger.error(f"Missing required tools: {', '.join(missing)}")
        sys.exit(2)
    logger.info("All required dependencies found")


def check_pgpass(server: str, port: int, logger: logging.Logger) -> None:
    pgpass = Path.home() / ".pgpass"
    if not pgpass.exists():
        logger.error(
            f"~/.pgpass not found. Create it:\n"
            f"  {server}:{port}:{DB_NAME}:{USERNAME}:your_password\n"
            f"  chmod 600 ~/.pgpass"
        )
        sys.exit(1)
    perms = oct(pgpass.stat().st_mode)[-3:]
    if perms != "600":
        logger.error(f"~/.pgpass has incorrect permissions ({perms}). Run: chmod 600 ~/.pgpass")
        sys.exit(1)
    os.environ["PGPASSFILE"] = str(pgpass)
    logger.info("~/.pgpass found with correct permissions")


def test_db_connection(server: str, port: int, logger: logging.Logger) -> None:
    logger.info(f"Testing connectivity to {server}:{port}")
    result = subprocess.run(
        ["psql", "-h", server, "-p", str(port), "-U", USERNAME, "-d", DB_NAME, "-c", "SELECT 1;"],
        capture_output=True,
    )
    if result.returncode != 0:
        logger.error(f"Cannot connect to {server}:{port} as {USERNAME}")
        logger.error("Check: server running, network reachable, ~/.pgpass credentials correct")
        sys.exit(3)
    logger.info("Database connectivity test passed")


def pg_dump_major(cmd: list[str]) -> int | None:
    """Major version of the pg_dump that cmd runs, or None if it cannot be determined."""
    try:
        result = subprocess.run([*cmd, "--version"], capture_output=True, text=True)
    except OSError:
        return None
    match = re.search(r"\)\s*(\d+)", result.stdout)
    return int(match.group(1)) if result.returncode == 0 and match else None


def select_pg_dump(server: str, port: int, logger: logging.Logger) -> None:
    """Make sure PG_DUMP is at least the server's major version.

    Falls back to CONTAINER_PG_DUMP when the local pg_dump is too old and
    PG_DUMP was not set explicitly.
    """
    global PG_DUMP
    result = subprocess.run(
        ["psql", "-X", "-h", server, "-p", str(port), "-U", USERNAME, "-d", DB_NAME, "-tA", "-c",
         "SHOW server_version_num"],
        capture_output=True,
        text=True,
    )
    try:
        server_major = int(result.stdout.strip()) // 10000
    except ValueError:
        logger.error(f"Cannot determine server version: {result.stderr.strip()}")
        sys.exit(2)

    local_major = pg_dump_major(PG_DUMP)
    if local_major is not None and local_major >= server_major:
        logger.info(f"pg_dump {local_major} matches server {server_major}: using {' '.join(PG_DUMP)}")
        return

    if "PG_DUMP" in os.environ:
        logger.error(f"PG_DUMP={os.environ['PG_DUMP']} is pg_dump {local_major}, older than server {server_major}")
        sys.exit(2)
    if not CONTAINER_PG_DUMP.is_file() or not shutil.which("podman"):
        logger.error(
            f"pg_dump {local_major} is older than server {server_major}, and the fallback "
            f"{CONTAINER_PG_DUMP.name} (needs podman) is not available"
        )
        sys.exit(2)

    container_major = pg_dump_major([str(CONTAINER_PG_DUMP)])
    if container_major is None or container_major < server_major:
        logger.error(f"{CONTAINER_PG_DUMP.name} gives pg_dump {container_major}, older than server {server_major}")
        sys.exit(2)
    PG_DUMP = [str(CONTAINER_PG_DUMP)]
    logger.info(
        f"Local pg_dump {local_major} is older than server {server_major}: "
        f"using {CONTAINER_PG_DUMP.name} (pg_dump {container_major})"
    )


def generate_unique_path(base: str, ext: str) -> Path:
    path = Path(f"{base}.{ext}")
    counter = 0
    while path.exists():
        counter += 1
        if counter > 99:
            raise RuntimeError("100+ backup files exist — clean up old backups before running again")
        path = Path(f"{base}-{counter}.{ext}")
    return path


def run_pg_dump(server: str, port: int, out_path: Path, logger: logging.Logger) -> None:
    logger.info(f"Creating pg_dump: {out_path}")
    with open(out_path, "wb") as f:
        result = subprocess.run(
            [*PG_DUMP, "-h", server, "-p", str(port), "-U", USERNAME, "-F", "t", "-d", DB_NAME],
            stdout=f,
            stderr=subprocess.PIPE,
        )
    if result.returncode != 0:
        raise RuntimeError(f"pg_dump failed: {result.stderr.decode().strip()}")
    size = out_path.stat().st_size
    if size == 0:
        raise RuntimeError("pg_dump produced an empty file")
    logger.info(f"pg_dump complete: {size / 1024:.1f} KB")


def list_tables(server: str, port: int) -> list[str]:
    result = subprocess.run(
        ["psql", "-X", "-h", server, "-p", str(port), "-U", USERNAME, "-d", DB_NAME, "-tA", "-c",
         "SELECT table_name FROM information_schema.tables "
         "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY table_name"],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"listing tables failed: {result.stderr.strip()}")
    tables = result.stdout.split()
    if not tables:
        raise RuntimeError("no tables found in schema public")
    return tables


def export_csv(server: str, port: int, table: str, logger: logging.Logger) -> Path:
    csv_path = Path(f"{table}.csv")
    ident = '"' + table.replace('"', '""') + '"'
    # SELECT * tracks the live column set, so schema changes cannot drop or break columns.
    copy_cmd = f"\\copy (SELECT * FROM public.{ident} ORDER BY 1) TO '{csv_path}' CSV HEADER"
    result = subprocess.run(
        ["psql", "-h", server, "-p", str(port), "-U", USERNAME, "-d", DB_NAME, "-c", copy_cmd],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"CSV export of {table} failed: {result.stderr.strip()}")
    if not csv_path.exists() or csv_path.stat().st_size == 0:
        raise RuntimeError(f"CSV export of {table} produced an empty or missing file")
    logger.info(f"  {table}: {csv_path.stat().st_size} bytes")
    return csv_path


def copy_to_remote(local_path: Path, logger: logging.Logger) -> None:
    logger.info(f"Copying {local_path} to {REMOTE_DEST}")
    result = subprocess.run(
        ["scp", "-p", str(local_path), REMOTE_DEST],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"scp failed: {result.stderr.strip()}")
    logger.info("Remote copy successful")


def main() -> None:
    today = date.today().strftime("%Y-%m-%d")
    log_file = Path(f"calendar-db-backup-{today}.log")
    logger = setup_logging(log_file)

    parser = argparse.ArgumentParser(description=f"Backup {DB_NAME} PostgreSQL database")
    parser.add_argument("server", help="Database server hostname or IP")
    parser.add_argument("port", nargs="?", type=int, default=DEFAULT_PORT,
                        help=f"Database port (default: {DEFAULT_PORT})")
    parser.add_argument("version", nargs="?", default=DEFAULT_VERSION,
                        help=f"Version tag for the backup filename (default: {DEFAULT_VERSION})")
    args = parser.parse_args()

    logger.info(f"server={args.server} port={args.port} version={args.version} user={USERNAME}")

    check_dependencies(logger)
    check_pgpass(args.server, args.port, logger)
    test_db_connection(args.server, args.port, logger)
    select_pg_dump(args.server, args.port, logger)

    backup_path = generate_unique_path(f"calendar_db-{args.version}-{today}", "tar")
    logger.info(f"Backup file: {backup_path}")

    csv_files: list[Path] = []

    try:
        run_pg_dump(args.server, args.port, backup_path, logger)

        tables = list_tables(args.server, args.port)
        logger.info(f"Exporting CSV tables ({len(tables)} found)")
        for table in tables:
            csv_files.append(export_csv(args.server, args.port, table, logger))

        copy_to_remote(backup_path, logger)

    except Exception as exc:
        logger.error(f"Backup failed: {exc}")
        if backup_path.exists():
            backup_path.unlink()
            logger.info(f"Removed partial backup: {backup_path}")
        sys.exit(4)

    finally:
        for f in csv_files:
            if f.exists():
                f.unlink()
                logger.info(f"Cleaned up {f.name}")

    logger.info(f"SUCCESS: {backup_path} ({backup_path.stat().st_size / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
