"""Shared defaults for collection and detection."""

SKIP_IF_NEWER_HOURS = 2.5
ESTABLISHED_MIN_STARS = 500
ESTABLISHED_PUSHED_DAYS = 7
STALE_WARN_HOURS = 7

MIN_GAIN_24H = 20
FOR_YOU_MIN_GAIN_24H = 5
BASELINE_K = 5
ACCELERATION_THRESHOLD = 5.0
BREAKOUT_HOLD_HOURS = 6
MAX_HOLD_GAP_HOURS = 12
MIN_WINDOW_HOURS = 18
MAX_WINDOW_HOURS = 36
STAGE_SPARK_MAX = 100
STAGE_RISING_MAX = 1000
CANDIDATE_LIMIT = 300
# Alerts from one run with nearly the same stars and gain are labelled as a group on the site.
BURST_MIN_ALERTS = 100
BURST_STAR_SPREAD = 0.15
BURST_GAIN_SPREAD = 0.25
# Repositories created minutes apart with nearly the same stars are listed without links.
TWIN_MIN_REPOS = 3
TWIN_CREATED_MINUTES = 10
LIFETIME_BASELINE_MAX_DAYS = 30  # older repos need 72 h of own history for a baseline

# AI judge (WP5). Prices are USD per million tokens from the model's price list.
JUDGE_MODEL = "claude-haiku-5-5"
JUDGE_PROMPT_VERSION = 1
JUDGE_EFFORT = "low"
JUDGE_MAX_TOKENS = 2048  # includes the model's thinking tokens
JUDGE_PER_RUN = 40  # model calls per run; cached repos do not count
JUDGE_README_FETCHES_PER_RUN = 120
README_EXCERPT_CHARS = 6000
AI_DAILY_BUDGET_USD = 0.50
JUDGE_RUN_ALLOWANCE_USD = 0.10  # granted to one Actions run before it starts
JUDGE_RETRIES_AFTER_TRUNCATION = 1
JUDGE_FAILURES_IN_A_ROW = 3  # API errors in a row that end a run as failed
MODEL_PRICES = {"claude-haiku-5-5": (0.10, 0.50)}
CACHE_WRITE_FACTOR = 1.25
CACHE_READ_FACTOR = 0.10
CATEGORIES = (
    "developer-tool", "library", "framework", "ai-model-or-agent", "infrastructure",
    "security", "data", "application", "learning-resource", "list-or-docs", "other",
)
SUBSTANCE = ("real-tool", "library", "thin-wrapper", "demo", "list-or-docs", "hype", "unclear")
FOR_YOU_MIN_FIT = 60  # AI-estimated fit needed to appear in the For you lane

# Coordinated groups (groups.py): this many hardly forked repos with one birthday, one language and nearly equal stars.
GROUP_MIN_REPOS = 30
GROUP_MIN_STARS = 50
GROUP_STAR_SPREAD = 0.2
GROUP_MAX_FORK_RATIO = 0.01
