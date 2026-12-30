"""All configuration and branding in one place.

Constants are plain module values; secrets and per-machine values come from the
repo-root `.env` through `Settings`. Never log or print Settings values.
"""
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# --- Branding ---------------------------------------------------------------
APP_NAME = "Kosha"
APP_VERSION = "0.1.0"
GITHUB_URL = "https://github.com/sreenivasanac/kosha-knowledge-library"
DOCS_URL = GITHUB_URL + "#readme"

# --- Paths ------------------------------------------------------------------
BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent

# --- Server -----------------------------------------------------------------
SERVER_HOST = "127.0.0.1"
SERVER_PORT = 8000
API_PREFIX = "/api"
CORS_ORIGINS = ["http://localhost:5173"]
SESSION_COOKIE = "kosha_session"
SESSION_MAX_AGE_S = 60 * 60 * 24 * 30
MAX_BODY_BYTES = 20 * 1024 * 1024  # larger requests are refused with 413
# Cookie-authenticated requests that change something must carry this header
# (a cross-site form cannot set it). Bearer-token requests are exempt.
CSRF_HEADER = "X-Requested-With"
CSRF_HEADER_VALUE = "kosha"
LOGIN_MAX_FAILURES = 5  # failed logins per client address ...
LOGIN_WINDOW_S = 60  # ... within this many seconds, then 429
# --- Accounts ---------------------------------------------------------------
PASSWORD_MIN_CHARS = 10
PASSWORD_MAX_CHARS = 200  # hashing a longer one costs the server time for nothing
SIGNUP_MODES = ("open", "invite", "closed")
DEFAULT_SIGNUP_MODE = "closed"  # after setup, until the admin opens sign-ups or makes an invite
INVITE_DEFAULT_DAYS = 7
INVITE_MAX_DAYS = 90
RESET_LINK_HOURS = 24
# Web app routes the admin's links point at (the token is in the query string).
SIGNUP_PATH = "/signup?invite="
RESET_PATH = "/reset?token="
ONBOARDING_STEPS = ("account", "sources", "ai", "media", "look")
ONBOARDING_ADMIN_STEPS = ("ai", "media")  # instance keys and storage: not a normal user's to set
ONBOARDING_STATES = ("done", "skipped", "todo")

# --- Demo mode (KOSHA_DEMO=true; kosha/demo.py) ------------------------------
DEMO_NOTICE = "This is a public demo. Changes are reset every night."
DEMO_WRITES_PER_MINUTE = 60  # changing requests per client address, then 429
DEMO_MEDIA_SUBDIR = "demo"  # the bundle's media files live here inside the media folder

STATEMENT_TIMEOUT_MS = 15_000  # a request handler's SQL statement is cancelled after this (kosha/db.py)
PIPELINE_MAX_CHARS = 4000  # longest pipeline text `query` accepts (REST and MCP)
WEB_DIST_DIR = REPO_ROOT / "web" / "dist"  # the built web app, served at / when present

# --- MCP --------------------------------------------------------------------
MCP_PATH = "/mcp"  # streamable HTTP endpoint, same bearer tokens as the API

# --- Lists ------------------------------------------------------------------
PAGE_SIZES = (25, 50, 100)
DEFAULT_PAGE_SIZE = 50

EMBEDDING_DIM = 1024

# --- Taxonomy (kosha/taxonomy_service.py) -------------------------------------
INITIAL_RUN_NAME = "main-initial"  # the run every account starts with
DEFAULT_MAX_CATEGORIES = 2  # a primary and a secondary per item
DEFAULT_ACCEPT_CUTOFF = 0.80  # a score at or above it files the item
DEFAULT_SECONDARY_ACCEPT_CUTOFF = 0.85  # the second category has to be surer
DEFAULT_DOUBTFUL_BELOW = 0.90  # filed, but listed for the owner to check
TOP_NEAR_MISSES = 3
WRITE_DIRECT_MAX = 25  # up to this many items a write applies at once; more needs a confirm token
CONFIRM_TTL_S = 600
# What the scorer reads of an item (kosha/jev.py). The cut and the part kept for
# evidence are Constella's `scoring_text`.
SCORING_TOTAL_CHARS = 2000  # about 500 tokens; longer adds nothing (measured)
SCORING_MIN_CHARS = 20  # less text than this cannot be judged: the item is skipped and counted
DEFAULT_DECIDER = "typesafe"  # Run 4 default per v15.2 LD-40 ($0.042/1M)
DECIDERS = ("fastino", "gemini", "typesafe", "openai")  # Constella's provider names; also key names in kosha/keys.py
# Shown to the owner and to agents as text. It is a file on the owner's computer: the server never expands or reads it.
LOCAL_SMRITI_PROFILE_PATH = "~/.local/share/smriti-memory/profile.md"

# --- Media ------------------------------------------------------------------
MEDIA_CONCURRENCY = 4
MEDIA_TIMEOUT_S = 60
# Downloads go only to these hosts (or their subdomains), over https, and a
# redirect is followed only to another of them.
MEDIA_ALLOWED_HOSTS = ("pbs.twimg.com", "video.twimg.com", "abs.twimg.com", "media.licdn.com",
                       "static.licdn.com", "dms.licdn.com", "i.ytimg.com")
MEDIA_MAX_REDIRECTS = 5
MEDIA_MAX_BYTES_IMAGE = 25 * 1024 * 1024
MEDIA_MAX_BYTES_VIDEO = 500 * 1024 * 1024

# --- Official X API ---------------------------------------------------------
X_API_BASE = "https://api.x.com/2"
X_API_COST_PER_BOOKMARK_USD = 0.001
X_API_PAGE_SIZE = 100
X_API_STALE_PAGES = 3  # stop after this many pages that add nothing new
X_SYNC_INTERVAL_S = 24 * 60 * 60  # the in-process scheduler syncs this often ...
X_SYNC_CHECK_S = 15 * 60  # ... and looks whether it is time this often

