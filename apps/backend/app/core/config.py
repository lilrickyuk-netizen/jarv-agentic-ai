"""
JAI Backend Configuration
Uses Pydantic Settings for environment variable management
"""
import json
from typing import Annotated, List, Literal, Optional
from pydantic import Field, PostgresDsn, RedisDsn, validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore"
    )

    # Application
    PROJECT_NAME: str = "JAI Agentic AI System"
    VERSION: str = "1.0.0"
    ENVIRONMENT: str = Field(default="development", pattern="^(development|staging|production)$")
    # Test-only flag. When true, infrastructure clients (e.g. Redis) use an
    # in-memory test double instead of connecting to real servers. Set ONLY by
    # the test harness (tests/conftest.py); defaults False so production/dev
    # behaviour is unchanged.
    TESTING: bool = False
    DEBUG: bool = False
    LOG_LEVEL: str = Field(default="INFO", pattern="^(DEBUG|INFO|WARNING|ERROR|CRITICAL)$")

    # Server
    BACKEND_HOST: str = "0.0.0.0"
    BACKEND_PORT: int = 8000
    # Browser origins allowed to call the API directly (CORS). The dashboard calls through its own
    # same-origin proxy, so this only matters for other browser clients. Comma-separated or a JSON list.
    ALLOWED_ORIGINS: Annotated[List[str], NoDecode] = ["http://localhost:3000", "http://localhost:8000"]

    @validator("ALLOWED_ORIGINS", pre=True)
    def split_origins(cls, v):
        if isinstance(v, str):
            text = v.strip()
            if text.startswith("["):
                return [str(o).strip().rstrip("/") for o in json.loads(text) if str(o).strip()]
            return [o.strip().rstrip("/") for o in text.split(",") if o.strip()]
        return v

    # Database
    POSTGRES_USER: str = "jarv"
    POSTGRES_PASSWORD: str = "jarv_password"
    POSTGRES_DB: str = "jarv"
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5432
    DATABASE_URL: Optional[PostgresDsn] = None
    DATABASE_POOL_SIZE: int = 20

    @validator("DATABASE_URL", pre=True)
    def assemble_db_connection(cls, v: Optional[str], values: dict) -> str:
        if isinstance(v, str) and v:
            return v
        return f"postgresql://{values.get('POSTGRES_USER')}:{values.get('POSTGRES_PASSWORD')}@{values.get('POSTGRES_HOST')}:{values.get('POSTGRES_PORT')}/{values.get('POSTGRES_DB')}"

    # Redis
    REDIS_HOST: str = "localhost"
    REDIS_PORT: int = 6379
    REDIS_DB: int = 0
    REDIS_URL: Optional[RedisDsn] = None
    REDIS_MAX_CONNECTIONS: int = 50

    @validator("REDIS_URL", pre=True)
    def assemble_redis_connection(cls, v: Optional[str], values: dict) -> str:
        if isinstance(v, str) and v:
            return v
        return f"redis://{values.get('REDIS_HOST')}:{values.get('REDIS_PORT')}/{values.get('REDIS_DB')}"

    # Security
    SECRET_KEY: str = Field(..., min_length=32)  # Required, minimum 32 characters
    JWT_SECRET_KEY: str = Field(default_factory=lambda: "")
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    SESSION_TIMEOUT_MINUTES: int = 60

    @validator("JWT_SECRET_KEY", pre=True)
    def set_jwt_secret(cls, v: Optional[str], values: dict) -> str:
        if v:
            return v
        return values.get("SECRET_KEY", "")

    # CORS
    CORS_ENABLED: bool = True

    # Rate Limiting
    RATE_LIMITING_ENABLED: bool = True
    RATE_LIMIT_PER_MINUTE: int = 60

    # LLM Providers
    # ANTHROPIC_API_KEY is the canonical Anthropic env var name; declared before
    # CLAUDE_API_KEY so the fallback validator below can read it from `values`.
    ANTHROPIC_API_KEY: Optional[str] = None
    CLAUDE_API_KEY: Optional[str] = None
    OPENAI_API_KEY: Optional[str] = None
    GEMINI_API_KEY: Optional[str] = None
    OLLAMA_BASE_URL: str = "http://localhost:11434"
    # Ollama counts as a provider only when switched on (a local server must be running).
    OLLAMA_ENABLED: bool = False
    OLLAMA_MODEL: str = "llama3.1"
    # Provider preference and failover order (Repair 12e). When an agent's model
    # belongs to a provider with no key, or that provider fails for an account
    # reason (no credit, bad key, rate limit, outage), the same tier of model on
    # the next configured provider is used.
    PROVIDER_ORDER: str = "claude,openai,gemini,ollama"
    OPENAI_MODEL: str = "gpt-6-luna"
    # How hard gpt-6-luna thinks when an agent works with tools (Responses API): none, low, medium, high,
    # xhigh or max. Without tools it answers at low effort.
    OPENAI_AGENT_REASONING_EFFORT: str = "medium"
    # The Verifier and the requirements step check rather than build, and think harder (Upgrade 2).
    OPENAI_VERIFIER_REASONING_EFFORT: str = "high"
    # How long the provider keeps a mission's cached prompt ("30m" or "12h"); empty uses the provider's default.
    # Only set it for models that accept prompt_cache_options (a cache_write_tokens figure in usage shows they do).
    OPENAI_PROMPT_CACHE_TTL: str = ""

    @validator("CLAUDE_API_KEY", pre=True)
    def claude_key_from_anthropic(cls, v: Optional[str], values: dict) -> Optional[str]:
        # Honor the standard ANTHROPIC_API_KEY when CLAUDE_API_KEY is unset/empty,
        # so either environment variable name configures the Claude provider.
        if v:
            return v
        return values.get("ANTHROPIC_API_KEY") or None

    # Local Runner
    RUNNER_TOKEN: str = Field(default="dev-runner-token")
    APPROVED_FOLDERS: List[str] = Field(default_factory=list)
    BANNED_FOLDERS: List[str] = Field(default_factory=list)

    # Workspace filesystem (real read-only inspection, scope-enforced).
    # WORKSPACE_HOST_ROOT is the host path prefix that operators type in commands;
    # WORKSPACE_CONTAINER_ROOT is where that prefix is mounted (read-only) inside
    # the backend container. The fs inspector translates host->container paths,
    # never writes, and only inspects paths inside this root.
    WORKSPACE_HOST_ROOT: str = Field(default="C:\\Users\\lilri\\OneDrive\\Desktop")
    WORKSPACE_CONTAINER_ROOT: str = Field(default="/host/workspaces")

    # Default LLM model used by the command pipeline (Claude is the primary provider).
    DEFAULT_MODEL: str = Field(default="claude-opus-5-5")
    # JAI's model tiers (Richard's choice). Hard thinking (missions, planning, the specialists, the Verifier) asks
    # for DEFAULT_MODEL, Claude Opus 5.5; if Anthropic cannot serve it (no credit, outage) the router moves to
    # OPENAI_REASONING_MODEL, GPT-6 Sol. Everything else (answers, summaries, reports, research write-ups,
    # scripts, the agents' routine analyses) runs on LIGHT_MODEL, GPT-6 Luna.
    MODEL_TIERS_ENABLED: bool = True
    LIGHT_MODEL: str = "gpt-6-luna"
    # The small model that chooses a specialist when no rule matches a brief (command/work_type.classify).
    ROUTER_MODEL: str = "claude-haiku-5-5"
    # The model that reads Richard's request before anything is decided: what kind of request it is, which mission,
    # workspace and agent it is about (command/understanding). If it cannot be reached the router model is asked,
    # and after that the word lists decide as before.
    UNDERSTANDING_ENABLED: bool = True
    UNDERSTANDING_MODEL: str = "gpt-6-luna"
    # The small model that writes the result card at the top of every mission report (command/result_card).
    CARD_MODEL: str = "claude-haiku-5-5"
    # How often (seconds) workflows are moved on when a step's mission has finished (core/councils, Celery beat).
    WORKFLOW_TICK_SECONDS: int = 60
    OPENAI_REASONING_MODEL: str = "gpt-6-sol"

    # Voicebox is an optional local service; the API remains disabled until
    # both its URL and a configured speech profile are provided.
    VOICEBOX_BASE_URL: Optional[str] = None
    VOICEBOX_PROFILE_ID: Optional[str] = None
    VOICEBOX_CONNECT_TIMEOUT_SECONDS: float = Field(default=3.0, gt=0, le=30)
    VOICEBOX_READ_TIMEOUT_SECONDS: float = Field(default=180.0, gt=0, le=600)
    VOICEBOX_MAX_AUDIO_BYTES: int = Field(default=25 * 1024 * 1024, gt=0, le=100 * 1024 * 1024)
    # Whisper size Voicebox transcribes with: base (fastest, least accurate), small, medium, large, turbo.
    VOICEBOX_STT_MODEL: Literal["base", "small", "medium", "large", "turbo"] = "small"
    WAKEWORD_MODEL_DIR: str = "/data/voice-models/sherpa-kws-gigaspeech"

    @validator("APPROVED_FOLDERS", pre=True)
    def parse_folders(cls, v):
        if isinstance(v, str):
            return [f.strip() for f in v.split(",") if f.strip()]
        return v or []

    @validator("BANNED_FOLDERS", pre=True)
    def parse_banned_folders(cls, v):
        if isinstance(v, str):
            return [f.strip() for f in v.split(",") if f.strip()]
        return v or []

    # Authority
    DEFAULT_AUTHORITY_LEVEL: int = Field(default=3, ge=1, le=7)
    AUTO_STAGING_DEPLOY: bool = False
    AUTO_PRODUCTION_REPAIR: bool = False

    # Swarm
    SWARM_ENABLED: bool = True
    MAX_SUBAGENTS_PER_WORKSPACE: int = 10
    MAX_SUBAGENTS_GLOBAL: int = 50
    SUBAGENT_TIMEOUT: int = 3600
    # Swarm limits (Repair 12e-3b). A workspace policy can only tighten these.
    SWARM_MAX_CONCURRENT: int = 5
    SWARM_MAX_SUBAGENTS_PER_SWARM: int = 10
    SWARM_MAX_TOTAL_SUBAGENTS: int = 50
    SWARM_MAX_COST_PER_SWARM: float = 5.0

    # Self-Evolution
    SELF_EVOLUTION_ENABLED: bool = True
    AUTO_APPROVE_SAFE_EVOLUTION: bool = False

    # Company Operator
    COMPANY_OPERATOR_ENABLED: bool = True

    # Self-Healing
    SELF_HEALING_ENABLED: bool = True

    # Mission runtime (Repair 12). Mode: celery | background | sync | deferred.
    # Empty means celery, or deferred inside the unit-test suite.
    MISSION_EXECUTION_MODE: str = ""
    MISSION_HEARTBEAT_SECONDS: float = 15.0
    MISSION_STALE_SECONDS: float = 120.0
    MISSION_QUEUE_STALE_SECONDS: float = 600.0
    MISSION_MAX_RECOVERIES: int = 2
    MISSION_RECOVERY_INTERVAL_SECONDS: float = 60.0

    # Observability (Repair 12b). When set, /metrics requires this bearer token.
    METRICS_TOKEN: str = ""
    # When set, Alertmanager must send this bearer token to /api/observability/alerts.
    # When empty, only private-network callers are accepted.
    ALERT_WEBHOOK_TOKEN: str = ""

    # Operations (Repair 12d). DOCKER_OPS_URL points at the restricted Docker
    # socket proxy (never the raw socket); empty disables container operations.
    DOCKER_OPS_URL: str = ""
    PROMETHEUS_URL: str = ""
    BACKUP_DIR: str = "/data/backups"
    BACKUP_INTERVAL_HOURS: float = 24.0
    # Company operating layer: the daily operating loop runs on this interval for
    # every active workspace with company mode enabled.
    COMPANY_LOOP_INTERVAL_HOURS: float = 24.0
    # Infrastructure money: fixed monthly costs as JSON ({"vps": 24, "domain": 1.2}), the
    # approved monthly budget, the monthly cost of one extra replica, and the replica ceiling.
    # Scaling beyond the budget or ceiling pauses for Richard.
    INFRA_FIXED_COSTS: str = ""
    INFRA_MONTHLY_BUDGET: float = 0.0
    INFRA_REPLICA_MONTHLY_COST: float = 0.0
    INFRA_MAX_REPLICAS: int = 5
    # Revenue and analytics adapters (read-only). Unset = disabled; JAI uses recorded data.
    STRIPE_SECRET_KEY: Optional[str] = None
    # Signing secret of the Stripe webhook endpoint (/api/revenue/{workspace}/stripe-webhook).
    STRIPE_WEBHOOK_SECRET: Optional[str] = None
    PLAUSIBLE_API_KEY: Optional[str] = None
    PLAUSIBLE_SITE_ID: Optional[str] = None
    PLAUSIBLE_URL: str = "https://plausible.io"
    APP_STORE_COUNTRY: str = "us"

    # Deployments to Richard's VPS over SSH (Repair 12e-2). The private key is
    # the base64 of a dedicated deploy key; the known-hosts line pins the
    # server's host key. See docs/DEPLOYMENT.md.
    DEPLOY_SSH_HOST: str = ""
    DEPLOY_SSH_USER: str = "deploy"
    DEPLOY_SSH_PORT: int = 22
    DEPLOY_SSH_PRIVATE_KEY: str = ""
    DEPLOY_SSH_KNOWN_HOSTS: str = ""
    DEPLOY_BASE_DIR: str = "/srv/jarv"
    DEPLOY_COMPOSE_COMMAND: str = "docker compose"

    # Logging and Monitoring
    AUDIT_LOGGING_ENABLED: bool = True
    BOUNDARY_REPORTING_ENABLED: bool = True
    LOG_RETENTION_DAYS: int = 90

    # Celery
    CELERY_BROKER_URL: Optional[str] = None
    CELERY_RESULT_BACKEND: Optional[str] = None
    CELERY_WORKER_CONCURRENCY: int = 4

    @validator("CELERY_BROKER_URL", pre=True)
    def set_celery_broker(cls, v: Optional[str], values: dict) -> str:
        # Follow REDIS_URL so the broker stays consistent with the cache
        # connection and is Docker-safe when REDIS_URL is overridden via env.
        # Always coerce to a plain string — Celery/Kombu cannot consume a
        # RedisDsn object. An explicit value is only used if REDIS_URL is unset.
        redis_url = values.get("REDIS_URL")
        if redis_url:
            return str(redis_url)
        if v:
            return str(v)
        return "redis://localhost:6379/0"

    @validator("CELERY_RESULT_BACKEND", pre=True)
    def set_celery_backend(cls, v: Optional[str], values: dict) -> str:
        # Follow REDIS_URL so the result backend stays consistent with the
        # cache connection and is Docker-safe when REDIS_URL is overridden via
        # env. Always coerce to a plain string — Celery/Kombu cannot consume a
        # RedisDsn object. An explicit value is only used if REDIS_URL is unset.
        redis_url = values.get("REDIS_URL")
        if redis_url:
            return str(redis_url)
        if v:
            return str(v)
        return "redis://localhost:6379/0"

    # Wave 3, research: JAI's own search engine (SearXNG, which asks Google, Bing, Brave, DuckDuckGo, Wikipedia,
    # GitHub and others at once, private to this computer) and its page reader (Crawl4AI, a headless browser
    # that renders JavaScript pages and returns their main content as Markdown). Empty turns either off; JAI then
    # searches DuckDuckGo directly and reads pages without rendering.
    SEARXNG_URL: str = "http://searxng:8080"
    # Search services with a free monthly allowance and no card on file (10 November: every engine SearXNG asks had
    # blocked JAI's home connection, and Bing searched only the first word). JAI asks them in SEARCH_ORDER and moves
    # to the next when one has no key, has used its allowance or is limiting requests; SearXNG and DuckDuckGo stay
    # as the last resort. Keys live only in apps/backend/.env. Exa: about 1,400-2,500 searches a month free;
    # Tavily: 1,000 a month free.
    EXA_API_KEY: Optional[str] = None
    TAVILY_API_KEY: Optional[str] = None
    SEARCH_ORDER: str = "exa,tavily,searxng"
    CRAWL4AI_URL: str = "http://crawl4ai:11235"
    CRAWL4AI_TOKEN: Optional[str] = None
    RESEARCH_TIMEOUT_SECONDS: float = Field(default=20.0, ge=3, le=120)
    # Wave 4a, images: JAI's ComfyUI with FLUX.1-schnell on the NVIDIA GPU (the "images" compose profile). Empty turns
    # image generation off.
    COMFYUI_URL: str = "http://comfyui:8188"
    # Video clips (30 November 2026): JAI's WanGP service on the NVIDIA GPU (the "clips" compose profile, created by the
    # installer and started only for a clip). Empty turns video clips off.
    WANGP_URL: str = "http://wangp:8790"
    # Video clips on a rented GPU (1 December 2026, Richard approved RunPod and pays by the hour): with his key in the
    # root .env, clips run on a RunPod GPU rented for that clip and given back when it is collected. CLIPS_RUNNER:
    # "auto" (rented when the key is set), "runpod" or "local". RUNPOD_GPUS: GPU type ids, in order of preference.
    # RUNPOD_DAILY_CAP_USD: no clip starts that could take the day's spending past it, and a rented GPU is given back
    # when the day reaches it. RUNPOD_MAX_CLIP_MINUTES: a rented GPU is given back after this long, whatever it does.
    # RUNPOD_VOLUME_GB: the network volume that keeps the video engine and its models between clips.
    RUNPOD_API_KEY: Optional[str] = None
    CLIPS_RUNNER: str = "auto"
    RUNPOD_GPUS: str = ("NVIDIA RTX PRO 6000 Blackwell Server Edition,NVIDIA H100 PCIe,NVIDIA A100-SXM4-80GB")
    RUNPOD_DAILY_CAP_USD: float = Field(default=10.0, ge=0, le=1000)
    RUNPOD_MAX_CLIP_MINUTES: int = Field(default=90, ge=10, le=600)
    RUNPOD_VOLUME_GB: int = Field(default=200, ge=50, le=4000)
    # Wave 4b-d: JAI's video maker (MoneyPrinterTurbo, the "content" profile), its natural voice for voiceovers
    # (Chatterbox), and Postiz for social drafts (the "social" profile; POSTIZ_API_KEY from Postiz's Settings >
    # Public API once Richard has created his account and connected his channels). Empty turns each off.
    MONEYPRINTER_URL: str = "http://moneyprinter:8090"
    CHATTERBOX_URL: str = "http://chatterbox:8770"
    POSTIZ_URL: str = "http://postiz:5000/api"
    POSTIZ_API_KEY: Optional[str] = None
    # Wave 5, code understanding: Serena's language servers (the "code" profile), read-only. Empty turns it off.
    SERENA_URL: str = "http://serena:9121"
    # Wave 6. JAI's model gateway: the services below call OpenAI only through it, with this token, inside the daily
    # spending limit and only for these models. No token turns the gateway off.
    JAI_GATEWAY_TOKEN: Optional[str] = None
    GATEWAY_MODELS: str = ("gpt-6-luna,gpt-6-sol,claude-opus-5-5,claude-sonnet-5-5,claude-haiku-5-5,"
                           "text-embedding-3-small")
    GATEWAY_UPSTREAM: str = "https://api.openai.com/v1"
    # Docling (the "docs" profile) turns PDFs, Word, PowerPoint, Excel and scanned pages into text.
    DOCLING_URL: str = "http://docling:5001"
    # JAI's browser (the "browser" profile, browser-use with Chromium): agents open pages, click and type.
    BROWSER_URL: str = "http://browser:8790"
    BROWSER_TOKEN: Optional[str] = None
    # JAI's knowledge service (the "knowledge" profile): Graphiti's knowledge graph and Mem0's memory of Richard.
    KNOWLEDGE_URL: str = "http://knowledge:8791"
    # promptfoo (the "evals" profile) checks JAI's prompts and every self-evolved agent instruction.
    PROMPTFOO_URL: str = "http://promptfoo:8792"
    PROMPTFOO_TOKEN: Optional[str] = None
    # Richard's JAI repository history, mounted read-only, so JAI can say what has been installed into it lately.
    JAI_REPO_GIT: str = "/repo/.git"
    KNOWLEDGE_TOKEN: Optional[str] = None
    # Outbound sales prospecting (Upgrade 6). Every message says who sends it and from where (UK PECR, US CAN-SPAM),
    # so nothing is sent until SALES_SENDER_NAME and SALES_SENDER_ADDRESS are set; every batch waits for Richard's
    # approval; at most SALES_DAILY_SEND_LIMIT a day, on weekdays 8am to 5pm in SALES_SEND_TIMEZONE.
    SALES_SENDER_NAME: str = ""
    SALES_SENDER_COMPANY: str = ""
    SALES_SENDER_ADDRESS: str = ""
    SALES_DAILY_SEND_LIMIT: int = Field(default=20, ge=0, le=500)
    SALES_SEND_TIMEZONE: str = "Europe/London"
    SALES_OUTBOX_INTERVAL_MINUTES: float = 15.0
    SALES_NOMINATIM_URL: str = "https://nominatim.openstreetmap.org/search"
    SALES_OVERPASS_URL: str = "https://overpass-api.de/api/interpreter"
    # Third-party skill packs (Superpowers, UI/UX Pro Max, Marketing Skills, No AI Slop, BRAG), each pinned to one
    # commit and cloned by scripts/skill-packs.sh into skill-packs/ (mounted read-only here and in the sandbox).
    SKILL_PACKS_DIR: str = "/data/skill-packs"
    SKILL_PACKS_ENABLED: bool = True
    # JAI's engineering sandbox (the "engineer" profile): the OpenHands Software Agent SDK runs each specialist's
    # work package with a full shell and file editor, every action checked by JAI first (POST /api/agent-gate/check)
    # and its model calls going through JAI's gateway. Empty URL or no token: specialists use JAI's own tool loop.
    OPENHANDS_URL: str = "http://openhands:8010"
    OPENHANDS_TOKEN: Optional[str] = None
    OPENHANDS_MAX_ITERATIONS: int = Field(default=80, ge=5, le=400)
    OPENHANDS_REASONING_EFFORT: str = "medium"
    # The sandbox's hands-on specialists (environment, builders, integration) work with Sonnet 5.5, half Opus's price;
    # the independent Verifier, and a specialist taking over a package that stopped, think with Opus 5.5 (OPENHANDS_MODEL).
    # Both go through JAI's gateway, and Sol takes over when Anthropic cannot serve them.
    # Richard, 10 November: speed and cost. Software (the builder and its Verifier) runs on Sonnet 5.5, half Opus's
    # price; Opus 5.5 (OPENHANDS_STUCK_MODEL) takes over only when a round of software work completed nothing.
    OPENHANDS_MODEL: str = "claude-sonnet-5-5"
    OPENHANDS_STUCK_MODEL: str = "claude-opus-5-5"
    OPENHANDS_SPECIALIST_MODEL: str = "claude-sonnet-5-5"
    # Research, sales, marketing and writing missions (and their check) run on Haiku 5.5: Luna's price, much better at
    # multi-step tool work. Without Anthropic, they run on OPENHANDS_RESEARCH_FALLBACK_MODEL (GPT-6 Luna), and on
    # Sonnet when neither can serve them.
    OPENHANDS_RESEARCH_MODEL: str = "claude-haiku-5-5"
    OPENHANDS_RESEARCH_FALLBACK_MODEL: str = "gpt-6-luna"
    OPENHANDS_RESEARCH_EFFORT: str = "low"
    # What one mission may spend on AI across all its rounds, re-queues included (US dollars). When it is reached the
    # mission stops, keeps its progress and reports; "carry on" starts a new allowance. 0 turns the cap off.
    MISSION_MAX_COST_USD: float = Field(default=12.0, ge=0, le=500)
    # 22 November: a video mission (OpenMontage, BRAG) may spend at most this across all its rounds and its check,
    # and runs on Sonnet (VIDEO_MODEL) at medium effort. A footage video had cost about £10 over three rounds.
    VIDEO_MISSION_MAX_COST_USD: float = Field(default=4.0, ge=0, le=100)
    VIDEO_MODEL: str = "claude-sonnet-5-5"
    # Richard, 22 November: "im the verifier when it comes to videos". A video's independent checker (a second agent
    # judging its stills) runs only when this is on; the maker still runs its own technical checks.
    VIDEO_INDEPENDENT_CHECK: bool = False
    OPENHANDS_FALLBACK_MODEL: str = "gpt-6-sol"
    # 24 November (audit batch 3): non-development work in the sandbox (a named skill's run, a builder acting as a
    # business or content specialist, their checks, and videos) runs as a Claude Agent SDK session there, with the
    # shell on and every tool call gated by JAI's sandbox rules; software builds stay on OpenHands. "... on OpenHands"
    # or "... on the Claude engine" in a brief chooses for that mission; "openhands" here puts that work back.
    SANDBOX_NON_DEV_ENGINE: str = "claude"
    SANDBOX_VIDEO_ENGINE: str = "claude"   # Richard, 24 November 02:39: videos move to the Claude SDK now
    # How long one model call of a Claude session in the sandbox may take before Claude Code retries it (its own
    # API_TIMEOUT_MS, default 10 minutes; a hung call stalled a mission for 8 minutes on 23 November), and how many
    # times it retries (CLAUDE_CODE_MAX_RETRIES, default 10).
    SANDBOX_CLAUDE_API_TIMEOUT_MS: int = Field(default=180000, ge=30000, le=600000)
    SANDBOX_CLAUDE_MAX_RETRIES: int = Field(default=3, ge=0, le=10)
    # The same for an OpenHands run (software builds, and videos until they move): one model call may take up to 5
    # minutes, retried twice (it was 10 minutes, retried 4 times: up to 50 minutes on one hung call). A build's model
    # call is not streamed, so it is given longer than a Claude session's.
    SANDBOX_BUILD_API_TIMEOUT_MS: int = Field(default=300000, ge=60000, le=600000)
    SANDBOX_BUILD_MAX_RETRIES: int = Field(default=2, ge=0, le=10)
    OPENHANDS_MAX_COST_PER_PACKAGE_USD: float = Field(default=6.0, gt=0, le=100)
    # The one builder (tier 2) works through a whole ledger in one session, so it gets more steps than a specialist;
    # the mission's own allowance (MISSION_MAX_COST_USD) still caps what it spends.
    OPENHANDS_BUILDER_MAX_ITERATIONS: int = Field(default=250, ge=20, le=400)

    # Voice
    VOICE_ENABLED: bool = False
    # Backends (Repair 12e-4c). auto = Voicebox when VOICEBOX_BASE_URL is set, otherwise the keyed
    # cloud service. STT: auto, voicebox, openai. TTS: auto, voicebox, elevenlabs, openai.
    STT_PROVIDER: str = "auto"
    TTS_PROVIDER: str = "auto"
    ELEVENLABS_API_KEY: Optional[str] = None
    ELEVENLABS_VOICE_ID: Optional[str] = None
    ELEVENLABS_MODEL_ID: str = "eleven_multilingual_v2"
    OPENAI_STT_MODEL: str = "whisper-1"
    # Fish Audio (Upgrade 7): a selectable British voice for the Pipecat conversation and spoken replies. The key
    # stays on the backend (the voice service reads it from this .env, read-only). FISH_VOICE_ID is the published
    # JARVIS-style voice; check its usage rights before using it in anything sold.
    FISH_API_KEY: Optional[str] = None
    FISH_VOICE_ID: str = "612b878b113047d9a770c069c8b4fdfe"
    FISH_MODEL: str = "s2.1-pro"
    OPENAI_TTS_MODEL: str = "tts-1"
    OPENAI_TTS_VOICE: str = "onyx"
    # Live conversation (OpenAI Realtime, speech to speech over WebRTC from the browser).
    OPENAI_REALTIME_MODEL: str = "gpt-realtime"
    OPENAI_REALTIME_VOICE: str = "cedar"
    OPENAI_REALTIME_TRANSCRIBE_MODEL: str = "gpt-4o-mini-transcribe"
    # Wave 2b: Talk with JAI on Pipecat (services/voice). pipecat = the Pipecat voice service first, with the
    # Realtime voice above as the fallback if it cannot be reached; realtime = the Realtime voice only.
    VOICE_ENGINE: str = "pipecat"
    VOICE_PIPELINE_PUBLIC_URL: str = "ws://localhost:8765/ws"
    VOICE_PIPELINE_MODEL: str = "gpt-6-luna"
    # JAI's speaking voice. kokoro = Kokoro, open source, run in the voice service on this computer (free),
    # British English with a British voice: bm_george, bm_daniel, bm_lewis, bm_fable (men) or bf_emma, bf_isabella,
    # bf_alice, bf_lily (women). openai = OpenAI text-to-speech (paid) with VOICE_PIPELINE_TTS_VOICE.
    # chatterbox = Chatterbox Turbo (open source, natural speech, on the GPU) in the voice of a reference clip in the
    # jai_voice_refs volume (george: made from Kokoro's British bm_george); Kokoro is its fallback.
    # fish = Fish Audio (paid, streamed, Upgrade 7) in the voice FISH_VOICE_ID; without FISH_API_KEY it is Kokoro.
    # How hard the brain voice thinks before answering (none, low, medium): low follows JAI's rules reliably and
    # still answers in about a second. The transcriber: gpt-transcribe is OpenAI's most accurate.
    # No reasoning pass before a spoken reply: it is the largest wait before JAI starts talking.
    VOICE_PIPELINE_REASONING: str = "none"
    VOICE_PIPELINE_STT_MODEL: str = "gpt-transcribe"
    VOICE_PIPELINE_TTS: str = "chatterbox"
    VOICE_PIPELINE_CHATTERBOX_VOICE: str = "george"
    # Chatterbox's voice folder, read-only, with the voice library's library.json (app/core/creative/voice_library).
    VOICE_LIBRARY_DIR: str = "/srv/voices"
    VOICE_PIPELINE_KOKORO_VOICE: str = "bm_george"
    VOICE_PIPELINE_SPEED: float = Field(default=1.0, ge=0.5, le=2.0)
    VOICE_PIPELINE_TTS_MODEL: str = "gpt-4o-mini-tts"
    VOICE_PIPELINE_TTS_VOICE: str = "fable"
    # Output budget for one agent turn; a whole document written through write_file needs room.
    AGENT_MAX_OUTPUT_TOKENS: int = Field(default=16000, ge=1024, le=128000)
    # How long one agent command may run. Builds, tests, installs and a project's own verify task (Terraform,
    # Helm and test suites together) take minutes, so they get the long limit; everything else the short one.
    # Wave 1, cost control: the most JAI may spend on AI (text models and the live voice) in one London day, in
    # US dollars. When reached, missions pause and the live voice stops until it is raised or the day turns over.
    # 0 turns the cap off (the spend is still measured).
    DAILY_SPEND_LIMIT_USD: float = Field(default=10.0, ge=0, le=10000)
    AGENT_COMMAND_TIMEOUT_SECONDS: int = Field(default=120, ge=10, le=3600)
    AGENT_LONG_COMMAND_TIMEOUT_SECONDS: int = Field(default=900, ge=60, le=7200)
    # Missions are run by a team: the orchestrator plans work packages, specialist agents (sub-agents of the
    # mission's lead, recorded on the Swarm page) do them in parallel, and an integration lead builds, tests and
    # hands the whole to the independent Verifier. How many specialists work at once, how many packages one round
    # may have, and how many 8-step rounds each specialist gets.
    MISSION_TEAM_ENABLED: bool = True
    # A specialist's mission (marketing, sales, partnerships, research, content, business, finance, legal, support)
    # is run by that role's own agent in JAI, with its trade's tools, not by the software builder in the coding
    # sandbox (command/role_mission; Richard, 10 November). Luna researches well for little, as in Plexecute;
    # Sonnet takes a round over when the last one completed nothing. Each such mission stops at its own allowance.
    ROLE_AGENTS_ENABLED: bool = True
    # A short request that needs several agents ("launch X: research, then the plan, then the posts") is split by
    # the Orchestrator into steps, each done by its own agent, on the workflow engine (councils/planner).
    ORCHESTRATED_MISSIONS_ENABLED: bool = True
    # The engine a specialist's mission does its work on (command/claude_engine): "claude", the Claude Agent SDK
    # (Claude Code's agent loop, skills, sub-agents and hooks, with JAI's own tools, gates and checks around it), or
    # "jai", JAI's own loop. Without the SDK or an Anthropic key, JAI's own loop runs, whatever this says.
    MISSION_ENGINE: str = "claude"
    CLAUDE_ENGINE_MODEL: str = "claude-sonnet-5-5"
    # With the Claude engine on, every step of a mission around the work (reading the request, the independent
    # check, the report, the debrief, the business tools' small steps) runs on Claude too: this one for light work
    # (15 November: the check on GPT-6 Luna hung for 45 minutes on a dropped OpenAI connection).
    CLAUDE_LIGHT_MODEL: str = "claude-haiku-5-5"
    # The workers a specialist hands parts of its job to in the Claude engine (Claude Code sub-agents): this model
    # (empty: CLAUDE_LIGHT_MODEL), while the specialist leading the job and the independent check stay on
    # CLAUDE_ENGINE_MODEL. Up to CLAUDE_WORKERS_AT_ONCE run at the same time (Claude Code's own default is 20); the
    # mission's spending limit covers them all together (the Agent SDK counts every worker's calls against it).
    CLAUDE_WORKER_MODEL: str = ""
    CLAUDE_WORKERS_AT_ONCE: int = Field(default=20, ge=1, le=20)
    # The independent check has this long, all its calls together, before the work is reported unchecked.
    VERIFIER_MAX_SECONDS: int = 600
    # Each engine mission's Claude Code folder (session transcripts, skill links), kept beside the code so a restart
    # keeps it (git-ignored).
    JAI_SESSIONS_DIR: str = "/app/.jai-sessions"
    # ECC's own learning system, unchanged from affaan-m/ECC: its hooks record each session, its continuous-learning-v2
    # observer (Haiku, in the background) turns what it sees into instincts, and its session-start hook hands each new
    # session the workspace's instincts and the last sessions' summaries. Kept here (git-ignored) so a restart keeps it.
    ECC_LEARNING_ENABLED: bool = True
    ECC_LEARNING_DIR: str = "/app/.jai-learned"
    # ECC hooks made for a developer at a desk that do not fit an unattended mission (switched off by ECC's own
    # ECC_DISABLED_HOOKS): its formatter and type check at every stop, its plan canvas, desktop notifications, its
    # fact-forcing gate on edits and commands (24 November: in the sandbox it held up a video session's first
    # commands until the agent switched it off itself) and its health check of MCP servers (JAI's tools run inside
    # the session).
    ECC_DISABLED_HOOKS: str = ("stop:format-typecheck,post:quality-gate,stop:check-console-log,stop:desktop-notify,"
                               "session-start:plan-canvas-sessions,stop:plan-canvas-pending,"
                               "pre:edit-write:gateguard-fact-force,pre:powershell:gateguard-fact-force,"
                               "pre:bash:gateguard-fact-force,"
                               "pre:mcp-health-check,post:mcp-health-check,pre:write:doc-file-warning")
    ROLE_AGENT_MODEL: str = "gpt-6-luna"
    ROLE_AGENT_STUCK_MODEL: str = "claude-sonnet-5-5"
    ROLE_MISSION_MAX_COST_USD: float = Field(default=2.5, ge=0, le=100)
    # After each round of a role's mission the agent that did it writes what it learned (command/debrief): filed
    # under its own role, used once grounded, through the self-evolution safety guard.
    MISSION_DEBRIEF_ENABLED: bool = True
    DEBRIEF_MODEL: str = ""  # empty: the role agents' own model
    ROLE_STEPS_PER_ROUND: int = Field(default=15, ge=4, le=60)
    MISSION_PARALLEL_AGENTS: int = Field(default=4, ge=1, le=16)
    MISSION_MAX_PACKAGES: int = Field(default=10, ge=2, le=40)
    MISSION_PACKAGE_ROUNDS: int = Field(default=2, ge=0, le=8)
    # Spoken replies are stored here for their owner and pruned after the retention period.
    VOICE_AUDIO_DIR: str = "/data/voice-audio"
    VOICE_AUDIO_RETENTION_HOURS: float = 24.0

    # Email (app/core/business/mailer.py): SMTP sends one message per recipient after approval;
    # IMAP is read-only (support inbox sync, the agents' email_read and email_search tools).
    SMTP_HOST: Optional[str] = None
    SMTP_PORT: int = 587
    SMTP_USER: Optional[str] = None
    SMTP_PASSWORD: Optional[str] = None
    SMTP_FROM: Optional[str] = None
    IMAP_HOST: Optional[str] = None
    IMAP_PORT: int = 993
    IMAP_USER: Optional[str] = None
    IMAP_PASSWORD: Optional[str] = None
    IMAP_FOLDER: str = "INBOX"
    # Where JAI notifies Richard: his own address (defaults to the signed-in operator, then
    # SMTP_FROM) and an optional https webhook (Slack, Discord, ntfy).
    NOTIFY_EMAIL: Optional[str] = None
    NOTIFY_WEBHOOK_URL: Optional[str] = None
    # Slack (app/tools/company/slack.py): the bot token switches Slack on; message search needs a user token.
    SLACK_BOT_TOKEN: Optional[str] = None
    SLACK_USER_TOKEN: Optional[str] = None

    # External Services
    SENTRY_DSN: Optional[str] = None
    GITHUB_TOKEN: Optional[str] = None
    UNSPLASH_ACCESS_KEY: Optional[str] = None
    PEXELS_API_KEY: Optional[str] = None

    # Backup
    AUTO_BACKUP_ENABLED: bool = True
    BACKUP_SCHEDULE: str = "0 2 * * *"
    BACKUP_RETENTION_DAYS: int = 30

    # Feature Flags
    EXPERIMENTAL_FEATURES: bool = False

    # Development
    HOT_RELOAD: bool = False
    DEBUG_TOOLBAR: bool = False
    SEED_TEST_DATA: bool = False

    @property
    def is_production(self) -> bool:
        """Check if running in production"""
        return self.ENVIRONMENT == "production"

    @property
    def is_development(self) -> bool:
        """Check if running in development"""
        return self.ENVIRONMENT == "development"

    @property
    def is_staging(self) -> bool:
        """Check if running in staging"""
        return self.ENVIRONMENT == "staging"


