"""Settings, read from environment variables so nothing secret is written in code."""
import os
from dataclasses import dataclass, field
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent

VERSION = "8.10.17"      # shown in the admin header and by /api/health, so a stale page can be spotted


@dataclass
class Settings:
    db_path: str = ""
    admin_passcode: str = ""          # empty = the admin page is switched off. There is no default passcode.
    product_name: str = "SHEworks"
    role_word: str = "advisor"        # "advisor" or "coach": still undecided with the sponsor
    human_after: int = 3            # "talk to a person" is offered from this message onwards (not too soon)
    human_contact: str = ""         # how to reach a person, e.g. an email or a link; empty shows a prototype placeholder
    llm_provider: str = "none"        # none | openai_compatible | anthropic | fake
    llm_model: str = ""
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_timeout: int = 30           # seconds; a model running on a laptop or Codespace processor may need 90 or more
    composer: str = "template"        # template | llm   (the library answer is always built from retrieved passages)
    session_minutes: int = 120
    max_question_chars: int = 1500
    ask_per_minute: int = 30
    login_failures_allowed: int = 5
    login_lock_seconds: int = 300
    metrics_enabled: bool = True      # anonymous counts and star ratings (no cookies, no identifiers, no question text)
    metrics_db_path: str = ""         # default: metrics.db next to the library file
    metrics_min_cell: int = 5         # reports hide any group smaller than this
    metrics_retention_days: int = 365
    rating_token_minutes: int = 120   # how long after an answer it can still be rated
    rate_per_minute: int = 20
    retraction_check: str = "off"           # off: the prototype never goes online; the button opens Crossref in the reviewer's browser. crossref: the server asks Crossref
    publish_rules: str = "warn"            # warn: Future17's rules are warnings, nothing blocks (8.10.7); future17: they stop publishing; basic: not checked
    rating_secret: str = ""           # optional; set it if you run more than one copy of the app
    demo_content: bool = True         # fill an EMPTY library with the invented demo passages (DEMO_CONTENT=off to skip)
    content_dir: str = ""             # folder holding sources.csv, inbox/ and packs/ (default: content/ in the project)
    min_score: float = 0.05           # tiny floor: the topic-word check does the real filtering, and small libraries give small scores
    top_k: int = 4
    # 8.10.8: community stories shared from the /share page
    story_publish: str = "no_human"   # 8.10.18: no_human (default): no person is in the loop. Code replaces every flagged identifying detail
                                      # with general words, checks the result again, and either publishes at once or sends it back to her
                                      # to change: nothing ever waits for the team. review: a person reads every story before it is
                                      # published. auto: a story that passes every check goes live at once; anything in doubt waits for the
                                      # team. Testing (the Samaran study) found automatic checks miss some job titles and events that can
                                      # identify someone, so no_human relies on the automatic replacements, her own answer to "could
                                      # someone recognise you?", and readers' reports after publication.
    story_review_days: int = 7        # 8.10.13: how often the team reviews waiting stories (weekly by default). Shown to contributors, and
                                      # used to mark stories as due. The wait is also a safeguard: a story published a week or more later
                                      # is harder to link to a recent event at work.
    story_sensitive: str = "review"   # review: health, pregnancy, religion and similar always go to the team; consent: explicit consent is enough
    story_ai: str = "local"           # local: a model may summarise only if it runs on this computer; any; off
    story_key: str = ""               # Fernet key for stories waiting for review; empty = a key file next to the library
    story_retention_days: int = 30    # a story still waiting after this many days is deleted
    story_per_hour: int = 6           # checks and submissions per hour from one address
    pii_detector: str = "auto"        # 8.10.13: auto (default): Microsoft Presidio on top of the built-in rules when it is installed, the built-in
                                      # rules alone when not; presidio: the same, stated explicitly; builtin: never use Presidio. English only for now.
    story_confirm_days: int = 14      # a story the team changed waits this long for her approval, then is deleted
    story_reports_to_hide: int = 3
    import_publish: str = "review"    # 8.10.14: review (default): uploads are drafts; the team publishes them, or ticks "publish on import".
                                      # auto: a template row that passes every check, including a model's, is published. Set per
                                      # upload, or IMPORT_PUBLISH=auto for a deployment that wants the old behaviour.
    extra: dict = field(default_factory=dict)


