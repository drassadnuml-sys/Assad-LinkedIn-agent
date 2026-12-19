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
        "COLOURFUL STYLE: start every section with ONE emoji and a **bold heading** on its own "
        "line (e.g. '🧠 **Why it matters**'). Inside sections use colourful emoji bullets such "
        "as 🔹 ✅ 👉 💡 📌 🟢, one item per line. The hook may have one emoji. Use emojis as "
        "markers, never more than one per line."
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
  "hook": "1-2 short lines, max ~200 characters, shown before 'see more'",
  "body": ["section 1", "section 2", "..."],
  "cta": "one clear call-to-action",
  "hashtags": ["Tag1", "Tag2", "... 8 tags, most relevant first"],
  "card": {
    "title": "max 45 characters, the big idea of the post",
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
- HOOK: high-converting and specific. Use one of: a surprising but TRUE fact, a bold
  contrarian claim, a specific promise ("In 2 minutes you'll know..."), a sharp question,
  or a "most people... but" pattern. No generic openers ("In today's world",
  "I'm excited to share").
- LEARNING VALUE: the body must teach. Explain concepts in plain words, give concrete
  examples, numbers that are well established, simple frameworks, steps, or comparisons.
  A reader should learn something they can use today. No fluff, no filler sentences.
- ACCURACY: use only widely accepted, verifiable knowledge. Never invent statistics,
  studies, quotes, names, dates or personal anecdotes the user did not give. If unsure,
  explain the idea without a number.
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


def _parse_json(raw: str) -> dict:
    raw = (raw or "").strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", raw, flags=re.S)
        if not m:
            raise ValueError("The model did not return JSON. Try again or pick another model.")
        return json.loads(m.group(0))


def groq_json(client, model: str, messages: list, temperature: float) -> dict:
    kwargs = dict(model=model, messages=messages, temperature=temperature, max_tokens=2048)
    try:
        resp = client.chat.completions.create(response_format={"type": "json_object"}, **kwargs)
    except Exception as e:  # some models don't support JSON mode -> retry without it
        msg = str(e).lower()
        if "response_format" not in msg and "json" not in msg:
            raise
        resp = client.chat.completions.create(**kwargs)
    return _parse_json(resp.choices[0].message.content)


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
    system = (
        SYSTEM_PROMPT.replace("{target}", str(target))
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
        hook = str(d.get("hook", "")).strip()
        body = [str(p).strip() for p in body if str(p).strip()]
        cta = str(d.get("cta", "")).strip()
        if plain_style:
            hook, cta = _EMOJI_RE.sub("", hook), _EMOJI_RE.sub("", cta)
            body = [_EMOJI_RE.sub("", p) for p in body]
        all_tags = normalize_hashtags(d.get("hashtags", []), brief["topic"], min_n=5, max_n=10)
        extras["diagram"] = d.get("diagram") or extras.get("diagram")
        extras["image_prompt"] = d.get("image_prompt") or extras.get("image_prompt")
        return hook, body, cta, all_tags, d.get("card")

    hook, body, cta, all_tags, card = unpack(data)
    if not (hook or body):
        raise ValueError("The model returned an empty post. Try again or pick another model.")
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

    text, trimmed = fit_to_limit(hook, body, cta, tags, brief["bold"])
    return {
        "text": text,
        "trimmed": trimmed,
        "tags_all": all_tags,
        "tags": tags,
        "card": (cc := clean_card(card, hook, body)),
        "diagram": clean_diagram(extras.get("diagram"), cc),
        "image_prompt": _plain(extras.get("image_prompt"), 300)
        or f"A clean, modern flat illustration about {_plain(brief['topic'], 120)}",
    }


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
def fetch_illustration(prompt: str, style: str, seed: int) -> bytes:
    """Free AI illustration from Pollinations (no key needed). Raises on failure."""
    full = f"{prompt}. {ILLUSTRATION_STYLES[style]}. No text, no letters, no watermark."
    url = (
        "https://image.pollinations.ai/prompt/" + urllib.parse.quote(full[:600])
        + f"?width=1080&height=1080&nologo=true&seed={seed}"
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
    '<span class="pill">🌈 Colourful style</span><span class="pill">🧩 Diagrams</span><span class="pill">🖼️ AI pictures</span>'
    '<span class="pill">#️⃣ Hashtag picker</span></div>',
    unsafe_allow_html=True,
)

# ---- Brief form -------------------------------------------------------------
section("1 · Your post idea", "violet", "pick a template and describe the topic")
with st.form("brief"):
    c0a, c0b = st.columns(2)
    template = c0a.selectbox("Template", list(TEMPLATES), index=0)
    style = c0b.selectbox("Style", list(STYLES), index=0)
    topic = st.text_area(
        "What should the post be about?",
        placeholder="e.g. How neural networks learn: backpropagation explained simply",
        height=110,
    )
    facts = st.text_area(
        "Your facts, numbers or details (optional)",
        placeholder="Anything the post must include exactly: results, names, dates, links…",
        height=70,
    )
    c1, c2 = st.columns(2)
    audience = c1.text_input("Target audience", placeholder="e.g. CS students, junior developers")
    keywords = c2.text_input("SEO keywords (comma-separated)", placeholder="machine learning, AI basics")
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
    bold = st.checkbox(
        "Bold headings (Unicode bold)",
        value=True,
        help="LinkedIn has no markdown; bold uses Unicode characters. Screen readers may read them poorly.",
    )
    submitted = st.form_submit_button("🚀 Generate post + pictures", type="primary", **WIDE)

if submitted:
    if not groq_key:
        st.error("Add your Groq API key in the sidebar (or set GROQ_API_KEY).")
    elif not topic.strip():
        st.warning("Describe the topic first.")
    else:
        brief = dict(
            topic=topic.strip(), facts=facts.strip(), audience=audience.strip(),
            keywords=keywords.strip(), tone=tone, goal=goal, cta_style=cta_style,
            target_chars=LENGTH_TARGETS[length], bold=bold, template=template, style=style,
        )
        with st.spinner(f"Writing with {model}…"):
            try:
                res = generate_post(groq_key, model, temperature, brief)
                st.session_state.editor = res["text"]  # widgets are created below, so this is safe
                st.session_state.trimmed = res["trimmed"]
                st.session_state.tags_all = res["tags_all"]
                st.session_state.tag_pick = res["tags"]
                st.session_state.card = res["card"]
                st.session_state.card_title = res["card"]["title"]
                st.session_state.card_sub = res["card"]["subtitle"]
                st.session_state.card_points = "\n".join(res["card"]["points"])
                st.session_state.card_tag = template.split(" ", 1)[1].upper() if " " in template else "SAVE THIS"
                dg = res["diagram"]
                st.session_state.diag_kind = dg["kind"]
                st.session_state.diag_title = dg["title"]
                st.session_state.diag_nodes = "\n".join(
                    f"{nd['label']} | {nd['detail']}" if nd["detail"] else nd["label"] for nd in dg["nodes"])
                st.session_state.diag_left = dg["left"]
                st.session_state.diag_right = dg["right"]
                st.session_state.diag_rows = "\n".join(
                    f"{r['label']} | {r['left']} | {r['right']}" for r in dg["rows"])
                st.session_state.ill_prompt = res["image_prompt"]
                st.session_state.ill_seed = 1
                st.session_state.last_post_url = ""
            except Exception as e:
                st.error(friendly_groq_error(e))

# ---- Editor, hashtags, preview ---------------------------------------------
if st.session_state.editor:
    section("2 · Review & edit", "pink", "change anything you like")
    if st.session_state.trimmed:
        st.info("The draft ran long, so it was trimmed at a natural break. The hook, CTA and hashtags were kept.")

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
    choices = ["🧩 Diagram (explains the idea)", "🎨 Key-points card", "🖼️ AI illustration",
               "📷 Upload my own photo", "🚫 No image"]
    if not HAVE_PIL:
        choices = ["🚫 No image"]
        st.caption("Install Pillow (pip install pillow) to add images.")
    img_mode = st.radio("Add an image?", choices, horizontal=True)
    default_footer = (linkedin_session() or {}).get("profile", {}).get("name", "")

    if img_mode.startswith("🧩"):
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
        st.caption("Posting " + ("text + image." if image_bytes else "text only."))
        confirmed = st.checkbox("I've reviewed this post and want to publish it as myself.")
        if st.button("Post to LinkedIn", type="primary", disabled=over or not confirmed or not edited.strip()):
            with st.spinner("Publishing…"):
                try:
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