# Global settings instance
settings = Settings()


def missions_on_claude() -> bool:
    """The Claude engine is on and has a key: a mission's every model call runs on Claude (never in tests, which
    keep the models their tests name)."""
    if getattr(settings, "TESTING", False):
        return False
    on = str(getattr(settings, "MISSION_ENGINE", "") or "").strip().lower() == "claude"
    return on and bool(getattr(settings, "ANTHROPIC_API_KEY", "") or getattr(settings, "CLAUDE_API_KEY", ""))


def light_model() -> str:
    """The model for light work: CLAUDE_LIGHT_MODEL when missions run on Claude, LIGHT_MODEL otherwise."""
    if missions_on_claude():
        return str(getattr(settings, "CLAUDE_LIGHT_MODEL", "") or "claude-haiku-5-5")
    return str(getattr(settings, "LIGHT_MODEL", "") or "gpt-6-luna")


def mission_model() -> str:
    """The model for a mission's own thinking (the check, the report, reading the request): CLAUDE_ENGINE_MODEL when
    missions run on Claude, ROLE_AGENT_MODEL otherwise."""
    if missions_on_claude():
        return str(getattr(settings, "CLAUDE_ENGINE_MODEL", "") or "claude-sonnet-5-5")
    return str(getattr(settings, "ROLE_AGENT_MODEL", "") or "gpt-6-luna")


# Export for convenience
__all__ = ["settings", "Settings", "missions_on_claude", "light_model", "mission_model"]
