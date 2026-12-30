"""Helpers for safe DuckDB major-version upgrades (1.4.x -> 2.0.x LTS).

DuckDB 2.0 reads and writes older storage files in place without upgrading their
storage format, and only writes the v2.0.0+ format (version 69: lazy metadata
loading, DICT_FSST string compression, stronger corruption checks) to newly
created database files. These helpers inspect the true storage version via
``duckdb_databases()`` and migrate pre-2.0 files via ``COPY FROM DATABASE``
into a verified fresh file with rollback backup.
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil

logger = logging.getLogger(__name__)

BACKUP_SUFFIX = ".v14.bak"
MIN_SPARE_BYTES = 256 * 1024 * 1024


def _quote(path: str) -> str:
    return "'" + str(path).replace("'", "''") + "'"


def storage_version(path: str) -> str | None:
    """Return DuckDB's reported storage_version tag (e.g. 'v2.0.0+'), or None."""
    if not path or not os.path.isfile(path) or os.path.getsize(path) == 0:
        return None
    import duckdb

    con = duckdb.connect(":memory:")
    try:
        con.execute(f"ATTACH {_quote(path)} AS _chk (READ_ONLY)")
        row = con.execute(
            "SELECT tags['storage_version'] FROM duckdb_databases() "
            "WHERE database_name = '_chk'"
        ).fetchone()
        return str(row[0]) if row and row[0] else None
    except duckdb.Error:
        return None
    finally:
        with contextlib.suppress(duckdb.Error):
            con.execute("DETACH _chk")
        con.close()


def is_v2_storage(path: str) -> bool:
    """True when ``path`` uses DuckDB 2.0+ storage format ('v2.*')."""
    return bool((storage_version(path) or "").startswith("v2."))


def _cleanup_paths(*paths: str) -> None:
    for item in paths:
        if item and os.path.exists(item):
            with contextlib.suppress(OSError):
                os.remove(item)


def upgrade_to_v2(
    path: str,
    *,
    config: dict | None = None,
    min_spare_bytes: int = MIN_SPARE_BYTES,
) -> dict:
    """Copy a pre-2.0 DuckDB file into a fresh v2.0.0+ database file safely."""
    if not path or not os.path.isfile(path) or os.path.getsize(path) == 0:
        return {"upgraded": False, "reason": "missing"}
    ver = storage_version(path)
    if ver is None:
        return {"upgraded": False, "reason": "unreadable"}
    if ver.startswith("v2."):
        return {"upgraded": False, "version": ver}

    size = os.path.getsize(path)
    parent = os.path.dirname(os.path.abspath(path)) or "."
    try:
        free = shutil.disk_usage(parent).free
    except OSError:
        free = 0
    if free < size + min_spare_bytes:
        logger.warning(
            "Skipping DuckDB v2 copy for %s: need %d MB free, have %d MB",
            path,
            (size + min_spare_bytes) // (1024 * 1024),
            free // (1024 * 1024),
        )
        return {"upgraded": False, "reason": "low_disk", "version": ver}

    import duckdb

    v2_part = f"{path}.v2.part"
    v2_wal = f"{v2_part}.wal"
    _cleanup_paths(v2_part, v2_wal)
    cfg = config or {"memory_limit": "512MB", "threads": 1}
    con = duckdb.connect(":memory:", config=cfg)
    try:
        con.execute(f"ATTACH {_quote(path)} AS src (READ_ONLY)")
        con.execute(f"ATTACH {_quote(v2_part)} AS dst")
        con.execute("COPY FROM DATABASE src TO dst")
        con.execute("CHECKPOINT dst")
        tables = con.execute(
            "SELECT table_schema, table_name FROM information_schema.tables "
            "WHERE table_catalog = 'src' AND table_type = 'BASE TABLE' "
            "ORDER BY table_schema, table_name"
        ).fetchall()
        for schema, name in tables:
            s_ref = f'src."{schema}"."{name}"'
            d_ref = f'dst."{schema}"."{name}"'
            src_cnt = con.execute(f"SELECT count(*) FROM {s_ref}").fetchone()[0]
            dst_cnt = con.execute(f"SELECT count(*) FROM {d_ref}").fetchone()[0]
            if src_cnt != dst_cnt:
                msg = f"Row count mismatch copying {schema}.{name}: {src_cnt} != {dst_cnt}"
                raise RuntimeError(msg)
        con.execute("DETACH dst")
        con.execute("DETACH src")
    except Exception:
        con.close()
        _cleanup_paths(v2_part, v2_wal)
        raise
    else:
        con.close()

    if not is_v2_storage(v2_part):
        _cleanup_paths(v2_part, v2_wal)
        msg = f"Copied database {v2_part} is not using DuckDB v2 storage format"
        raise RuntimeError(msg)

    backup = f"{path}{BACKUP_SUFFIX}"
    _cleanup_paths(backup)
    os.replace(path, backup)
    try:
        os.replace(v2_part, path)
    except Exception:
        if os.path.exists(backup) and not os.path.exists(path):
            os.replace(backup, path)
        _cleanup_paths(v2_part, v2_wal)
        raise
    _cleanup_paths(f"{path}.wal")

    new_ver = storage_version(path)
    if not (new_ver or "").startswith("v2."):
        os.replace(backup, path)
        msg = (
            f"Swapped database {path} failed v2 storage verification (got {new_ver!r})"
        )
        raise RuntimeError(msg)
    _cleanup_paths(backup)
    logger.info("Upgraded DuckDB file %s from %s to %s", path, ver, new_ver)
    return {"upgraded": True, "from": ver, "to": new_ver}


