"""
LinkedIn Post Generator
=======================
Streamlit UI + Groq LLM + LinkedIn OAuth 2.0 (one-click sign-in and posting).

New in v2: colourful learning posts (hook + real teaching content), post templates,
hashtag picker, an auto-made colourful image card, and posting with an image.

HOW TO RUN (do NOT paste this file into a notebook cell and run it there):
    pip install -r requirements.txt
    streamlit run app.py

Settings are read from .streamlit/secrets.toml or environment variables:
    GROQ_API_KEY            (required)  https://console.groq.com/keys
    LINKEDIN_CLIENT_ID      (optional)  for one-click posting
    LINKEDIN_CLIENT_SECRET  (optional)
    LINKEDIN_REDIRECT_URI   (optional)  default http://localhost:8501/
    APP_SECRET              (optional)  signs the OAuth "state" value
    LINKEDIN_API_VERSION    (optional)  YYYYMM, picked automatically if empty
"""

from __future__ import annotations

# --------------------------------------------------------------------------- #
# Friendly checks before anything else
# --------------------------------------------------------------------------- #
try:
    import requests
    import streamlit as st
    from groq import Groq
except ImportError as _missing:
    print(
        f"\nMissing library: {_missing.name}\n"
        "Install everything first:\n"
        "    pip install -r requirements.txt\n"
        "(In Colab/Jupyter: !pip install -r requirements.txt)\n"
    )
    raise SystemExit(1)

try:
    from streamlit import runtime as _st_runtime

    if not _st_runtime.exists():
        print(
            "\nThis is a Streamlit app. Start it from a terminal with:\n"
            "    streamlit run app.py\n"
            "Running it with 'python app.py' or inside a notebook cell will not work.\n"
        )
        raise SystemExit(0)
except ImportError:
    pass

import datetime as dt
import hashlib
import io
import tempfile
import hmac
import json
import os
import re
import secrets
import time
import urllib.parse

# --------------------------------------------------------------------------- #
# Constants & config
# --------------------------------------------------------------------------- #
st.set_page_config(page_title="LinkedIn Post Generator", page_icon="✍️", layout="centered")

# Full-width option that works on both old and new Streamlit versions.
try:
    _ST_VER = tuple(int(x) for x in st.__version__.split(".")[:2])
except ValueError:
    _ST_VER = (1, 37)
WIDE = {"width": "stretch"} if _ST_VER >= (1, 48) else {"use_container_width": True}
if _ST_VER >= (1, 48):
    IMG_WIDE = {"width": "stretch"}
elif _ST_VER >= (1, 40):
    IMG_WIDE = {"use_container_width": True}
else:
    IMG_WIDE = {"use_column_width": True}

try:
    from PIL import Image, ImageDraw, ImageFont
    HAVE_PIL = True
except ImportError:  # image cards are optional; text posts still work
    HAVE_PIL = False

LINKEDIN_CHAR_LIMIT = 3000
SEE_MORE_CUTOFF = 210  # approx. characters shown before "...see more" on desktop

AUTH_URL = "https://www.linkedin.com/oauth/v2/authorization"
TOKEN_URL = "https://www.linkedin.com/oauth/v2/accessToken"
USERINFO_URL = "https://api.linkedin.com/v2/userinfo"
POSTS_URL = "https://api.linkedin.com/rest/posts"
UGC_URL = "https://api.linkedin.com/v2/ugcPosts"
IMAGES_URL = "https://api.linkedin.com/rest/images?action=initializeUpload"
ASSETS_URL = "https://api.linkedin.com/v2/assets?action=registerUpload"
DOCUMENTS_URL = "https://api.linkedin.com/rest/documents?action=initializeUpload"
SCOPES = "openid profile email w_member_social"

FALLBACK_MODELS = [
    "llama-3.3-70b-versatile",
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
    "llama-3.1-8b-instant",
]
NON_CHAT_MODEL_HINTS = ("whisper", "guard", "tts", "playai", "orpheus", "distil", "compound")

LENGTH_TARGETS = {
    "Short (~600 chars)": 600,
    "Medium (~1,300 chars)": 1300,
    "Long (~2,200 chars)": 2200,
    "Max (~2,800 chars)": 2800,
}

# Post templates: each one tells the AI how to structure the post.
TEMPLATES = {
    "🎓 Teach a topic (explainer)": (
        "Teach the topic. Sections: what it is in plain words, why it matters, 3-5 key ideas "
        "each with a concrete example, one common mistake or myth, and a one-line takeaway."
    ),
    "💡 Tips list": (
        "Give 5-7 practical, specific tips. Each tip: a bold short title, then one line on how "
        "to apply it. End with the single most important tip repeated as the takeaway."
    ),
    "🪜 Step-by-step how-to": (
        "A numbered how-to with 4-7 steps. Each step: action first, then why it works or what "
        "to watch for. Add the tools or prerequisites up front and a quick checklist at the end."
    ),
    "⚖️ Myth vs fact": (
        "3-5 common myths about the topic. For each: '❌ Myth:' line, then '✅ Fact:' line with "
        "a short, accurate explanation. End with what to do instead."
    ),
    "🚫 Mistakes to avoid": (
        "4-6 common mistakes. For each: the mistake, why it hurts, and the fix in one line."
    ),
    "🔍 Compare two things": (
        "Compare the two options in the topic on 4-6 clear criteria, one line each, then say "
        "when to choose each one."
    ),
    "📖 Story + lesson": (
        "A short real-feeling story ONLY from details the user gave (never invent people), then "
        "3 lessons with examples, then the takeaway."
    ),
    "🏆 Achievement / announcement": (
        "Announce the news from the details given, thank people the user named, share 2-3 "
        "things learned along the way, and what comes next."
    ),
    "📅 Event recap": (
        "Recap the event: what it was, 3-5 key insights or sessions with one learning each, "
        "and how the reader can apply them."
    ),
    "🧭 Career advice": (
        "Practical career guidance: the situation, 4-6 concrete actions with examples, and "
        "resources or skills to learn next."
    ),
}

STYLES = {
    "🌈 Colourful (emoji headings + bold)": (
        "COLOURFUL STYLE, written like a top LinkedIn creator, NOT like a report:\n"
        "  * Line 3 (right after the hook): one short line that creates curiosity or says "
        "what the reader will get, e.g. 'Here's what's really going on 👇'.\n"
        "  * Each section starts with ONE emoji and a **bold heading** on its own line.\n"
        "  * VARY the sections: one section of 2-3 short punchy sentences, one numbered "
        "list using 1️⃣ 2️⃣ 3️⃣, one list using ✅ or 👉, one contrast like '❌ ... / ✅ ...'. "
        "Never repeat the same bullet symbol in every section, never more than 3 bullets "
        "in a row.\n"
        "  * Short lines (max ~12 words), lots of white space, plain conversational words.\n"
        "  * Include one 'aha' line on its own, e.g. a simple analogy or a sharp insight.\n"
        "  * Before the CTA add one line pointing to the picture: '📌 Save the visual below.'\n"
        "  * Never more than one emoji per line. The hook has NO emoji."
    ),
    "✨ Clean (few emojis)": (
        "CLEAN STYLE: bold headings without emojis, bullets with '→' or '✅', at most 3 emojis "
        "in the whole post."
    ),
    "📄 Plain (no emojis)": "PLAIN STYLE: no emojis at all. Bullets with '→'. Bold headings only.",
}

CARD_THEMES = {
    "Purple → Blue": ("#6D28D9", "#2563EB", ["#7C3AED", "#2563EB", "#DB2777", "#059669", "#EA580C"]),
    "Sunset": ("#F43F5E", "#F59E0B", ["#E11D48", "#EA580C", "#D97706", "#7C3AED", "#2563EB"]),
    "Ocean": ("#0E7490", "#1D4ED8", ["#0891B2", "#2563EB", "#7C3AED", "#059669", "#DB2777"]),
    "Forest": ("#047857", "#65A30D", ["#059669", "#16A34A", "#0891B2", "#CA8A04", "#7C3AED"]),
    "LinkedIn blue": ("#0A66C2", "#004182", ["#0A66C2", "#7C3AED", "#059669", "#EA580C", "#DB2777"]),
    "Night neon": ("#0F172A", "#4C1D95", ["#A855F7", "#06B6D4", "#F472B6", "#22C55E", "#F59E0B"]),
}


def cfg(name: str, default: str = "") -> str:
    """Read a setting from st.secrets first, then environment variables."""
    try:
        if name in st.secrets:
            return str(st.secrets[name]).strip()
    except Exception:  # no secrets.toml present -> that's fine
        pass
    return os.getenv(name, default).strip()


LI_CLIENT_ID = cfg("LINKEDIN_CLIENT_ID")
LI_CLIENT_SECRET = cfg("LINKEDIN_CLIENT_SECRET")
LI_REDIRECT_URI = cfg("LINKEDIN_REDIRECT_URI", "http://localhost:8501/")
APP_SECRET = cfg("APP_SECRET") or hashlib.sha256(
    f"state-signing:{LI_CLIENT_SECRET or 'dev'}".encode()
).hexdigest()


# --------------------------------------------------------------------------- #
# Text utilities: character counting, Unicode bold, hashtags, graceful trimming
# --------------------------------------------------------------------------- #
def li_len(text: str) -> int:
    """Character count as LinkedIn measures it (UTF-16 code units).

    Unicode bold letters and most emoji count as 2, so this is the safe count.
    """
    return len(text.encode("utf-16-le")) // 2


def _bold_char(c: str) -> str:
    if "A" <= c <= "Z":
        return chr(0x1D5D4 + ord(c) - ord("A"))  # sans-serif bold capital
    if "a" <= c <= "z":
        return chr(0x1D5EE + ord(c) - ord("a"))  # sans-serif bold small
    if "0" <= c <= "9":
        return chr(0x1D7EC + ord(c) - ord("0"))  # sans-serif bold digit
    return c


def apply_bold(text: str, enabled: bool = True) -> str:
    """Turn **markdown bold** into Unicode bold (or just remove the asterisks)."""

    def repl(m: re.Match) -> str:
        inner = m.group(1)
        return "".join(_bold_char(c) for c in inner) if enabled else inner

    return re.sub(r"\*\*(.+?)\*\*", repl, text, flags=re.S)


def normalize_hashtags(tags, topic: str = "", min_n: int = 3, max_n: int = 5) -> list:
    out, seen = [], set()
    if isinstance(tags, str):
        tags = re.split(r"[\s,]+", tags)
    for t in tags or []:
        t = re.sub(r"[^\w]", "", str(t).strip().lstrip("#"))
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    if len(out) < min_n:  # top up from topic words if the model returned too few
        for w in re.findall(r"[A-Za-z][A-Za-z0-9]{3,}", topic):
            tag = w[0].upper() + w[1:]
            if tag.lower() not in seen:
                seen.add(tag.lower())
                out.append(tag)
            if len(out) >= min_n:
                break
    return out[:max_n]


def assemble(hook: str, body: list, cta: str, tags: list, bold: bool) -> str:
    parts = [hook.strip(), *[p.strip() for p in body if p and p.strip()], cta.strip()]
    if tags:
        parts.append(" ".join(f"#{t}" for t in tags))
    text = "\n\n".join(p for p in parts if p)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return apply_bold(text, bold)


def fit_to_limit(hook, body, cta, tags, bold, limit=LINKEDIN_CHAR_LIMIT):
    """Build the post and trim gracefully if it is too long.

    Drops trailing paragraphs, then trailing sentences, then words.
    The hook, CTA and hashtags are always kept. Returns (text, was_trimmed).
    """
    body = [p for p in body if p and p.strip()]
    text = assemble(hook, body, cta, tags, bold)
    if li_len(text) <= limit:
        return text, False

    while len(body) > 1 and li_len(assemble(hook, body, cta, tags, bold)) > limit:
        body.pop()

    if body and li_len(assemble(hook, body, cta, tags, bold)) > limit:
        sentences = re.split(r"(?<=[.!?])\s+", body[-1].strip())
        while len(sentences) > 1 and li_len(
            assemble(hook, body[:-1] + [" ".join(sentences)], cta, tags, bold)
        ) > limit:
            sentences.pop()
        body[-1] = " ".join(sentences)

    text = assemble(hook, body, cta, tags, bold)
    if body and li_len(text) > limit:
        words = body[-1].split()
        while words and li_len(
            assemble(hook, body[:-1] + [" ".join(words) + "…"], cta, tags, bold)
        ) > limit:
            words.pop()
        body[-1] = (" ".join(words) + "…") if words else ""
        text = assemble(hook, body, cta, tags, bold)

    if li_len(text) > limit:  # last resort, e.g. a gigantic hook
        while li_len(text) > limit - 1 and text:
            cut = text[: max(0, len(text) - 20)]
            text = cut.rsplit(" ", 1)[0] if " " in cut else cut
        text = text.rstrip() + "…"
    return text, True


def split_post(text: str):
    """Split an edited post back into hook / body / cta / hashtags."""
    paras = [p for p in re.split(r"\n\s*\n", text) if p.strip()]
    tags_line = paras.pop() if paras and paras[-1].lstrip().startswith("#") else ""
    hook = paras.pop(0) if paras else ""
    cta = paras.pop() if paras else ""
    tags = [t.lstrip("#") for t in tags_line.split() if t.lstrip("#")]
    return hook, paras, cta, tags


# --------------------------------------------------------------------------- #
# Groq
# --------------------------------------------------------------------------- #
SYSTEM_PROMPT = """You are an elite LinkedIn educator and ghostwriter. Your posts stop the
scroll with a strong hook and then TEACH real, useful, accurate knowledge, so readers save
and share them. They also rank in LinkedIn search.

Return ONLY a valid JSON object with exactly these keys:
{
  "hooks": ["5 different hook options, each 2 lines, each a DIFFERENT pattern, best first"],
  "hook": "the strongest of the 5 hooks",
  "body": ["section 1", "section 2", "..."],
  "cta": "one clear call-to-action",
  "hashtags": ["Tag1", "Tag2", "... 8 tags, most relevant first"],
  "card": {
    "title": "max 45 characters, a catchy headline that makes people stop (not a label)",
    "subtitle": "max 70 characters",
    "points": ["3-5 key takeaways, each max 70 characters"]
  },
  "diagram": {
    "kind": "flow | cycle | compare | layers  (choose what explains the topic best)",
    "title": "max 45 characters",
    "nodes": [{"label": "max 28 characters", "detail": "max 60 characters"}],
    "left": "only for compare: name of option A",
    "right": "only for compare: name of option B",
    "rows": [{"label": "only for compare: criterion", "left": "A in max 40 chars", "right": "B in max 40 chars"}]
  },
  "image_prompt": "one sentence describing a clean illustration of the topic, concrete objects and scene, no text, no letters, no logos, no real people"
}

Rules:
- HOOK: 2 lines separated by a single newline. Line 1: max 8 words, a sharp tension or
  surprise. Line 2: max 12 words, the twist, the stakes or the promise. Write like a
  headline, not a sentence from an essay. Concrete words, strong verbs, no filler.
  Patterns (use a different one for each of the 5 options):
    1. Reframe:        "Pakistan doesn't have an admission problem.\nIt has a staying problem."
    2. Contrast:       "Getting in takes one exam.\nStaying in takes a hundred small battles."
    3. Hidden cause:   "Students don't leave because they're lazy.\nThey leave because the maths stops working."
    4. Painful truth:  "Your degree won't save you.\nWhat you do with semester one might."
    5. Promise:        "Why bright students vanish after admission.\nAnd the 3 fixes that keep them."
  The hook must be about THIS topic, specific enough that it could not be pasted on
  another post. BANNED: starting with an emoji or symbol, "Did you know", "In today's
  world", "Have you ever wondered", "Let's talk about", "Here's why", any statistic.
- LOGIC (most important after accuracy): the post argues ONE clear idea, step by step.
  Order: hook -> what is happening (the problem, in one or two lines) -> WHY it happens
  (the real causes) -> what it LEADS TO (the cost) -> what to DO about it (practical,
  specific fixes) -> takeaway. Each section must follow from the one before; use
  connecting words ("because", "so", "that's why", "which means", "the fix:").
  Every bullet is specific: a cause with its mechanism, or an action with who does it and
  how. No slogans, no vague lines that could fit any topic ("this impacts growth"),
  no two bullets that say the same thing. Prefer 2-3 strong bullets over 4 weak ones.
- LEARNING VALUE (make it HIGHLY informative): pack the post with 6-10 genuinely useful
  insights. Every line carries one concrete idea: a definition in plain words, a mechanism
  ("X happens because Y"), a real-world example, a simple framework, a practical step, a
  common mistake and its fix, or a memorable analogy. The reader should finish able to
  explain the topic to a friend or use it today. Zero fluff, zero motivational filler.
- ACCURACY (very important): do NOT write any percentage, statistic, survey result,
  ranking, year, amount of money or "X out of Y" number unless it appears in the user's
  facts. Do NOT say a report, study, university, ministry, HEC or any organisation
  "found", "documented" or "says" something unless the user gave that source. Explain
  causes and ideas in general words instead ("many students", "often").
- STRUCTURE: follow the TEMPLATE below. Each body item is one section of 1-6 short lines,
  easy to skim on mobile. Lines inside a section are separated by a single newline.
- FORMAT: {style}
  Wrap headings and 2-4 key phrases in **double asterisks** for bold. Never bold whole
  paragraphs.
- SEO: naturally use the primary keywords in the hook and first section, then related
  terms once or twice. No keyword stuffing.
- CTA: one specific action matching the goal (a question inviting comments, "Follow
  for...", "Save this for later", "Repost to help someone").
- HASHTAGS: 8 relevant tags, a mix of broad and niche, PascalCase, without '#'.
- CARD and DIAGRAM: plain text, NO emojis, short and punchy; they are printed on images.
- DIAGRAM: pick the kind that best explains the idea. flow = ordered steps or a process
  (3-6 nodes); cycle = a repeating loop (3-6 nodes); compare = two things side by side
  (fill left, right and 3-5 rows, nodes may be empty); layers = levels or a hierarchy from
  top (smallest) to bottom (biggest), 3-5 nodes. Every node must be accurate.
- Keep the whole post (hook + body + cta + 5 hashtags) under {target} characters.
- Write in the language of the user's topic description.

TEMPLATE: {template}
"""


@st.cache_data(ttl=3600, show_spinner=False)
def list_groq_models(api_key: str) -> list:
    try:
        models = Groq(api_key=api_key).models.list().data
        ids = sorted(
            m.id
            for m in models
            if getattr(m, "active", True)
            and not any(h in m.id.lower() for h in NON_CHAT_MODEL_HINTS)
        )
        preferred = [m for m in FALLBACK_MODELS if m in ids]
        result = preferred + [m for m in ids if m not in preferred]
        return result or FALLBACK_MODELS
    except Exception:
        return FALLBACK_MODELS


