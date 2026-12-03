"""The web app: the chat page, the passcode-protected admin page for the two libraries (verified research and community experiences), and their JSON APIs."""
import hashlib
import hmac
import json
import os
import secrets
import sys
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

MAX_BODY = 64 * 1024        # bytes: far more than the longest question and ten earlier messages; larger requests are refused unread
from urllib.parse import urlparse

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import textnorm, vocab, config, db, escalation, ingest, llm as llm_mod, pay, suggest, stories, storycheck, records
from .metrics import Metrics, RatingTokens
from .orchestrator import McpLibrary, Orchestrator

STATIC = Path(__file__).parent / "static"
COOKIE = "sw_admin"
CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


class Headers(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        r = await call_next(request)
        r.headers["Content-Security-Policy"] = CSP
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["Referrer-Policy"] = "no-referrer"
        r.headers["X-Frame-Options"] = "DENY"
        if request.url.path.startswith("/api/"):
            r.headers["Cache-Control"] = "no-store"
        else:                                                   # pages, scripts and styles: always ask the server, so an upgrade shows at once (an unchanged file costs one tiny reply)
            r.headers["Cache-Control"] = "no-cache"
        return r


def _json(data, status=200):
    return JSONResponse(data, status_code=status)


def create_app(settings=None, llm=None, start_mcp=True):
    s = settings or config.load()
    db.init(s.db_path)
    ingest.load_topics(s.content_dir, s.db_path)                       # topic keywords and starter questions
    for r in ingest.load_packs(s.content_dir, s.db_path):          # saved, curated content: loaded before anything else
        if r.get("problems"):
            print(f"Content pack {r['file']}: {len(r['problems'])} passage(s) were not loaded. Run: python -m app.ingest packs", file=sys.stderr)
    if s.demo_content:
        db.seed_if_empty(s.db_path)                                  # only fills a library that is still empty
    st = SimpleNamespace(sessions={}, failures=defaultdict(list), asks=defaultdict(deque), orch=None, lib=None,
                         llm=llm or llm_mod.build(s))

    _c = db.connect(s.db_path)
    escalation.seed_if_needed(_c)
    stories.init(_c)                                                  # 8.10.8: community stories and suggested resources
    records.init(_c)                                                  # 8.10.12: uploaded Future17 templates
    stories.purge(_c)
    _c.close()
    st.esc = escalation.Matcher(s.db_path)
    st.metrics, st.rates = None, defaultdict(deque)
    st.reports_rate, st.reported = defaultdict(deque), set()      # reports: rate limit, and one report per answer and reason
    st.tokens = RatingTokens(s.rating_token_minutes * 60, s.rating_secret or None)
    if s.metrics_enabled:
        try:
            m = Metrics(s)
            m.init(); m.purge(); st.metrics = m
        except Exception as e:
            print("Counting and ratings are OFF: could not open the counts file (" + type(e).__name__ + ").", file=sys.stderr)

    @asynccontextmanager
    async def lifespan(app):
        if start_mcp:
            st.lib = McpLibrary(s)
            await st.lib.start()
            st.orch = Orchestrator(s, st.lib, st.llm, st.esc)
            st.preview = Orchestrator(config.load(**{**s.__dict__, "composer": "template"}), st.lib, llm_mod.NoLLM(), st.esc)
        yield
        if st.lib:
            await st.lib.stop()

    def ip(request):
        return request.client.host if request.client else "unknown"

    def conn():
        return db.connect(s.db_path)

    # ---------- public
    async def index(request):
        return FileResponse(STATIC / "chat.html")

    async def admin_page(request):
        return FileResponse(STATIC / "admin.html")

    # ---------------------------------------------------------------- 8.10.8: community stories and suggested resources
    async def share_page(request):
        return FileResponse(STATIC / "share.html")

    async def sitemap_page(request):
        return FileResponse(STATIC / "sitemap.html")

    st.story_rate = defaultdict(deque)

    def _limited(request, kind, per_hour):
        """True if this address has used its allowance for this kind of request in the last hour. Addresses are held in memory only."""
        now, q = time.time(), st.story_rate[(kind, ip(request))]
        while q and q[0] < now - 3600:
            q.popleft()
        if len(q) >= per_hour:
            return True
        q.append(now)
        return False

    async def story_form(request):
        return _json({"sections": [{"key": k, "label": l, "hint": h, "required": r, "max": m} for k, l, h, r, m in stories.SECTIONS],
                      "approach_labels": dict(stories.APPROACHES), "outcome_labels": dict(stories.OUTCOMES),
                      "approaches": [{"key": k, "label": l} for k, l in stories.APPROACHES], "outcomes": [{"key": k, "label": l} for k, l in stories.OUTCOMES],
                      "countries": stories.COUNTRIES, "themes": [{"key": k, "label": v[0]} for k, v in vocab.THEMES.items()],
                      "topics": [{"key": t, "label": t.replace("_", " ").capitalize(), "theme": k, "theme_label": v[0]}
                                 for k, v in vocab.THEMES.items() for t in v[1]],
                      "resource_types": [{"key": k, "label": l} for k, l in stories.RESOURCE_TYPES],
                      "publish": ("no_human" if stories.no_human(s) else
                                  "review" if (s.story_publish == "review" or s.publish_rules == "future17") else "auto"),
                      "review_days": s.story_review_days,                          # 8.10.13: shown on the share page
                      "sensitive": s.story_sensitive, "retention_days": s.story_retention_days, "product": s.product_name,
                      # 8.10.14: a local model is available to draft the template fields from her anonymised story; with no
                      # local model she fills them in herself, so the form shows them instead
                      "drafting": bool(getattr(st.llm, "available", False)) and s.story_ai != "off"
                                 and (s.story_ai != "local" or suggest.is_local(s))})

    async def _prepare(request, draft=True):
        body, err = await _read_json(request)
        if err:
            return None, None, err
        form, errors = stories.read_form(body if isinstance(body, dict) else {})
        if errors:
            return None, None, _json({"error": errors[0], "errors": errors}, 400)
        found = await st.orch.topic_for(form["sections"]["happened"]) if st.orch else ""
        cues = st.orch.topic_cues if st.orch else {}
        prep = stories.prepare(form, cues, st.esc, found, settings=s)                    # layer 1, and the rules' checks
        review = await storycheck.model_review(st.llm, prep["sections"], s)               # layer 2: the model reads only masked text
        if review:
            stories.add_model_review(prep, review)
        if draft:                                   # 8.10.14: narrative first — a local model drafts the fields she did not give,
            prep = await stories.draft_template(st.llm, prep, s)   # from the anonymised story only; on submit her preview is final
        if not prep["provided"].get("summary") and not prep["drafted"].get("summary"):
            by = await stories.model_summary(st.llm, prep, s)      # only when neither she nor the draft wrote the summary
            if by:
                prep["summary"], prep["summary_by"] = by[0], by[2]
                if not prep["provided"].get("title") and not prep["drafted"].get("title"):
                    prep["title"] = by[1]
        if stories.no_human(s):                     # 8.10.18: no person in the loop. Done here, on the server, for the preview AND again
            prep = stories.auto_generalise(prep)   # on submit, so what is published never depends on what the browser sent back
            prep["personal_left"] = stories.leftover_personal(prep, s)
        return body, prep, None

    async def story_check(request):
        """She sees exactly what would be published. Nothing is stored at this step."""
        if not _origin_ok(request):
            return _json({"error": "request refused"}, 403)
        if _limited(request, "check", s.story_per_hour * 4):
            return _json({"error": "too many checks from here in the last hour, please try again later"}, 429)
        body, prep, err = await _prepare(request)
        if err:
            return err
        c = body.get("consents") if isinstance(body.get("consents"), dict) else {}
        decision, reasons = storycheck.decide(prep, {"special": c.get("special") is True, "recognisable": c.get("recognisable")}, s)   # layer 3
        return _json({**prep, "decision": decision, "will": {"pass": "publish", "hold": "review", "decline": "decline"}[decision],
                      "reasons": reasons, "stored": False})

    async def story_submit(request):
        if not s.admin_passcode and (s.story_publish == "review" or s.publish_rules == "future17"):
            return _json({"error": "stories can't be received yet: the team's review page is switched off"}, 503)
        if not _origin_ok(request):
            return _json({"error": "request refused"}, 403)
        if _limited(request, "submit", s.story_per_hour):
            return _json({"error": "too many stories from here in the last hour, please try again later"}, 429)
        body, prep, err = await _prepare(request, draft=False)      # 8.10.14: on submit her preview is final — nothing is re-drafted
        if err:
            return err
        c = body.get("consents") if isinstance(body.get("consents"), dict) else {}
        consents = {k: c.get(k) is True for k in ("publish", "own", "special")}
        consents["recognisable"] = c.get("recognisable") if c.get("recognisable") in ("no", "unsure", "yes") else None
        if not (consents["publish"] and consents["own"]):
            return _json({"error": "please confirm that this is your own experience and that it may be added to the library"}, 400)
        if not consents["recognisable"]:
            return _json({"error": "please answer whether someone could recognise you, or anyone else, from your story", "needs": "recognisable"}, 400)
        if prep["sensitive"] and not consents["special"]:
            return _json({"error": "Your story mentions " + ", ".join(prep["sensitive"]) + ". Tick the box to give your explicit consent, "
                                   "or remove those details, before sending it.", "needs": "special"}, 400)
        decision, reasons = storycheck.decide(prep, consents, s)                          # layer 3, on the server, again
        if decision == "decline":
            return _json({"error": "Your story can't be published as it is, because " + "; ".join(reasons) + ". Please change it, then check it again.",
                          "decision": "decline", "reasons": reasons}, 400)
        cn = conn()
        try:
            out = stories.submit(cn, settings=s, prep=prep, consents=consents, summary_by=prep["summary_by"], reasons=reasons)
        finally:
            cn.close()
        if out["status"] == "declined":                 # 8.10.18: no_human mode never keeps a story it can't publish
            return _json({"error": "Your story can't be published as it is, because " + "; ".join(out["reasons"]) + ". Please change it, then check it again.",
                          "decision": "decline", "reasons": out["reasons"]}, 400)
        return _json({"status": out["status"], "code": out["code"], "reasons": out["reasons"], "passage_id": out.get("passage_id"),
                      "retention_days": s.story_retention_days})

    async def story_withdraw(request):
        if not _origin_ok(request):
            return _json({"error": "request refused"}, 403)
        if _limited(request, "withdraw", 20):
            return _json({"error": "too many attempts from here, please try again later"}, 429)
        body, err = await _read_json(request)
        if err:
            return err
        code = body.get("code") if isinstance(body, dict) else None
        if not isinstance(code, str) or not (8 <= len(code.strip()) <= 40):
            return _json({"error": "enter the code you were given"}, 400)
        cn = conn()
        try:
            found = stories.withdraw(cn, code)
        finally:
            cn.close()
        return _json({"ok": True, "deleted": found} if found else {"ok": False, "error": "no story was found with that code"}, 200 if found else 404)

    async def story_status(request):
        """8.10.11: with her code, she sees where her story is, and approves or refuses any changes the team made."""
        if not _origin_ok(request):
            return _json({"error": "request refused"}, 403)
        if _limited(request, "withdraw", 20):
            return _json({"error": "too many attempts from here, please try again later"}, 429)
        body, err = await _read_json(request)
        if err:
            return err
        code = body.get("code") if isinstance(body, dict) else None
        if not isinstance(code, str) or not (8 <= len(code.strip()) <= 40):
            return _json({"error": "enter the code you were given"}, 400)
        cn = conn()
        try:
            if body.get("action") in ("approve", "withdraw"):
                out, problem = stories.confirm(cn, s, code, body["action"])
                return _json(out) if out else _json({"error": problem}, 404)
            out = stories.status(cn, s, code)
        finally:
            cn.close()
        return _json(out) if out else _json({"error": "no story was found with that code"}, 404)

    async def story_report(request):
        """8.10.11: anyone reading a community story can report it. One report per answer, held in the library without any address."""
        if not _origin_ok(request):
            return _json({"error": "request refused"}, 403)
        if _limited(request, "report", 30):
            return _json({"error": "too many reports from here, please try again later"}, 429)
        body, err = await _read_json(request)
        if err:
            return err
        b = body if isinstance(body, dict) else {}
        pid, reason, token = b.get("passage_id"), b.get("reason"), b.get("token")
        if reason not in stories.STORY_REPORT_REASONS or not isinstance(pid, str) or not db.ID_RE.match(pid) or not isinstance(token, str):
            return _json({"error": "choose one of the reasons"}, 400)
        try:
            st.tokens.check(token)
        except (ValueError, LookupError):
            return _json({"error": "this answer is too old to report from: ask again, and report it there"}, 409)
        who = hashlib.sha256(("story-report:" + token).encode()).hexdigest()[:32]       # the same answer can't report a story twice
        cn = conn()
        try:
            out, problem = stories.report(cn, s, pid, reason, who)
        finally:
            cn.close()
        return _json(out) if out else _json({"error": problem}, 400)

    async def resource_suggest(request):
        if not _origin_ok(request):
            return _json({"error": "request refused"}, 403)
        if _limited(request, "resource", s.story_per_hour * 2):
            return _json({"error": "too many suggestions from here in the last hour, please try again later"}, 429)
        body, err = await _read_json(request)
        if err:
            return err
        r, errors = stories.read_resource(body)
        if errors:
            return _json({"error": errors[0], "errors": errors}, 400)
        cn = conn()
        try:
            cn.execute("INSERT INTO resource_suggestions(created_at,link,title,content_type,theme,why) VALUES(?,?,?,?,?,?)",
                       (db.now(), r["link"], r["title"], r["content_type"], r["theme"], r["why"]))
            cn.commit()
        finally:
            cn.close()
        return _json({"ok": True})

    async def get_config(request):
        c = conn()
        try:
            demo = c.execute("SELECT COUNT(*) FROM passages WHERE placeholder=1 AND status='published'").fetchone()[0] > 0
            # Suggested starting points: only topics with published passages, the best-resourced first, at most six.
            starters = [r[0] for r in c.execute(
                "SELECT t.example FROM topics t JOIN (SELECT topic, COUNT(*) AS n FROM passages WHERE status = 'published' GROUP BY topic) p "
                "ON p.topic = t.topic WHERE t.example != '' ORDER BY p.n DESC, t.ord LIMIT 6")]
            library_counts = dict(c.execute("SELECT library, COUNT(*) FROM passages WHERE status = 'published' GROUP BY library").fetchall())
        finally:
            c.close()
        return _json({"product": s.product_name, "role": s.role_word, "admin_enabled": bool(s.admin_passcode), "demo_content": demo,
                      "composer": s.composer, "model": st.llm.name, "max_chars": s.max_question_chars, "ratings_enabled": bool(st.metrics), "starters": starters, "human_after": s.human_after, "human_contact": s.human_contact,
                      "library_counts": {"research": library_counts.get("research", 0), "experience": library_counts.get("experience", 0)}, "model_available": bool(st.llm.available)})

    async def pay_info(request):
        """Workers' pay rights and official Eurostat aggregates. Public data: the page filters it, so a person's choices are never sent."""
        return _json(pay.payload(s.content_dir))

    async def ask(request):
        if st.orch is None:
            return _json({"error": "engine not running"}, 503)
        now = time.time()
        q = st.asks[ip(request)]
        while q and q[0] < now - 60:
            q.popleft()
        if len(q) >= s.ask_per_minute:
            return _json({"error": "too many questions, please wait a moment"}, 429)
        q.append(now)
        body, err = await _read_json(request)
        if err:
            return err
        question = body.get("question") if isinstance(body, dict) else None
        if not isinstance(question, str):
            return _json({"error": "question must be text"}, 400)
        question = textnorm.clean(question)                     # invisible characters can't hide words from the checks
        if len(question) > s.max_question_chars:
            return _json({"error": f"please keep it under {s.max_question_chars} characters"}, 400)
        context, turn = body.get("context", []), body.get("turn", 1)
        if not isinstance(context, list) or len(context) > 10 or any(not isinstance(x, str) or len(x) > s.max_question_chars for x in context):
            return _json({"error": "context must be a short list of your earlier messages"}, 400)
        context = [textnorm.clean(x) for x in context]
        turn = turn if isinstance(turn, int) and not isinstance(turn, bool) else 1
        pending = body.get("pending") if body.get("pending") in ("person", "connected") else None    # what the app last asked (8.10)
        want = body.get("help") if body.get("help") in vocab.HELP_LABEL else None        # 8.10.7: what she said would help, from a fixed list
        resp = await st.orch.ask(question, context=context[-3:], turn=min(max(turn, 1), 100), pending=pending,
                                 asked_connected=body.get("asked_connected") is True, help=want)
        hu = resp.get("human") or {}
        if hu.get("asked") and not hu.get("available") and hu.get("note"):
            resp["pending"] = "person"            # she asked for a person and was asked for a little more: her next message offers one
        if st.metrics:
            try:
                st.metrics.record_ask(resp)       # counts fixed labels only; the question is never passed in
            except Exception:
                pass                              # counting must never stop an answer
            if resp.get("route") == "answer" and (resp.get("answer") or {}).get("comparison"):   # only ask for a rating when options were given
                topic = (resp.get("trace") or {}).get("topic") or ""
                resp["rating_token"] = st.tokens.issue(topic)
                resp["option_tokens"] = {c["approach"]: st.tokens.issue(topic, c["approach"]) for c in resp["answer"]["comparison"]}
        return _json(resp)

    # ---------- admin
    REPORT_REASONS = {"inaccurate": "Inaccurate", "biased": "Biased or stereotyped", "outdated": "Out of date",
                      "inappropriate": "Inappropriate or harmful", "unhelpful": "Not relevant to what I asked"}

    async def report(request):
        """Report a problem with an answer (Future17 governance: a way to report problematic content). Fixed reasons, no free text,
        so nothing personal can be sent. It carries the answer's topic and approach, and the ids of the library sources shown."""
        now = time.time()
        q = st.reports_rate[ip(request)]
        while q and q[0] < now - 60:
            q.popleft()
        if len(q) >= s.rate_per_minute:
            return _json({"error": "too many reports, please wait a moment"}, 429)
        q.append(now)
        body, err = await _read_json(request)
        if err:
            return err
        body = body if isinstance(body, dict) else {}
        token, reason, ids = body.get("token"), body.get("reason"), body.get("passages", [])
        if reason not in REPORT_REASONS or not isinstance(token, str):
            return _json({"error": "choose one of the reasons"}, 400)
        if not isinstance(ids, list) or len(ids) > 30 or any(not isinstance(x, str) or not db.ID_RE.match(x) for x in ids):
            return _json({"error": "the sources must be a short list of library ids"}, 400)
        try:
            topic, approach = st.tokens.check(token)
        except ValueError:
            return _json({"error": "invalid report link"}, 400)
        except LookupError:
            return _json({"error": "this answer is too old to report: ask again, and report the new answer"}, 409)
        key = (token, reason)
        if key in st.reported:
            return _json({"ok": True, "already": True})
        st.reported.add(key)
        c = conn()
        try:
            known = {r[0] for r in c.execute("SELECT id FROM passages WHERE id IN (%s)" % ",".join("?" * len(ids)), ids)} if ids else set()
            c.execute("INSERT INTO reports(ts,reason,topic,approach,passages) VALUES(?,?,?,?,?)", (db.now(), reason, topic, approach, ",".join(sorted(known))))
            c.commit()
        finally:
            c.close()
        return _json({"ok": True})

    async def _read_json(request):
        """The body as JSON, refusing anything over MAX_BODY before it is read into memory."""
        cl = request.headers.get("content-length", "")
        if cl.isdigit() and int(cl) > MAX_BODY:
            return None, _json({"error": "that request is too large"}, 413)
        raw = b""
        async for chunk in request.stream():                     # also covers requests that don't say their size
            raw += chunk
            if len(raw) > MAX_BODY:
                return None, _json({"error": "that request is too large"}, 413)
        try:
            return json.loads(raw or b"null"), None
        except Exception:
            return None, _json({"error": "send JSON"}, 400)

    def _origin_ok(request):
        o = request.headers.get("origin")
        return not o or urlparse(o).netloc == request.headers.get("host", "")

    def guard(fn):
        async def wrapper(request):
            if not s.admin_passcode:
                return _json({"error": "The admin page is switched off. Set ADMIN_PASSCODE to turn it on."}, 503)
            tok = request.cookies.get(COOKIE)
            if not tok or st.sessions.get(tok, 0) < time.time():
                return _json({"error": "sign in first"}, 401)
            if request.method != "GET" and (request.headers.get("x-requested-with") != "sheworks" or not _origin_ok(request)):
                return _json({"error": "request refused"}, 403)
            return await fn(request)
        return wrapper

    async def login(request):
        if not s.admin_passcode:
            return _json({"error": "The admin page is switched off. Set ADMIN_PASSCODE to turn it on."}, 503)
        if request.headers.get("x-requested-with") != "sheworks" or not _origin_ok(request):
            return _json({"error": "request refused"}, 403)
        now, who = time.time(), ip(request)
        st.failures[who] = [t for t in st.failures[who] if t > now - s.login_lock_seconds]
        if len(st.failures[who]) >= s.login_failures_allowed:
            wait = int(st.failures[who][0] + s.login_lock_seconds - now) + 1
            r = _json({"error": f"too many wrong passcodes. Try again in {wait} seconds."}, 429)
            r.headers["Retry-After"] = str(wait)
            return r
        try:
            b, err = await _read_json(request)
            if err:
                return err
            given = str((b if isinstance(b, dict) else {}).get("passcode", ""))
        except Exception:
            given = ""
        ok = hmac.compare_digest(hashlib.sha256(given.encode()).digest(), hashlib.sha256(s.admin_passcode.encode()).digest())
        if not ok:
            st.failures[who].append(now)
            return _json({"error": "wrong passcode"}, 401)
        st.failures[who] = []
        tok = secrets.token_urlsafe(32)
        st.sessions[tok] = now + s.session_minutes * 60
        r = _json({"ok": True})
        r.set_cookie(COOKIE, tok, httponly=True, samesite="strict", secure=request.url.scheme == "https", max_age=s.session_minutes * 60, path="/")
        return r

    async def logout(request):
        st.sessions.pop(request.cookies.get(COOKIE, ""), None)
        r = _json({"ok": True})
        r.delete_cookie(COOKIE, path="/")
        return r

    async def session(request):
        tok = request.cookies.get(COOKIE)
        signed = bool(tok and st.sessions.get(tok, 0) > time.time())
        out = {"signed_in": signed, "enabled": bool(s.admin_passcode)}
        if signed:
            out["retraction_check"] = s.retraction_check                  # only for a signed-in admin; off by default: the prototype never goes online
        return _json(out)

    @guard
    async def admin_stories(request):
        """Stories waiting for the team, opened here only, with the parts in doubt marked. Nothing is decrypted anywhere else."""
        cn = conn()
        try:
            rows = stories.pending(cn, s)
            live = cn.execute("SELECT COUNT(*) FROM stories WHERE status='published'").fetchone()[0]
        finally:
            cn.close()
        return _json({"pending": rows, "published_count": live, "key": stories.key_source(s), "publish": s.story_publish,
                      "sensitive": s.story_sensitive, "retention_days": s.story_retention_days, "headings": stories.HEADINGS,
                      "themes": [{"key": k, "label": v[0]} for k, v in vocab.THEMES.items()],
                      "approaches": [{"key": k, "label": l} for k, l in stories.APPROACHES],
                      "stances": [{"key": k, "label": l} for k, l in stories.OUTCOMES]})

    @guard
    async def admin_story_decide(request):
        body, err = await _read_json(request)
        if err:
            return err
        b = body if isinstance(body, dict) else {}
        if b.get("action") not in ("publish", "delete"):
            return _json({"error": "action must be publish or delete"}, 400)
        cn = conn()
        try:
            out, problem = stories.decide(cn, s, request.path_params["sid"], b["action"], b.get("sections"), str(b.get("reviewer") or ""),
                                          b.get("theme") if b.get("theme") in vocab.THEMES else "",
                                          b.get("approach") if b.get("approach") in dict(stories.APPROACHES) else "",
                                          b.get("stance") if b.get("stance") in ("helps", "mixed", "hurts", "context") else "")
        finally:
            cn.close()
        return _json(out) if out else _json({"error": problem}, 400)

    MAX_UPLOAD = 5 * 1024 * 1024

    @guard
    async def records_template(request):
        """The current Future17 template, generated from the library's own lists (scripts/make_template.py)."""
        kind = request.path_params["kind"]
        f = Path(s.content_dir) / "examples" / f"future17-template.{kind}"
        if kind not in ("xlsx", "csv") or not f.exists():
            return _json({"error": "template not found: run python scripts/make_template.py"}, 404)
        from starlette.responses import Response
        media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" if kind == "xlsx" else "text/csv"
        return Response(f.read_bytes(), media_type=media, headers={"Content-Disposition": f'attachment; filename="future17-template.{kind}"'})

    @guard
    async def records_upload(request):
        """A filled template, sent as {filename, data (base64), dry_run, publish}. Every row is checked; clean rows are published
        only when publish is true (the team confirmed the file) or the server is set to IMPORT_PUBLISH=auto; otherwise they
        are drafts. A file whose columns are wrong is refused whole."""
        import base64
        cl = request.headers.get("content-length", "")
        if cl.isdigit() and int(cl) > MAX_UPLOAD * 4 // 3 + 4096:
            return _json({"error": "the file is too large: upload at most 5 MB, or split it"}, 413)
        body = await _body(request)
        name, data = str(body.get("filename") or ""), body.get("data")
        if not isinstance(data, str):
            return _json({"error": "choose a file to upload"}, 400)
        try:
            raw = base64.b64decode(data, validate=True)
        except Exception:
            return _json({"error": "the file could not be read"}, 400)
        if len(raw) > MAX_UPLOAD:
            return _json({"error": "the file is too large: upload at most 5 MB, or split it"}, 413)
        cn = conn()
        try:
            out = await records.upload(cn, s, st.llm, name, raw, dry_run=body.get("dry_run") is True,
                                       publish=body.get("publish") if isinstance(body.get("publish"), bool) else None)
        finally:
            cn.close()
        return _json(out, 422 if out.get("error") else 200)

    @guard
    async def records_publish(request):
        """8.10.14: publish the drafts one upload created, in one step, when the team has reviewed the file."""
        cn = conn()
        try:
            out, problem = await records.publish_batch(cn, s, st.llm, request.path_params["batch"])
        finally:
            cn.close()
        return _json(out) if out else _json({"error": problem}, 404)

    @guard
    async def records_batches(request):
        cn = conn()
        try:
            return _json({"batches": records.batches(cn), "publish": s.import_publish, "model": getattr(st.llm, "name", None) if getattr(st.llm, "available", False) else None})
        finally:
            cn.close()

    @guard
    async def records_recheck(request):
        cn = conn()
        try:
            out = await records.recheck(cn, s, st.llm)
        finally:
            cn.close()
        return _json(out, 409 if out.get("error") else 200)

    @guard
    async def records_undo(request):
        cn = conn()
        try:
            out = records.undo(cn, request.path_params["batch"])
        finally:
            cn.close()
        return _json(out) if out else _json({"error": "no upload with that id, or it was already undone"}, 404)

    @guard
    async def admin_story_reports(request):
        cn = conn()
        try:
            return _json({"reported": stories.reported(cn), "hide_after": s.story_reports_to_hide})
        finally:
            cn.close()

    @guard
    async def admin_story_report_decide(request):
        body, err = await _read_json(request)
        if err:
            return err
        cn = conn()
        try:
            out, problem = stories.resolve_report(cn, request.path_params["pid"], (body or {}).get("action") if isinstance(body, dict) else None)
        finally:
            cn.close()
        return _json(out) if out else _json({"error": problem}, 400)

    @guard
    async def admin_resources(request):
        cn = conn()
        try:
            rows = [dict(zip(("id", "created_at", "link", "title", "content_type", "theme", "why", "status"), r)) for r in
                    cn.execute("SELECT id,created_at,link,title,content_type,theme,why,status FROM resource_suggestions WHERE status='new' ORDER BY id")]
        finally:
            cn.close()
        return _json({"suggestions": rows})

    @guard
    async def admin_resource_decide(request):
        """'draft' makes a research draft from the suggestion, for a reviewer to complete; 'dismiss' removes it."""
        body, err = await _read_json(request)
        if err:
            return err
        action = (body or {}).get("action") if isinstance(body, dict) else None
        rid = request.path_params["rid"]
        cn = conn()
        try:
            row = cn.execute("SELECT link,title,content_type,theme,why FROM resource_suggestions WHERE id=? AND status='new'", (rid,)).fetchone()
            if not row:
                return _json({"error": "no suggestion with that id"}, 404)
            if action == "dismiss":
                cn.execute("DELETE FROM resource_suggestions WHERE id=?", (rid,)); cn.commit()
                return _json({"dismissed": True})
            if action != "draft":
                return _json({"error": "action must be draft or dismiss"}, 400)
            link, title, ct, theme, why = row
            doi = stories._DOI.search(link)
            d = {"library": "research", "title": (title or "Suggested resource")[:200], "summary": "Suggested by a user, not yet read by the team.",
                 "text": ("Why it was suggested: " + why) if why else "Suggested by a user. Read the source, then write the summary and text.",
                 "citation": link, "topic": vocab.topic_for(theme) if theme else "suggested_resources", "approach": "unreviewed", "stance": "context",
                 "status": "draft", "content_type": ct, "url": link if link.lower().startswith("http") else "", "doi": doi.group(0) if doi else "",
                 "contributor": "community"}
            p, errors, _ = db.create(cn, d, actor="admin")
            if not p:
                return _json({"error": "; ".join(errors)}, 400)
            cn.execute("DELETE FROM resource_suggestions WHERE id=?", (rid,)); cn.commit()
            return _json({"draft": p["id"]})
        finally:
            cn.close()

    @guard
    async def passages(request):
        a = request.query_params
        days = a.get("added")
        try:
            days = int(days) if days else None
        except ValueError:
            days = None
        c = conn()
        try:
            rows = db.list_passages(c, a.get("library") or None, a.get("status") or None, a.get("q") or None, a.get("topic") or None,
                                    a.get("provenance") or None, days, a.get("sort") or None)
            for p in rows:                                   # one clear state per passage, so the page only offers actions that will work
                p["publish_blockers"] = db.publish_blockers(p)        # for a live passage, these are problems to fix (it stays live meanwhile)
                p["future17_gaps"] = db.governance_gaps(p) if s.publish_rules != "basic" else []      # what Future17 would still want (8.10.7)
                p["state"] = "published" if p["status"] == "published" else ("ready" if not p["publish_blockers"] else "needs_review")
            return _json({"passages": rows, "version": db.version(c)})
        finally:
            c.close()

    def _future17(c, d, old=None):
        """Future17's rules, when the record is being published: (what blocks it, what to warn about).
        future17: the gaps block publishing. warn (the default): they are warnings, and nothing blocks. basic: not checked."""
        merged = {**(old or {}), **d}
        if s.publish_rules == "basic" or merged.get("status") != "published":
            return [], []
        gaps = db.governance_gaps(merged)
        return (gaps, []) if s.publish_rules == "future17" else ([], ["Future17: " + g for g in gaps])

    @guard
    async def create(request):
        c = conn()
        try:
            body = await _body(request)
            blocked, gaps = _future17(c, body)
            if blocked:
                return _json({"errors": blocked, "warnings": []}, 422)
            p, errors, warnings = db.create(c, body, "admin")
            warnings = list(warnings) + gaps
        finally:
            c.close()
        return _json({"errors": errors, "warnings": warnings}, 422) if errors else _json({"passage": p, "warnings": warnings}, 201)

    @guard
    async def update(request):
        c = conn()
        try:
            body, pid = await _body(request), request.path_params["pid"]
            old = db.get(c, pid)
            blocked, gaps = _future17(c, body, old) if old else ([], [])
            if blocked:
                return _json({"errors": blocked, "warnings": []}, 422)
            p, errors, warnings = db.update(c, pid, body, "admin")
            warnings = list(warnings) + gaps
        finally:
            c.close()
        if errors == ["not found"]:
            return _json({"errors": errors}, 404)
        return _json({"errors": errors, "warnings": warnings}, 422) if errors else _json({"passage": p, "warnings": warnings})

    @guard
    async def remove(request):
        c = conn()
        try:
            ok = db.delete(c, request.path_params["pid"], "admin")
        finally:
            c.close()
        return _json({"ok": True}) if ok else _json({"errors": ["not found"]}, 404)

    @guard
    async def retraction_check(request):
        """Ask Crossref whether this record's source was retracted or corrected (8.10.7). Only the DOI is sent."""
        from . import retraction
        if s.retraction_check != "crossref":
            return _json({"status": "off", "detail": "The prototype does not go online. Look the DOI up on Crossref in your own browser, or set RETRACTION_CHECK=crossref."}, 200)
        c = conn()
        try:
            p = db.get(c, request.path_params["pid"])
        finally:
            c.close()
        if not p:
            return _json({"error": "not found"}, 404)
        r = await retraction.check(p.get("doi", ""), getattr(st, "crossref_client", None))
        if r["status"] not in ("no_doi", "unavailable"):
            c = conn()
            try:
                db._audit(c, "admin", "retraction check", p["id"], f"{p.get('doi')}: {r['status']}")
                c.commit()
            finally:
                c.close()
        return _json(r)

    TRAINING_TOPICS = ("what the agent can and cannot do", "bias risks", "privacy rules", "escalation rules")

    @guard
    async def training(request):
        """AI Act Article 4: a record of who was trained, when and on what. Initials only."""
        c = conn()
        try:
            if request.method == "POST":
                b = await _body(request)
                ini, when = str(b.get("initials", "")).strip()[:10], str(b.get("trained_on", "")).strip()
                covered = [t for t in (b.get("covered") or []) if t in TRAINING_TOPICS]
                if not ini or not db.DATE_RE.match(when) or len(when) != 10:
                    return _json({"error": "give initials and the date of the training (2026-11-27)"}, 400)
                c.execute("INSERT INTO training(ts,initials,trained_on,covered) VALUES(?,?,?,?)", (db.now(), ini, when, ",".join(covered)))
                db._audit(c, "admin", "training", "", f"{ini} trained on {when}")
                c.commit()
            rows = [dict(r) for r in c.execute("SELECT * FROM training ORDER BY trained_on DESC, id DESC LIMIT 200")]
        finally:
            c.close()
        return _json({"training": rows, "topics": list(TRAINING_TOPICS)})

    @guard
    async def reports_list(request):
        c = conn()
        try:
            rows = [dict(r) for r in c.execute("SELECT * FROM reports ORDER BY status='open' DESC, id DESC LIMIT 200")]
        finally:
            c.close()
        for r in rows:
            r["reason_label"] = REPORT_REASONS.get(r["reason"], r["reason"])
        return _json({"reports": rows, "open": sum(r["status"] == "open" for r in rows)})

    @guard
    async def report_resolve(request):
        body = await _body(request)
        status, note = body.get("status"), str(body.get("note", "") or "")[:300]
        if status not in ("open", "fixed", "no_change"):
            return _json({"error": "status must be open, fixed or no_change"}, 400)
        c = conn()
        try:
            n = c.execute("UPDATE reports SET status=?, note=? WHERE id=?", (status, note, request.path_params["rid"])).rowcount
            db._audit(c, "admin", "report", "", f"report {request.path_params['rid']}: {status}" + (f" ({note})" if note else ""))
            c.commit()
        finally:
            c.close()
        return _json({"ok": True}) if n else _json({"error": "not found"}, 404)

    @guard
    async def review_due(request):
        c = conn()
        try:
            rows = db.due_for_review(c)
        finally:
            c.close()
        return _json({"passages": rows})

    @guard
    async def audit(request):
        c = conn()
        try:
            return _json({"audit": db.audit_list(c, 200)})
        finally:
            c.close()

    @guard
    async def export(request):
        c = conn()
        try:
            data = db.export_all(c)
        finally:
            c.close()
        r = Response(json.dumps(data, indent=1), media_type="application/json")
        r.headers["Content-Disposition"] = 'attachment; filename="sheworks-library.json"'
        return r

    @guard
    async def import_(request):
        body = await _body(request)
        mode = body.get("mode", "merge")
        if mode not in ("merge", "replace"):
            return _json({"errors": ["mode must be merge or replace"]}, 422)
        c = conn()
        try:
            ok, errors, n = db.import_all(c, body.get("data"), mode, "admin")
        finally:
            c.close()
        return _json({"ok": True, "imported": n}) if ok else _json({"errors": errors}, 422)

    @guard
    async def preview(request):
        if st.preview is None:
            return _json({"error": "engine not running"}, 503)
        body = await _body(request)
        return _json(await st.preview.ask(str(body.get("question", ""))[: s.max_question_chars]))

    async def _body(request):
        try:
            b = await request.json()
            return b if isinstance(b, dict) else {}
        except Exception:
            return {}

    async def rate(request):
        if not st.metrics:
            return _json({"error": "ratings are switched off"}, 404)
        now = time.time()
        q = st.rates[ip(request)]
        while q and q[0] < now - 60:
            q.popleft()
        if len(q) >= s.rate_per_minute:
            return _json({"error": "too many ratings, please wait a moment"}, 429)
        q.append(now)
        body, err = await _read_json(request)            # a rating is tiny: refuse large requests unread
        if err:
            return err
        body = body if isinstance(body, dict) else {}
        token, stars = body.get("token"), body.get("stars")
        if not isinstance(token, str) or isinstance(stars, bool) or not isinstance(stars, int) or not 1 <= stars <= 5:
            return _json({"error": "send a rating token and a whole number of stars from 1 to 5"}, 400)
        try:
            topic, approach = st.tokens.redeem_with_approach(token)
        except ValueError:
            return _json({"error": "invalid rating link"}, 400)
        except LookupError:
            return _json({"error": "this answer was already rated, or is too old to rate"}, 409)
        try:
            if approach:
                st.metrics.record_option_rating(topic, approach, stars)
            else:
                st.metrics.record_rating(topic, stars)
        except Exception:
            return _json({"error": "could not save the rating"}, 500)
        return _json({"ok": True})

    @guard
    async def stats(request):
        if not st.metrics:
            return _json({"enabled": False})
        try:
            days = int(request.query_params.get("days", 30))
        except ValueError:
            days = 30
        return _json({"enabled": True, **st.metrics.report(days)})

    @guard
    async def esc_list(request):
        c = conn()
        try:
            return _json({"categories": escalation.list_all(c)})
        finally:
            c.close()

    @guard
    async def esc_add(request):
        body = await _body(request)
        c = conn()
        try:
            row, errors = escalation.add_term(c, body.get("category"), body.get("term"), "admin")
        finally:
            c.close()
        return _json({"errors": errors}, 422) if errors else _json({"term": row}, 201)

    @guard
    async def esc_remove(request):
        try:
            tid = int(request.path_params["tid"])
        except ValueError:
            return _json({"errors": ["not found"]}, 404)
        c = conn()
        try:
            ok, errors = escalation.remove_term(c, tid, "admin")
        finally:
            c.close()
        if ok:
            return _json({"ok": True})
        return _json({"errors": errors}, 404 if errors == ["not found"] else 422)

    @guard
    async def esc_restore(request):
        c = conn()
        try:
            return _json({"added": escalation.restore_defaults(c, "admin")})
        finally:
            c.close()

    @guard
    async def esc_test(request):
        body = await _body(request)
        text = str(body.get("text", ""))[: s.max_question_chars]
        hit = st.esc.check(text)
        return _json({"matches": st.esc.check_all(text), "outcome": None if not hit else {"category": hit["category"], "label": hit["label"], "mode": hit["mode"], "route": hit["route"]}})

    @guard
    async def content_status(request):
        c = conn()
        try:
            return _json(db.content_summary(c))
        finally:
            c.close()

    @guard
    async def remove_demo(request):
        c = conn()
        try:
            return _json({"removed": db.remove_demo(c, "admin")})
        finally:
            c.close()

    @guard
    async def remove_fictionalised(request):
        """8.10.14: the pre-launch step — delete every fictionalised story, so only true anonymised personal stories remain."""
        c = conn()
        try:
            return _json({"removed": db.remove_fictionalised(c, "admin")})
        finally:
            c.close()

    @guard
    async def get_suggestion(request):
        c = conn()
        try:
            return _json({"suggestion": db.get_suggestion(c, request.path_params["pid"])})
        finally:
            c.close()

    @guard
    async def make_suggestion(request):
        if not st.llm.available:
            return _json({"error": "No language model is connected, so there is nothing to ask. See the model steps in the guide."}, 503)
        if not suggest.is_local(s) and os.environ.get("ALLOW_REMOTE_SUGGEST") != "1":
            return _json({"error": "This model is not on this computer, so the passage text would be sent to it. Set ALLOW_REMOTE_SUGGEST=1 only if you are allowed to do that."}, 403)
        c = conn()
        try:
            p = db.get(c, request.path_params["pid"])
            if not p:
                return _json({"error": "not found"}, 404)
            if p["library"] != "research":
                return _json({"error": "Women's stories are never sent to a model. Write that summary yourself."}, 422)
            try:
                clean, errors = await suggest.draft_one(st.llm, p)
            except llm_mod.LLMError as e:
                return _json({"error": "The model could not be reached or took too long: " + str(e)[:80]}, 502)
            if errors:
                return _json({"error": "The model's draft was rejected: " + "; ".join(errors)}, 422)
            db.save_suggestion(c, p["id"], clean, st.llm.name)
            return _json({"suggestion": db.get_suggestion(c, p["id"])})
        finally:
            c.close()

    async def health(request):
        return _json({"ok": True, "version": config.VERSION})

    routes = [
        Route("/", index), Route("/admin", admin_page), Route("/share", share_page), Route("/sitemap", sitemap_page),
        Route("/api/story/form", story_form), Route("/api/story/check", story_check, methods=["POST"]), Route("/api/story/submit", story_submit, methods=["POST"]),
        Route("/api/story/withdraw", story_withdraw, methods=["POST"]), Route("/api/story/status", story_status, methods=["POST"]),
        Route("/api/story/report", story_report, methods=["POST"]), Route("/api/admin/story-reports", admin_story_reports),
        Route("/api/admin/story-reports/{pid}", admin_story_report_decide, methods=["POST"]),
        Route("/api/admin/records/template.{kind}", records_template), Route("/api/admin/records/upload", records_upload, methods=["POST"]),
        Route("/api/admin/records/batches", records_batches), Route("/api/admin/records/undo/{batch}", records_undo, methods=["POST"]),
        Route("/api/admin/records/publish/{batch}", records_publish, methods=["POST"]),
        Route("/api/admin/records/recheck", records_recheck, methods=["POST"]), Route("/api/resource/suggest", resource_suggest, methods=["POST"]),
        Route("/api/admin/stories", admin_stories), Route("/api/admin/stories/{sid}", admin_story_decide, methods=["POST"]),
        Route("/api/admin/resources", admin_resources), Route("/api/admin/resources/{rid:int}", admin_resource_decide, methods=["POST"]), Route("/api/health", health), Route("/api/config", get_config),
        Route("/api/ask", ask, methods=["POST"]), Route("/api/pay", pay_info), Route("/api/rate", rate, methods=["POST"]), Route("/api/admin/stats", stats), Route("/api/admin/content-status", content_status), Route("/api/admin/remove-demo", remove_demo, methods=["POST"]), Route("/api/admin/remove-fictionalised", remove_fictionalised, methods=["POST"]),
        Route("/api/admin/escalation", esc_list), Route("/api/admin/escalation", esc_add, methods=["POST"]),
        Route("/api/admin/escalation/restore", esc_restore, methods=["POST"]), Route("/api/admin/escalation/test", esc_test, methods=["POST"]),
        Route("/api/admin/escalation/{tid}", esc_remove, methods=["DELETE"]),
        Route("/api/admin/login", login, methods=["POST"]), Route("/api/admin/logout", logout, methods=["POST"]),
        Route("/api/admin/session", session),
        Route("/api/admin/passages", passages), Route("/api/admin/passages", create, methods=["POST"]),
        Route("/api/admin/passages/{pid}/suggestion", get_suggestion), Route("/api/admin/passages/{pid}/suggest", make_suggestion, methods=["POST"]),
        Route("/api/admin/passages/{pid}", update, methods=["PUT"]), Route("/api/admin/passages/{pid}", remove, methods=["DELETE"]),
        Route("/api/admin/audit", audit), Route("/api/report", report, methods=["POST"]),
        Route("/api/admin/reports", reports_list), Route("/api/admin/reports/{rid:int}", report_resolve, methods=["POST"]), Route("/api/admin/review-due", review_due), Route("/api/admin/passages/{pid}/retraction", retraction_check, methods=["POST"]),
        Route("/api/admin/training", training, methods=["GET", "POST"]), Route("/api/admin/export", export),
        Route("/api/admin/import", import_, methods=["POST"]), Route("/api/admin/preview", preview, methods=["POST"]),
        Mount("/static", StaticFiles(directory=str(STATIC)), name="static"),
    ]
    app = Starlette(routes=routes, middleware=[Middleware(Headers)], lifespan=lifespan)
    app.state.sw = st
    st.preview = None
    return app


def listen_address(env=None):
    """Where the server listens. On your own computer: this computer only (127.0.0.1).
    In Codespaces or on a host, set HOST=0.0.0.0 so the forwarded port can reach it."""
    env = os.environ if env is None else env
    host = env.get("HOST") or "127.0.0.1"
    try:
        port = int(env.get("PORT") or "8080")
    except ValueError:
        raise SystemExit("PORT must be a number, for example 8080")
    return host, port


def main():
    import uvicorn
    s = config.load()
    host, port = listen_address()
    if not s.admin_passcode:
        print("Admin page is OFF (no ADMIN_PASSCODE set). Set one to switch it on.")
    if os.environ.get("CODESPACES") == "true":
        print(f"Running. Open the PORTS tab at the bottom and click the globe icon next to port {port}.")
    else:
        print(f"Running at http://{'127.0.0.1' if host == '0.0.0.0' else host}:{port}  (press Ctrl+C to stop)")
    uvicorn.run(create_app(s), host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
