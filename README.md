# Calendar Database

PostgreSQL database backups for the calendar application. This repository stores versioned database dumps used for backup and restore of the calendar app's data.

## Backup

```bash
./run-backup.py <server> [port] [version]
```

Each run produces:

- a `pg_dump -F t` archive of `calendar_db` (committed naming convention below), copied to `raspi:/home/pi/downloads/calendar-db-bkp/`
- a per-table CSV export (`SELECT *`) of every table in schema `public`, discovered at run time so new columns and tables are picked up automatically; used to eyeball sizes in the log and then deleted
- `calendar-db-backup-<date>.log`

The script overrides `PGPASSFILE` to `~/.pgpass`, so credentials must live there even if
`PGPASSFILE` points elsewhere in your environment.

## Backup File Format

Files follow the naming convention:

```
calendar_db-v<postgres_version>-<date>[-<sequence>].tar
```

Example: `calendar_db-v18.4-2026-09-20.tar`

## Restore

To restore a backup into a running PostgreSQL instance:

```bash
pg_restore -U <user> -d <database> calendar_db-v18.4-<date>.tar
```

If the local `pg_restore` is older than the `pg_dump` that wrote the archive, use the
container instead (see [PostgreSQL client versions](#postgresql-client-versions)):

```bash
./pg-container.sh pg_restore -h <server> -U <user> -d <database> calendar_db-v19.0-<date>.tar
```

## Schema

`calendar_fresh_db-create.sql` is the schema-only DDL, kept in sync with the dump that
`run-backup.py` produces. Apply it to an existing, empty database:

```bash
psql -X -v ON_ERROR_STOP=1 -U henninb -d calendar_fresh_db -f calendar_fresh_db-create.sql
```

`-X` matters: `~/.psqlrc` sets `AUTOCOMMIT off`, and without it psql reports every
statement as succeeding and then rolls the whole script back at exit, leaving an empty
database. The file also wraps itself in `BEGIN`/`COMMIT` so it is safe either way.

After a schema change, re-sync this file against the newest backup:

```bash
pg_restore -s -f /tmp/actual-schema.sql calendar_db-v18.4-<date>.tar
# then diff /tmp/actual-schema.sql against calendar_fresh_db-create.sql
```

When the schema changes, update `calendar_fresh_db-create.sql` by hand; nothing checks it
against the database automatically. `run-backup.py` needs no change, since it discovers
tables and columns at run time.

## Validating a backup

```bash
./validate-backup.py calendar_db-v18.4-2026-09-20.tar             # newest older backup alongside is the comparison
./validate-backup.py calendar_db-v18.4-2026-09-20.tar --live <server>   # also compare row counts with the running database
./validate-backup.py calendar_db-v18.4-2026-09-20.tar --restore-test localhost   # also restore into a temporary database
```

It reads the archive with `pg_restore` only (no database, password or temp database needed) and checks:

- the tar is complete and `pg_restore` can read every section (a truncated backup fails fast)
- the schema inside the backup matches `calendar_fresh_db-create.sql`
- every table has a data section, and no table has gone empty or shrunk more than `--max-drop` (default 10%, tables under `--min-rows` = 100 are only checked for emptying) compared with the previous backup
- with `--live`, row counts against the running database (small differences are warnings, since data changes after a backup)
- with `--restore-test SERVER`, restores into a temporary database on that server, checks restored row counts against the archive, then drops it

Exit status is 0 on pass (warnings allowed), 1 on failure, 2 on a usage or environment problem.
Validation failing on schema means `calendar_fresh_db-create.sql` or the backup is out of date; regenerate the schema file (see above).

## PostgreSQL client versions

`pg_dump` refuses to dump a server newer than itself, and `pg_restore` cannot read an
archive written by a newer `pg_dump`. Arch's `postgresql` package lags major releases, so
the scripts pick their tools through `pgtools.py`:

- `pg_dump` (`run-backup.py`): the local one if its major version is at least the
  server's, otherwise `pg-container.sh` with `docker.io/library/postgres:<server major>`
- `pg_restore` (`validate-backup.py`, `run-restore.py`): the local one if it can read the
  archive, otherwise `pg-container.sh` with `docker.io/library/postgres:latest`

`pg-container.sh` needs podman; it mounts `~/.pgpass` and any files named in its arguments
read-only. Set `PG_DUMP` / `PG_RESTORE` to force a specific command, or `PG_IMAGE` to pick
the fallback image. Once Arch ships the new major version, the local tools are used again.

## Related Projects

- [calendar-app](../calendar-app) — Frontend calendar application
- [raspi-finance-database](../raspi-finance-database) — Finance app database backups