def load(**overrides) -> Settings:
    e = os.environ.get
    s = Settings(
        db_path=e("SHEWORKS_DB", str(BASE / "data" / "library.db")),
        admin_passcode=e("ADMIN_PASSCODE", ""),
        product_name=e("PRODUCT_NAME", "SHEworks"),
        role_word=e("ROLE_WORD", "advisor"),
        llm_provider=e("LLM_PROVIDER", "none"),
        llm_model=e("LLM_MODEL", ""),
        llm_base_url=e("LLM_BASE_URL", ""),
        human_after=max(1, int(e("HUMAN_HANDOFF_AFTER", "3") or 3)),
        ask_per_minute=max(1, int(e("ASK_PER_MINUTE", "30") or 30)),
        human_contact=e("HUMAN_CONTACT", ""),
        llm_api_key=e("LLM_API_KEY", ""),
        llm_timeout=max(5, min(600, int(e("LLM_TIMEOUT", "30") or 30))),
        composer=e("COMPOSER", "template"),
        retraction_check="crossref" if e("RETRACTION_CHECK", "off").strip().lower() == "crossref" else "off",
        publish_rules=(lambda v: v if v in ("basic", "warn", "future17") else "warn")(e("PUBLISH_RULES", "warn").strip().lower()),
        metrics_enabled=e("METRICS", "on").lower() not in ("off", "0", "false", "no"),
        rating_secret=e("RATING_SECRET", ""),
        metrics_min_cell=int(e("METRICS_MIN_GROUP", "5")) if e("METRICS_MIN_GROUP", "5").isdigit() and int(e("METRICS_MIN_GROUP", "5")) >= 1 else 5,
        demo_content=e("DEMO_CONTENT", "on").lower() not in ("off", "0", "false", "no"),
        story_publish=(lambda v: v if v in ("no_human", "auto", "review") else "no_human")(e("STORY_PUBLISH", "no_human").strip().lower()),   # 8.10.18
        story_review_days=max(1, min(30, int(e("STORY_REVIEW_DAYS", "7")) if e("STORY_REVIEW_DAYS", "7").isdigit() else 7)),
        story_sensitive="consent" if e("STORY_SENSITIVE", "review").strip().lower() == "consent" else "review",
        story_ai=(lambda v: v if v in ("local", "any", "off") else "local")(e("STORY_AI", "local").strip().lower()),
        story_key=e("STORY_KEY", ""),
        story_retention_days=max(1, min(365, int(e("STORY_RETENTION_DAYS", "30")) if e("STORY_RETENTION_DAYS", "30").isdigit() else 30)),
        story_per_hour=max(1, int(e("STORY_PER_HOUR", "6")) if e("STORY_PER_HOUR", "6").isdigit() else 6),
        pii_detector=(lambda v: v if v in ("auto", "presidio", "builtin") else "auto")(e("PII_DETECTOR", "auto").strip().lower()),
        story_confirm_days=max(1, min(60, int(e("STORY_CONFIRM_DAYS", "14")) if e("STORY_CONFIRM_DAYS", "14").isdigit() else 14)),
        import_publish="auto" if e("IMPORT_PUBLISH", "review").strip().lower() == "auto" else "review",
        story_reports_to_hide=max(1, int(e("STORY_REPORTS_TO_HIDE", "3")) if e("STORY_REPORTS_TO_HIDE", "3").isdigit() else 3),
    )
    for k, v in overrides.items():
        setattr(s, k, v)
    if not s.metrics_db_path:
        s.metrics_db_path = e("SHEWORKS_METRICS_DB") or str(Path(s.db_path).with_name("metrics.db"))
    if not s.content_dir:
        s.content_dir = e("SHEWORKS_CONTENT") or str(BASE / "content")
    return s
