"""
Parse natural-language music orders into structured intent dicts via a local
Ollama LLM.  No GPU cloud calls — everything runs on the local machine.
"""

from __future__ import annotations

import json
import re
from typing import Optional, TypedDict

import requests

OLLAMA_URL = "http://localhost:11434/api/chat"
DEFAULT_MODEL = "qwen2.5:3b"

SYSTEM_PROMPT = """\
You are a music order parser. Extract the download intent from the user's message.
Return ONLY a valid JSON object with these exact keys:
  "type"    : "track" or "album"
  "artist"  : the artist name (string)
  "title"   : the song title (string) — only include when type is "track"
  "album"   : the album name (string) — only include when type is "album"
  "quality" : "HIGH" or "LOSSLESS" — default to "HIGH" if not mentioned

Rules:
- If the user mentions a full album or discography use type "album".
- If the user mentions a specific song use type "track".
- When unsure, prefer "album".
- Respond with ONLY the JSON object. No explanation, no markdown, no code fences.

Examples:
User: "download Rosalía - Motomami"
→ {"type":"album","artist":"Rosalía","album":"Motomami","quality":"HIGH"}

User: "get me Blinding Lights by The Weeknd in lossless"
→ {"type":"track","artist":"The Weeknd","title":"Blinding Lights","quality":"LOSSLESS"}

User: "quiero el album de Taylor Swift Midnights"
→ {"type":"album","artist":"Taylor Swift","album":"Midnights","quality":"HIGH"}

User: "Bad Bunny - Un Verano Sin Ti en lossless"
→ {"type":"album","artist":"Bad Bunny","album":"Un Verano Sin Ti","quality":"LOSSLESS"}
"""


class MusicIntent(TypedDict, total=False):
    type: str     # "track" | "album"
    artist: str
    title: str    # present when type == "track"
    album: str    # present when type == "album"
    quality: str  # "HIGH" | "LOSSLESS" | "HI_RES" | "LOW"


def parse_order(
    message: str,
    model: str = DEFAULT_MODEL,
    ollama_url: str = OLLAMA_URL,
) -> Optional[MusicIntent]:
    """
    Send a natural-language order to the local Ollama LLM and return a parsed
    MusicIntent dict, or None if Ollama is unreachable or parsing fails.
    """
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": message},
        ],
        "stream": False,
        "format": "json",
    }
    try:
        resp = requests.post(ollama_url, json=payload, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        content: str = data["message"]["content"]
        # Strip markdown code fences in case the model wraps anyway
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip())
        intent: MusicIntent = json.loads(content)
    except Exception:
        return None

    # Normalise and validate
    if "type" not in intent or intent["type"] not in ("track", "album"):
        return None
    if "artist" not in intent or not intent["artist"].strip():
        return None
    quality = str(intent.get("quality", "HIGH")).upper()
    if quality not in ("HIGH", "LOSSLESS", "HI_RES", "LOW"):
        quality = "HIGH"
    intent["quality"] = quality

    return intent
