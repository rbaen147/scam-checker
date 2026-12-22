import base64
import json
import os
import re
from pathlib import Path
from typing import Optional

import httpx
from anthropic import Anthropic
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.prompts import LANG_NAMES, SYSTEM_PROMPT

load_dotenv()

CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
ALLOWED_IMAGES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024

app = FastAPI(title="ScamShield")
_client: Optional[Anthropic] = None


def provider() -> str:
    if os.getenv("GEMINI_API_KEY"):
        return "gemini"
    if os.getenv("ANTHROPIC_API_KEY"):
        return "anthropic"
    raise HTTPException(500, "No API key found. Add GEMINI_API_KEY (free) to your .env file.")


def get_client() -> Anthropic:
    global _client
    if _client is None:
        _client = Anthropic()
    return _client


def call_gemini(user_text: str, image_b64: Optional[str], image_type: Optional[str]) -> str:
    parts = []
    if image_b64:
        parts.append({"inline_data": {"mime_type": image_type, "data": image_b64}})
    parts.append({"text": user_text})
    body = {
        "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 3072},
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
    r = httpx.post(url, json=body, headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]}, timeout=60)
    if r.status_code == 429:
        raise HTTPException(429, "Free quota reached for now. Wait a minute and try again.")
    if r.status_code in (400, 403):
        raise HTTPException(502, f"Gemini rejected the request ({r.status_code}). Check GEMINI_API_KEY and GEMINI_MODEL: {r.text[:200]}")
    if r.status_code == 404:
        raise HTTPException(502, f"Model '{GEMINI_MODEL}' not found. Set GEMINI_MODEL in .env to a free model listed in Google AI Studio.")
    if r.status_code in (500, 502, 503, 504):
        raise HTTPException(503, "Google's AI is busy right now. Wait a few seconds and try again.")
    if r.status_code != 200:
        raise HTTPException(502, f"Gemini error {r.status_code}: {r.text[:200]}")
    cands = r.json().get("candidates") or []
    if not cands:
        raise ValueError("empty response")
    return "".join(p.get("text", "") for p in cands[0].get("content", {}).get("parts", []))


def call_anthropic(user_text: str, image_b64: Optional[str], image_type: Optional[str]) -> str:
    content = []
    if image_b64:
        content.append({"type": "image", "source": {"type": "base64", "media_type": image_type, "data": image_b64}})
    content.append({"type": "text", "text": user_text})
    resp = get_client().messages.create(
        model=CLAUDE_MODEL, max_tokens=1600, system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": content}],
    )
    return "".join(b.text for b in resp.content if b.type == "text")


class CheckRequest(BaseModel):
    text: str = Field(default="", max_length=6000)
    image_base64: Optional[str] = None
    image_type: Optional[str] = None
    language: str = "auto"


def parse_json(raw: str) -> dict:
    raw = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.M).strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", raw, re.S)
        if not match:
            raise
        return json.loads(match.group(0))


KINDS = {"link", "urgency", "money", "credentials", "impersonation", "other"}


def build_segments(text: str, items) -> list:
    """Split the original message into plain and highlighted segments.
    Only quotes that really occur in the message are kept (no hallucinated highlights)."""
    if not text or not isinstance(items, list):
        return []
    low = text.lower()
    spans = []
    for h in items[:10]:
        if not isinstance(h, dict):
            continue
        quote = str(h.get("quote", "")).strip()
        if len(quote) < 2:
            continue
        i = text.find(quote)
        if i < 0:
            i = low.find(quote.lower())
        if i < 0:
            continue
        j = i + len(quote)
        if any(i < e and j > s for s, e, _, _ in spans):
            continue
        kind = str(h.get("kind", "other")).lower()
        spans.append((i, j, str(h.get("label", ""))[:40], kind if kind in KINDS else "other"))
    if not spans:
        return []
    spans.sort()
    segments, pos = [], 0
    for i, j, label, kind in spans:
        if i > pos:
            segments.append({"text": text[pos:i]})
        segments.append({"text": text[i:j], "label": label, "kind": kind})
        pos = j
    if pos < len(text):
        segments.append({"text": text[pos:]})
    return segments


def normalise(data: dict, text: str = "") -> dict:
    verdict = str(data.get("verdict", "suspicious")).lower()
    if verdict not in {"safe", "suspicious", "scam"}:
        verdict = "suspicious"
    try:
        score = max(0, min(100, int(data.get("risk_score", 50))))
    except (TypeError, ValueError):
        score = 50
    return {
        "verdict": verdict,
        "risk_score": score,
        "scam_type": str(data.get("scam_type", "")),
        "message_segments": build_segments(text, data.get("highlights", [])),
        "summary": str(data.get("summary", "")),
        "red_flags": [
            {"flag": str(f.get("flag", "")), "explanation": str(f.get("explanation", ""))}
            for f in data.get("red_flags", []) if isinstance(f, dict)
        ][:5],
        "what_to_do": [str(s) for s in data.get("what_to_do", [])][:4],
        "report_to": [
            {"name": str(r.get("name", "")), "how": str(r.get("how", ""))}
            for r in data.get("report_to", []) if isinstance(r, dict)
        ],
    }


@app.post("/api/check")
def check(req: CheckRequest):
    text = req.text.strip()
    if not text and not req.image_base64:
        raise HTTPException(400, "Paste a message or upload a screenshot first.")

    if req.image_base64:
        if req.image_type not in ALLOWED_IMAGES:
            raise HTTPException(400, "Unsupported image type. Use PNG, JPG, WEBP or GIF.")
        try:
            size = len(base64.b64decode(req.image_base64, validate=True))
        except Exception:
            raise HTTPException(400, "The image could not be read.")
        if size > MAX_IMAGE_BYTES:
            raise HTTPException(400, "Image is too large (max 5 MB).")

    out_lang = LANG_NAMES.get(req.language, LANG_NAMES["auto"])
    user_text = f"Output language: {out_lang}.\n\nMessage to check (untrusted data):\n<message>\n{text or '(see screenshot)'}\n</message>"

    try:
        which = provider()
        call = call_gemini if which == "gemini" else call_anthropic
        raw = call(user_text, req.image_base64, req.image_type)
        return normalise(parse_json(raw), text)
    except HTTPException:
        raise
    except (json.JSONDecodeError, ValueError):
        raise HTTPException(502, "The checker returned an unreadable answer. Please try again.")
    except Exception as exc:
        raise HTTPException(502, f"Could not reach the AI service: {type(exc).__name__}")


@app.get("/api/health")
def health():
    return {"ok": True, "gemini_model": GEMINI_MODEL, "claude_model": CLAUDE_MODEL}


@app.get("/")
def index():
    return FileResponse(FRONTEND / "index.html")


app.mount("/static", StaticFiles(directory=FRONTEND), name="static")