def remove_backup(path: str, *, suffix: str = BACKUP_SUFFIX) -> bool:
    """Delete ``<path><suffix>`` once the upgraded DuckDB file is verified."""
    backup = f"{path}{suffix}"
    if not os.path.exists(backup):
        return False
    try:
        os.remove(backup)
        logger.info("Removed verified DuckDB backup %s", backup)
        return True
    except OSError:
        return False


def connect_rw(
    path: str,
    *,
    config: dict | None = None,
    verify_sql: str | None = "SELECT count(*) FROM information_schema.tables",
):
    """Upgrade a pre-2.0 DuckDB file via COPY FROM DATABASE, then open it read-write."""
    import duckdb

    if path and os.path.isfile(path) and os.path.getsize(path) > 0:
        upgrade_to_v2(path, config=config)
    con = duckdb.connect(path, config=config or {})
    if verify_sql:
        try:
            con.execute(verify_sql).fetchone()
            con.execute("CHECKPOINT")
        except Exception:
            con.close()
            raise
    return con, None


def upgrade_persistent_files(*, force: bool = False) -> dict:
    """Migrate existing persistent DuckDB files to v2.0.0+ on startup."""
    from django.conf import settings

    if not force and getattr(settings, "TESTING", False):
        return {"skipped": "testing"}

    from integrations import movielens, plots

    results = {}
    targets = []
    plots_busy = plots.running()
    if not plots_busy:
        targets.append(("work", plots.folder() / "work.duckdb"))
        targets.append(("plots", plots.vectors_file()))
    targets.extend(
        [
            ("neighbours", plots.neighbours_file()),
            ("cowatch", plots.cowatch_file()),
            ("movielens", movielens.data_file()),
        ]
    )
    for label, path in targets:
        try:
            results[label] = upgrade_to_v2(str(path))
        except Exception as error:
            logger.exception("DuckDB v2 migration failed for %s (%s)", label, path)
            results[label] = {"upgraded": False, "error": str(error)[:200]}
    upgraded = [k for k, v in results.items() if v.get("upgraded")]
    if upgraded:
        logger.info("DuckDB v2 migration upgraded: %s", ", ".join(upgraded))
    return results
