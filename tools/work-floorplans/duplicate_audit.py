"""Aggregate-only inspection of indexed Work originals. Run on the Work host."""

import argparse
import json
import os
import sqlite3
import time
from collections import Counter
from contextlib import closing
from hashlib import sha256

import psycopg
from PIL import Image
from psycopg.rows import dict_row

from work import Fingerprint, source, source_image

# Sorting keeps just one address group in RAM. No address coalescing across
# road and lot strings, and no global bucket for unknown addresses.
SQL = """
SELECT c.smb_folder_path, f.local_path, f.size_bytes,
       normalize(coalesce(
           nullif(trim(c.road_address_normalized->>'road_addr_part1'),''),
           nullif(trim(split_part(c.road_addr,'(',1)),''),
           nullif(trim(split_part(c.jibun_addr,'(',1)),'')), NFC) COLLATE "C" AS address
FROM cases c JOIN files f ON f.case_id=c.id
WHERE c.deleted_at IS NULL AND c.status <> 'canceled'
  AND EXISTS (SELECT 1 FROM services s WHERE s.case_id=c.id AND s.deleted_at IS NULL
              AND s.service_type='permit' AND s.status='done')
  AND f.storage_scope='case_folder' AND f.deleted_at IS NULL AND f.missing_at IS NULL
  AND lower(normalize(regexp_replace(f.local_path,'^.*/',''), NFC))
      IN ('준공도면.jpg','준공도면.jpeg','준공도면.png')
ORDER BY address NULLS LAST, f.id LIMIT %s
"""


def rows(full):
    if os.getenv("WORK_PSQL_COMMAND"):
        from host_db import rows as local_rows

        yield from local_rows(SQL.replace("%s", "ALL" if full else "100"))
        return
    # WITH HOLD avoids keeping the original transaction open while reading SMB.
    with psycopg.connect(
        os.environ["WORK_FLOORPLANS_DSN"],
        row_factory=dict_row,
        autocommit=True,
        connect_timeout=3,
        options="-c default_transaction_read_only=on -c statement_timeout=15000 -c lock_timeout=500",
    ) as db:
        if db.info.dbname != "sh_erp":
            raise ValueError("unexpected database")
        with db.cursor("work_drawing_audit", withhold=True) as cursor:
            cursor.itersize = 32
            cursor.execute(SQL, (None if full else 100,))
            yield from cursor


def audit(records, delay=0.05):
    totals = Counter(
        indexed=0,
        unreadable=0,
        readable=0,
        exact_unique=0,
        exact_duplicate_files=0,
        exact_duplicate_groups=0,
        no_address=0,
        visual_groups=0,
        visual_duplicate_files=0,
        visual_duplicate_groups=0,
        visual_unclassified=0,
    )
    address = None
    groups = []
    repeated = set()
    # Temporary, private SQLite data holds only salted digests and counts.
    # No image, address, raw SHA or permanent output. No writes to Work.
    salt = os.urandom(32)
    with closing(sqlite3.connect("")) as tmp:
        tmp.execute("PRAGMA cache_size=-2048")
        tmp.execute("CREATE TABLE hits (key blob PRIMARY KEY, n integer) WITHOUT ROWID")
        for row in records:
            totals["indexed"] += 1
            time.sleep(delay)
            try:
                _, raw = source(row)
                fp = Fingerprint.of(source_image(raw))
            except (OSError, ValueError, Image.DecompressionBombError):
                totals["unreadable"] += 1
                continue
            totals["readable"] += 1
            key = sha256(salt)
            key.update(raw)
            del raw
            tmp.execute(
                "INSERT INTO hits VALUES (?,1) ON CONFLICT(key) DO UPDATE SET n=n+1",
                (key.digest(),),
            )
            if not row["address"]:
                totals["no_address"] += 1
                continue
            if row["address"] != address:
                address = row["address"]
                groups = []
                repeated = set()
            for index, other in enumerate(groups):
                if fp.close(other):
                    totals["visual_duplicate_files"] += 1
                    if index not in repeated:
                        totals["visual_duplicate_groups"] += 1
                        repeated.add(index)
                    break
            else:
                if len(groups) >= 64:
                    totals["visual_unclassified"] += 1
                else:
                    groups.append(fp)
                    totals["visual_groups"] += 1
        totals["exact_unique"], totals["exact_duplicate_groups"] = tmp.execute(
            "SELECT count(*), count(*) FILTER(WHERE n>1) FROM hits"
        ).fetchone()
    totals["exact_duplicate_files"] = totals["readable"] - totals["exact_unique"]
    return dict(totals)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", action="store_true", help="read all eligible files")
    args = parser.parse_args()
    try:
        print(json.dumps({"full": args.full, **audit(rows(args.full))}))
    except Exception as error:
        raise SystemExit(type(error).__name__) from None
