"""
WroCycle — FastAPI Web Application
Serves the static HTML frontend and provides the AI waste classification API.

Run with:  python main.py
Or:        uvicorn main:app --reload --port 8000
"""

import os
import io
import json
import time
import uuid
import base64
import asyncio
import threading
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, UploadFile, File, Form, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from PIL import Image
from dotenv import load_dotenv

from classifier_service import (
    classify_waste,
    strip_exif_to_jpeg_bytes,
    moderate_game_photo,
    SYSTEM_INSTRUCTION,
)

# Load environment variables
load_dotenv()

# App setup
app = FastAPI(
    title="WroCycle API",
    description="AI-powered waste classification for Wrocław dormitories",
    version="1.0.0",
)

# CORS — allow the frontend to call the API
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Paths
BASE_DIR = Path(__file__).resolve().parent
SCREENS_DIR = BASE_DIR / "stitch_screens"
COMMUNITY_DIR = BASE_DIR / "community_uploads"
COMMUNITY_DIR.mkdir(exist_ok=True)
COMMUNITY_INDEX = COMMUNITY_DIR / "items.json"
COMMUNITY_LOCK = threading.Lock()

# Mount static files (CSS, JS, images if any)
app.mount("/static", StaticFiles(directory=str(SCREENS_DIR)), name="static")
app.mount("/community_uploads", StaticFiles(directory=str(COMMUNITY_DIR)), name="community_uploads")


# ──────────────────────────────────────────────
# Page Routes (with optional GA4 injection)
# ──────────────────────────────────────────────

def _serve_html_with_ga(html_path: Path) -> HTMLResponse:
    """Serve an HTML page and inject Google Tag Manager / GA4 snippet."""
    html = html_path.read_text(encoding="utf-8")
    tag_id = os.getenv("GA_MEASUREMENT_ID", "GTM-5TJCHVCM").strip()
    if tag_id:
        if tag_id.startswith("GTM-"):
            ga_snippet = (
                f'\n<!-- Google Tag Manager / Google tag -->\n'
                f'<script async src="https://www.googletagmanager.com/gtm.js?id={tag_id}"></script>\n'
                f'<script>\n'
                f'  window.dataLayer = window.dataLayer || [];\n'
                f'  function gtag(){{dataLayer.push(arguments);}}\n'
                f'  gtag("js", new Date());\n'
                f'  dataLayer.push({{"gtm.start": new Date().getTime(), event: "gtm.js"}});\n'
                f'</script>\n'
            )
        else:
            ga_snippet = (
                f'\n<!-- Google tag (gtag.js) -->\n'
                f'<script async src="https://www.googletagmanager.com/gtag/js?id={tag_id}"></script>\n'
                f'<script>\n'
                f'  window.dataLayer = window.dataLayer || [];\n'
                f'  function gtag(){{dataLayer.push(arguments);}}\n'
                f'  gtag("js", new Date());\n'
                f'  gtag("config", "{tag_id}", {{ "anonymize_ip": true }});\n'
                f'</script>\n'
            )
        html = html.replace("</head>", f"{ga_snippet}</head>", 1)
    return HTMLResponse(content=html)


@app.get("/")
async def home():
    """Serve the home page."""
    return _serve_html_with_ga(SCREENS_DIR / "wrocycle_home.html")


@app.get("/game")
async def game():
    """Serve the game page."""
    return _serve_html_with_ga(SCREENS_DIR / "wrocycle_game.html")


@app.get("/blog")
async def blog():
    """Serve the blog page."""
    return _serve_html_with_ga(SCREENS_DIR / "wrocycle_blog.html")


# ──────────────────────────────────────────────
# AI Classification API
# ──────────────────────────────────────────────

@app.post("/api/classify")
async def api_classify(image: UploadFile = File(...)):
    """
    Accept an image upload, run AI waste classification,
    and return structured JSON with the sorting decision.
    """
    # Validate file type
    allowed_types = {"image/jpeg", "image/png", "image/webp", "image/gif"}
    if image.content_type not in allowed_types:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid file type '{image.content_type}'. Allowed: {', '.join(allowed_types)}"
        )

    # Read and validate image
    try:
        contents = await image.read()
        if len(contents) > 10 * 1024 * 1024:  # 10 MB limit
            raise HTTPException(status_code=400, detail="Image too large. Max 10 MB.")

        pil_image = Image.open(io.BytesIO(contents))

        # Convert to RGB if needed (e.g. RGBA PNGs)
        if pil_image.mode != "RGB":
            pil_image = pil_image.convert("RGB")

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Could not read image: {str(e)}")

    # Run classification
    try:
        result = classify_waste(pil_image)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Classification failed: {str(e)}")

    return JSONResponse(content=result)


# ──────────────────────────────────────────────
# Live Video Classification WebSocket (Gemini Live API)
# ──────────────────────────────────────────────