def _repair_json(raw: str):
    """Best-effort fix for JSON that was cut off or slightly malformed. Returns dict or None."""
    raw = (raw or "").strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw)
    start = raw.find("{")
    if start < 0:
        return None
    raw = raw[start:]
    end = raw.rfind("}")
    for cand in ([raw[: end + 1]] if end > 0 else []) + [raw]:
        try:
            return json.loads(re.sub(r",\s*([}\]])", r"\1", cand))
        except json.JSONDecodeError:
            pass
    # close an unfinished string / arrays / objects, cutting back to the last complete item
    text = raw
    for _ in range(40):
        stack, in_str, esc = [], False, False
        for ch in text:
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch in "{[":
                stack.append("}" if ch == "{" else "]")
            elif ch in "}]" and stack:
                stack.pop()
        fixed = text + ('"' if in_str else "")
        fixed = re.sub(r'[\s,:]+$', "", fixed)
        fixed = re.sub(r',\s*"[^"]*"$', "", fixed)  # a key with no value
        fixed = re.sub(r",\s*([}\]])", r"\1", fixed + "".join(reversed(stack)))
        try:
            out = json.loads(fixed)
            return out if isinstance(out, dict) else None
        except json.JSONDecodeError:
            cut = max(text.rfind(","), text.rfind("\n"))
            if cut <= 1:
                return None
            text = text[:cut]
    return None


def _parse_json(raw: str) -> dict:
    out = _repair_json(raw)
    if out is None:
        raise ValueError("The model did not return JSON. Try again or pick another model.")
    return out


def _failed_generation(e: Exception) -> str:
    """Groq puts the rejected text in the error body when JSON mode fails."""
    body = getattr(e, "body", None)
    if isinstance(body, dict):
        err = body.get("error", body)
        if isinstance(err, dict) and err.get("failed_generation"):
            return str(err["failed_generation"])
    m = re.search(r"'failed_generation':\s*'(.*)'\s*}", str(e), re.S)
    return m.group(1) if m else ""


def groq_json(client, model: str, messages: list, temperature: float) -> dict:
    """Ask for JSON and never give up easily: repair, retry, then try a backup model."""
    models = [model] + [m for m in ("llama-3.3-70b-versatile", "openai/gpt-oss-120b") if m != model]
    last_err = None
    for attempt, mdl in enumerate([models[0], models[0]] + models[1:2]):
        kwargs = dict(model=mdl, messages=messages, temperature=temperature if attempt == 0 else 0.3,
                      max_tokens=6000)
        try:
            try:
                resp = client.chat.completions.create(response_format={"type": "json_object"}, **kwargs)
                raw = resp.choices[0].message.content
            except Exception as e:  # JSON mode rejected the reply, or isn't supported
                low = str(e).lower()
                if "json" not in low and "response_format" not in low:
                    raise
                raw = _failed_generation(e)
                if not _repair_json(raw):
                    msgs = messages + [{"role": "user", "content": "Reply with ONLY the JSON object, no other text."}]
                    resp = client.chat.completions.create(**dict(kwargs, messages=msgs))
                    raw = resp.choices[0].message.content
            out = _repair_json(raw)
            if out:
                return out
            last_err = ValueError("The model did not return JSON.")
        except Exception as e:
            low = str(e).lower()
            if "401" in low or "invalid api key" in low:
                raise
            last_err = e
            if "429" in low or "rate limit" in low:
                time.sleep(2)
    raise last_err or ValueError("The model did not return JSON. Try again or pick another model.")


_EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]")


def clean_card(card, hook: str, body: list) -> dict:
    """Make the image-card text safe: no emoji, no markdown, sensible lengths."""
    card = card if isinstance(card, dict) else {}

    def plain(t, n):
        t = _EMOJI_RE.sub("", str(t or "")).replace("**", "")
        t = re.sub(r"\s+", " ", t).strip(" -•→✅")
        return t[: n - 1].rstrip() + "…" if len(t) > n else t

    title = plain(card.get("title"), 60) or plain(hook.split("\n")[0], 60)
    subtitle = plain(card.get("subtitle"), 90)
    points = card.get("points") or []
    if isinstance(points, str):
        points = [p for p in points.split("\n") if p.strip()]
    points = [plain(p, 90) for p in points if plain(p, 90)][:5]
    if not points:  # fall back to the post's section headings
        for sec in body:
            first = plain(sec.split("\n")[0], 90)
            if first:
                points.append(first)
            if len(points) == 4:
                break
    return {"title": title, "subtitle": subtitle, "points": points}


DIAGRAM_KINDS = {
    "flow": "Flow (steps in order)",
    "cycle": "Cycle (repeating loop)",
    "compare": "Compare (A vs B)",
    "layers": "Layers (levels / pyramid)",
}


def _plain(t, n: int) -> str:
    t = _EMOJI_RE.sub("", str(t or "")).replace("**", "")
    t = re.sub(r"\s+", " ", t).strip(" -•→✅")
    return t[: n - 1].rstrip() + "…" if len(t) > n else t


def clean_diagram(dg, card: dict) -> dict:
    """Normalise the AI's diagram so the drawing code can trust it."""
    dg = dg if isinstance(dg, dict) else {}
    kind = str(dg.get("kind", "")).strip().lower()
    kind = next((k for k in DIAGRAM_KINDS if k in kind), "flow")
    nodes = []
    for nd in dg.get("nodes") or []:
        if isinstance(nd, dict):
            lab, det = _plain(nd.get("label"), 34), _plain(nd.get("detail"), 70)
        else:
            lab, det = _plain(nd, 34), ""
        if lab:
            nodes.append({"label": lab, "detail": det})
    rows = []
    for r in dg.get("rows") or []:
        if isinstance(r, dict) and _plain(r.get("label"), 30):
            rows.append({"label": _plain(r.get("label"), 30), "left": _plain(r.get("left"), 50),
                         "right": _plain(r.get("right"), 50)})
    if kind == "compare" and len(rows) < 2:
        kind = "flow"
    if kind != "compare" and len(nodes) < 2:  # fall back to the card's points
        nodes = [{"label": _plain(p, 34), "detail": ""} for p in card.get("points", [])]
    return {
        "kind": kind,
        "title": _plain(dg.get("title"), 60) or card.get("title", ""),
        "nodes": nodes[:6],
        "left": _plain(dg.get("left"), 24) or "Option A",
        "right": _plain(dg.get("right"), 24) or "Option B",
        "rows": rows[:5],
    }


FACTS_MODE = """FACTS MODE: you are a writer and editor, NOT a source of information.
Use ONLY the SOURCE FACTS given by the user. Every claim in the post must come from one of
those facts. You may explain what a fact means in plain words and connect facts logically,
but never add any new fact, number, name, date, study or source. Copy numbers exactly. When
a sentence uses a research or news fact, name its source briefly in brackets, e.g.
"(World Bank)" or "(Khan et al., 2021)". If the facts are not enough for a section, leave
that section out rather than inventing. Keep it focused: do not compare countries or
options unless the facts themselves are a comparison.

"""

GROUNDED_MODE = """GROUNDED MODE: the SOURCE FACTS below were checked against Wikipedia and the news.
Use them for every specific number, name, date, event or claim about what happened.
Around them, TEACH with widely accepted, textbook-level knowledge: clear definitions, how it
works step by step, causes and effects, concrete examples, simple frameworks, practical tips
and common mistakes. Never invent statistics, studies, quotes, rankings or sources. Do not
compare countries unless the facts are a comparison. Do not mention "sources" or "facts"
in the post itself.

"""

EDITOR_PROMPT = """You are now a strict LinkedIn editor. Review the draft above and fix it.
Check, in order:
1. HOOK: is line 1 at most 8 words with real tension? Is it specific to this topic? If it
   is weak, generic, a question like "Did you know", or starts with an emoji, rewrite it.
   Also make sure the 5 "hooks" are all strong, all different patterns, best first, and
   that "hook" is the best one.
2. LOGIC: does every section follow from the one before (problem -> causes -> cost ->
   fixes -> takeaway)? Add connecting words. Reorder or merge sections that don't flow.
3. SPECIFICITY: replace every vague or slogan bullet with a concrete mechanism, example
   or action. Delete bullets that repeat another one.
4. ACCURACY: remove any statistic, year, amount or named source the user did not give.
5. Keep the same style, emojis and format rules, and the same JSON keys.
Return ONLY the improved JSON object."""


def _clean_hooks(hooks: list, plain: bool) -> list:
    out, seen = [], set()
    for h in hooks:
        h = str(h).replace("**", "").strip().strip('"')
        h = re.sub(r"\s*\n\s*", "\n", h)
        h = re.sub(r"^[\W_]+", "", h) if not plain else _EMOJI_RE.sub("", h).strip()
        key = h.lower()
        if h and key not in seen and not key.startswith("did you know"):
            seen.add(key)
            out.append(h)
    return out[:6]


_SOURCE_RE = re.compile(
    r"\b(according to|documented by|reported by|study|studies|survey|research shows|report(?:ed|s)?|"
    r"statistics|data shows|HEC|Higher Education Commission|UNESCO|World Bank|Gallup|"
    r"Harvard|McKinsey|Forbes)\b", re.I)
_NUMBER_RE = re.compile(r"\d[\d,.]*\s*(?:%|percent|per cent|million|billion|lakh|crore|k\b)|\b\d{2,}[\d,.]*\b|\b\d+\s*(?:out of|in)\s*\d+\b", re.I)


def unsupported_claims(text: str, given: str) -> list:
    """Numbers and named sources in the post that the user never supplied."""
    given_low = given.lower()
    given_nums = {re.sub(r"[^\d]", "", g) for g in re.findall(r"\d[\d,.]*", given)}
    found = []
    for m in _NUMBER_RE.finditer(text):
        tok = m.group(0).strip()
        after = text[m.end():m.end() + 14].lower()
        if "%" not in tok and re.match(r"\s*(steps?|tips?|ways?|mistakes?|lessons?|seconds?|minutes?|days?|"
                                       r"things?|rules?|ideas?|questions?|skills?|habits?|layers?)\b", after):
            continue  # "5 tips", "60 seconds" are structure, not statistics
        digits = re.sub(r"[^\d]", "", tok)
        if digits and digits not in given_nums and digits not in re.sub(r"[^\d ]", " ", given):
            found.append(tok)
    for m in _SOURCE_RE.finditer(text):
        if m.group(0).lower() not in given_low:
            found.append(m.group(0))
    return list(dict.fromkeys(found))[:8]


def generate_post(api_key: str, model: str, temperature: float, brief: dict) -> dict:
    client = Groq(api_key=api_key)
    target = brief["target_chars"]
    user_msg = (
        f"Topic / key message:\n{brief['topic']}\n\n"
        f"Facts or details to include (use exactly, do not add others): {brief.get('facts') or 'none given'}\n"
        f"Target audience: {brief['audience'] or 'LinkedIn professionals'}\n"
        f"Tone: {brief['tone']}\n"
        f"Post goal: {brief['goal']}\n"
        f"Primary SEO keywords: {brief['keywords'] or 'infer from topic'}\n"
        f"Preferred CTA style: {brief['cta_style']}\n"
        f"Target length: about {target} characters in total."
    )
    src = brief.get("source_facts") or []
    if src:
        user_msg += ("\n\nSOURCE FACTS (checked; use them for all specifics):\n" if brief.get("grounded")
                     else "\n\nSOURCE FACTS (the ONLY information you may use):\n") + "\n".join(
            f"[{f['id']}] {f['text']} — {f['source']}" for f in src)
    system = (
        ((GROUNDED_MODE if brief.get("grounded") else FACTS_MODE) if src else "")
        + SYSTEM_PROMPT.replace("{target}", str(target))
        .replace("{style}", STYLES[brief["style"]])
        .replace("{template}", TEMPLATES[brief["template"]])
    )
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user_msg}]
    data = groq_json(client, model, messages, temperature)
    plain_style = brief["style"].startswith("📄")
    extras: dict = {}

    def unpack(d: dict):
        body = d.get("body", [])
        if isinstance(body, str):
            body = [p for p in re.split(r"\n\s*\n", body) if p.strip()]
        hook = re.sub(r"^[\W_]+", "", str(d.get("hook", "")).strip())
        body = [str(p).strip() for p in body if str(p).strip()]
        cta = str(d.get("cta", "")).strip()
        if plain_style:
            hook, cta = _EMOJI_RE.sub("", hook), _EMOJI_RE.sub("", cta)
            body = [_EMOJI_RE.sub("", p) for p in body]
        all_tags = normalize_hashtags(d.get("hashtags", []), brief["topic"], min_n=5, max_n=10)
        hk = d.get("hooks")
        if isinstance(hk, list) and hk:
            extras["hooks"] = [str(x).strip() for x in hk if str(x).strip()][:6]
        extras["diagram"] = d.get("diagram") or extras.get("diagram")
        extras["image_prompt"] = d.get("image_prompt") or extras.get("image_prompt")
        return hook, body, cta, all_tags, d.get("card")

    hook, body, cta, all_tags, card = unpack(data)
    if not (hook or body):
        raise ValueError("The model returned an empty post. Try again or pick another model.")

    # Editor pass: a strict second read that sharpens the hook and the logic.
    if brief.get("polish", True):
        edit_msgs = messages + [
            {"role": "assistant", "content": json.dumps(data, ensure_ascii=False)},
            {"role": "user", "content": EDITOR_PROMPT},
        ]
        try:
            edited_data = groq_json(client, model, edit_msgs, max(0.3, temperature - 0.2))
            h2, b2, c2, t2, k2 = unpack(edited_data)
            if h2 and len(b2) >= max(2, len(body) - 2):
                data, hook, body, cta, all_tags, card = edited_data, h2, b2, c2 or cta, t2 or all_tags, (k2 or card)
        except Exception:
            pass

    # Accuracy guard: numbers or sources the user never gave are probably made up.
    given_text = brief.get("facts", "") + " " + brief["topic"] + " " + " ".join(
        f["text"] + " " + f["source"] for f in src)
    problems = unsupported_claims("\n".join([hook, *body, cta]), given_text)
    if problems:
        fix_msgs = messages + [
            {"role": "assistant", "content": json.dumps(data, ensure_ascii=False)},
            {"role": "user", "content": (
                "Remove these unsupported claims, which the user did not provide and may be "
                f"false: {problems}. Rewrite in the same JSON format, explaining the idea in "
                "general words without numbers or named sources. Keep everything else."
            )},
        ]
        try:
            fixed = groq_json(client, model, fix_msgs, max(0.2, temperature - 0.3))
            h2, b2, c2, t2, k2 = unpack(fixed)
            if h2 or b2:
                data, hook, body, cta, all_tags, card = fixed, h2, b2, c2, t2, (k2 or card)
        except Exception:
            pass
    left_over = unsupported_claims("\n".join([hook, *body, cta]), given_text)
    tags = all_tags[:5]

    # One model-driven shortening pass before mechanical trimming.
    if li_len(assemble(hook, body, cta, tags, brief["bold"])) > LINKEDIN_CHAR_LIMIT:
        messages += [
            {"role": "assistant", "content": json.dumps(data, ensure_ascii=False)},
            {
                "role": "user",
                "content": (
                    "That is too long for LinkedIn. Rewrite it in the same JSON format so the "
                    f"whole post is under {LINKEDIN_CHAR_LIMIT - 300} characters. Keep the hook, "
                    "the teaching points, CTA and hashtags; tighten the wording."
                ),
            },
        ]
        try:
            h2, b2, c2, t2, k2 = unpack(groq_json(client, model, messages, temperature))
            if h2 or b2:
                hook, body, cta, all_tags = h2, b2, c2, t2
                card = k2 or card
                tags = all_tags[:5]
        except Exception:
            pass  # fall through to graceful trimming

    if brief.get("bold_hook") and brief["bold"] and hook and "**" not in hook:
        first, _, rest = hook.partition("\n")
        hook = f"**{first}**" + (f"\n{rest}" if rest else "")
    text, trimmed = fit_to_limit(hook, body, cta, tags, brief["bold"])
    if src and (brief.get("add_sources") or not brief.get("grounded")):
        text = insert_before_hashtags(text, sources_line(src))
    return {
        "warnings": left_over,
        "hooks": _clean_hooks([hook] + extras.get("hooks", []), plain_style),
        "text": text,
        "trimmed": trimmed,
        "tags_all": all_tags,
        "tags": tags,
        "card": (cc := clean_card(card, hook, body)),
        "diagram": clean_diagram(extras.get("diagram"), cc),
        "image_prompt": _plain(extras.get("image_prompt"), 300)
        or f"A clean, modern flat illustration about {_plain(brief['topic'], 120)}",
    }


# --------------------------------------------------------------------------- #
# Research: real facts from authentic, free sources (no API keys needed)
# --------------------------------------------------------------------------- #
HTTP_HEADERS = {"User-Agent": "LinkedInPostGenerator/3.0 (educational Streamlit app)"}

COUNTRIES = {  # name: (ISO3, ISO2)
    "Pakistan": ("PAK", "PK"), "India": ("IND", "IN"), "Bangladesh": ("BGD", "BD"),
    "Afghanistan": ("AFG", "AF"), "Sri Lanka": ("LKA", "LK"), "Nepal": ("NPL", "NP"),
    "China": ("CHN", "CN"), "Saudi Arabia": ("SAU", "SA"), "United Arab Emirates": ("ARE", "AE"),
    "Turkey": ("TUR", "TR"), "Iran": ("IRN", "IR"), "Malaysia": ("MYS", "MY"),
    "Indonesia": ("IDN", "ID"), "Egypt": ("EGY", "EG"), "Nigeria": ("NGA", "NG"),
    "United States": ("USA", "US"), "United Kingdom": ("GBR", "GB"), "Canada": ("CAN", "CA"),
    "Germany": ("DEU", "DE"), "Australia": ("AUS", "AU"), "World": ("WLD", "1W"),
}

