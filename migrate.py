"""Copy the whole collection from one database into another.

The move from a local vocab.db to a shared server, or back out of it again.
Source is read-only; the target is replaced, so it is safe to re-run.

    python migrate.py                       # vocab.db -> $VOCAB_DATABASE_URL
    python migrate.py <source-url> <target-url>
"""
import os
import sys

from sqlalchemy.orm import sessionmaker

from app import models  # noqa: F401  (register mappers before create_all)
from app.db import DB_PATH, Base, add_missing_columns, make_engine
from app.services import backup
from app.services import config  # noqa: F401  (registers the settings table)


def main() -> int:
    source_url = sys.argv[1] if len(sys.argv) > 1 else f"sqlite:///{DB_PATH}"
    target_url = sys.argv[2] if len(sys.argv) > 2 else os.environ.get("VOCAB_DATABASE_URL", "")

    if not target_url:
        print("Thiếu đích: đặt VOCAB_DATABASE_URL hoặc truyền URL làm tham số thứ hai.")
        return 1
    if source_url == target_url:
        print("Nguồn và đích trùng nhau, không có gì để chuyển.")
        return 1

    source_engine = make_engine(source_url)
    target_engine = make_engine(target_url)

    with sessionmaker(bind=source_engine)() as source:
        payload = backup.export_all(source)

    Base.metadata.create_all(target_engine)
    add_missing_columns(target_engine)  # a pre-existing table needs the newer columns
    with sessionmaker(bind=target_engine)() as target:
        counts = backup.import_all(target, payload)

    print(f"{source_url}\n  -> {target_url}")
    for table, count in counts.items():
        print(f"  {table}: {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