LIVE_SYSTEM_INSTRUCTION = (
    SYSTEM_INSTRUCTION
    + "\n\nYou are in LIVE VIDEO mode. Watch incoming camera frames. "
    "Whenever a waste item is clearly visible in the frame, immediately call the `report_waste` tool "
    "with the exact Wrocław sorting decision. If no clear waste item is visible (e.g. blank wall, blurry, "
    "or empty table), wait for the next frame without calling the tool."
)


@app.websocket("/ws/live-scan")
async def ws_live_scan(websocket: WebSocket):
    """Stream camera frames over WebSocket to Gemini Live API for instant waste sorting."""
    await websocket.accept()

    gemini_key = os.getenv("GEMINI_API_KEY")
    if not gemini_key:
        await websocket.send_json({"type": "error", "message": "GEMINI_API_KEY is not configured."})
        await websocket.close()
        return

    from google import genai
    from google.genai import types

    live_model = os.getenv("GEMINI_LIVE_MODEL", "gemini-3.8-live")
    client = genai.Client(api_key=gemini_key)

    report_waste_tool = types.Tool(
        function_declarations=[
            types.FunctionDeclaration(
                name="report_waste",
                description="Report the identified waste item and its Wrocław bin color.",
                parameters=types.Schema(
                    type=types.Type.OBJECT,
                    properties={
                        "item_identified": types.Schema(type=types.Type.STRING),
                        "fraction": types.Schema(
                            type=types.Type.STRING,
                            enum=[
                                "PLASTICS & METALS",
                                "PAPER",
                                "GLASS",
                                "BIO-WASTE",
                                "MIXED WASTE",
                                "KAUCJA",
                                "CLOTHES & BATTERIES",
                            ],
                        ),
                        "bin_color": types.Schema(
                            type=types.Type.STRING,
                            enum=[
                                "YELLOW",
                                "BLUE",
                                "GREEN",
                                "BROWN",
                                "BLACK",
                                "STORE RETURN",
                                "RED",
                            ],
                        ),
                        "action_required": types.Schema(type=types.Type.STRING),
                    },
                    required=["item_identified", "fraction", "bin_color", "action_required"],
                ),
            )
        ]
    )

    config = types.LiveConnectConfig(
        response_modalities=[types.Modality.AUDIO],
        tools=[report_waste_tool],
        system_instruction=LIVE_SYSTEM_INSTRUCTION,
    )

    try:
        async with client.aio.live.connect(model=live_model, config=config) as session:
            await websocket.send_json({"type": "ready", "model": live_model})

            last_prompt_at = 0.0
            session_start = time.monotonic()

            async def forward_frames():
                nonlocal last_prompt_at
                while True:
                    if time.monotonic() - session_start > 60.0:
                        await websocket.send_json({"type": "timeout", "message": "Live session paused after 60s."})
                        break

                    raw = await websocket.receive_text()
                    payload = json.loads(raw)
                    msg_type = payload.get("type")

                    if msg_type == "frame":
                        b64_data = payload.get("data", "")
                        if "," in b64_data:
                            b64_data = b64_data.split(",", 1)[1]
                        if not b64_data:
                            continue

                        img_bytes = base64.b64decode(b64_data)
                        await session.send_realtime_input(
                            video=types.Blob(data=img_bytes, mime_type="image/jpeg")
                        )

                        now = time.monotonic()
                        if now - last_prompt_at >= 1.5:
                            last_prompt_at = now
                            await session.send_realtime_input(
                                text="Identify the waste item in the camera view and call report_waste if clearly visible."
                            )
                    elif msg_type == "stop":
                        break

            async def forward_results():
                async for msg in session.receive():
                    tool_call = getattr(msg, "tool_call", None)
                    if tool_call and getattr(tool_call, "function_calls", None):
                        responses = []
                        for fc in tool_call.function_calls:
                            if fc.name == "report_waste" and fc.args:
                                await websocket.send_json({"type": "result", "data": dict(fc.args)})
                            responses.append(
                                types.FunctionResponse(
                                    id=fc.id,
                                    name=fc.name,
                                    response={"status": "displayed"},
                                )
                            )
                        await session.send_tool_response(function_responses=responses)

            t_in = asyncio.create_task(forward_frames())
            t_out = asyncio.create_task(forward_results())
            done, pending = await asyncio.wait(
                [t_in, t_out], return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            for task in done:
                exc = task.exception()
                if exc and not isinstance(exc, WebSocketDisconnect):
                    raise exc

    except WebSocketDisconnect:
        pass
    except Exception as e:
        try:
            await websocket.send_json({"type": "error", "message": str(e)})
        except Exception:
            pass


# ──────────────────────────────────────────────
# Community Game Photos (RODO / GDPR Compliant)
# ──────────────────────────────────────────────

BIN_TO_GAME_CATEGORY = {
    "YELLOW": "up",
    "BLUE": "down",
    "GREEN": "left",
    "BLACK": "right",
}


def _load_community_items() -> list:
    if not COMMUNITY_INDEX.exists():
        return []
    try:
        return json.loads(COMMUNITY_INDEX.read_text(encoding="utf-8"))
    except Exception:
        return []


def _save_community_items(items: list) -> None:
    COMMUNITY_INDEX.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


@app.post("/api/game-photos")
async def add_game_photo(
    image: UploadFile = File(...),
    item_name: str = Form(...),
    bin_color: str = Form(...),
    consent_accepted: bool = Form(...),
):
    """
    Opt-in endpoint to contribute a scanned waste photo to the public sorting game.
    Enforces RODO/GDPR compliance:
      - Requires explicit opt-in consent (consent_accepted=True)
      - Strips all EXIF/GPS/device metadata via Pillow re-encoding
      - Runs AI moderation to reject faces, people, or personal data (Art. 81 Copyright Act / RODO)
      - Stores no user PII or original filenames
    """
    if not consent_accepted:
        raise HTTPException(
            status_code=400,
            detail="Explicit opt-in consent is required to add a photo to the game.",
        )

    normalized_bin = bin_color.upper().strip()
    game_category = BIN_TO_GAME_CATEGORY.get(normalized_bin)
    if not game_category:
        raise HTTPException(
            status_code=400,
            detail="The sorting game currently supports YELLOW, BLUE, GREEN, and BLACK bin items only.",
        )

    allowed_types = {"image/jpeg", "image/png", "image/webp"}
    if image.content_type not in allowed_types:
        raise HTTPException(status_code=400, detail="Invalid image format. Use JPEG, PNG, or WebP.")

    try:
        raw_bytes = await image.read()
        if len(raw_bytes) > 10 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="Image too large. Max 10 MB.")
        pil_image = Image.open(io.BytesIO(raw_bytes))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Could not read image: {str(e)}")

    # 1. Strip all EXIF / GPS / device metadata immediately
    clean_jpeg_bytes = strip_exif_to_jpeg_bytes(pil_image)
    clean_pil = Image.open(io.BytesIO(clean_jpeg_bytes))

    # 2. Run AI safety & PII moderation (reject faces, people, shipping labels, IDs)
    try:
        mod = moderate_game_photo(clean_pil)
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Moderation unavailable: {str(e)}")

    if not mod.get("safe_for_game", False) or mod.get("has_person_or_face") or mod.get("has_personal_data"):
        reason = mod.get("rejection_reason") or "Contains a person, personal data, or is not a clear waste item."
        raise HTTPException(status_code=400, detail=f"Photo rejected for privacy/safety: {reason}")

    # 3. Persist sanitized image with random UUID (no user metadata)
    photo_id = uuid.uuid4().hex[:12]
    filename = f"{photo_id}.jpg"
    (COMMUNITY_DIR / filename).write_bytes(clean_jpeg_bytes)

    clean_label = item_name.strip()[:60] or "Waste item"
    entry = {
        "id": photo_id,
        "namePl": clean_label,
        "nameEn": clean_label,
        "category": game_category,
        "img": f"/community_uploads/{filename}",
        "community": True,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "reported": False,
    }

    with COMMUNITY_LOCK:
        items = _load_community_items()
        items.append(entry)
        # Cap local list to most recent 100 items
        if len(items) > 100:
            items = items[-100:]
        _save_community_items(items)

    return JSONResponse(content={"status": "added", "item": entry})


