"""Single-user, loopback-only helper for the local HTML editor. No Work credentials needed."""

import argparse
import asyncio
import json
import os
import secrets
import subprocess
import tempfile
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from PIL import Image

from mask_draft import prepare, read_words
from work import digest

HERE = Path(__file__).parent


def compile_ocr(folder):
    """Build only the adapter shipped with this checkout. Never fetch a binary."""
    win = Path(os.environ["WINDIR"])
    gac = win / "Microsoft.NET" / "assembly" / "GAC_MSIL"
    compiler = win / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
    libs = (
        "System.Runtime",
        "System.Runtime.WindowsRuntime",
        "System.Collections",
        "System.Threading.Tasks",
        "System.Runtime.InteropServices.WindowsRuntime",
    )
    sdk = (
        Path(os.environ["ProgramFiles(x86)"]) / "Windows Kits" / "10" / "UnionMetadata"
    )
    metadata = max(sdk.glob("10.*/Windows.winmd"))
    refs = [next((gac / name).glob(f"*/{name}.dll")) for name in libs]
    exe = folder / "win_ocr.exe"
    subprocess.run(
        [
            str(compiler),
            "/nologo",
            "/target:exe",
            f"/out:{exe}",
            "/reference:System.Web.Extensions.dll",
            f"/reference:{metadata}",
            *(f"/r:{lib}" for lib in refs),
            str(HERE / "win_ocr.cs"),
        ],
        check=True,
        timeout=45,
    )
    return exe


def editor(port, reader, wall_dir=None):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    host = f"127.0.0.1:{port}"
    token = secrets.token_hex()
    lock = asyncio.Lock()
    page = (
        (HERE / "review_mask.html")
        .read_text("utf8")
        .replace("const localKey = null;", f"const localKey = '{token}';")
        .replace("default-src 'none';", "default-src 'none'; connect-src 'self';")
    )

    @app.middleware("http")
    async def protect(request: Request, call_next):
        if request.headers.get("host") != host:
            return Response(status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        return response

    @app.get("/")
    async def home():
        return HTMLResponse(page)

    @app.post("/detect")
    async def detect(request: Request):
        h = request.headers
        if h.get("origin") != "http://" + host or h.get("x-local-key") != token:
            return Response(status_code=403)
        if h.get("content-type") != "image/jpeg" or lock.locked():
            return Response(status_code=409)
        async with lock:
            buf = bytearray()
            async for chunk in request.stream():
                if len(buf) + len(chunk) > 32 * 1024**2:
                    return Response(status_code=413)
                buf.extend(chunk)
            try:
                raw = bytes(buf)
                wall = None
                if wall_dir:
                    cached = wall_dir / (digest(raw) + ".json")
                    if cached.exists():
                        wall = json.loads(cached.read_bytes())
                        if not isinstance(wall, dict):
                            raise ValueError("invalid wall result")
                _, edits, _ = await asyncio.to_thread(prepare, raw, reader, wall=wall)
                return JSONResponse(edits)
            except (
                OSError,
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
                Image.DecompressionBombError,
                subprocess.SubprocessError,
            ):
                return Response(status_code=422)

    return app


if __name__ == "__main__":
    import uvicorn

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--port", type=int, default=8042)
    cli.add_argument("--walls", type=Path)
    args = cli.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        adapter = compile_ocr(Path(tmp)) if os.name == "nt" else None
        app = editor(args.port, lambda frame: read_words(frame, adapter), args.walls)
        print(f"http://127.0.0.1:{args.port}", flush=True)
        uvicorn.run(
            app, host="127.0.0.1", port=args.port, access_log=False, proxy_headers=False
        )
