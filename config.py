import os
from dotenv import load_dotenv

load_dotenv()

# --- DO NOT MODIFY THE BELOW SECTION ---

# =================================================================
# 1. CORE SYSTEM CONFIGURATION (Do Not Modify)
# =================================================================
SUPABASE_URL: str = os.environ.get("SUPABASE_URL")
SUPABASE_SERVICE_ROLE_KEY: str = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
SUPABASE_TABLE_NAME: str = "jobs"
SUPABASE_CUSTOMIZED_RESUMES_TABLE_NAME = "customized_resumes"
SUPABASE_STORAGE_BUCKET = "personalized_resumes"
SUPABASE_RESUME_STORAGE_BUCKET = "resumes"
SUPABASE_BASE_RESUME_TABLE_NAME = "base_resume"
SUPABASE_RESUME_STYLE_TABLE_NAME = "resume_style_settings"
BASE_RESUME_PATH = "resume.json"

# API keys — set the key for your chosen provider.
# The key is picked to match the model's provider (see api_key_for_model), so a
# Gemini key is never sent to Fireworks or the other way round.
_PROVIDER_KEY_ENV = {
    "fireworks_ai": ["FIREWORKS_API_KEY", "FIREWORKS_AI_API_KEY"],
    "fireworks": ["FIREWORKS_API_KEY", "FIREWORKS_AI_API_KEY"],
    "gemini": ["GEMINI_API_KEY", "GEMINI_FIRST_API_KEY"],
    "openai": ["OPENAI_API_KEY"],
    "anthropic": ["ANTHROPIC_API_KEY"],
    "groq": ["GROQ_API_KEY"],
}


def api_key_for_model(model: str | None) -> str | None:
    """API key for the model's provider. LLM_API_KEY is only a fallback."""
    model = (model or "").strip()
    provider = model.split("/", 1)[0].lower() if "/" in model else model.lower()
    if model.startswith("accounts/fireworks/"):
        provider = "fireworks_ai"
    for env in _PROVIDER_KEY_ENV.get(provider, []):
        if os.environ.get(env):
            return os.environ[env]
    return os.environ.get("LLM_API_KEY")


# =================================================================
# 2. USER PREFERENCES (Editable)
# =================================================================

# --- LLM Settings ---
# Use any model supported by LiteLLM (gemini, openai/gpt-4o-mini, groq/llama-3.3-70b-versatile)
# Full list of supported models & naming: https://docs.litellm.ai/docs/providers
# Development default: Gemini free tier (key from aistudio.google.com, set GEMINI_API_KEY).
# For production, set LLM_MODEL to a paid model, e.g. "anthropic/claude-haiku-5-5" or
# "fireworks_ai/accounts/fireworks/models/glm-5p3-flash", with that provider's key.
# Do not send users' resumes or personal data to a free tier.
LLM_MODEL = os.environ.get("LLM_MODEL") or "gemini/gemini-3.5-flash-lite"
LLM_API_KEY = api_key_for_model(LLM_MODEL)
LLM_TIMEOUT_SECONDS = float(os.environ.get("LLM_TIMEOUT_SECONDS") or 90)  # per LLM request
# Minimum gap between LLM calls. Default 4s on Gemini (Flash-Lite free tier allows
# 15 requests a minute), 0 elsewhere. Set 1 or less with billing on.
LLM_MIN_INTERVAL_SECONDS = float(
    os.environ.get("LLM_MIN_INTERVAL_SECONDS") or (4 if LLM_MODEL.startswith("gemini/") else 0)
)

# --- Job sources ---
# Ingest settings (sources, companies, limits) live in ingest/settings.py and
# ingest/companies.json. LinkedIn and CareersFuture scraping were removed.

# --- Processing Limits ---
JOBS_TO_SCORE_PER_RUN = 10
JOBS_TO_CUSTOMIZE_PER_RUN = 2

# =================================================================
# 3. ADVANCED SYSTEM SETTINGS (Modify with Caution)
# =================================================================
LLM_MAX_RPM = 10
LLM_MAX_RETRIES = 3
LLM_RETRY_BASE_DELAY = 10
LLM_DAILY_REQUEST_BUDGET = 0
LLM_REQUEST_DELAY_SECONDS = 8

REQUEST_TIMEOUT = 30

MAX_DESCRIPTION_CHARS = 12_000
MAX_KNOWN_SKILLS = 80
MAX_KNOWN_SKILL_CHARS = 60
MAX_NAME_CHARS = 60
MAX_EVIDENCE_CHARS = 300
MAX_SKILLS_OUT = 40
MIN_CONFIDENCE = 0.5
MAX_ATTEMPTS = 3
MAX_OUTPUT_TOKENS = 4096


GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

GEMINI_MODEL = os.getenv(
    "GEMINI_MODEL",
    "gemini-3.8-flash"
)

# LLM extraction results are cached by job description in the job_extractions
# table (see extraction_cache.py), so each posting is sent to the LLM once.
