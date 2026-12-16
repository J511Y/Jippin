"""Optional local psql transport. Only fixed SQL files run in read-only transactions."""

import json
import os
import re
import subprocess
from uuid import UUID

from work import SQL


def rows(sql):
    command = json.loads(os.environ["WORK_PSQL_COMMAND"])
    statement = sql.strip().removesuffix(";")
    body = (
        "BEGIN READ ONLY; SET LOCAL statement_timeout='15s'; SET LOCAL lock_timeout='400ms'; "
        "SELECT row_to_json(t) FROM ("
        + statement
        + ") t WHERE current_database()='sh_erp'; ROLLBACK;"
    )
    result = subprocess.run(
        command, input=body.encode(), capture_output=True, timeout=25, check=True
    )
    return [json.loads(line) for line in result.stdout.splitlines() if line]


def query(params):
    # No interpolated customer text or addresses in argv. Values are hex only.
    def lit(value):
        if value is None:
            return "NULL::text"
        if isinstance(value, list):
            return "ARRAY[" + ",".join(map(lit, value)) + "]::text[]"
        return "convert_from(decode('" + value.encode().hex() + "','hex'),'UTF8')"

    statement = re.sub(r"%\((\w+)\)s", lambda m: lit(params[m[1]]), SQL)
    try:
        result = rows(statement)
    except subprocess.SubprocessError:
        raise OSError("reader unavailable") from None
    for row in result:
        row["case_id"] = UUID(row["case_id"])
        if row["file_id"]:
            row["file_id"] = UUID(row["file_id"])
    return result