# keywords -> World Bank indicator (code, label, unit)
WB_INDICATORS = [
    (("universit", "tertiary", "higher education", "college", "degree"), "SE.TER.ENRR", "University (tertiary) enrolment", "% gross"),
    (("out of school", "out-of-school", "primary school", "school children"), "SE.PRM.UNER.ZS", "Children of primary age out of school", "%"),
    (("school", "education", "student", "enrol"), "SE.SEC.ENRR", "Secondary school enrolment", "% gross"),
    (("literacy", "illiterate", "reading"), "SE.ADT.LITR.ZS", "Adult literacy rate", "%"),
    (("education spend", "education budget", "education funding", "fund"), "SE.XPD.TOTL.GD.ZS", "Government spending on education", "% of GDP"),
    (("youth unemployment", "graduate", "jobs for young", "young people"), "SL.UEM.1524.ZS", "Youth unemployment (ages 15-24)", "%"),
    (("unemploy", "jobless", "job market", "employment"), "SL.UEM.TOTL.ZS", "Unemployment rate", "% of labour force"),
    (("women", "female", "gender"), "SL.TLF.CACT.FE.ZS", "Women in the labour force", "% of women 15+"),
    (("internet", "digital", "online", "social media", "e-commerce", "freelanc"), "IT.NET.USER.ZS", "People using the internet", "% of population"),
    (("mobile", "smartphone", "phone"), "IT.CEL.SETS.P2", "Mobile subscriptions", "per 100 people"),
    (("research", "r&d", "innovation", "science"), "GB.XPD.RSDV.GD.ZS", "Research & development spending", "% of GDP"),
    (("gdp", "economy", "economic growth", "growth"), "NY.GDP.MKTP.KD.ZG", "GDP growth", "% a year"),
    (("inflation", "prices", "cost of living"), "FP.CPI.TOTL.ZG", "Inflation", "% a year"),
    (("poverty", "poor"), "SI.POV.DDAY", "People in extreme poverty", "% of population"),
    (("health", "hospital", "doctor"), "SH.XPD.CHEX.GD.ZS", "Health spending", "% of GDP"),
    (("life expectancy", "lifespan"), "SP.DYN.LE00.IN", "Life expectancy at birth", "years"),
    (("electricity", "power", "energy access"), "EG.ELC.ACCS.ZS", "Access to electricity", "% of population"),
    (("population", "youth bulge", "demograph"), "SP.POP.TOTL", "Population", "people"),
    (("export", "trade"), "NE.EXP.GNFS.ZS", "Exports of goods and services", "% of GDP"),
]

_STOP = set("a an the of in on for to and or is are was were be how why what who when where which with "
            "about from by at as that this these those it its into than then so do does did can could "
            "should would will your you my our their they we i me us vs explained simply".split())


def search_query(topic: str, keywords: str = "") -> str:
    if keywords.strip():
        return re.sub(r"\s*,\s*", " ", keywords.strip())[:120]
    words = [w for w in re.findall(r"[A-Za-z0-9&+-]+", topic) if w.lower() not in _STOP]
    return " ".join(words[:8]) or topic[:80]


def detect_country(text: str, default: str) -> str:
    low = text.lower()
    for name in COUNTRIES:
        if name != "World" and name.lower() in low:
            return name
    return default


def _get(url: str, **kw):
    return requests.get(url, headers=HTTP_HEADERS, timeout=kw.pop("timeout", 15), **kw)


def _fmt_num(v: float, unit: str) -> str:
    if unit == "people":
        return f"{v / 1e6:,.1f} million" if v >= 1e6 else f"{v:,.0f}"
    return f"{v:,.1f}" + ("%" if unit.startswith("%") else f" {unit}")


def wb_latest(code: str, iso3: str):
    r = _get(f"https://api.worldbank.org/v2/country/{iso3}/indicator/{code}?format=json&mrnev=1")
    js = r.json()
    if isinstance(js, list) and len(js) > 1 and js[1]:
        row = js[1][0]
        if row.get("value") is not None:
            return float(row["value"]), str(row.get("date", ""))
    return None


def fetch_worldbank(topic: str, country: str, codes: list | None = None, compare: bool = False) -> list:
    low = topic.lower()
    iso3, iso2 = COUNTRIES[country]
    picked, seen = [], set()
    if codes is not None:  # chosen by the research planner
        lookup = {code: (code, label, unit) for _, code, label, unit in WB_INDICATORS}
        picked = [lookup[c] for c in codes if c in lookup][:2]
    else:
        for keys, code, label, unit in WB_INDICATORS:
            if any(k in low for k in keys) and code not in seen:
                picked.append((code, label, unit))
                seen.add(code)
            if len(picked) == 2:
                break
    facts = []
    for code, label, unit in picked:
        try:
            mine = wb_latest(code, iso3)
            world = wb_latest(code, "WLD") if (compare and iso3 != "WLD") else None
        except Exception:
            continue
        if not mine:
            continue
        txt = f"{label}: {_fmt_num(mine[0], unit)} in {country} ({mine[1]})"
        if world:
            txt += f", compared with a world average of {_fmt_num(world[0], unit)} ({world[1]})"
        facts.append({
            "kind": "stat", "text": txt + ".", "source": f"World Bank Open Data ({mine[1]})",
            "short": "World Bank Open Data",
            "url": f"https://data.worldbank.org/indicator/{code}?locations={iso2}",
            "label": label, "code": code, "country": country, "cval": _fmt_num(mine[0], unit), "cyear": mine[1],
            "wval": _fmt_num(world[0], unit) if world else "", "wyear": world[1] if world else "",
        })
    return facts


def _sentences(text: str) -> list:
    text = re.sub(r"\s+", " ", text or "").strip()
    return [x.strip() for x in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'])", text) if len(x.strip()) > 25]


def fetch_wikipedia(query: str) -> list:
    r = _get("https://en.wikipedia.org/w/api.php", params={
        "action": "query", "list": "search", "srsearch": query, "format": "json", "srlimit": 1})
    titles = [x["title"] for x in r.json().get("query", {}).get("search", [])]
    facts = []
    for n, title in enumerate(titles):
        r2 = _get("https://en.wikipedia.org/w/api.php", params={
            "action": "query", "prop": "extracts", "exintro": 1, "explaintext": 1, "redirects": 1,
            "titles": title, "format": "json"})
        pages = r2.json().get("query", {}).get("pages", {})
        extract = next(iter(pages.values()), {}).get("extract", "") if pages else ""
        for sent in _sentences(extract)[:3]:
            facts.append({
                "kind": "background", "text": sent[:320], "source": f"Wikipedia: {title}",
                "short": "Wikipedia", "url": "https://en.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_")),
            })
    return facts


_FINDING_RE = re.compile(r"\b(we find|found|find that|results? (show|suggest|indicate)|shows? that|suggests? that|"
                         r"reveal|indicates? that|evidence|significant|associated with|leads? to|increase|decrease)\b", re.I)


def fetch_openalex(query: str) -> list:
    r = _get("https://api.openalex.org/works", params={
        "search": query, "per-page": 5, "filter": "has_abstract:true,from_publication_date:2012-01-01",
        "select": "title,publication_year,cited_by_count,doi,id,authorships,primary_location,abstract_inverted_index",
        "mailto": "linkedin-post-generator@example.com"})
    facts = []
    for w in r.json().get("results", [])[:5]:
        inv = w.get("abstract_inverted_index") or {}
        pos = sorted((p, word) for word, ps in inv.items() for p in ps)
        abstract = " ".join(word for _, word in pos)
        sents = _sentences(abstract)
        if not sents:
            continue
        best = next((x for x in sents if _FINDING_RE.search(x)), sents[0])
        if len(best) > 280:
            best = best[:277].rsplit(" ", 1)[0] + "…"
        auth = (w.get("authorships") or [{}])[0].get("author", {}).get("display_name", "")
        last = auth.split()[-1] if auth else "Authors"
        year = w.get("publication_year") or ""
        venue = (((w.get("primary_location") or {}).get("source") or {}).get("display_name")) or ""
        facts.append({
            "kind": "research", "text": best,
            "source": f'{last} et al. ({year}), "{(w.get("title") or "")[:90]}"' + (f", {venue}" if venue else "")
                      + f" · cited {w.get('cited_by_count', 0)} times",
            "short": f"{last} et al. ({year})", "url": w.get("doi") or w.get("id") or "",
        })
    facts.sort(key=lambda f: -int(re.search(r"cited (\d+)", f["source"]).group(1)))
    return facts[:8]


def fetch_news(query: str, country: str) -> list:
    import xml.etree.ElementTree as ET
    iso2 = COUNTRIES.get(country, ("", "US"))[1]
    gl = iso2 if iso2 not in ("1W",) else "US"
    r = _get("https://news.google.com/rss/search", params={
        "q": query + " when:1y", "hl": "en", "gl": gl, "ceid": f"{gl}:en"})
    root = ET.fromstring(r.content)
    facts = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        src_el = item.find("source")
        outlet = (src_el.text or "").strip() if src_el is not None else ""
        if outlet and title.endswith(" - " + outlet):
            title = title[: -len(outlet) - 3]
        date = (item.findtext("pubDate") or "")[5:16]
        if title:
            facts.append({"kind": "news", "text": title, "source": f"{outlet or 'News'} ({date.strip()})",
                          "short": outlet or "News", "url": item.findtext("link") or ""})
        if len(facts) == 5:
            break
    return facts


def fetch_tavily(query: str, key: str) -> list:
    r = requests.post("https://api.tavily.com/search", timeout=20,
                      json={"api_key": key, "query": query, "max_results": 5, "search_depth": "basic"})
    facts = []
    for x in r.json().get("results", [])[:5]:
        first = (_sentences(x.get("content", "")) or [""])[0][:240]
        if first:
            dom = urllib.parse.urlparse(x.get("url", "")).netloc.replace("www.", "")
            facts.append({"kind": "web", "text": first, "source": f"{x.get('title', '')[:80]} ({dom})",
                          "short": dom, "url": x.get("url", "")})
    return facts


SOURCE_OPTIONS = {
    "World Bank statistics": "wb",
    "Wikipedia background": "wiki",
    "Research papers (OpenAlex)": "papers",
    "News & analysts (Google News)": "news",
    "Web search (Tavily, needs key)": "web",
}


PLANNER_PROMPT = """You plan web research for a LinkedIn post. You do NOT write the post.
Return ONLY JSON:
{
  "core": "the topic in 3-6 words",
  "must_words": ["2-4 words that a relevant source MUST mention"],
  "wikipedia": "the best Wikipedia search phrase (an encyclopedia topic, 2-5 words)",
  "papers": "the best academic search phrase (3-7 words, research vocabulary)",
  "news": "the best news search phrase (3-6 words, as a journalist would write it)",
  "indicators": ["0-3 codes from the list below that DIRECTLY measure the topic, else []"],
  "country": "the country the topic is about, or empty"
}
World Bank indicator codes you may choose from:
""" + "\n".join(f"{code}: {label}" for _, code, label, _ in WB_INDICATORS)

JUDGE_PROMPT = """Rate how relevant each numbered fact is for a LinkedIn post about the TOPIC.
10 = directly about the topic and useful; 7 = clearly related; 4 = same general area but off the
point; 0 = unrelated. Be strict: a fact about a different country, a different field, or a
different meaning of the same word scores 0-3.
Return ONLY JSON: {"scores": {"<id>": <0-10>, ...}}"""


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def plan_research(_api_key: str, model: str, topic: str, keywords: str, country: str) -> dict:
    try:
        plan = groq_json(Groq(api_key=_api_key), model, [
            {"role": "system", "content": PLANNER_PROMPT},
            {"role": "user", "content": f"Topic: {topic}\nKeywords: {keywords or '-'}\nDefault country: {country}"},
        ], 0.2)
        return plan if isinstance(plan, dict) else {}
    except Exception:
        return {}


def _stems(text: str) -> set:
    return {w[:5] for w in re.findall(r"[a-z]{4,}", text.lower()) if w not in _STOP}


def keyword_relevance(topic: str, must: list, fact: dict) -> float:
    """0-10 score from word overlap (used when no AI key is available, and as a sanity check)."""
    t, f = _stems(topic + " " + " ".join(must)), _stems(fact["text"] + " " + fact.get("source", ""))
    if not t:
        return 5.0
    score = 10 * len(t & f) / max(3, min(len(t), 6))
    if must and not any(m.lower()[:5] in (fact["text"] + fact.get("source", "")).lower() for m in must):
        score = min(score, 4.0)
    return round(min(10.0, score), 1)


def judge_relevance(api_key: str, model: str, topic: str, facts: list) -> dict:
    if not (api_key and facts):
        return {}
    listing = "\n".join(f"[{f['id']}] ({f['kind']}) {f['text']} — {f['source']}" for f in facts)
    try:
        js = groq_json(Groq(api_key=api_key), model, [
            {"role": "system", "content": JUDGE_PROMPT},
            {"role": "user", "content": f"TOPIC: {topic}\n\nFACTS:\n{listing}"},
        ], 0.0)
        return {int(k): float(v) for k, v in (js.get("scores") or {}).items()}
    except Exception:
        return {}


KEEP_PER_KIND = {"stat": 2, "background": 2, "research": 2, "news": 2, "web": 2}


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def research(topic: str, keywords: str, country: str, sources: tuple, tavily_key: str = "",
             _api_key: str = "", model: str = "", compare: bool = False) -> dict:
    """Plan the searches, collect facts in parallel, then keep only the relevant ones."""
    from concurrent.futures import ThreadPoolExecutor
    plan = plan_research(_api_key, model, topic, keywords, country) if _api_key else {}
    base_q = search_query(topic, keywords)
    q_wiki = str(plan.get("wikipedia") or base_q)
    q_pap = str(plan.get("papers") or base_q)
    q_news = str(plan.get("news") or base_q)
    must = [str(m) for m in (plan.get("must_words") or []) if str(m).strip()][:4]
    plan_country = str(plan.get("country") or "").strip()
    country = plan_country if plan_country in COUNTRIES else detect_country(topic, country)
    codes = plan.get("indicators") if isinstance(plan.get("indicators"), list) else None
    jobs = {
        "wb": lambda: fetch_worldbank(topic + " " + keywords, country, codes, compare),
        "wiki": lambda: fetch_wikipedia(q_wiki),
        "papers": lambda: fetch_openalex(q_pap),
        "news": lambda: fetch_news(q_news, country),
        "web": lambda: fetch_tavily(q_news, tavily_key) if tavily_key else [],
    }
    names = {v: k for k, v in SOURCE_OPTIONS.items()}
    facts, errors = [], []
    with ThreadPoolExecutor(max_workers=5) as ex:
        futs = {k: ex.submit(jobs[k]) for k in sources if k in jobs}
        for k in ("wb", "wiki", "papers", "news", "web"):
            if k in futs:
                try:
                    facts += futs[k].result(timeout=40)
                except Exception as e:
                    errors.append(f"{names[k]}: {str(e)[:80]}")
    uniq, seen = [], set()
    for f in facts:
        key = re.sub(r"\W+", "", f["text"].lower())[:120]
        if key and key not in seen:
            seen.add(key)
            uniq.append(f)
    for i, f in enumerate(uniq, 1):
        f["id"] = i

    # ---- relevance: AI judge if possible, otherwise word overlap
    scores = judge_relevance(_api_key, model, topic + (f" ({keywords})" if keywords else ""), uniq)
    for f in uniq:
        kw = keyword_relevance(topic + " " + keywords, must, f)
        if f["kind"] == "stat" and codes is not None:
            kw = max(kw, 7.0)  # the planner chose this statistic on purpose
        f["score"] = scores.get(f["id"], kw)
    dropped = sum(1 for f in uniq if f["score"] < 5)
    kept = []
    for kind, n in KEEP_PER_KIND.items():
        group = sorted((f for f in uniq if f["kind"] == kind and f["score"] >= 5), key=lambda f: -f["score"])
        kept += group[:n]
    for i, f in enumerate(kept, 1):
        f["id"] = i
    queries = f"Wikipedia “{q_wiki}” · papers “{q_pap}” · news “{q_news}”"
    return {"facts": kept, "errors": errors, "query": queries, "country": country,
            "dropped": dropped, "planned": bool(plan)}


FACT_BADGE = {"stat": ("📊", "Statistic"), "background": ("📖", "Background"), "research": ("🔬", "Research"),
              "news": ("📰", "News"), "web": ("🌐", "Web")}


def sources_line(facts: list) -> str:
    names = list(dict.fromkeys(f["short"] for f in facts if f.get("short")))
    return "📚 Sources: " + " · ".join(names[:6]) if names else ""


def insert_before_hashtags(text: str, block: str) -> str:
    if not block:
        return text
    paras = [p for p in re.split(r"\n\s*\n", text.rstrip()) if p.strip()]
    if paras and paras[-1].lstrip().startswith("#"):
        return "\n\n".join(paras[:-1] + [block, paras[-1]])
    return "\n\n".join(paras + [block])


CODE_TAGS = {
    "SE.TER.ENRR": "HigherEducation", "SE.PRM.UNER.ZS": "EducationForAll", "SE.SEC.ENRR": "Education",
    "SE.ADT.LITR.ZS": "Literacy", "SE.XPD.TOTL.GD.ZS": "EducationPolicy", "SL.UEM.1524.ZS": "YouthUnemployment",
    "SL.UEM.TOTL.ZS": "Jobs", "SL.TLF.CACT.FE.ZS": "WomenInWork", "IT.NET.USER.ZS": "DigitalEconomy",
    "IT.CEL.SETS.P2": "Mobile", "GB.XPD.RSDV.GD.ZS": "Innovation", "NY.GDP.MKTP.KD.ZG": "Economy",
    "FP.CPI.TOTL.ZG": "Inflation", "SI.POV.DDAY": "Poverty", "SH.XPD.CHEX.GD.ZS": "PublicHealth",
    "SP.DYN.LE00.IN": "Health", "EG.ELC.ACCS.ZS": "Energy", "SP.POP.TOTL": "Population", "NE.EXP.GNFS.ZS": "Trade",
}


def facts_hashtags(topic: str, facts: list) -> list:
    tags = []
    countries = [f["country"] for f in facts if f.get("country") and f["country"] != "World"]
    if countries:
        tags.append(countries[0].replace(" ", ""))
    tags += [CODE_TAGS[f["code"]] for f in facts if f.get("code") in CODE_TAGS]
    words = [w for w in re.findall(r"[A-Za-z]{5,}", topic) if w.lower() not in _STOP]
    tags += [w.capitalize() for w in words]
    tags += ["DataDriven", "Research"]
    return normalize_hashtags(tags, topic, min_n=5, max_n=8)


def facts_only_post(topic: str, facts: list, bold: bool, bold_hook: bool) -> dict:
    """Build a post ONLY from the retrieved facts, without any AI writing."""
    by = {k: [f for f in facts if f["kind"] == k] for k in FACT_BADGE}
    short_topic = _plain(topic, 70).rstrip(".?!")
    stats = by["stat"]
    if stats and stats[0].get("wval"):
        s0 = stats[0]
        hook = f"{s0['label']} in {s0['country']}: {s0['cval']}.\nThe world average: {s0['wval']}. Here's what the data says 👇"
    elif stats:
        s0 = stats[0]
        hook = f"{s0['label']} in {s0['country']}: {s0['cval']}.\nHere's what the evidence says 👇"
    else:
        hook = f"What the evidence says about {short_topic}.\nFacts only, with sources 👇"
    if bold_hook:
        first, _, rest = hook.partition("\n")
        hook = f"**{first}**\n{rest}"
    body = []
    if stats:
        body.append("📊 **The numbers**\n" + "\n".join(f"🔹 {f['text']}" for f in stats))
    if by["background"]:
        body.append("📖 **Background**\n" + "\n".join(f"🔹 {f['text']}" for f in by["background"][:2]))
    if by["research"]:
        body.append("🔬 **What research finds**\n" + "\n".join(
            f"🔹 {f['text']} — {f['short']}" for f in by["research"][:2]))
    if by["news"]:
        body.append("📰 **In the news**\n" + "\n".join(
            f"🔹 {f['text']} — {f['short']}" for f in by["news"][:2]))
    if by["web"]:
        body.append("🌐 **From analysts and the web**\n" + "\n".join(
            f"🔹 {f['text']} — {f['short']}" for f in by["web"][:3]))
    cta = "What do these facts tell you? Share your view below. 👇"
    tags = facts_hashtags(topic, facts)
    text, trimmed = fit_to_limit(hook, body, cta, tags[:5], bold)
    text = insert_before_hashtags(text, sources_line(facts))
    return {"text": text, "trimmed": trimmed, "warnings": [], "hooks": [], "tags_all": tags,
            "tags": tags[:5], **visuals_from_facts(topic, facts), "image_prompt":
            f"A clean modern illustration about {short_topic}"}