@app.get("/api/game-items")
async def get_game_items():
    """Return approved, non-reported community photos for the sorting game."""
    with COMMUNITY_LOCK:
        items = [it for it in _load_community_items() if not it.get("reported", False)]
    return {"items": items}


@app.post("/api/game-photos/{photo_id}/report")
async def report_game_photo(photo_id: str):
    """
    EU DSA / RODO Art. 17 takedown endpoint: immediately removes a reported
    community photo from the game and deletes its file from disk.
    """
    with COMMUNITY_LOCK:
        items = _load_community_items()
        found = False
        remaining = []
        for it in items:
            if it.get("id") == photo_id:
                found = True
                img_path = COMMUNITY_DIR / f"{photo_id}.jpg"
                if img_path.exists():
                    img_path.unlink(missing_ok=True)
            else:
                remaining.append(it)
        if not found:
            raise HTTPException(status_code=404, detail="Photo not found.")
        _save_community_items(remaining)

    return {"status": "removed", "id": photo_id}


# ──────────────────────────────────────────────
# Health check
# ──────────────────────────────────────────────

@app.get("/api/health")
async def health():
    """Health check endpoint."""
    has_gemini = bool(os.getenv("GEMINI_API_KEY"))
    has_openai = bool(os.getenv("OPENAI_API_KEY"))
    return {
        "status": "ok",
        "gemini_configured": has_gemini,
        "openai_configured": has_openai,
        "ga4_configured": bool(os.getenv("GA_MEASUREMENT_ID", "GTM-5TJCHVCM").strip()),
        "tag_id": os.getenv("GA_MEASUREMENT_ID", "GTM-5TJCHVCM").strip(),
        "model": os.getenv("GEMINI_MODEL", os.getenv("OPENAI_MODEL", "not set")),
    }


# ──────────────────────────────────────────────
# Run with: python main.py
# ──────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn
    port = int(os.getenv("PORT", 8000))
    print(f"\n♻️  WroCycle is running at http://localhost:{port}\n")
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=True)
