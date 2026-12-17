"""
LinkedIn Post Generator
=======================
Streamlit UI + Groq LLM + LinkedIn OAuth 2.0 (one-click sign-in and posting).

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

import sys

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

LINKEDIN_CHAR_LIMIT = 3000
SEE_MORE_CUTOFF = 210  # approx. characters shown before "...see more" on desktop

AUTH_URL = "https://www.linkedin.com/oauth/v2/authorization"
TOKEN_URL = "https://www.linkedin.com/oauth/v2/accessToken"
USERINFO_URL = "https://api.linkedin.com/v2/userinfo"
POSTS_URL = "https://api.linkedin.com/rest/posts"
UGC_URL = "https://api.linkedin.com/v2/ugcPosts"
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
SYSTEM_PROMPT = """You are an elite LinkedIn ghostwriter and SEO copywriter. You write posts
that stop the scroll, earn dwell time and comments, and rank in LinkedIn search.

Return ONLY a valid JSON object with exactly these keys:
{
  "hook": "1-2 short lines, max ~200 characters, shown before 'see more'",
  "body": ["paragraph 1", "paragraph 2", "..."],
  "cta": "one clear call-to-action",
  "hashtags": ["Tag1", "Tag2", "Tag3"]
}

Rules:
- HOOK: high-converting. Use one of: a bold contrarian claim, a specific
  promise/outcome, a sharp question, a mini-story opener, or a "most people... but"
  pattern. No generic openers ("In today's world", "I'm excited to share").
- BODY: 3-7 short paragraphs of 1-3 sentences each, easy to skim on mobile.
  Lists may use "→" or "✅" bullets inside a paragraph, one item per line.
  Wrap 2-4 key phrases in **double asterisks** for bold. Never bold whole paragraphs.
- SEO: naturally use the primary keywords in the hook and first paragraph, then
  related terms once or twice. No keyword stuffing.
- CTA: one specific action (a question inviting comments, "Follow for...",
  "DM me 'X'", "Save this for later") that matches the requested goal.
- HASHTAGS: 3-5, relevant, a mix of broad and niche, PascalCase, without '#'.
- Never invent statistics, studies, quotes, names or personal anecdotes that the
  user did not provide.
- Keep the whole post (hook + body + cta + hashtags) under {target} characters.
- Write in the language of the user's topic description.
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


def generate_post(api_key: str, model: str, temperature: float, brief: dict):
    client = Groq(api_key=api_key)
    target = brief["target_chars"]
    user_msg = (
        f"Topic / key message:\n{brief['topic']}\n\n"
        f"Target audience: {brief['audience'] or 'LinkedIn professionals'}\n"
        f"Tone: {brief['tone']}\n"
        f"Post goal: {brief['goal']}\n"
        f"Primary SEO keywords: {brief['keywords'] or 'infer from topic'}\n"
        f"Preferred CTA style: {brief['cta_style']}\n"
        f"Emojis: {'a few, tasteful' if brief['emojis'] else 'none'}\n"
        f"Target length: about {target} characters in total."
    )
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT.replace("{target}", str(target))},
        {"role": "user", "content": user_msg},
    ]
    data = groq_json(client, model, messages, temperature)

    def unpack(d: dict):
        body = d.get("body", [])
        if isinstance(body, str):
            body = [p for p in re.split(r"\n\s*\n", body) if p.strip()]
        hook = str(d.get("hook", "")).strip()
        body = [str(p) for p in body]
        cta = str(d.get("cta", "")).strip()
        if not brief["emojis"]:
            hook, cta = _EMOJI_RE.sub("", hook), _EMOJI_RE.sub("", cta)
            body = [_EMOJI_RE.sub("", p) for p in body]
        return hook, body, cta, normalize_hashtags(d.get("hashtags", []), brief["topic"])

    hook, body, cta, tags = unpack(data)
    if not (hook or body):
        raise ValueError("The model returned an empty post. Try again or pick another model.")

    # One model-driven shortening pass before mechanical trimming.
    if li_len(assemble(hook, body, cta, tags, brief["bold"])) > LINKEDIN_CHAR_LIMIT:
        messages += [
            {"role": "assistant", "content": json.dumps(data, ensure_ascii=False)},
            {
                "role": "user",
                "content": (
                    "That is too long for LinkedIn. Rewrite it in the same JSON format so the "
                    f"whole post is under {LINKEDIN_CHAR_LIMIT - 300} characters. Keep the hook, "
                    "CTA and hashtags; tighten the body."
                ),
            },
        ]
        try:
            hook2, body2, cta2, tags2 = unpack(groq_json(client, model, messages, temperature))
            if hook2 or body2:
                hook, body, cta, tags = hook2, body2, cta2, tags2
        except Exception:
            pass  # fall through to graceful trimming

    return fit_to_limit(hook, body, cta, tags, brief["bold"])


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