def visuals_from_facts(topic: str, facts: list) -> dict:
    """Card + diagram made from real facts (a compare diagram when there are country vs world numbers)."""
    stats = [f for f in facts if f["kind"] == "stat"]
    title = _plain(topic, 45)
    points = [f"{f['label']}: {f['cval']}" for f in stats][:3]
    points += [_plain(f["text"], 70) for f in facts if f["kind"] in ("research", "background")][: 4 - len(points)]
    card = {"title": title, "subtitle": "Facts from trusted sources", "points": points or [title]}
    cmp_rows = [{"label": _plain(f["label"], 30), "left": f["cval"], "right": f["wval"]} for f in stats if f.get("wval")]
    if len(cmp_rows) >= 2:
        diagram = {"kind": "compare", "title": f"{stats[0]['country']} vs the world", "nodes": [],
                   "left": stats[0]["country"], "right": "World average", "rows": cmp_rows}
    else:
        nodes = [{"label": FACT_BADGE[f["kind"]][1], "detail": _plain(f["text"], 70)} for f in facts[:5]]
        diagram = {"kind": "flow", "title": title, "nodes": nodes, "left": "", "right": "", "rows": []}
    return {"card": clean_card(card, title, []), "diagram": clean_diagram(diagram, card)}


def friendly_groq_error(e: Exception) -> str:
    msg = str(e)
    low = msg.lower()
    if "401" in msg or "invalid api key" in low or "authentication" in low:
        return "Groq rejected the API key. Check GROQ_API_KEY (it starts with gsk_)."
    if "429" in msg or "rate limit" in low:
        return "Groq's free-tier rate limit was hit. Wait a minute or choose a smaller model."
    if "model" in low and ("not found" in low or "decommissioned" in low or "does not exist" in low):
        return "That model isn't available any more. Pick another model in the sidebar."
    return f"Generation failed: {msg[:400]}"


# --------------------------------------------------------------------------- #
# Colourful image card (Pillow): 1080 x 1350, LinkedIn's portrait size
# --------------------------------------------------------------------------- #
FONT_URLS = {
    "bold": "https://raw.githubusercontent.com/google/fonts/main/ofl/poppins/Poppins-Bold.ttf",
    "semi": "https://raw.githubusercontent.com/google/fonts/main/ofl/poppins/Poppins-SemiBold.ttf",
    "regular": "https://raw.githubusercontent.com/google/fonts/main/ofl/poppins/Poppins-Regular.ttf",
}
SYSTEM_FONTS = {
    "bold": ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "DejaVuSans-Bold.ttf", "arialbd.ttf"],
    "semi": ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "DejaVuSans-Bold.ttf", "arialbd.ttf"],
    "regular": ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "DejaVuSans.ttf", "arial.ttf"],
}


@st.cache_resource(show_spinner=False)
def font_paths() -> dict:
    """Download Poppins once (free Google font); fall back to system fonts."""
    out = {}
    folder = os.path.join(tempfile.gettempdir(), "li_post_fonts")
    os.makedirs(folder, exist_ok=True)
    for kind, url in FONT_URLS.items():
        path = os.path.join(folder, os.path.basename(url))
        if not os.path.exists(path):
            try:
                r = requests.get(url, timeout=15)
                if r.ok and r.content[:4] in (b"\x00\x01\x00\x00", b"true", b"OTTO"):
                    with open(path, "wb") as f:
                        f.write(r.content)
            except Exception:
                pass
        out[kind] = path if os.path.exists(path) else None
    return out


def get_font(kind: str, size: int):
    candidates = [font_paths().get(kind)] + SYSTEM_FONTS[kind]
    for c in candidates:
        if not c:
            continue
        try:
            return ImageFont.truetype(c, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # very old Pillow
        return ImageFont.load_default()


def _hex(c: str) -> tuple:
    c = c.lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))


def _wrap(draw, text: str, font, width: int) -> list:
    words, lines, cur = text.split(), [], ""
    for w in words:
        trial = (cur + " " + w).strip()
        if draw.textlength(trial, font=font) <= width or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def _background(W: int, H: int, theme: str):
    """Diagonal two-colour gradient with soft decorative circles (RGBA)."""
    from PIL import ImageChops
    c1, c2, _ = CARD_THEMES[theme]
    grad = ImageChops.add(
        Image.linear_gradient("L").resize((W, H)),
        Image.linear_gradient("L").rotate(90).resize((W, H)).transpose(Image.FLIP_LEFT_RIGHT),
        scale=2.0,
    )
    img = Image.composite(Image.new("RGB", (W, H), _hex(c2)), Image.new("RGB", (W, H), _hex(c1)), grad)
    deco = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    dd = ImageDraw.Draw(deco)
    dd.ellipse((W - 380, -220, W + 220, 380), fill=(255, 255, 255, 34))
    dd.ellipse((-260, H - 420, 300, H + 140), fill=(255, 255, 255, 26))
    dd.ellipse((W - 250, H - 330, W - 90, H - 170), fill=(255, 255, 255, 30))
    return Image.alpha_composite(img.convert("RGBA"), deco)


def _header(d, W: int, M: int, title: str, tag: str, theme: str, max_lines: int = 2) -> int:
    """Draw the tag pill and title; return the y where content can start."""
    c1 = CARD_THEMES[theme][0]
    f_tag = get_font("bold", 26)
    tag = (tag or "EXPLAINED").upper()[:40]
    tw = d.textlength(tag, font=f_tag)
    d.rounded_rectangle((M, 80, M + tw + 44, 130), radius=25, fill=(255, 255, 255, 235))
    d.text((M + 22, 105), tag, font=f_tag, fill=_hex(c1), anchor="lm")
    for size in (76, 68, 60, 54):
        f = get_font("bold", size)
        lines = _wrap(d, title, f, W - 2 * M)
        if len(lines) <= max_lines:
            break
    y = 160
    for ln in lines[:max_lines]:
        d.text((M, y), ln, font=f, fill="white")
        y += int(size * 1.12)
    return y + 34


def _footer(d, W: int, H: int, M: int, footer: str) -> None:
    f_foot = get_font("semi", 28)
    d.line((M, H - 118, W - M, H - 118), fill=(255, 255, 255, 120), width=2)
    if footer:
        d.text((M, H - 72), footer[:40], font=f_foot, fill="white", anchor="lm")
    d.text((W - M, H - 72), "Save  •  Share  •  Follow", font=f_foot, fill=(255, 255, 255, 230), anchor="rm")


def _fit_lines(d, text: str, kind: str, size: int, width: int, max_lines: int, min_size: int = 20):
    """Largest font (down to min_size) that wraps text into max_lines."""
    while True:
        f = get_font(kind, size)
        lines = _wrap(d, text, f, width) if text else []
        if len(lines) <= max_lines or size <= min_size:
            return f, lines[:max_lines], size
        size -= 2


def _arrow(d, x1, y1, x2, y2, fill, width=8, head=24) -> None:
    import math
    d.line((x1, y1, x2, y2), fill=fill, width=width)
    ang = math.atan2(y2 - y1, x2 - x1)
    pts = [(x2, y2),
           (x2 - head * math.cos(ang - 0.45), y2 - head * math.sin(ang - 0.45)),
           (x2 - head * math.cos(ang + 0.45), y2 - head * math.sin(ang + 0.45))]
    d.polygon(pts, fill=fill)


def make_diagram(dg: dict, theme: str, footer: str, tag: str = "EXPLAINED") -> bytes:
    """Draw an explaining diagram (flow, cycle, compare or layers) as a 1080x1350 PNG."""
    import math
    W, H, M = 1080, 1350, 80
    _, _, accents = CARD_THEMES[theme]
    dark = theme == "Night neon"
    box_fill = (17, 24, 39, 230) if dark else (255, 255, 255, 248)
    ink = (241, 245, 249) if dark else (17, 24, 39)
    sub_ink = (203, 213, 225) if dark else (75, 85, 99)
    white_a = (255, 255, 255, 235)

    img = _background(W, H, theme)
    d = ImageDraw.Draw(img)
    top = _header(d, W, M, dg.get("title", ""), tag, theme)
    bottom = H - 150
    kind = dg.get("kind", "flow")
    nodes = dg.get("nodes") or []

    if kind == "flow":
        n = max(1, len(nodes))
        gap = 46
        bh = min(190, (bottom - top - gap * (n - 1)) / n)
        y = top + max(0, (bottom - top - (bh * n + gap * (n - 1))) / 2)
        for i, nd in enumerate(nodes):
            acc = _hex(accents[i % len(accents)])
            d.rounded_rectangle((M, y, W - M, y + bh), radius=26, fill=box_fill)
            d.rounded_rectangle((M, y, M + 120, y + bh), radius=26, fill=acc)
            d.rectangle((M + 60, y, M + 120, y + bh), fill=acc)
            d.text((M + 60, y + bh / 2), str(i + 1), font=get_font("bold", 54), fill="white", anchor="mm")
            tx, tw = M + 150, W - 2 * M - 180
            fl, ll, ls = _fit_lines(d, nd["label"], "bold", 40, tw, 1, 26)
            fd, dl, ds = _fit_lines(d, nd.get("detail", ""), "regular", 30, tw, 2 if bh > 140 else 1, 20)
            block = ls * 1.2 + len(dl) * ds * 1.25
            ty = y + (bh - block) / 2
            for ln in ll:
                d.text((tx, ty), ln, font=fl, fill=ink); ty += ls * 1.2
            for ln in dl:
                d.text((tx, ty), ln, font=fd, fill=sub_ink); ty += ds * 1.25
            if i < n - 1:
                _arrow(d, W / 2, y + bh + 6, W / 2, y + bh + gap - 6, white_a, width=7, head=20)
            y += bh + gap

    elif kind == "cycle":
        n = max(3, len(nodes))
        cx, cy = W / 2, (top + bottom) / 2 + 10
        R = min(W / 2 - M - 140, (bottom - top) / 2 - 95)
        d.ellipse((cx - R, cy - R, cx + R, cy + R), outline=(255, 255, 255, 140), width=10)
        bw, bh = 360, 170
        pos = []
        for i in range(len(nodes)):
            a = -math.pi / 2 + 2 * math.pi * i / len(nodes)
            pos.append((cx + R * math.cos(a), cy + R * math.sin(a), a))
        # arrowheads on the ring, between nodes
        for i in range(len(nodes)):
            a = -math.pi / 2 + 2 * math.pi * (i + 0.5) / len(nodes)
            px, py = cx + R * math.cos(a), cy + R * math.sin(a)
            tx, ty = -math.sin(a), math.cos(a)  # tangent (clockwise)
            _arrow(d, px - tx * 30, py - ty * 30, px + tx * 26, py + ty * 26, white_a, width=10, head=34)
        for i, (x, y, a) in enumerate(pos):
            acc = _hex(accents[i % len(accents)])
            x0 = min(max(M - 20, x - bw / 2), W - M + 20 - bw)
            y0 = y - bh / 2
            d.rounded_rectangle((x0, y0, x0 + bw, y0 + bh), radius=24, fill=box_fill)
            d.rounded_rectangle((x0, y0, x0 + bw, y0 + 14), radius=7, fill=acc)
            d.ellipse((x0 + 18, y0 + 30, x0 + 66, y0 + 78), fill=acc)
            d.text((x0 + 42, y0 + 54), str(i + 1), font=get_font("bold", 28), fill="white", anchor="mm")
            fl, ll, ls = _fit_lines(d, nodes[i]["label"], "bold", 33, bw - 100, 2, 20)
            ty = y0 + 30
            for ln in ll:
                d.text((x0 + 80, ty), ln, font=fl, fill=ink); ty += ls * 1.15
            fd, dl, ds = _fit_lines(d, nodes[i].get("detail", ""), "regular", 25, bw - 36, 2, 16)
            ty = max(ty + 4, y0 + 86)
            for ln in dl:
                if ty + ds > y0 + bh - 8:
                    break
                d.text((x0 + 18, ty), ln, font=fd, fill=sub_ink); ty += ds * 1.2
        # centre: a simple "repeat" mark
        d.ellipse((cx - 78, cy - 78, cx + 78, cy + 78), outline="white", width=6)
        d.text((cx, cy), "REPEAT", font=get_font("bold", 30), fill="white", anchor="mm")

    elif kind == "compare":
        rows = dg.get("rows") or []
        colw = (W - 2 * M - 24) / 2
        xL, xR = M, M + colw + 24
        hy = top
        for x, name, acc in ((xL, dg.get("left", "A"), accents[0]), (xR, dg.get("right", "B"), accents[1])):
            d.rounded_rectangle((x, hy, x + colw, hy + 96), radius=26, fill=_hex(acc))
            fh, hl, hs = _fit_lines(d, name, "bold", 42, colw - 40, 1, 24)
            d.text((x + colw / 2, hy + 48), hl[0] if hl else "", font=fh, fill="white", anchor="mm")
        y = hy + 120
        n = max(1, len(rows))
        rh = min(190, (bottom - y - 18 * (n - 1)) / n)
        for i, r in enumerate(rows):
            f_lab = get_font("bold", 24)
            d.text((W / 2, y + 2), r["label"].upper(), font=f_lab, fill="white", anchor="mt")
            cy0 = y + 38
            for x, txt in ((xL, r.get("left", "")), (xR, r.get("right", ""))):
                d.rounded_rectangle((x, cy0, x + colw, y + rh), radius=20, fill=box_fill)
                ft, tl, ts = _fit_lines(d, txt, "semi", 30, colw - 44, 3, 18)
                ty = cy0 + ((y + rh - cy0) - len(tl) * ts * 1.22) / 2
                for ln in tl:
                    d.text((x + colw / 2, ty + ts * 0.6), ln, font=ft, fill=ink, anchor="mm"); ty += ts * 1.22
            y += rh + 18

    else:  # layers / pyramid
        n = max(1, len(nodes))
        gap = 14
        lh = min(170, (bottom - top - gap * (n - 1)) / n)
        y = top + max(0, (bottom - top - (lh * n + gap * (n - 1))) / 2)
        minw, maxw = 420, W - 2 * M
        for i, nd in enumerate(nodes):
            w = minw + (maxw - minw) * (i / max(1, n - 1))
            x0 = (W - w) / 2
            acc = _hex(accents[i % len(accents)])
            d.rounded_rectangle((x0, y, x0 + w, y + lh), radius=22, fill=acc)
            fl, ll, ls = _fit_lines(d, nd["label"], "bold", 38, w - 60, 1, 22)
            fd, dl, ds = _fit_lines(d, nd.get("detail", ""), "regular", 26, w - 60, 2 if lh > 120 else 1, 16)
            block = ls * 1.2 + len(dl) * ds * 1.22
            ty = y + (lh - block) / 2
            for ln in ll:
                d.text((W / 2, ty + ls * 0.6), ln, font=fl, fill="white", anchor="mm"); ty += ls * 1.2
            for ln in dl:
                d.text((W / 2, ty + ds * 0.6), ln, font=fd, fill=(255, 255, 255, 230), anchor="mm"); ty += ds * 1.22
            y += lh + gap

    _footer(d, W, H, M, footer)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    return buf.getvalue()


ILLUSTRATION_STYLES = {
    "Flat illustration": "clean modern flat vector illustration, soft gradients, bright friendly colours",
    "3D render": "colourful 3D render, soft studio lighting, clean background",
    "Isometric": "isometric illustration, vibrant colours, clean white background",
    "Photo-realistic": "high quality realistic photo, natural light, sharp focus",
}


@st.cache_data(ttl=86400, show_spinner=False, max_entries=40)
def fetch_illustration(prompt: str, style: str, seed: int, height: int = 1080) -> bytes:
    """Free AI illustration from Pollinations (no key needed). Raises on failure."""
    full = f"{prompt}. {ILLUSTRATION_STYLES[style]}. No text, no letters, no watermark."
    url = (
        "https://image.pollinations.ai/prompt/" + urllib.parse.quote(full[:600])
        + f"?width=1080&height={height}&nologo=true&seed={seed}"
    )
    r = requests.get(url, timeout=90)
    if not r.ok or not r.headers.get("content-type", "").startswith("image"):
        raise RuntimeError(f"Image service answered {r.status_code}")
    im = Image.open(io.BytesIO(r.content)).convert("RGB")
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def add_title_band(data: bytes, title: str, theme: str) -> bytes:
    """Put a colourful title band under an illustration (1080 wide)."""
    im = Image.open(io.BytesIO(data)).convert("RGB")
    im = im.resize((1080, int(im.height * 1080 / im.width)))
    band_h = 230
    out = Image.new("RGBA", (1080, im.height + band_h))
    out.paste(im, (0, 0))
    band = _background(1080, band_h, theme)
    out.paste(band, (0, im.height))
    d = ImageDraw.Draw(out)
    f, lines, size = _fit_lines(d, title, "bold", 64, 1080 - 140, 2, 32)
    y = im.height + (band_h - len(lines) * size * 1.15) / 2
    for ln in lines:
        d.text((540, y + size * 0.55), ln, font=f, fill="white", anchor="mm"); y += size * 1.15
    buf = io.BytesIO()
    out.convert("RGB").save(buf, format="JPEG", quality=92)
    return buf.getvalue()


# ---- Turning the post text into picture-ready pieces -------------------------
_PIC_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\u2190-\u21FF\u2300-\u23FF\u2460-\u27BF\u2900-\u297F\u2B00-\u2BFF"
    "\uFE0F\u200D\u20E3\u00A9\u00AE]"
)
_KEYCAP_RE = re.compile(r"^\s*(\d{1,2})\s*(?:\uFE0F?\u20E3|[.)])\s*")


def unbold(text: str) -> str:
    """Turn LinkedIn Unicode bold letters back into normal letters for drawing."""
    out = []
    for ch in text:
        o = ord(ch)
        if 0x1D5D4 <= o <= 0x1D5ED:
            out.append(chr(ord("A") + o - 0x1D5D4))
        elif 0x1D5EE <= o <= 0x1D607:
            out.append(chr(ord("a") + o - 0x1D5EE))
        elif 0x1D7EC <= o <= 0x1D7F5:
            out.append(chr(ord("0") + o - 0x1D7EC))
        else:
            out.append(ch)
    return "".join(out)


