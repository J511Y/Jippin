"""One relay identity per Gunicorn master, inherited by both workers."""

import os
import re
import secrets


def on_starting(server):
    env = os.environ
    # Never replace manually provisioned credentials or activate a preview app.
    if (
        not env.get("WORK_FLOORPLAN_RELAY_APP")
        or env.get("FLY_APP_NAME") != env["WORK_FLOORPLAN_RELAY_APP"]
        or env.get("WORK_FLOORPLAN_URL") != "relay://work"
        or not re.fullmatch("[a-f0-9]{64}", env.get("WORK_FLOORPLAN_PEER_SHA256", ""))
        or env.get("WORK_FLOORPLAN_TOKEN")
    ):
        return
    env["WORK_FLOORPLAN_TOKEN"] = secrets.token_urlsafe(48)
    # A deployment rotates only the relay. Keep existing cards and ten-minute
    # selections valid when the operator has provided a dedicated signing key.
    if not env.get("WORK_FLOORPLAN_SIGNING_KEY"):
        env["WORK_FLOORPLAN_SIGNING_KEY"] = secrets.token_urlsafe(48)
    env["WORK_FLOORPLAN_EPHEMERAL"] = "true"
