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
import base64
import asyncio
from pathlib import Path

from fastapi import FastAPI, UploadFile, File, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from PIL import Image
from dotenv import load_dotenv

from classifier_service import classify_waste, SYSTEM_INSTRUCTION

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

# Mount static files (CSS, JS, images if any)
app.mount("/static", StaticFiles(directory=str(SCREENS_DIR)), name="static")


# ──────────────────────────────────────────────
# Page Routes
# ──────────────────────────────────────────────

@app.get("/")
async def home():
    """Serve the home page."""
    return FileResponse(SCREENS_DIR / "wrocycle_home.html")


@app.get("/game")
async def game():
    """Serve the game page."""
    return FileResponse(SCREENS_DIR / "wrocycle_game.html")


@app.get("/blog")
async def blog():
    """Serve the blog page."""
    return FileResponse(SCREENS_DIR / "wrocycle_blog.html")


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