def post_to_linkedin(token: str, person_id: str, text: str, visibility: str) -> str:
    """Publish a text post. Tries the versioned Posts API, then the older UGC Posts API."""
    author = f"urn:li:person:{person_id}"
    base_headers = {
        "Authorization": f"Bearer {token}",
        "X-Restli-Protocol-Version": "2.0.0",
        "Content-Type": "application/json",
    }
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
    headers = {**base_headers, "LinkedIn-Version": cfg("LINKEDIN_API_VERSION") or default_api_version()}
    r = requests.post(POSTS_URL, json=payload, headers=headers, timeout=30)
    if r.status_code == 201:
        return r.headers.get("x-restli-id", "")
    if r.status_code == 401:
        raise RuntimeError("Your LinkedIn sign-in has expired. Disconnect and sign in again.")
    if r.status_code == 403:
        raise RuntimeError(
            "LinkedIn refused the post (403). In your LinkedIn app, make sure the "
            "'Share on LinkedIn' product is added, then disconnect and sign in again."
        )

    ugc_payload = {
        "author": author,
        "lifecycleState": "PUBLISHED",
        "specificContent": {
            "com.linkedin.ugc.ShareContent": {
                "shareCommentary": {"text": text},
                "shareMediaCategory": "NONE",
            }
        },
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
    raise RuntimeError(
        f"Posting failed. Posts API: {r.status_code} {r.text[:300]} | "
        f"UGC API: {r2.status_code} {r2.text[:300]}"
    )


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


def cb_disconnect() -> None:
    st.session_state.pop("li", None)


# --------------------------------------------------------------------------- #
# UI
# --------------------------------------------------------------------------- #
handle_oauth_callback()

for _k, _v in {"editor": "", "trimmed": False, "last_post_url": "", "gen_error": ""}.items():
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

# ---- Brief form -------------------------------------------------------------
st.title("✍️ LinkedIn Post Generator")
st.caption(
    "SEO-optimised hooks, bold formatting, 3–5 hashtags and a clear CTA, "
    "within LinkedIn's 3,000-character limit."
)

with st.form("brief"):
    topic = st.text_area(
        "What should the post be about?",
        placeholder="e.g. 3 lessons from moving our data pipeline to the cloud",
        height=120,
    )
    c1, c2 = st.columns(2)
    audience = c1.text_input("Target audience", placeholder="e.g. CTOs at SaaS startups")
    keywords = c2.text_input("SEO keywords (comma-separated)", placeholder="cloud migration, data engineering")
    c3, c4 = st.columns(2)
    tone = c3.selectbox(
        "Tone",
        ["Professional", "Conversational", "Bold / contrarian", "Storytelling", "Inspirational", "Educational"],
    )
    goal = c4.selectbox(
        "Goal",
        ["Engagement (comments)", "Thought leadership", "Lead generation", "Followers",
         "Drive traffic to a link", "Hiring / recruiting"],
    )
    c5, c6 = st.columns(2)
    cta_style = c5.selectbox(
        "CTA style",
        ["Question to spark comments", "Follow for more", "DM me / book a call",
         "Visit link in comments", "Save / repost this"],
    )
    length = c6.selectbox("Length", list(LENGTH_TARGETS), index=1)
    c7, c8 = st.columns(2)
    emojis = c7.checkbox("Use emojis", value=True)
    bold = c8.checkbox(
        "Unicode bold text",
        value=True,
        help="LinkedIn has no markdown; bold uses Unicode characters. Screen readers may read them poorly.",
    )
    submitted = st.form_submit_button("🚀 Generate post", type="primary")

if submitted:
    if not groq_key:
        st.error("Add your Groq API key in the sidebar (or set GROQ_API_KEY).")
    elif not topic.strip():
        st.warning("Describe the topic first.")
    else:
        brief = dict(
            topic=topic.strip(), audience=audience.strip(), keywords=keywords.strip(),
            tone=tone, goal=goal, cta_style=cta_style,
            target_chars=LENGTH_TARGETS[length], emojis=emojis, bold=bold,
        )
        with st.spinner(f"Writing with {model}…"):
            try:
                text, trimmed = generate_post(groq_key, model, temperature, brief)
                st.session_state.editor = text  # editor widget is created below, so this is safe
                st.session_state.trimmed = trimmed
                st.session_state.last_post_url = ""
            except Exception as e:
                st.error(friendly_groq_error(e))

# ---- Editor, counter & preview ---------------------------------------------
if st.session_state.editor:
    st.subheader("📝 Review & edit")
    if st.session_state.trimmed:
        st.info("The draft ran long, so it was trimmed at a natural break. The hook, CTA and hashtags were kept.")

    st.text_area("Post", key="editor", height=380, label_visibility="collapsed")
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
    b1.button("Apply bold", on_click=cb_apply_bold)
    b2.button("Fit to limit", on_click=cb_fit_to_limit, disabled=not over)
    b3.download_button("Download .txt", edited.encode("utf-8"), "linkedin_post.txt", "text/plain")

    with st.expander("👀 Feed preview (text before “…see more”)", expanded=True):
        long_post = len(edited) > SEE_MORE_CUTOFF
        cut = edited[:SEE_MORE_CUTOFF]
        if long_post and " " in cut:
            cut = cut.rsplit(" ", 1)[0]
        safe = cut.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        more = "<span style='color:#666'>…see more</span>" if long_post else ""
        st.markdown(
            "<div style='white-space:pre-wrap;border:1px solid #ddd;border-radius:8px;padding:12px;'>"
            f"{safe}{more}</div>",
            unsafe_allow_html=True,
        )
        st.caption("Approximate: desktop shows about 210 characters, mobile fewer. Keep the hook up front.")

    with st.expander("📋 Copy-ready text"):
        st.code(edited, language=None)

    # ---- Publish ---------------------------------------------------------------
    st.subheader("📤 Publish to LinkedIn")
    li = linkedin_session()
    if not li:
        st.caption("Sign in with LinkedIn in the sidebar to post directly, or copy the text above.")
    else:
        visibility = st.radio(
            "Who can see it?", ["PUBLIC", "CONNECTIONS"], horizontal=True,
            format_func=lambda v: "Anyone" if v == "PUBLIC" else "Connections only",
        )
        confirmed = st.checkbox("I've reviewed this post and want to publish it as myself.")
        if st.button("Post to LinkedIn", type="primary", disabled=over or not confirmed or not edited.strip()):
            with st.spinner("Publishing…"):
                try:
                    urn = post_to_linkedin(li["token"], li["profile"]["sub"], edited, visibility)
                    st.session_state.last_post_url = (
                        f"https://www.linkedin.com/feed/update/{urn}/" if urn else "https://www.linkedin.com/feed/"
                    )
                    st.balloons()
                except Exception as e:
                    st.error(str(e))
        if st.session_state.last_post_url:
            st.success(f"Published! [View your post]({st.session_state.last_post_url})")