# --- User settings (stored per user in `settings`; these are the defaults) --
DEFAULT_SETTINGS: dict = {
    "store_images": True,
    "store_videos": False,
    "x_api_sync_enabled": False,
    "x_api_monthly_cap_usd": 3.0,
    "page_size": DEFAULT_PAGE_SIZE,
    # Jev (kosha/jev.py): the most one pipeline call may spend (also a label
    # run's budget when none is given), and the most all Jev calls may spend
    # in a calendar month. Raised in v15.2 to accommodate full-corpus TypeSafe A/B/C/D.
    "jev_run_budget_usd": 5.00,
    # The most a label run may spend in total, whatever budget the agent asks for when it starts the run.
    "jev_run_max_budget_usd": 15.0,
    "jev_monthly_budget_usd": 25.0,
    # LLM layer (kosha/llm.py). Model ids are LiteLLM names ("provider/model").
    # Chosen from OpenAI's line-up and price list as of 21 Nov 2026; the Ask
    # default follows docs/experiments/ask_eval_2026-11-21.md.
    "llm_small_model": "openai/gpt-6-luna",  # summaries, image descriptions ($0.10 / $0.50 per 1M tokens)
    "llm_ask_model": "openai/gpt-6.1-terra",  # Ask ($1 / $5 per 1M tokens)
    # Watches a short video that has nothing spoken (kosha.media_text._watch); "" turns it off, and it is
    # skipped while its provider has no key ($0.25 / $1.50 per 1M tokens, read 1 Dec 2026).
    "llm_video_model": "gemini/gemini-3.1-flash-lite",
    # Speech to text. "auto": DeepInfra Whisper large-v3-turbo ($0.0002 a minute) when a
    # transcription key is set, else OpenAI ($0.0045 a minute); see kosha.llm.stt_model.
    "stt_model": "auto",
    # Queue the media of newly captured items for media text without being asked (kosha.media_text.auto_queue).
    "media_text_auto": False,
    # For newly captured items (kosha.enrich): read the title of linked pages (free), and
    # translate posts in another language to English (the small model, under the LLM cap).
    "link_previews_auto": True,
    "translate_auto": True,
    # Languages (ISO 639-1 codes) whose posts are shown in the original first; every other
    # non-English post is shown in its English translation first. Either way both can be read.
    "original_languages": ["ta"],
    "llm_monthly_cap_usd": 5.0,  # all LLM and speech-to-text calls in a calendar month
    "voyage_monthly_cap_usd": 5.0,  # embeddings and Voyage reranking in a calendar month
}
# The settings that limit paid calls. The admin sets an instance-wide maximum
# for each (`instance_settings.caps`); a normal user's own value cannot exceed it.
CAP_SETTINGS = ("x_api_monthly_cap_usd", "jev_run_budget_usd", "jev_run_max_budget_usd", "jev_monthly_budget_usd",
                "llm_monthly_cap_usd", "voyage_monthly_cap_usd")


class Settings(BaseSettings):
    # env_ignore_empty: `OPENAI_API_KEY=` (present but empty) means "not set".
    model_config = SettingsConfigDict(env_file=REPO_ROOT / ".env", extra="ignore", env_ignore_empty=True)

    database_url: str
    test_database_url: str = ""
    kosha_secret_key: str
    # Optional: `kosha create-admin` makes this account, so the setup screen is skipped.
    kosha_admin_email: str = ""
    kosha_admin_password: str = ""
    kosha_api_token: str = ""
    kosha_media_dir: Path = REPO_ROOT / "data" / "media"
    # The step-by-step traces of organization runs (kosha/trace_store.py): a JSONL file and an HTML page per run.
    kosha_trace_dir: Path = REPO_ROOT / "data" / "traces"
    # Send the session cookie over HTTPS only. Set KOSHA_COOKIE_SECURE=false for plain-http local use.
    kosha_cookie_secure: bool = True
    # Reverse proxies whose X-Forwarded-For and X-Forwarded-Proto `kosha serve` believes: addresses and
    # networks (CIDR), separated by commas. In Docker the proxy is not 127.0.0.1; docker-compose.yml sets it.
    kosha_trusted_proxies: str = "127.0.0.1"
    # Local development: the API docs and schema are served without signing in.
    kosha_dev: bool = False
    # Official X API (optional; the daily sync does nothing without them).
    kosha_x_access_token: str = ""
    kosha_x_user_id: str = ""
    # Voyage embeddings (semantic search). Without it search is keyword-only.
    voyage_api_key: str = ""
    # Fastino GLiDE, the decision model behind the `jev` and `score_labels` pipeline stages.
    fastino_api_key: str = ""
    # Other decision models `score_labels provider=…` can use: Gemini and TypeSafe Jev.
    gemini_api_key: str = ""
    typesafe_api_key: str = ""
    # OpenAI (Ask, LLM summaries, media text). Other LiteLLM providers read their own environment variables.
    openai_api_key: str = ""
    # A separate speech-to-text provider (optional): key, provider and model name.
    kosha_transcription_api_key: str = ""
    deepinfra_api_key: str = ""  # used for speech to text when KOSHA_TRANSCRIPTION_API_KEY is not set
    kosha_transcription_provider: str = ""
    kosha_transcription_model: str = ""
    # The web app shows a public landing page to signed-out visitors, with a link to the demo.
    kosha_landing: bool = False
    kosha_demo_url: str = ""
    # This instance is the public demo (kosha/demo.py): one published account, paid and destructive actions refused.
    kosha_demo: bool = False
    kosha_demo_email: str = ""
    kosha_demo_password: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
