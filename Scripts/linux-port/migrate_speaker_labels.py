#!/usr/bin/env python3
"""Migrate Chinese anonymous speaker labels ('说话人 N' / bare '说话人') to Korean ('화자 N')."""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import time
from pathlib import Path

LABEL_NUMBER = re.compile(r"说话人(\s*)(\d+)")
BRACKET_BARE = re.compile(r"\[说话人\]")
QUOTED_BARE = re.compile(r"(?<=[\"'])\s*说话人\s*(?=[\"'])")


def replace_labels(text: str) -> tuple[str, int]:
    if not isinstance(text, str) or "说话人" not in text:
        return text, 0
    before = text.count("说话人")
    value = LABEL_NUMBER.sub(r"화자\1\2", text)
    value = BRACKET_BARE.sub("[화자]", value)
    if value.strip() == "说话人":
        value = value.replace("说话人", "화자")
    else:
        value = QUOTED_BARE.sub("화자", value)
    return value, before - value.count("说话人")


def sqlite_backup(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(source) as src, sqlite3.connect(destination) as dst:
        src.backup(dst)


def migrate_sqlite(
    path: Path,
    *,
    skip_columns: dict[str, set[str]] | None = None,
    dry_run: bool = False,
) -> tuple[dict[str, int], set[str]]:
    skip_columns = skip_columns or {}
    stats: dict[str, int] = {}
    changed_sources: set[str] = set()
    with sqlite3.connect(path) as db:
        db.row_factory = sqlite3.Row
        tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        for table in tables:
            columns = [row[1] for row in db.execute(f'PRAGMA table_info("{table}")')]
            skipped = skip_columns.get(table, set())
            try:
                rows = db.execute(f'SELECT rowid AS "__rowid", * FROM "{table}"').fetchall()
                use_rowid = True
            except sqlite3.OperationalError:
                rows = db.execute(f'SELECT * FROM "{table}"').fetchall()
                use_rowid = False
            changes = 0
            for row in rows:
                updates: dict[str, object] = {}
                for column in columns:
                    if column in skipped:
                        continue
                    value = row[column]
                    if not isinstance(value, str) or "说话人" not in value:
                        continue
                    new_value, changed = replace_labels(value)
                    if changed:
                        updates[column] = new_value
                if table == "sources":
                    source_id = str(row["id"]) if "id" in columns else ""
                    if source_id and any(isinstance(row[c], str) and "说话人" in row[c] for c in ("text", "payload") if c in columns):
                        changed_sources.add(source_id)
                if table == "source_spans" and "payload" in updates and "source_id" in columns:
                    changed_sources.add(str(row["source_id"]))
                if table == "span_speaker_overrides" and "speaker" in updates and "source_id" in columns:
                    changed_sources.add(str(row["source_id"]))
                if not updates:
                    continue
                if use_rowid:
                    clause = 'rowid=?'
                    params = [row["__rowid"]]
                else:
                    primary = [c for c in columns if c in ("id", "source_id")]
                    if not primary:
                        continue
                    clause = " AND ".join(f'"{c}"=?' for c in primary)
                    params = [row[c] for c in primary]
                assignments = ", ".join(f'"{c}"=?' for c in updates)
                if not dry_run:
                    db.execute(f'UPDATE "{table}" SET {assignments} WHERE {clause}', [*updates.values(), *params])
                changes += 1
            if changes:
                stats[table] = changes
        if not dry_run:
            db.commit()
    return stats, changed_sources


def migrate_markdown(root: Path, backup_root: Path, *, dry_run: bool = False) -> tuple[int, int]:
    files = 0
    replacements = 0
    if not root.exists():
        return files, replacements
    for path in sorted(root.rglob("*.md")):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        new_text, changed = replace_labels(text)
        if not changed:
            continue
        rel = path.resolve().relative_to(root.resolve())
        backup = backup_root / "memories" / rel
        if not dry_run:
            backup.parent.mkdir(parents=True, exist_ok=True)
            backup.write_text(text, encoding="utf-8")
            temporary = path.with_name(path.name + ".speaker-migrate.tmp")
            temporary.write_text(new_text, encoding="utf-8")
            temporary.replace(path)
        files += 1
        replacements += changed
    return files, replacements


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path.home() / "workspace/momo-data")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--keep-search-index", action="store_true", help="Do not reset runtime/memory-search.sqlite")
    args = parser.parse_args()
    data_dir = args.data_dir.expanduser()
    context_db = data_dir / "context/context.sqlite"
    backup_dir = data_dir / "backups" / time.strftime("speaker-labels-ko-%Y%m%d-%H%M%S")

    if not args.dry_run:
        backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        sqlite_backup(context_db, backup_dir / "context.sqlite")
        search_db = data_dir / "runtime/memory-search.sqlite"
        if search_db.exists():
            sqlite_backup(search_db, backup_dir / "memory-search.sqlite")

    # Keep sources.text in Chinese for now; ContextStore.refresh_mac_source_speakers will
    # rebuild it from the migrated payload spans and bump source versions/revisions.
    stats, changed_sources = migrate_sqlite(context_db, skip_columns={"sources": {"text"}}, dry_run=args.dry_run)
    print("context.sqlite tables:", json.dumps(stats, ensure_ascii=False))
    print("changed source ids:", len(changed_sources))

    if not args.dry_run and changed_sources:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "Apps/MacApp/Context"))
        from context_store import ContextStore, digest

        store = ContextStore(data_dir / "context")
        try:
            updated = store.refresh_mac_source_speakers(sorted(changed_sources))
            print("sources refreshed (version/revision bumped):", updated)
            # Sources that refresh skipped (e.g. not transcribed_on_mac) still need a text pass.
            rows = store.db.execute("SELECT id, generation, version, text, payload FROM sources WHERE text LIKE '%说话人%'").fetchall()
            now = time.time()
            for row in rows:
                new_text, changed = replace_labels(str(row["text"]))
                if not changed:
                    continue
                payload = json.loads(row["payload"])
                new_version = int(row["version"]) + 1
                new_hash = digest(new_text)
                new_revision = f"{int(row['generation'])}:{new_version}:{new_hash}:0"
                payload["version"] = new_version
                payload["text_sha256"] = new_hash
                with store.write():
                    store.db.execute(
                        "UPDATE sources SET version=?, revision=?, hash=?, text=?, payload=?, updated=MAX(updated+0.000001, ?) WHERE id=?",
                        (new_version, new_revision, new_hash, new_text, json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True), now, row["id"]),
                    )
                if rows:
                    store.advance()
            if rows:
                print("fallback direct sources.text rows:", len(rows))
        finally:
            store.close()

    md_files, md_changes = migrate_markdown(data_dir / "memories", backup_dir, dry_run=args.dry_run)
    print("memory vault markdown files:", md_files, "replacements:", md_changes)

    if not args.dry_run and not args.keep_search_index:
        search_db = data_dir / "runtime/memory-search.sqlite"
        for suffix in ("", "-wal", "-shm"):
            path = Path(str(search_db) + suffix)
            if path.exists():
                path.unlink()
        print("reset derived memory-search index (backup kept)")

    if not args.dry_run:
        print("backup:", backup_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
