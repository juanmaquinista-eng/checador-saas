"""CANE-IT database tool (run with the service STOPPED for restore/migrate).

    python scripts/db_tool.py check
    python scripts/db_tool.py backup
    python scripts/db_tool.py list
    python scripts/db_tool.py restore --file backups/caneit-20261129-020000-diario.db
    python scripts/db_tool.py to-postgres --target postgresql+psycopg://usuario:clave@127.0.0.1:5432/caneit

``to-postgres`` copies every table from the current DATABASE_URL (normally
SQLite) into an EMPTY PostgreSQL database, verifies row counts, and prints the
DATABASE_URL line to put in .env. The source database is never modified.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    sub.add_parser("backup")
    sub.add_parser("list")
    restore = sub.add_parser("restore")
    restore.add_argument("--file", required=True)
    pg = sub.add_parser("to-postgres")
    pg.add_argument("--target", required=True)
    args = parser.parse_args()

    from sqlalchemy import create_engine, func, inspect, select, text
    from app.config import settings
    from app import backups

    if args.cmd == "check":
        engine = create_engine(settings.database_url)
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        print(f"Conexión correcta: {engine.url.render_as_string(hide_password=True)}")
        print(f"Tablas: {len(inspect(engine).get_table_names())}")
        return 0
    if args.cmd == "backup":
        info = backups.create_backup("manual")
        print(f"Respaldo creado: {info['path']} ({info['size_bytes']} bytes)")
        return 0
    if args.cmd == "list":
        for row in backups.list_backups():
            print(f"{row['created_at']}  {row['size_bytes']:>12}  {row['file']}")
        return 0
    if args.cmd == "restore":
        source = Path(args.file)
        if not source.is_absolute():
            source = backups.backup_dir() / source.name if not source.exists() else source
        if not source.exists():
            print(f"No existe {source}", file=sys.stderr)
            return 2
        answer = input(f"Se reemplazará la base actual con {source.name}. Detén CANE-IT antes. ¿Continuar? (S/N) ")
        if answer.strip().lower() not in ("s", "si", "sí", "y", "yes"):
            print("Cancelado.")
            return 1
        target = backups.restore_sqlite(source)
        print(f"Base restaurada en {target}. Se guardó una copia de la base anterior junto a ella.")
        return 0

    # to-postgres
    from app.db import Base
    from app import models  # noqa: F401
    source = create_engine(settings.database_url)
    target = create_engine(args.target)
    if not target.url.drivername.startswith("postgresql"):
        print("El destino debe ser una URL postgresql+psycopg://", file=sys.stderr)
        return 2
    if inspect(target).get_table_names():
        print("La base PostgreSQL de destino no está vacía. Usa una base nueva.", file=sys.stderr)
        return 2
    Base.metadata.create_all(target)
    source_tables = set(inspect(source).get_table_names())
    with source.connect() as src, target.begin() as dst:
        for table in Base.metadata.sorted_tables:
            if table.name not in source_tables:
                continue
            rows = [dict(r._mapping) for r in src.execute(select(table))]
            if rows:
                dst.execute(table.insert(), rows)
            print(f"{table.name}: {len(rows)} filas")
        # Keep PostgreSQL sequences ahead of copied ids.
        for table in Base.metadata.sorted_tables:
            pk = list(table.primary_key.columns)
            if len(pk) == 1 and str(pk[0].type).upper().startswith("INTEGER") and table.name in source_tables:
                dst.execute(text(f"SELECT setval(pg_get_serial_sequence('{table.name}', '{pk[0].name}'), "
                                 f"COALESCE((SELECT MAX({pk[0].name}) FROM {table.name}), 0) + 1, false)"))
    with source.connect() as src, target.connect() as dst:
        for table in Base.metadata.sorted_tables:
            if table.name in source_tables:
                a = src.execute(select(func.count()).select_from(table)).scalar()
                b = dst.execute(select(func.count()).select_from(table)).scalar()
                if a != b:
                    print(f"Diferencia en {table.name}: {a} vs {b}", file=sys.stderr)
                    return 3
    print("\nCopia verificada. Cambia en .env:")
    print(f"DATABASE_URL={args.target}")
    print("y reinicia CANE-IT. La base SQLite original se conserva sin cambios.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