def pic_line(raw: str):
    """Classify one line of the post: (kind, clean text). kind: num/good/bad/bullet/text."""
    line = unbold(raw).replace("**", "").strip()
    kind, num = "text", None
    m = _KEYCAP_RE.match(line)
    if m:
        kind, num, line = "num", m.group(1), line[m.end():]
    elif line.startswith("❌") or line.lower().startswith("myth"):
        kind = "bad"
    elif line.startswith("✅") or line.lower().startswith("fact"):
        kind = "good"
    elif line[:1] in "-•→*" or (_PIC_EMOJI_RE.match(line) and len(line) > 2):
        kind = "bullet"
    line = _PIC_EMOJI_RE.sub("", line)
    line = re.sub(r"^[\s\-•→*]+", "", line)
    line = re.sub(r"\s+", " ", line).strip()
    return kind, num, line


_LEAD_EMOJI_RE = re.compile(
    "^\\s*((?:[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u2300-\u23FF]"
    "(?:\uFE0F|\u200D|[\U0001F3FB-\U0001F3FF])*)+)"
)
EMOJI_FONT_PATHS = [
    "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf",
    "/usr/share/fonts/noto/NotoColorEmoji.ttf",
    "/System/Library/Fonts/Apple Color Emoji.ttc",
]


@st.cache_resource(show_spinner=False)
def emoji_font():
    """Colour emoji font (Noto). Returns a font or None if not available."""
    for p in EMOJI_FONT_PATHS:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, 109)
            except Exception:
                pass
    path = os.path.join(tempfile.gettempdir(), "li_post_fonts", "NotoColorEmoji.ttf")
    if not os.path.exists(path):
        try:
            r = requests.get("https://raw.githubusercontent.com/googlefonts/noto-emoji/main/fonts/NotoColorEmoji.ttf",
                             timeout=30)
            if r.ok and len(r.content) > 100000:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as f:
                    f.write(r.content)
        except Exception:
            return None
    try:
        return ImageFont.truetype(path, 109)
    except Exception:
        return None


def draw_emoji(img, emo: str, x: float, y: float, size: int) -> int:
    """Paste a colour emoji with its top-left at (x, y). Returns the width used (0 if none)."""
    f = emoji_font() if emo else None
    if not f:
        return 0
    tmp = Image.new("RGBA", (140 * max(1, len(emo)), 150), (0, 0, 0, 0))
    try:
        ImageDraw.Draw(tmp).text((5, 5), emo, font=f, embedded_color=True)
    except Exception:
        return 0
    box = tmp.getbbox()
    if not box:
        return 0
    tmp = tmp.crop(box)
    w = max(1, int(tmp.width * size / tmp.height))
    tmp = tmp.resize((w, size), Image.LANCZOS)
    img.alpha_composite(tmp, (int(x), int(y)))
    return w


def _looks_bold(raw: str) -> bool:
    return "**" in raw or any(0x1D5D4 <= ord(c) <= 0x1D7F5 for c in raw)


_POINTER_RE = re.compile(r"(visual|image|picture|diagram|carousel|swipe)\b.*\b(below|above|attached)|"
                         r"\b(save|see|check)\b.*\b(visual|image|picture|diagram)\b", re.I)


def post_to_sections(text: str) -> dict:
    """Split the edited post into hook, intro line, sections [{heading, items}] and cta."""
    hook, paras, cta, _tags = split_post(text)
    hook_lines = [pic_line(h)[2] for h in hook.split("\n") if pic_line(h)[2]]
    sections, intro = [], ""
    for p in paras:
        lines = [ln for ln in p.split("\n") if ln.strip()]
        if not lines:
            continue
        first_kind, _, first = pic_line(lines[0])
        if len(lines) == 1 and _POINTER_RE.search(first):
            continue  # "Save the visual below" makes no sense on the visual itself
        is_heading = len(lines) > 1 and len(first) <= 48 and first_kind != "num" and (
            _looks_bold(lines[0]) or not first.endswith((".", "?", "!"))
        )
        if not sections and len(lines) == 1 and not intro and not _looks_bold(lines[0]):
            intro = first  # curiosity line after the hook
            continue
        heading = first if is_heading else ""
        items = [pic_line(ln) for ln in (lines[1:] if is_heading else lines)]
        items = [it for it in items if it[2] and not _POINTER_RE.search(it[2])]
        icon_m = _LEAD_EMOJI_RE.match(lines[0]) if is_heading else None
        if heading or items:
            sections.append({"heading": heading, "items": items, "icon": icon_m.group(1) if icon_m else ""})
    cta_clean = " ".join(pic_line(c)[2] for c in cta.split("\n") if pic_line(c)[2])
    hook_icon = _LEAD_EMOJI_RE.match(hook)
    return {"hook_icon": hook_icon.group(1) if hook_icon else "",
            "hook": " ".join(hook_lines), "hook_lines": hook_lines, "intro": intro,
            "sections": sections, "cta": cta_clean}


def _marker(d, kind: str, num, x: float, y: float, r: float, acc, ink) -> None:
    """Draw a bullet marker centred at (x, y)."""
    if kind == "num":
        d.ellipse((x - r, y - r, x + r, y + r), fill=acc)
        d.text((x, y), str(num), font=get_font("bold", int(r * 1.2)), fill="white", anchor="mm")
    elif kind == "good":
        d.ellipse((x - r, y - r, x + r, y + r), fill=(22, 163, 74))
        d.line((x - r * .45, y, x - r * .1, y + r * .4, x + r * .5, y - r * .4), fill="white", width=max(3, int(r * .3)))
    elif kind == "bad":
        d.ellipse((x - r, y - r, x + r, y + r), fill=(220, 38, 38))
        k = r * .4
        d.line((x - k, y - k, x + k, y + k), fill="white", width=max(3, int(r * .3)))
        d.line((x - k, y + k, x + k, y - k), fill="white", width=max(3, int(r * .3)))
    elif kind == "bullet":
        d.ellipse((x - r * .45, y - r * .45, x + r * .45, y + r * .45), fill=acc)
    else:
        d.rounded_rectangle((x - r * .5, y - 3, x + r * .5, y + 3), radius=3, fill=acc)


def make_poster(text: str, theme: str, footer: str) -> bytes:
    """The whole post (hook, sections, CTA) on one colourful 1080x1350 poster."""
    W, H, M = 1080, 1350, 60
    _, _, accents = CARD_THEMES[theme]
    dark = theme == "Night neon"
    panel = (17, 24, 39, 235) if dark else (255, 255, 255, 250)
    ink = (241, 245, 249) if dark else (17, 24, 39)
    data = post_to_sections(text)
    secs = [dict(sc, items=list(sc["items"])) for sc in data["sections"]][:6]

    img = _background(W, H, theme)
    d = ImageDraw.Draw(img)

    def layout(scale: float, secs):
        hs, bs = int(34 * scale), int(28 * scale)
        f_h, f_b = get_font("bold", hs), get_font("regular", bs)
        cols = 2 if len(secs) >= 4 else 1
        colw = (W - 2 * M - 24 * (cols - 1)) / cols
        blocks = []
        for sc in secs:
            hl = _wrap(d, sc["heading"], f_h, colw - 48)[:2] if sc["heading"] else []
            il = [(k, n, _wrap(d, t, f_b, colw - 48 - bs * 1.4)) for k, n, t in sc["items"]]
            h = 44 + len(hl) * hs * 1.2 + (12 if hl and il else 0) + sum(len(x[2]) * bs * 1.3 + 8 for x in il)
            blocks.append((hl, il, h))
        # pack into columns, shortest column first
        col_h, place = [0.0] * cols, []
        for b in blocks:
            c = col_h.index(min(col_h))
            place.append((c, col_h[c]))
            col_h[c] += b[2] + 20
        return dict(hs=hs, bs=bs, f_h=f_h, f_b=f_b, cols=cols, colw=colw, blocks=blocks, place=place,
                    total=max(col_h) if col_h else 0)

    # headline (hook)
    f_hook, hook_lines, hsz = None, [], 70
    for hsz in (70, 64, 58, 52, 46, 42):
        f_hook = get_font("bold", hsz)
        hook_lines = []
        for part in data["hook_lines"] or [data["hook"]]:
            hook_lines += _wrap(d, part, f_hook, W - 2 * M)
        if len(hook_lines) <= 3:
            break
    hook_lines = hook_lines[:4]
    y = 70
    for i, ln in enumerate(hook_lines):
        d.text((M, y), ln, font=f_hook, fill="white" if i < len(hook_lines) - 1 or len(hook_lines) == 1 else (255, 236, 179))
        y += int(hsz * 1.15)
    top = y + 26

    cta_h = 96 if data["cta"] else 0
    avail = H - 130 - cta_h - top
    lay = None
    while True:
        for sc in (1.0, 0.92, 0.85, 0.78, 0.72, 0.66, 0.6):
            lay = layout(sc, secs)
            if lay["total"] <= avail:
                break
        if lay["total"] <= avail:
            break
        longest = max(secs, key=lambda x: len(x["items"]), default=None)
        if longest and len(longest["items"]) > 2:
            longest["items"].pop()          # drop the last line of the longest section
        elif len(secs) > 2:
            secs.pop()                      # or the last section
        else:
            break

    for i, ((hl, il, h), (c, yoff)) in enumerate(zip(lay["blocks"], lay["place"])):
        acc = _hex(accents[i % len(accents)])
        x0 = M + c * (lay["colw"] + 24)
        y0 = top + yoff
        d.rounded_rectangle((x0, y0, x0 + lay["colw"], y0 + h), radius=24, fill=panel)
        d.rounded_rectangle((x0, y0, x0 + lay["colw"], y0 + 12), radius=6, fill=acc)
        ty = y0 + 30
        for ln in hl:
            d.text((x0 + 24, ty), ln, font=lay["f_h"], fill=acc)
            ty += lay["hs"] * 1.2
        if hl and il:
            ty += 12
        for k, n, lines in il:
            r = lay["bs"] * 0.48
            _marker(d, k, n, x0 + 24 + r, ty + lay["bs"] * 0.62, r, acc, ink)
            for ln in lines:
                d.text((x0 + 24 + lay["bs"] * 1.4, ty), ln, font=lay["f_b"], fill=ink)
                ty += lay["bs"] * 1.3
            ty += 8

    if data["cta"]:
        cy = H - 130 - cta_h + 10
        d.rounded_rectangle((M, cy, W - M, cy + cta_h - 20), radius=22, fill=(15, 23, 42), outline="white", width=3)
        f_c, cl, csz = _fit_lines(d, data["cta"], "semi", 32, W - 2 * M - 50, 2, 20)
        ty = cy + (cta_h - 20 - len(cl) * csz * 1.2) / 2
        for ln in cl:
            d.text((W / 2, ty + csz * 0.6), ln, font=f_c, fill="white", anchor="mm")
            ty += csz * 1.2
    _footer(d, W, H, M, footer)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    return buf.getvalue()


_TAKEAWAY_RE = re.compile(r"take\s*-?\s*away|bottom line|key lesson|in short|remember this|one[- ]line", re.I)


def make_tabs_poster(text: str, theme: str, footer: str, bg: bytes | None = None) -> bytes:
    """Whole post as coloured tabs (hook tab on top, one tab per section) on a picture or gradient."""
    W, H, M = 1080, 1350, 46
    c1, c2, accents = CARD_THEMES[theme]
    data = post_to_sections(text)
    secs = [dict(sc, items=list(sc["items"])) for sc in data["sections"]]
    take = next((sc for sc in secs if _TAKEAWAY_RE.search(sc["heading"] or "")), None)
    if take:
        secs.remove(take)
    secs = secs[:6]

    # ---- background: picture (cover-cropped and darkened) or gradient
    if bg:
        pic = Image.open(io.BytesIO(bg)).convert("RGB")
        sc_ = max(W / pic.width, H / pic.height)
        pic = pic.resize((int(pic.width * sc_ + 1), int(pic.height * sc_ + 1)), Image.LANCZOS)
        left, top_ = (pic.width - W) // 2, (pic.height - H) // 2
        base = pic.crop((left, top_, left + W, top_ + H)).convert("RGBA")
        shade = Image.new("RGBA", (W, H), _hex(c1) + (0,))
        grad = Image.linear_gradient("L").resize((W, H)).point(lambda v: 110 + v * 0.35)
        shade.putalpha(grad)
        base = Image.alpha_composite(base, shade)
        base = Image.alpha_composite(base, Image.new("RGBA", (W, H), (10, 10, 30, 70)))
    else:
        base = _background(W, H, theme)
    measure = ImageDraw.Draw(base)

    # ---- hook tab
    hook_icon = data["hook_icon"] or ("❓" if data["hook"].rstrip().endswith("?") else "💡")
    hook_label = "THE BIG QUESTION" if data["hook"].rstrip().endswith("?") else "READ THIS"
    f_lab = get_font("bold", 26)
    tab_h = 56
    hook_lines, hsz = [], 54
    for hsz in (56, 52, 48, 44, 40, 36):
        f_hook = get_font("bold", hsz)
        hook_lines = []
        for part in data["hook_lines"] or [data["hook"]]:
            hook_lines += _wrap(measure, part, f_hook, W - 2 * M - 60)
        if len(hook_lines) <= 3:
            break
    hook_lines = hook_lines[:4]
    hook_y = 54
    hook_panel_h = int(len(hook_lines) * hsz * 1.16 + 56)
    top = hook_y + tab_h + hook_panel_h + 30

    take_h = 0
    take_text = ""
    if take:
        take_text = " ".join(t for _, _, t in take["items"]) or take["heading"]
        f_tk, tk_lines, tksz = _fit_lines(measure, take_text, "bold", 32, W - 2 * M - 120, 2, 22)
        take_h = int(len(tk_lines) * tksz * 1.2 + 44)
    bottom = H - 104 - (take_h + 22 if take else 0)

    # ---- section layout (fit by scaling, then trimming)
    def layout(scale):
        hs, bs = int(28 * scale), int(25 * scale)
        f_b = get_font("semi", bs)
        cols = 2 if len(secs) >= 3 else 1
        colw = (W - 2 * M - 22 * (cols - 1)) / cols
        blocks = []
        for sc in secs:
            head = sc["heading"] or "Key point"
            f_hh, hl, hhs = _fit_lines(measure, head, "bold", hs, colw - 90, 1, 18)
            il = [(k, n, _wrap(measure, t, f_b, colw - 40 - bs * 1.3)) for k, n, t in sc["items"]]
            ph = 26 + sum(len(x[2]) * bs * 1.28 + 10 for x in il) + 10
            blocks.append(dict(head=hl[0] if hl else head, f_head=f_hh, hhs=hhs, il=il, ph=ph, icon=sc["icon"]))
        col_h, place = [0.0] * cols, []
        for b in blocks:
            c = col_h.index(min(col_h))
            place.append((c, col_h[c]))
            col_h[c] += 52 + b["ph"] + 22
        return dict(hs=hs, bs=bs, f_b=f_b, cols=cols, colw=colw, blocks=blocks, place=place,
                    total=max(col_h) if col_h else 0)

    avail = bottom - top
    lay = layout(1.0)
    for _ in range(30):
        for scale in (1.0, 0.93, 0.86, 0.8, 0.75):
            lay = layout(scale)
            if lay["total"] <= avail:
                break
        if lay["total"] <= avail:
            break
        longest = max(secs, key=lambda x: len(x["items"]), default=None)
        if longest and len(longest["items"]) > 2:
            longest["items"].pop()
        elif len(secs) > 2:
            secs.pop()
        else:
            break

    # ---- shapes on a see-through layer
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    lab_w = int(measure.textlength(hook_label, font=f_lab)) + 110
    d.rounded_rectangle((M, hook_y, M + lab_w, hook_y + tab_h + 20), radius=18, fill=(255, 255, 255, 255))
    hook_box = (M, hook_y + tab_h, W - M, hook_y + tab_h + hook_panel_h)
    grad_panel = Image.composite(Image.new("RGBA", (W, H), _hex(c2) + (250,)), Image.new("RGBA", (W, H), _hex(c1) + (250,)),
                                 Image.linear_gradient("L").rotate(90).resize((W, H)).transpose(Image.FLIP_LEFT_RIGHT))
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).rounded_rectangle(hook_box, radius=26, fill=255)
    ImageDraw.Draw(mask).rectangle((M, hook_box[1], M + 40, hook_box[1] + 40), fill=255)
    ov.paste(grad_panel, (0, 0), mask)
    d.rounded_rectangle(hook_box, radius=26, outline=(255, 255, 255, 200), width=3)

    tabs = []
    for i, (b, (c, yoff)) in enumerate(zip(lay["blocks"], lay["place"])):
        acc = _hex(accents[i % len(accents)])
        x0 = M + c * (lay["colw"] + 22)
        y0 = top + yoff
        tw = min(lay["colw"], int(measure.textlength(b["head"], font=b["f_head"])) + (92 if b["icon"] else 50))
        d.rounded_rectangle((x0, y0, x0 + tw, y0 + 52 + 20), radius=16, fill=acc + (255,))
        d.rounded_rectangle((x0, y0 + 52, x0 + lay["colw"], y0 + 52 + b["ph"]), radius=20, fill=(255, 255, 255, 240))
        d.rectangle((x0, y0 + 52, x0 + 20, y0 + 72), fill=(255, 255, 255, 240))
        d.rectangle((x0, y0 + 52, x0 + 6, y0 + 52 + b["ph"] - 14), fill=acc + (255,))
        tabs.append((b, x0, y0, acc))
    if take:
        ty0 = bottom + 22
        d.rounded_rectangle((M, ty0, W - M, ty0 + take_h), radius=24, fill=(253, 224, 71, 250))
    d.rectangle((0, H - 104, W, H), fill=(10, 10, 30, 120))
    img = Image.alpha_composite(base, ov)
    d = ImageDraw.Draw(img)

    # ---- text and icons
    ew = draw_emoji(img, hook_icon, M + 22, hook_y + 12, 34)
    d.text((M + 22 + (ew + 12 if ew else 0), hook_y + tab_h / 2 + 2), hook_label, font=f_lab, fill=_hex(c1), anchor="lm")
    y = hook_box[1] + 28
    f_hook = get_font("bold", hsz)
    for i, ln in enumerate(hook_lines):
        last_half = len(hook_lines) > 1 and i >= (len(hook_lines) + 1) // 2
        d.text((M + 30, y), ln, font=f_hook, fill=(254, 240, 138) if last_half else "white")
        y += hsz * 1.16

    for b, x0, y0, acc in tabs:
        ex = draw_emoji(img, b["icon"], x0 + 18, y0 + 9, 34)
        d.text((x0 + 18 + (ex + 12 if ex else 4), y0 + 27), b["head"], font=b["f_head"], fill="white", anchor="lm")
        ty = y0 + 52 + 22
        bs = lay["bs"]
        for k, n, lines in b["il"]:
            r = bs * 0.42
            _marker(d, k, n, x0 + 22 + r, ty + bs * 0.62, r, acc, (17, 24, 39))
            for ln in lines:
                d.text((x0 + 22 + bs * 1.3, ty), ln, font=lay["f_b"], fill=(17, 24, 39))
                ty += bs * 1.28
            ty += 10

    if take:
        ty0 = bottom + 22
        tw_ = draw_emoji(img, take.get("icon") or "🎯", M + 26, ty0 + (take_h - 48) / 2, 48)
        f_tk, tk_lines, tksz = _fit_lines(d, take_text, "bold", 32, W - 2 * M - 120, 2, 22)
        yy = ty0 + (take_h - len(tk_lines) * tksz * 1.2) / 2
        for ln in tk_lines:
            d.text((M + 26 + (tw_ + 20 if tw_ else 0), yy), ln, font=f_tk, fill=(30, 27, 75)); yy += tksz * 1.2

    f_foot = get_font("semi", 28)
    if footer:
        d.text((M, H - 52), footer[:40], font=f_foot, fill="white", anchor="lm")
    d.text((W - M, H - 52), "Save  •  Share  •  Follow", font=f_foot, fill="white", anchor="rm")
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    return buf.getvalue()


