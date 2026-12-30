#!/usr/bin/env python3
"""Собрать черновую SQLite-БД из текущих пресетов/стратегий zapret2.

Не изменяет активный конфиг и не используется панелью в работе.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.legacy_presets import MigrationError, migrate_presets  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-root",
        default=os.getenv("ZAPRET_DATA_ROOT", "/var/lib/zapret2"),
        help="каталог данных zapret2 (lua/bin/lists/presets/managed)",
    )
    parser.add_argument(
        "--config",
        default=os.getenv("ZAPRET_CONFIG_PATH", "/opt/zapret2/config"),
        help="текущий конфиг zapret2",
    )
    parser.add_argument(
        "--db",
        default="",
        help="файл SQLite (по умолчанию <data-root>/zapret2.sqlite3)",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="пересоздать существующую БД",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="exit 2, если собранный из БД NFQWS2_OPT/config не совпал с исходным",
    )
    parser.add_argument(
        "--json-out",
        default="",
        help="дополнительно сохранить отчёт в JSON-файл",
    )
    parser.add_argument(
        "--materialize-dir",
        default="",
        help="каталог current_strategy для материализации BLOB-ассетов working-набора",
    )
    args = parser.parse_args()
    db_path = args.db or str(Path(args.data_root) / "zapret2.sqlite3")
    try:
        report = migrate_presets(
            data_root=args.data_root,
            config_path=args.config,
            db_path=db_path,
            replace=args.replace,
            materialize_dir=args.materialize_dir or None,
        )
    except (MigrationError, RuntimeError, OSError) as exc:
        print(f"ошибка миграции: {exc}", file=sys.stderr)
        return 1
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if args.json_out:
        Path(args.json_out).write_text(text + "\n", encoding="utf-8")
    if args.strict:
        compare = report.get("compare") or {}
        if not (compare.get("config_canonical_match") and compare.get("config_same_lines")):
            return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