def make_carousel(text: str, theme: str, footer: str) -> list:
    """Swipeable slides: cover (hook), one slide per section, closing slide. Returns PNG bytes list."""
    W, H, M = 1080, 1350, 80
    _, _, accents = CARD_THEMES[theme]
    dark = theme == "Night neon"
    panel = (17, 24, 39, 235) if dark else (255, 255, 255, 250)
    ink = (241, 245, 249) if dark else (17, 24, 39)
    data = post_to_sections(text)
    secs = data["sections"][:8]
    total = len(secs) + 2
    pages = []

    def finish(img, d, page):
        f = get_font("semi", 28)
        d.line((M, H - 118, W - M, H - 118), fill=(255, 255, 255, 120), width=2)
        if footer:
            d.text((M, H - 72), footer[:40], font=f, fill="white", anchor="lm")
        d.text((W - M, H - 72), f"{page} / {total}", font=f, fill="white", anchor="rm")
        if page < total:  # swipe arrow
            _arrow(d, W - M - 190, H - 72, W - M - 120, H - 72, "white", width=6, head=18)
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG")
        pages.append(buf.getvalue())

    # cover
    img = _background(W, H, theme); d = ImageDraw.Draw(img)
    f_tag = get_font("bold", 28)
    d.rounded_rectangle((M, 110, M + 260, 166), radius=28, fill=(255, 255, 255, 240))
    d.text((M + 30, 138), "SWIPE", font=f_tag, fill=_hex(CARD_THEMES[theme][0]), anchor="lm")
    _arrow(d, M + 150, 138, M + 225, 138, _hex(CARD_THEMES[theme][0]), width=6, head=18)
    for size in (104, 94, 84, 74, 64):
        f = get_font("bold", size)
        lines = []
        for part in data["hook_lines"] or [data["hook"]]:
            lines += _wrap(d, part, f, W - 2 * M)
        if len(lines) * size * 1.15 <= 700:
            break
    y = 260 + max(0, (760 - len(lines) * size * 1.15) / 2)
    for i, ln in enumerate(lines):
        d.text((M, y), ln, font=f, fill="white" if i < len(lines) / 2 or len(lines) == 1 else (255, 236, 179))
        y += size * 1.15
    if data.get("intro"):
        f_i, il, isz = _fit_lines(d, data["intro"], "semi", 40, W - 2 * M, 2, 26)
        y += 30
        for ln in il:
            d.text((M, y), ln, font=f_i, fill="white"); y += isz * 1.25
    finish(img, d, 1)

    # one slide per section
    for i, sc in enumerate(secs):
        acc = _hex(accents[i % len(accents)])
        img = _background(W, H, theme); d = ImageDraw.Draw(img)
        d.ellipse((M, 110, M + 96, 206), fill="white")
        d.text((M + 48, 158), str(i + 1), font=get_font("bold", 52), fill=acc, anchor="mm")
        f_h, hl, hs = _fit_lines(d, sc["heading"] or f"Point {i + 1}", "bold", 72, W - 2 * M, 2, 44)
        y = 240
        for ln in hl:
            d.text((M, y), ln, font=f_h, fill="white"); y += hs * 1.12
        y += 30
        items = sc["items"][:6]
        for bs in (52, 48, 44, 40, 36, 32, 28):
            f_b = get_font("regular", bs)
            wrapped = [(k, n, _wrap(d, t, f_b, W - 2 * M - 70 - bs * 1.5)) for k, n, t in items]
            need = sum(len(w[2]) * bs * 1.32 + 26 for w in wrapped) + 60
            if need <= H - 170 - y:
                break
        if items:
            y += max(0, (H - 170 - y - need) / 3)  # sit a little above the middle of the free space
            d.rounded_rectangle((M, y, W - M, y + need), radius=30, fill=panel)
            d.rounded_rectangle((M, y, M + 14, y + need), radius=7, fill=acc)
            ty = y + 34
            for k, n, lines in wrapped:
                r = bs * 0.5
                _marker(d, k, n, M + 44 + r, ty + bs * 0.62, r, acc, ink)
                for ln in lines:
                    if ty + bs > y + need - 10:
                        break
                    d.text((M + 44 + bs * 1.5, ty), ln, font=f_b, fill=ink); ty += bs * 1.32
                ty += 26
        finish(img, d, i + 2)

    # closing slide
    img = _background(W, H, theme); d = ImageDraw.Draw(img)
    d.text((M, 200), "Found this useful?", font=get_font("bold", 76), fill="white")
    f_c, cl, cs = _fit_lines(d, data["cta"] or "Save it for later and share it with a friend.", "semi", 52, W - 2 * M, 5, 30)
    y = 340
    for ln in cl:
        d.text((M, y), ln, font=f_c, fill=(255, 236, 179)); y += cs * 1.25
    y += 60
    for j, word in enumerate(["Save", "Share", "Follow"]):
        acc = _hex(accents[j % len(accents)])
        d.rounded_rectangle((M, y, W - M, y + 110), radius=30, fill=panel)
        d.ellipse((M + 30, y + 25, M + 90, y + 85), fill=acc)
        d.text((M + 60, y + 55), str(j + 1), font=get_font("bold", 32), fill="white", anchor="mm")
        label = {"Save": "Save this post to come back to it", "Share": "Repost it to help someone learn",
                 "Follow": f"Follow {footer} for more" if footer else "Follow for more posts like this"}[word]
        f_l, ll, lsz = _fit_lines(d, label, "semi", 38, W - 2 * M - 140, 1, 24)
        d.text((M + 120, y + 55), ll[0] if ll else "", font=f_l, fill=ink, anchor="lm")
        y += 140
    finish(img, d, total)
    return pages


def pages_to_pdf(pages: list) -> bytes:
    ims = [Image.open(io.BytesIO(p)).convert("RGB") for p in pages]
    buf = io.BytesIO()
    ims[0].save(buf, format="PDF", save_all=True, append_images=ims[1:], resolution=150)
    return buf.getvalue()


def make_card(title: str, subtitle: str, points: list, theme: str, footer: str, tag: str) -> bytes:
    """Draw a colourful 1080x1350 PNG with a title and numbered takeaways."""
    W, H, M = 1080, 1350, 80
    c1, c2, accents = CARD_THEMES[theme]
    dark_theme = theme == "Night neon"

    img = _background(W, H, theme)
    d = ImageDraw.Draw(img)

    points = [p for p in points if p.strip()][:5] or ["Add your key points"]
    # pick the biggest font sizes that fit the canvas
    for t_size, p_size in ((88, 44), (82, 40), (74, 37), (66, 34), (58, 31), (52, 28)):
        f_title, f_sub = get_font("bold", t_size), get_font("regular", int(p_size * 0.95))
        f_pt, f_num = get_font("semi", p_size), get_font("bold", int(p_size * 1.05))
        t_lines = _wrap(d, title, f_title, W - 2 * M)[:3]
        s_lines = _wrap(d, subtitle, f_sub, W - 2 * M)[:2] if subtitle else []
        text_w = W - 2 * M - 150
        p_lines = [_wrap(d, p, f_pt, text_w)[:3] for p in points]
        y_head = 190 + len(t_lines) * int(t_size * 1.12) + len(s_lines) * int(p_size * 1.35) + 62
        cards_h = sum(max(2, len(pl)) * int(p_size * 1.3) + 52 for pl in p_lines) + 22 * (len(points) - 1)
        if y_head + cards_h <= H - 150:
            break

    # tag pill
    f_tag = get_font("bold", 26)
    tag = (tag or "SAVE THIS").upper()[:40]
    tw = d.textlength(tag, font=f_tag)
    d.rounded_rectangle((M, 96, M + tw + 44, 146), radius=25, fill=(255, 255, 255, 235))
    d.text((M + 22, 121), tag, font=f_tag, fill=_hex(c1), anchor="lm")

    y = 190
    for ln in t_lines:
        d.text((M, y), ln, font=f_title, fill="white")
        y += int(t_size * 1.12)
    y += 22
    for ln in s_lines:
        d.text((M, y), ln, font=f_sub, fill=(255, 255, 255, 225))
        y += int(p_size * 1.35)
    y += 40

    # takeaway cards
    card_fill = (17, 24, 39, 215) if dark_theme else (255, 255, 255, 245)
    text_fill = (241, 245, 249) if dark_theme else (17, 24, 39)
    for i, pl in enumerate(p_lines):
        lh = int(p_size * 1.3)
        h = max(2, len(pl)) * lh + 52
        d.rounded_rectangle((M, y, W - M, y + h), radius=28, fill=card_fill)
        acc = _hex(accents[i % len(accents)])
        d.rounded_rectangle((M, y, M + 14, y + h), radius=7, fill=acc)
        cx, cy = M + 78, y + h // 2
        d.ellipse((cx - 38, cy - 38, cx + 38, cy + 38), fill=acc)
        d.text((cx, cy), str(i + 1), font=f_num, fill="white", anchor="mm")
        ty = y + (h - len(pl) * lh) // 2
        for ln in pl:
            d.text((M + 140, ty + lh // 2), ln, font=f_pt, fill=text_fill, anchor="lm")
            ty += lh
        y += h + 22

    # footer
    f_foot = get_font("semi", 28)
    d.line((M, H - 118, W - M, H - 118), fill=(255, 255, 255, 120), width=2)
    if footer:
        d.text((M, H - 72), footer[:40], font=f_foot, fill="white", anchor="lm")
    d.text((W - M, H - 72), "Save  •  Share  •  Follow", font=f_foot, fill=(255, 255, 255, 230), anchor="rm")

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    return buf.getvalue()


def prepare_upload(data: bytes) -> bytes:
    """Re-encode an uploaded photo as a JPEG LinkedIn accepts (max 4000 px side)."""
    im = Image.open(io.BytesIO(data))
    im = im.convert("RGB")
    im.thumbnail((4000, 4000))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


# --------------------------------------------------------------------------- #
# LinkedIn OAuth 2.0 + posting
# --------------------------------------------------------------------------- #
def make_state() -> str:
    """Signed, timestamped OAuth state (works even though the redirect starts a new session)."""
    msg = f"{secrets.token_urlsafe(16)}.{int(time.time())}"
    sig = hmac.new(APP_SECRET.encode(), msg.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{msg}.{sig}"


def verify_state(state: str, max_age: int = 900) -> bool:
    try:
        nonce, ts, sig = state.split(".")
        expected = hmac.new(
            APP_SECRET.encode(), f"{nonce}.{ts}".encode(), hashlib.sha256
        ).hexdigest()[:32]
        return hmac.compare_digest(sig, expected) and (time.time() - int(ts)) < max_age
    except Exception:
        return False


def linkedin_auth_url() -> str:
    params = {
        "response_type": "code",
        "client_id": LI_CLIENT_ID,
        "redirect_uri": LI_REDIRECT_URI,
        "state": make_state(),
        "scope": SCOPES,
    }
    return f"{AUTH_URL}?{urllib.parse.urlencode(params)}"


def exchange_code(code: str) -> dict:
    r = requests.post(
        TOKEN_URL,
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": LI_REDIRECT_URI,
            "client_id": LI_CLIENT_ID,
            "client_secret": LI_CLIENT_SECRET,
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=20,
    )
    r.raise_for_status()
    return r.json()


def fetch_profile(token: str) -> dict:
    r = requests.get(USERINFO_URL, headers={"Authorization": f"Bearer {token}"}, timeout=20)
    r.raise_for_status()
    return r.json()  # contains sub, name, email, picture


def default_api_version() -> str:
    """LinkedIn versioned APIs use YYYYMM; use two months back so it is always live."""
    today = dt.date.today()
    total = today.year * 12 + (today.month - 1) - 2
    return f"{total // 12}{total % 12 + 1:02d}"


_LITTLE_TEXT_RESERVED = set("\\|{}@[]()<>#*_~")


def to_little_text(text: str) -> str:
    """Escape text for the Posts API 'commentary' field (Little Text Format).

    Unescaped reserved characters can silently cut a post short. Hashtags become
    the hashtag template so they stay clickable.
    """

    def esc(s: str) -> str:
        return "".join("\\" + c if c in _LITTLE_TEXT_RESERVED else c for c in s)

    out = []
    for piece in re.split(r"(#\w+)", text):
        if piece.startswith("#") and len(piece) > 1:
            out.append("{hashtag|\\#|" + esc(piece[1:]) + "}")
        else:
            out.append(esc(piece))
    return "".join(out)


def _upload_image_rest(token: str, author: str, data: bytes, version: str) -> str:
    """Images API: initialize an upload, PUT the bytes, return urn:li:image:..."""
    r = requests.post(
        IMAGES_URL,
        json={"initializeUploadRequest": {"owner": author}},
        headers={
            "Authorization": f"Bearer {token}",
            "LinkedIn-Version": version,
            "X-Restli-Protocol-Version": "2.0.0",
            "Content-Type": "application/json",
        },
        timeout=30,
    )
    if r.status_code not in (200, 201):
        raise RuntimeError(f"image init {r.status_code} {r.text[:200]}")
    value = r.json().get("value", {})
    up = requests.put(
        value["uploadUrl"], data=data,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/octet-stream"},
        timeout=90,
    )
    if up.status_code not in (200, 201):
        raise RuntimeError(f"image upload {up.status_code} {up.text[:200]}")
    return value["image"]


def _upload_image_ugc(token: str, author: str, data: bytes) -> str:
    """Older Assets API: register an upload, send the bytes, return urn:li:digitalmediaAsset:..."""
    r = requests.post(
        ASSETS_URL,
        json={
            "registerUploadRequest": {
                "recipes": ["urn:li:digitalmediaRecipe:feedshare-image"],
                "owner": author,
                "serviceRelationships": [
                    {"relationshipType": "OWNER", "identifier": "urn:li:userGeneratedContent"}
                ],
            }
        },
        headers={"Authorization": f"Bearer {token}", "X-Restli-Protocol-Version": "2.0.0"},
        timeout=30,
    )
    if r.status_code not in (200, 201):
        raise RuntimeError(f"asset register {r.status_code} {r.text[:200]}")
    value = r.json()["value"]
    url = value["uploadMechanism"]["com.linkedin.digitalmedia.uploading.MediaUploadHttpRequest"]["uploadUrl"]
    up = requests.put(url, data=data, headers={"Authorization": f"Bearer {token}"}, timeout=90)
    if up.status_code not in (200, 201):
        raise RuntimeError(f"asset upload {up.status_code} {up.text[:200]}")
    return value["asset"]


def _upload_document_rest(token: str, author: str, data: bytes, version: str) -> str:
    """Documents API (PDF carousels): initialize, PUT the bytes, return urn:li:document:..."""
    r = requests.post(
        DOCUMENTS_URL,
        json={"initializeUploadRequest": {"owner": author}},
        headers={
            "Authorization": f"Bearer {token}",
            "LinkedIn-Version": version,
            "X-Restli-Protocol-Version": "2.0.0",
            "Content-Type": "application/json",
        },
        timeout=30,
    )
    if r.status_code not in (200, 201):
        raise RuntimeError(f"document init {r.status_code} {r.text[:200]}")
    value = r.json().get("value", {})
    up = requests.put(
        value["uploadUrl"], data=data,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/octet-stream"},
        timeout=120,
    )
    if up.status_code not in (200, 201):
        raise RuntimeError(f"document upload {up.status_code} {up.text[:200]}")
    return value["document"]


def post_document_to_linkedin(token: str, person_id: str, text: str, visibility: str,
                              pdf: bytes, title: str) -> str:
    """Publish a carousel post (a PDF document) with the Posts API."""
    author = f"urn:li:person:{person_id}"
    version = cfg("LINKEDIN_API_VERSION") or default_api_version()
    try:
        urn = _upload_document_rest(token, author, pdf, version)
    except Exception as e:
        raise RuntimeError(
            "LinkedIn didn't accept the carousel upload from this app "
            f"({e}). Download the PDF and add it on LinkedIn yourself: Start a post › "
            "the '+' or 'Add a document' button."
        )
    payload = {
        "author": author,
        "commentary": to_little_text(text),
        "visibility": visibility,
        "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [],
                         "thirdPartyDistributionChannels": []},
        "content": {"media": {"title": (title or "Carousel")[:200], "id": urn}},
        "lifecycleState": "PUBLISHED",
        "isReshareDisabledByAuthor": False,
    }
    headers = {"Authorization": f"Bearer {token}", "X-Restli-Protocol-Version": "2.0.0",
               "Content-Type": "application/json", "LinkedIn-Version": version}
    r = None
    for attempt in range(4):  # a new document can need a few seconds to process
        r = requests.post(POSTS_URL, json=payload, headers=headers, timeout=30)
        if r.status_code == 201:
            return r.headers.get("x-restli-id", "")
        if r.status_code in (400, 422) and attempt < 3:
            time.sleep(3)
            continue
        break
    if r.status_code == 401:
        raise RuntimeError("Your LinkedIn sign-in has expired. Disconnect and sign in again.")
    raise RuntimeError(
        f"LinkedIn refused the carousel post ({r.status_code} {r.text[:200]}). "
        "Download the PDF and add it on LinkedIn yourself."
    )


def post_to_linkedin(token: str, person_id: str, text: str, visibility: str,
                     image: bytes | None = None, image_title: str = "") -> str:
    """Publish a post (optionally with one image).

    Tries the versioned Posts API first, then the older UGC Posts API.
    """
    author = f"urn:li:person:{person_id}"
    version = cfg("LINKEDIN_API_VERSION") or default_api_version()
    base_headers = {
        "Authorization": f"Bearer {token}",
        "X-Restli-Protocol-Version": "2.0.0",
        "Content-Type": "application/json",
    }
    errors = []

    # ---- 1) Posts API --------------------------------------------------------
    payload = {
        "author": author,
        "commentary": to_little_text(text),
        "visibility": visibility,
        "distribution": {
            "feedDistribution": "MAIN_FEED",
            "targetEntities": [],
            "thirdPartyDistributionChannels": [],
        },
        "lifecycleState": "PUBLISHED",
        "isReshareDisabledByAuthor": False,
    }
    rest_ok = True
    if image:
        try:
            urn = _upload_image_rest(token, author, image, version)
            payload["content"] = {"media": {"title": (image_title or "Image")[:200], "id": urn}}
        except Exception as e:
            rest_ok = False
            errors.append(f"Posts API image: {e}")
    if rest_ok:
        headers = {**base_headers, "LinkedIn-Version": version}
        r = None
        for attempt in range(3):  # a fresh image can need a moment to process
            r = requests.post(POSTS_URL, json=payload, headers=headers, timeout=30)
            if r.status_code == 201:
                return r.headers.get("x-restli-id", "")
            if image and r.status_code in (400, 422) and "process" in r.text.lower() and attempt < 2:
                time.sleep(2)
                continue
            break
        if r.status_code == 401:
            raise RuntimeError("Your LinkedIn sign-in has expired. Disconnect and sign in again.")
        if r.status_code == 403:
            raise RuntimeError(
                "LinkedIn refused the post (403). In your LinkedIn app, make sure the "
                "'Share on LinkedIn' product is added, then disconnect and sign in again."
            )
        errors.append(f"Posts API: {r.status_code} {r.text[:300]}")

    # ---- 2) UGC Posts API ----------------------------------------------------
    share = {"shareCommentary": {"text": text}, "shareMediaCategory": "NONE"}
    if image:
        try:
            asset = _upload_image_ugc(token, author, image)
            share["shareMediaCategory"] = "IMAGE"
            share["media"] = [{
                "status": "READY",
                "media": asset,
                "title": {"text": (image_title or "Image")[:200]},
            }]
        except Exception as e:
            errors.append(f"UGC image: {e}")
            raise RuntimeError("Could not upload the image to LinkedIn. " + " | ".join(errors))
    ugc_payload = {
        "author": author,
        "lifecycleState": "PUBLISHED",
        "specificContent": {"com.linkedin.ugc.ShareContent": share},
        "visibility": {"com.linkedin.ugc.MemberNetworkVisibility": visibility},
    }
    r2 = requests.post(UGC_URL, json=ugc_payload, headers=base_headers, timeout=30)
    if r2.status_code == 201:
        rid = r2.headers.get("x-restli-id", "")
        if not rid:
            try:
                rid = r2.json().get("id", "")
            except ValueError:
                rid = ""
        return rid
    errors.append(f"UGC API: {r2.status_code} {r2.text[:300]}")
    raise RuntimeError("Posting failed. " + " | ".join(errors))


def handle_oauth_callback() -> None:
    qp = st.query_params
    if "error" in qp:
        st.error(
            "LinkedIn sign-in was cancelled or failed: "
            f"{qp.get('error_description') or qp.get('error')}"
        )
        st.query_params.clear()
        return
    if "code" not in qp:
        return
    code, state = qp.get("code", ""), qp.get("state", "")
    st.query_params.clear()  # codes are single-use; never exchange twice
    if not verify_state(state):
        st.error("Sign-in check failed or expired. Click 'Sign in with LinkedIn' again.")
        return
    try:
        tok = exchange_code(code)
        profile = fetch_profile(tok["access_token"])
        st.session_state.li = {
            "token": tok["access_token"],
            "expires_at": time.time() + int(tok.get("expires_in", 0) or 0),
            "profile": profile,
        }
        st.toast(f"Connected as {profile.get('name', 'LinkedIn member')}", icon="✅")
    except requests.HTTPError as e:
        st.error(
            f"LinkedIn sign-in failed ({e.response.status_code}). Check that the redirect URL "
            f"in your LinkedIn app is exactly {LI_REDIRECT_URI}. Details: {e.response.text[:300]}"
        )
    except Exception as e:
        st.error(f"LinkedIn sign-in failed: {e}")


def linkedin_session():
    li = st.session_state.get("li")
    if li and li.get("expires_at") and time.time() > li["expires_at"]:
        st.session_state.pop("li", None)
        return None
    return li


# --------------------------------------------------------------------------- #
# Button callbacks (run before the page redraws, so they may change the editor)
# --------------------------------------------------------------------------- #
def cb_apply_bold() -> None:
    st.session_state.editor = apply_bold(st.session_state.get("editor", ""), True)


def cb_fit_to_limit() -> None:
    hook, body, cta, tags = split_post(st.session_state.get("editor", ""))
    st.session_state.editor, _ = fit_to_limit(hook, body, cta, tags, bold=False)


def cb_update_hashtags() -> None:
    text = st.session_state.get("editor", "").rstrip()
    paras = [p for p in re.split(r"\n\s*\n", text) if p.strip()]
    if paras and paras[-1].lstrip().startswith("#"):
        paras.pop()
    picked = list(st.session_state.get("tag_pick", []))
    extra = st.session_state.get("tag_extra", "")
    picked += [t for t in normalize_hashtags(extra, min_n=0, max_n=10) if t not in picked]
    if picked:
        paras.append(" ".join(f"#{t}" for t in picked))
    st.session_state.editor = "\n\n".join(paras)


def cb_use_hook() -> None:
    opts = st.session_state.get("hook_options", [])
    i = st.session_state.get("hook_pick", 0) or 0
    if not opts or i >= len(opts):
        return
    hook = opts[i].replace("**", "")
    if st.session_state.get("bold_hook"):
        first, _, rest = hook.partition("\n")
        hook = apply_bold(f"**{first}**") + (f"\n{rest}" if rest else "")
    text = st.session_state.get("editor", "")
    paras = re.split(r"\n\s*\n", text, maxsplit=1)
    st.session_state.editor = hook + ("\n\n" + paras[1] if len(paras) > 1 else "")


def cb_disconnect() -> None:
    st.session_state.pop("li", None)


# --------------------------------------------------------------------------- #
# Look & feel
# --------------------------------------------------------------------------- #
THEME_CSS = """
<style>
.stApp {background: linear-gradient(160deg,#F5F3FF 0%,#EFF6FF 45%,#FDF2F8 100%);}
.block-container {padding-top: 2rem; max-width: 860px;}
section[data-testid="stSidebar"] > div {background: linear-gradient(180deg,#1E1B4B 0%,#312E81 55%,#0A66C2 100%);}
section[data-testid="stSidebar"] * {color: #EEF2FF;}
section[data-testid="stSidebar"] input, section[data-testid="stSidebar"] [data-baseweb="select"] * {color: #111827 !important;}
section[data-testid="stSidebar"] [data-testid="stAlert"] * {color: #0F172A !important;}
section[data-testid="stSidebar"] [data-testid="stAlert"] {background: rgba(255,255,255,.92); border-radius: 12px;}
.hero {background: linear-gradient(120deg,#0A66C2 0%,#7C3AED 55%,#DB2777 100%); color:#fff;
       border-radius: 24px; padding: 28px 30px 24px; box-shadow: 0 18px 40px rgba(76,29,149,.25); margin-bottom: 18px;}
.hero h1 {color:#fff; font-size: 2.2rem; margin: 0 0 6px; padding: 0;}
.hero p {color:#EDE9FE; margin: 0 0 14px; font-size: 1.02rem;}
.pill {display:inline-block; background: rgba(255,255,255,.18); border: 1px solid rgba(255,255,255,.35);
       border-radius: 999px; padding: 4px 12px; margin: 0 6px 6px 0; font-size: .85rem; color:#fff;}
.sec {display:flex; align-items:center; gap:10px; margin: 26px 0 10px; padding: 10px 16px; border-radius: 14px;
      color:#fff; font-weight:700; font-size: 1.15rem; box-shadow: 0 8px 20px rgba(0,0,0,.08);}
.sec small {font-weight:500; opacity:.9; font-size:.85rem;}
[data-testid="stForm"] {background:#fff; border-radius:20px; border: 1px solid #E9D5FF; box-shadow: 0 10px 30px rgba(124,58,237,.10);}
.stButton > button[kind="primary"], [data-testid="stFormSubmitButton"] > button {
    background: linear-gradient(90deg,#7C3AED,#DB2777); color:#fff; border:0; border-radius:12px; font-weight:700;}
.stButton > button[kind="primary"]:hover, [data-testid="stFormSubmitButton"] > button:hover {filter: brightness(1.08); color:#fff;}
[data-baseweb="tag"] {background: linear-gradient(90deg,#7C3AED,#0A66C2) !important; border-radius: 999px !important;}
.feed {background:#fff; border:1px solid #E5E7EB; border-radius:14px; padding:14px 16px; white-space:pre-wrap;
       font-family: -apple-system, Segoe UI, Roboto, sans-serif; color:#111827;}
.feed .who {font-weight:700; color:#111827; margin-bottom:6px; white-space:normal;}
</style>
"""

SEC_COLORS = {
    "violet": "linear-gradient(90deg,#7C3AED,#A855F7)",
    "pink": "linear-gradient(90deg,#DB2777,#F472B6)",
    "blue": "linear-gradient(90deg,#0A66C2,#38BDF8)",
    "green": "linear-gradient(90deg,#059669,#34D399)",
    "orange": "linear-gradient(90deg,#EA580C,#F59E0B)",
}


def section(title: str, color: str, note: str = "") -> None:
    st.markdown(
        f'<div class="sec" style="background:{SEC_COLORS[color]};">{title}'
        f'{f" <small>· {note}</small>" if note else ""}</div>',
        unsafe_allow_html=True,
    )


# --------------------------------------------------------------------------- #
# UI
# --------------------------------------------------------------------------- #
st.markdown(THEME_CSS, unsafe_allow_html=True)
handle_oauth_callback()

for _k, _v in {"editor": "", "trimmed": False, "last_post_url": "", "tags_all": [],
               "card": None, "card_png": None}.items():
    if _k not in st.session_state:
        st.session_state[_k] = _v

# ---- Sidebar ----------------------------------------------------------------
with st.sidebar:
    st.header("⚙️ Settings")
    groq_key = cfg("GROQ_API_KEY")
    if not groq_key:
        groq_key = st.text_input(
            "Groq API key", type="password", help="Free key at console.groq.com/keys"
        ).strip()
    else:
        st.caption("Groq API key loaded from settings ✅")
    models = list_groq_models(groq_key) if groq_key else FALLBACK_MODELS
    model = st.selectbox("Groq model", models, index=0)
    temperature = st.slider("Creativity", 0.0, 1.2, 0.7, 0.1)

    st.divider()
    st.header("🔗 LinkedIn")
    li = linkedin_session()
    if not (LI_CLIENT_ID and LI_CLIENT_SECRET):
        st.info(
            "Add LINKEDIN_CLIENT_ID and LINKEDIN_CLIENT_SECRET to enable one-click posting. "
            "You can still generate and copy posts without them."
        )
    elif li:
        p = li.get("profile", {})
        if p.get("picture"):
            st.image(p["picture"], width=56)
        st.success(f"Connected as {p.get('name', 'LinkedIn member')}")
        if p.get("email"):
            st.caption(p["email"])
        if li.get("expires_at"):
            days = max(0, int((li["expires_at"] - time.time()) // 86400))
            st.caption(f"Sign-in valid for about {days} days (this browser session only).")
        st.button("Disconnect", on_click=cb_disconnect)
    else:
        auth_url = linkedin_auth_url()
        # target="_top": LinkedIn refuses to load inside a frame, and Streamlit Cloud
        # shows apps inside a frame, so the sign-in must take over the whole tab.
        st.markdown(
            f'<a href="{auth_url}" target="_top" style="display:block;'
            "text-align:center;background:#0A66C2;color:#fff;padding:0.55rem;"
            'border-radius:8px;text-decoration:none;font-weight:600;">Sign in with LinkedIn</a>',
            unsafe_allow_html=True,
        )
        st.caption("Sign in before generating: the sign-in reloads the page.")
        st.link_button("Button not working? Sign in in a new tab", auth_url)

# ---- Hero -------------------------------------------------------------------
st.markdown(
    '<div class="hero"><h1>✍️ LinkedIn Post Generator</h1>'
    "<p>Scroll-stopping hooks, real learning content, colourful formatting and pictures that explain, "
    "ready to post.</p>"
    '<span class="pill">🪝 Strong hooks</span><span class="pill">🎓 Teaches real knowledge</span>'
    '<span class="pill">🌈 Colourful style</span><span class="pill">📰 Posters</span><span class="pill">📚 Carousels</span><span class="pill">🧩 Diagrams</span><span class="pill">🖼️ AI pictures</span>'
    '<span class="pill">#️⃣ Hashtag picker</span></div>',
    unsafe_allow_html=True,
)

# ---- Brief form -------------------------------------------------------------
section("1 · Your post idea", "violet", "pick a template and describe the topic")
with st.form("brief"):
    topic = st.text_area(
        "What should the post be about?",
        placeholder="e.g. How neural networks learn  ·  Why students drop out of university  ·  5 Excel tricks",
        height=100,
    )
    c0a, c0b = st.columns(2)
    template = c0a.selectbox("Template", list(TEMPLATES), index=0)
    style = c0b.selectbox("Style", list(STYLES), index=0)
    with st.expander("⚙️ More options (optional)"):
        mode = st.radio(
            "Content",
            ["⚡ Informative, auto-checked (recommended)", "📚 Review facts first", "🤖 AI only (no checking)"],
            key="content_mode",
            help="Auto-checked: Wikipedia and news are searched quietly so names, numbers and events are "
                 "accurate, and the AI explains around them. Review facts first: you approve every fact.",
        )
        facts = st.text_area(
            "Your facts, numbers or details",
            placeholder="Anything the post must include exactly: results, names, dates, links…",
            height=70,
        )
        r1, r2 = st.columns([1, 2])
        country = r1.selectbox("Country (for news and statistics)", list(COUNTRIES), index=0)
        tavily_key = cfg("TAVILY_API_KEY")
        src_opts = [k for k in SOURCE_OPTIONS if SOURCE_OPTIONS[k] != "web" or tavily_key]
        src_default = [k for k in src_opts if SOURCE_OPTIONS[k] in ("wiki", "news")]
        src_pick = r2.multiselect("Sources to check", src_opts, default=src_default,
                                  help="Wikipedia + News by default. Add 'World Bank statistics' when numbers fit "
                                       "the topic, or 'Research papers' for academic findings.")
        oc1, oc2 = st.columns(2)
        compare_world = oc1.checkbox("Compare with world average (statistics only)", value=False)
        add_sources = oc2.checkbox("Add a 📚 Sources line to the post", value=False)
        c1, c2 = st.columns(2)
        audience = c1.text_input("Target audience", placeholder="e.g. CS students, junior developers")
        keywords = c2.text_input("Search / SEO keywords", placeholder="machine learning, AI basics")
        c3, c4 = st.columns(2)
        tone = c3.selectbox(
            "Tone",
            ["Educational", "Professional", "Conversational", "Bold / contrarian", "Storytelling", "Inspirational"],
        )
        goal = c4.selectbox(
            "Goal",
            ["Saves & shares (learning)", "Engagement (comments)", "Thought leadership", "Followers",
             "Lead generation", "Drive traffic to a link", "Hiring / recruiting"],
        )
        c5, c6 = st.columns(2)
        cta_style = c5.selectbox(
            "CTA style",
            ["Save / repost this", "Question to spark comments", "Follow for more",
             "DM me / book a call", "Visit link in comments"],
        )
        length = c6.selectbox("Length", list(LENGTH_TARGETS), index=2)
        cx1, cx2, cx3 = st.columns(3)
        polish = cx1.checkbox("Editor pass (sharper hook + logic)", value=True,
                              help="A second AI read that rewrites weak hooks, vague points and broken logic.")
        bold_hook = cx2.checkbox("Bold first line of hook", value=True)
        bold = cx3.checkbox(
            "Bold headings (Unicode bold)",
            value=True,
            help="LinkedIn has no markdown; bold uses Unicode characters. Screen readers may read them poorly.",
        )
    submitted = st.form_submit_button("🚀 Generate post", type="primary", **WIDE)

def apply_result(res: dict, bold_hook: bool, bold: bool) -> None:
    """Put a generated post (AI or facts-only) into the editor and picture fields."""
    st.session_state.editor = res["text"]  # widgets are created below, so this is safe
    st.session_state.trimmed = res["trimmed"]
    st.session_state.claim_warn = res.get("warnings", [])
    st.session_state.hook_options = res.get("hooks", [])
    st.session_state.bold_hook = bold_hook and bold
    st.session_state.tags_all = res["tags_all"]
    st.session_state.tag_pick = res["tags"]
    st.session_state.card = res["card"]
    st.session_state.card_title = res["card"]["title"]
    st.session_state.card_sub = res["card"]["subtitle"]
    st.session_state.card_points = "\n".join(res["card"]["points"])
    st.session_state.card_tag = "SAVE THIS"
    dg = res["diagram"]
    st.session_state.diag_kind = dg["kind"]
    st.session_state.diag_title = dg["title"]
    st.session_state.diag_nodes = "\n".join(
        f"{nd['label']} | {nd['detail']}" if nd["detail"] else nd["label"] for nd in dg["nodes"])
    st.session_state.diag_left = dg["left"]
    st.session_state.diag_right = dg["right"]
    st.session_state.diag_rows = "\n".join(f"{r['label']} | {r['left']} | {r['right']}" for r in dg["rows"])
    st.session_state.ill_prompt = res["image_prompt"]
    st.session_state.ill_seed = 1
    st.session_state.last_post_url = ""


if submitted:
    brief = dict(
        topic=topic.strip(), facts=facts.strip(), audience=audience.strip(),
        keywords=keywords.strip(), tone=tone, goal=goal, cta_style=cta_style,
        target_chars=LENGTH_TARGETS[length], bold=bold, template=template, style=style,
        polish=polish, bold_hook=bold_hook, add_sources=add_sources,
    )
    if not topic.strip():
        st.warning("Describe the topic first.")
    elif mode.startswith("⚡"):
        if not groq_key:
            st.error("Add your Groq API key in the sidebar (or set GROQ_API_KEY).")
        else:
            found = {"facts": [], "errors": [], "query": "", "country": country}
            if src_pick:
                with st.spinner("Checking Wikipedia and the news for accurate facts…"):
                    try:
                        found = research(topic.strip(), keywords.strip(), country,
                                         tuple(SOURCE_OPTIONS[k] for k in src_pick), tavily_key,
                                         _api_key=groq_key, model=model, compare=compare_world)
                    except Exception:
                        pass
            used = [f for f in found["facts"] if f.get("score", 10) >= 6]
            with st.spinner(f"Writing an informative post with {model}…"):
                try:
                    res = generate_post(groq_key, model, temperature,
                                        dict(brief, source_facts=used, grounded=True))
                    apply_result(res, bold_hook, bold)
                    st.session_state.research = None
                    st.session_state.auto_facts = used
                except Exception as e:
                    st.error(friendly_groq_error(e))
    elif mode.startswith("📚"):
        with st.spinner("Searching World Bank, Wikipedia, research papers and news…"):
            found = research(topic.strip(), keywords.strip(), country,
                             tuple(SOURCE_OPTIONS[k] for k in src_pick), tavily_key,
                             _api_key=groq_key or "", model=model, compare=compare_world)
        st.session_state.research = found
        st.session_state.research_brief = brief
        for f in found["facts"]:
            st.session_state[f"fact_{f['id']}"] = f.get("score", 10) >= 7
        st.session_state.editor = ""
    elif not groq_key:
        st.error("Add your Groq API key in the sidebar (or set GROQ_API_KEY).")
    else:
        st.session_state.research = None
        st.session_state.auto_facts = []
        with st.spinner(f"Writing with {model}…"):
            try:
                apply_result(generate_post(groq_key, model, temperature, brief), bold_hook, bold)
            except Exception as e:
                st.error(friendly_groq_error(e))

# ---- Facts found ----------------------------------------------------------
found = st.session_state.get("research")
if found:
    section("📚 Facts found", "blue", f"statistics for {found['country']}")
    st.caption("Searched " + found["query"] + (f" · {found['dropped']} off-topic results removed" if found.get("dropped") else ""))
    if not found.get("planned"):
        st.caption("Tip: with a Groq key the searches are planned and checked by AI, which makes them much more relevant.")
    if found["errors"]:
        st.caption("Some sources didn't answer: " + "; ".join(found["errors"]))
    if not found["facts"]:
        st.warning("No facts were found. Try shorter or different keywords, another country, "
                   "or switch to 'AI only'.")
    else:
        st.caption("Untick anything you don't want. The post will use only the ticked facts, "
                   "and every number is checked against them.")
        for f in found["facts"]:
            icon, label = FACT_BADGE[f["kind"]]
            fc1, fc2 = st.columns([0.06, 0.94])
            fc1.checkbox(" ", key=f"fact_{f['id']}", label_visibility="collapsed")
            link = f" · [open source]({f['url']})" if f.get("url") else ""
            sc_ = f.get("score")
            badge = (f" · <span style='color:{'#059669' if sc_ >= 7 else '#D97706'}'>relevance {sc_:.0f}/10</span>"
                     if sc_ is not None else "")
            fc2.markdown(f"**{icon} {label}** · {f['text']}  \n<small>— {f['source']}{link}{badge}</small>",
                         unsafe_allow_html=True)
        chosen = [f for f in found["facts"] if st.session_state.get(f"fact_{f['id']}")]
        rb = st.session_state.get("research_brief", {})
        w1, w2 = st.columns(2)
        do_ai = w1.button("✍️ AI arranges these facts", type="primary", disabled=not chosen, **WIDE,
                          help="The AI only orders and rewords the ticked facts. It may not add any.")
        do_plain = w2.button("📋 Facts-only post (no AI)", disabled=not chosen, **WIDE,
                             help="Built directly from the facts, with no AI writing at all.")
        if do_plain:
            apply_result(facts_only_post(rb["topic"], chosen, rb["bold"], rb["bold_hook"]),
                         rb["bold_hook"], rb["bold"])
        if do_ai:
            if not groq_key:
                st.error("Add your Groq API key in the sidebar, or use 'Facts-only post'.")
            else:
                with st.spinner(f"Arranging the facts with {model}…"):
                    try:
                        res = generate_post(groq_key, model, temperature, dict(rb, source_facts=chosen))
                        apply_result(res, rb["bold_hook"], rb["bold"])
                    except Exception as e:
                        st.error(friendly_groq_error(e))
        links = [f"{f['short']}: {f['url']}" for f in chosen if f.get("url")]
        if links:
            with st.expander("🔗 Source links (paste them as the first comment)"):
                st.code("Sources:\n" + "\n".join(dict.fromkeys(links)), language=None)
                st.caption("LinkedIn shows posts with links to fewer people, so creators usually put "
                           "links in the first comment.")

# ---- Editor, hashtags, preview ---------------------------------------------
if st.session_state.editor:
    section("2 · Review & edit", "pink", "change anything you like")
    if st.session_state.get("claim_warn"):
        st.warning(
            "⚠️ Check these before posting. They look like numbers or sources that you didn't give, "
            "so the AI may have made them up: " + ", ".join(st.session_state.claim_warn)
        )
    if st.session_state.trimmed:
        st.info("The draft ran long, so it was trimmed at a natural break. The hook, CTA and hashtags were kept.")

    if st.session_state.get("auto_facts"):
        with st.expander(f"✅ Checked against {len(st.session_state.auto_facts)} facts from trusted sources"):
            for f in st.session_state.auto_facts:
                icon, label = FACT_BADGE[f["kind"]]
                link = f" · [open]({f['url']})" if f.get("url") else ""
                st.markdown(f"{icon} {f['text']}  \n<small>— {f['source']}{link}</small>", unsafe_allow_html=True)
    st.text_area("Post", key="editor", height=420, label_visibility="collapsed")
    edited = st.session_state.editor
    st.caption("Tip: wrap words in **double asterisks** and click 'Apply bold' to make them bold.")

    n = li_len(edited)
    st.progress(min(n / LINKEDIN_CHAR_LIMIT, 1.0))
    over = n > LINKEDIN_CHAR_LIMIT
    if over:
        st.error(f"{n:,} / {LINKEDIN_CHAR_LIMIT:,} characters — {n - LINKEDIN_CHAR_LIMIT:,} over the limit. Shorten it or click 'Fit to limit'.")
    else:
        st.caption(f"{n:,} / {LINKEDIN_CHAR_LIMIT:,} characters")

    b1, b2, b3 = st.columns(3)
    b1.button("Apply bold", on_click=cb_apply_bold, **WIDE)
    b2.button("Fit to limit", on_click=cb_fit_to_limit, disabled=not over, **WIDE)
    b3.download_button("Download .txt", edited.encode("utf-8"), "linkedin_post.txt", "text/plain",
                       **WIDE)

    # hook options
    if len(st.session_state.get("hook_options", [])) > 1:
        section("🪝 Pick your hook", "violet", "the first 2 lines decide if people click 'see more'")
        opts = st.session_state.hook_options
        st.radio("Hook options", list(range(len(opts))), key="hook_pick",
                 format_func=lambda i: opts[i].replace("\n", "  ⏎  "), label_visibility="collapsed")
        st.button("Use this hook", on_click=cb_use_hook, type="primary")

    # hashtags
    section("#️⃣ Hashtags", "blue", "pick 3–5 for best reach")
    options = list(dict.fromkeys(st.session_state.tags_all + list(st.session_state.get("tag_pick", []))))
    st.multiselect("Suggested hashtags", options, key="tag_pick")
    st.text_input("Add your own (comma or space separated)", key="tag_extra", placeholder="e.g. NUML, StudentLife")
    st.button("Update hashtags in post", on_click=cb_update_hashtags)
    if len(st.session_state.get("tag_pick", [])) > 5:
        st.caption("More than 5 hashtags can look spammy; 3–5 usually works best.")

    with st.expander("👀 Feed preview (text before “…see more”)", expanded=True):
        long_post = len(edited) > SEE_MORE_CUTOFF
        cut = edited[:SEE_MORE_CUTOFF]
        if long_post and " " in cut:
            cut = cut.rsplit(" ", 1)[0]
        safe = cut.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        more = "<span style='color:#666'>…see more</span>" if long_post else ""
        li_now = linkedin_session()
        who = (li_now or {}).get("profile", {}).get("name", "You")
        st.markdown(f"<div class='feed'><div class='who'>{who}</div>{safe}{more}</div>", unsafe_allow_html=True)
        st.caption("Approximate: desktop shows about 210 characters, mobile fewer. Keep the hook up front.")

    with st.expander("📋 Copy-ready text"):
        st.code(edited, language=None)

    # ---- Image -------------------------------------------------------------
    section("3 · Image", "green", "a picture that helps people understand the topic")
    image_bytes, image_title = None, ""
    choices = ["🗂️ Tabs poster (picture + tabs)", "📰 Poster (whole post, colourful)", "📚 Carousel (swipe slides)",
               "🧩 Diagram (explains the idea)", "🎨 Key-points card", "🖼️ AI illustration",
               "📷 Upload my own photo", "🚫 No image"]
    doc_pdf = None
    if not HAVE_PIL:
        choices = ["🚫 No image"]
        st.caption("Install Pillow (pip install pillow) to add images.")
    img_mode = st.radio("Add an image?", choices, horizontal=True, key="img_mode")
    default_footer = (linkedin_session() or {}).get("profile", {}).get("name", "")

    if img_mode.startswith("🗂️"):
        lc, rc = st.columns([1, 2])
        with lc:
            theme = st.selectbox("Colour theme", list(CARD_THEMES), key="tabs_theme")
            use_pic = st.checkbox("AI picture of the topic in the background", value=True, key="tabs_pic")
            if use_pic:
                st.text_area("Background picture shows…", key="ill_prompt", height=90)
                tabs_style = st.selectbox("Picture style", list(ILLUSTRATION_STYLES), index=3, key="tabs_style")
                if st.button("🔄 Different background"):
                    st.session_state.ill_seed = st.session_state.get("ill_seed", 1) + 1
            footer = st.text_input("Your name on the poster", value=default_footer, key="tabs_footer")
            st.caption("Hook on the top tab, every section on its own coloured tab. Made from the post "
                       "text above, so edits show up here.")
        bg = None
        if use_pic and st.session_state.get("ill_prompt", "").strip():
            try:
                with st.spinner("Getting the background picture (up to a minute)…"):
                    bg = fetch_illustration(st.session_state["ill_prompt"].strip(), tabs_style,
                                            st.session_state.get("ill_seed", 1), height=1350)
            except Exception:
                st.caption("⚠️ The free picture service is busy, so a colour background is used. "
                           "Try 'Different background' in a moment.")
        with st.spinner("Designing your poster…"):
            image_bytes = make_tabs_poster(edited, theme, footer, bg)
        image_title = post_to_sections(edited)["hook"][:100] or "Poster"
        with rc:
            st.image(image_bytes, caption="Tabs poster · 1080 × 1350", **IMG_WIDE)
            st.download_button("⬇️ Download poster (PNG)", image_bytes, "linkedin_tabs_poster.png",
                               "image/png", **WIDE)

    elif img_mode.startswith("📰"):
        lc, rc = st.columns([1, 2])
        with lc:
            theme = st.selectbox("Colour theme", list(CARD_THEMES), key="poster_theme")
            footer = st.text_input("Your name on the poster", value=default_footer, key="poster_footer")
            st.caption("The poster is made from the post text above. Edit the text and the poster "
                       "updates. Long posts are shortened to fit one page; use the Carousel for everything.")
        with st.spinner("Designing your poster…"):
            image_bytes = make_poster(edited, theme, footer)
        image_title = post_to_sections(edited)["hook"][:100] or "Poster"
        with rc:
            st.image(image_bytes, caption="Poster · 1080 × 1350", **IMG_WIDE)
            st.download_button("⬇️ Download poster (PNG)", image_bytes, "linkedin_poster.png",
                               "image/png", **WIDE)

    elif img_mode.startswith("📚"):
        c_a, c_b = st.columns(2)
        theme = c_a.selectbox("Colour theme", list(CARD_THEMES), key="car_theme")
        footer = c_b.text_input("Your name on the slides", value=default_footer, key="car_footer")
        with st.spinner("Designing your slides…"):
            pages = make_carousel(edited, theme, footer)
            doc_pdf = pages_to_pdf(pages)
        image_title = post_to_sections(edited)["hook"][:100] or "Carousel"
        st.caption(f"{len(pages)} slides: a cover with your hook, one slide per section, and a closing "
                   "slide. On LinkedIn people swipe through them like a mini course.")
        for row in range(0, len(pages), 3):
            cols = st.columns(3)
            for c, pg in zip(cols, pages[row:row + 3]):
                c.image(pg, **IMG_WIDE)
        st.download_button("⬇️ Download carousel (PDF)", doc_pdf, "linkedin_carousel.pdf",
                           "application/pdf", **WIDE)

    elif img_mode.startswith("🧩"):
        lc, rc = st.columns([1, 1])
        with lc:
            theme = st.selectbox("Colour theme", list(CARD_THEMES), key="diag_theme")
            st.selectbox("Diagram type", list(DIAGRAM_KINDS), key="diag_kind", format_func=DIAGRAM_KINDS.get)
            st.text_input("Diagram title", key="diag_title")
            if st.session_state.get("diag_kind") == "compare":
                ca, cb = st.columns(2)
                ca.text_input("Left side", key="diag_left")
                cb.text_input("Right side", key="diag_right")
                st.text_area("Rows: criterion | left | right (one per line)", key="diag_rows", height=150)
            else:
                st.text_area("Boxes: label | short detail (one per line, up to 6)", key="diag_nodes", height=170)
            footer = st.text_input("Your name on the image", value=default_footer, key="diag_footer")
        nodes = []
        for line in st.session_state.get("diag_nodes", "").split("\n"):
            if line.strip():
                lab, _, det = line.partition("|")
                nodes.append({"label": lab.strip(), "detail": det.strip()})
        rows = []
        for line in st.session_state.get("diag_rows", "").split("\n"):
            parts = [p.strip() for p in line.split("|")]
            if parts and parts[0]:
                parts += ["", ""]
                rows.append({"label": parts[0], "left": parts[1], "right": parts[2]})
        dg = clean_diagram({
            "kind": st.session_state.get("diag_kind", "flow"),
            "title": st.session_state.get("diag_title", ""), "nodes": nodes,
            "left": st.session_state.get("diag_left", ""), "right": st.session_state.get("diag_right", ""),
            "rows": rows,
        }, st.session_state.get("card") or {"title": "", "points": []})
        if dg["kind"] != st.session_state.get("diag_kind"):
            st.caption("Not enough rows for a comparison yet, so a flow is shown. Add at least 2 rows.")
        with st.spinner("Drawing your diagram…"):
            image_bytes = make_diagram(dg, theme, footer)
        image_title = dg["title"] or "Diagram"
        with rc:
            st.image(image_bytes, caption="Diagram · 1080 × 1350", **IMG_WIDE)
            st.download_button("⬇️ Download diagram (PNG)", image_bytes, "linkedin_diagram.png",
                               "image/png", **WIDE)

    elif img_mode.startswith("🎨"):
        lc, rc = st.columns([1, 1])
        with lc:
            theme = st.selectbox("Colour theme", list(CARD_THEMES), key="card_theme")
            st.text_input("Card title", key="card_title")
            st.text_input("Subtitle", key="card_sub")
            st.text_area("Key points (one per line, up to 5)", key="card_points", height=150)
            st.text_input("Top label", key="card_tag")
            footer = st.text_input("Your name on the card", value=default_footer, key="card_footer")
        pts = [p.strip() for p in st.session_state.get("card_points", "").split("\n") if p.strip()]
        with st.spinner("Drawing your card…"):
            image_bytes = make_card(
                st.session_state.get("card_title", ""), st.session_state.get("card_sub", ""),
                pts, theme, footer, st.session_state.get("card_tag", ""),
            )
        image_title = st.session_state.get("card_title", "") or "Post image"
        with rc:
            st.image(image_bytes, caption="1080 × 1350 · portrait, best size for the feed", **IMG_WIDE)
            st.download_button("⬇️ Download card (PNG)", image_bytes, "linkedin_card.png", "image/png",
                               **WIDE)

    elif img_mode.startswith("🖼️"):
        lc, rc = st.columns([1, 1])
        with lc:
            st.text_area("What should the picture show?", key="ill_prompt", height=110,
                         help="Written by the AI from your topic. Change it to get a different picture.")
            ill_style = st.selectbox("Picture style", list(ILLUSTRATION_STYLES), key="ill_style")
            band = st.checkbox("Add the title under the picture", value=True, key="ill_band")
            band_theme = st.selectbox("Title band colours", list(CARD_THEMES), key="ill_theme") if band else None
            if st.button("🔄 Make a different picture"):
                st.session_state.ill_seed = st.session_state.get("ill_seed", 1) + 1
            st.caption("Free AI pictures from Pollinations.ai. Check the picture is accurate before posting.")
        prompt = st.session_state.get("ill_prompt", "").strip()
        with rc:
            if prompt:
                try:
                    with st.spinner("Painting your picture (can take up to a minute)…"):
                        pic = fetch_illustration(prompt, ill_style, st.session_state.get("ill_seed", 1))
                    title_txt = st.session_state.get("card_title", "") or st.session_state.get("diag_title", "")
                    image_bytes = add_title_band(pic, title_txt, band_theme) if band and title_txt else pic
                    image_title = title_txt or "Illustration"
                    st.image(image_bytes, **IMG_WIDE)
                    st.download_button("⬇️ Download picture (JPG)", image_bytes, "linkedin_picture.jpg",
                                       "image/jpeg", **WIDE)
                except Exception:
                    st.warning("The free picture service is busy or unreachable right now. "
                               "Try 'Make a different picture' in a moment, or use the Diagram instead.")

    elif img_mode.startswith("📷"):
        up = st.file_uploader("Choose a photo", type=["png", "jpg", "jpeg", "webp"])
        if up is not None:
            try:
                image_bytes = prepare_upload(up.getvalue())
                image_title = os.path.splitext(up.name)[0][:100]
                st.image(image_bytes, **IMG_WIDE)
            except Exception:
                st.error("That file couldn't be read as an image. Try a JPG or PNG.")

    # ---- Publish -------------------------------------------------------------
    section("4 · Publish to LinkedIn", "orange")
    li = linkedin_session()
    if not li:
        st.caption("Sign in with LinkedIn in the sidebar to post directly, or copy the text and download the card.")
    else:
        visibility = st.radio(
            "Who can see it?", ["PUBLIC", "CONNECTIONS"], horizontal=True,
            format_func=lambda v: "Anyone" if v == "PUBLIC" else "Connections only",
        )
        st.caption("Posting " + ("text + carousel (PDF)." if doc_pdf else
                                 "text + image." if image_bytes else "text only."))
        confirmed = st.checkbox("I've reviewed this post and want to publish it as myself.")
        if st.button("Post to LinkedIn", type="primary", disabled=over or not confirmed or not edited.strip()):
            with st.spinner("Publishing…"):
                try:
                    if doc_pdf:
                        urn = post_document_to_linkedin(li["token"], li["profile"]["sub"], edited,
                                                        visibility, doc_pdf, image_title)
                    else:
                        urn = post_to_linkedin(li["token"], li["profile"]["sub"], edited, visibility,
                                               image=image_bytes, image_title=image_title)
                    st.session_state.last_post_url = (
                        f"https://www.linkedin.com/feed/update/{urn}/" if urn else "https://www.linkedin.com/feed/"
                    )
                    st.balloons()
                except Exception as e:
                    st.error(str(e))
        if st.session_state.last_post_url:
            st.success(f"Published! [View your post]({st.session_state.last_post_url})")
