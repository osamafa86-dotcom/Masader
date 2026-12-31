"""Command line: marsad --help"""

import getpass
import logging

import typer
from sqlalchemy import select

from marsad.config import get_settings
from marsad.db import session_factory, session_scope

app = typer.Typer(help="Marsad engine commands", no_args_is_help=True)
sources_app = typer.Typer(help="Inspect and verify sources", no_args_is_help=True)
app.add_typer(sources_app, name="sources")
eval_app = typer.Typer(help="Translation quality evaluation against the golden set", no_args_is_help=True)
app.add_typer(eval_app, name="eval")


def _logging(verbose: bool = False) -> None:
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@app.command("db-upgrade")
def db_upgrade():
    """Apply database migrations."""
    from pathlib import Path

    from alembic import command
    from alembic.config import Config

    cfg = Config()  # no ini file needed: works both from a checkout and from an installed package
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parent / "migrations"))
    command.upgrade(cfg, "head")


@app.command()
def seed():
    """Load or refresh sources, taxonomy and the starter glossary (editorial choices are kept)."""
    from marsad.seed import seed_all

    with session_scope() as s:
        typer.echo(seed_all(s))


@app.command("create-user")
def create_user(email: str, name: str, role: str = typer.Option("editor", help="admin | editor")):
    """Create an editor account (password is asked interactively)."""
    from marsad.api.auth import hash_password
    from marsad.models import User

    password = getpass.getpass("Password: ")
    if len(password) < 10:
        raise typer.BadParameter("password must be at least 10 characters")
    with session_scope() as s:
        user = s.scalar(select(User).where(User.email == email))
        if user is None:
            user = User(email=email)
            s.add(user)
        user.name, user.role, user.password_hash, user.is_active = name, role, hash_password(password), True
    typer.echo(f"user {email} saved with role {role}")


@app.command("publish-ready")
def publish_ready_cmd(dry_run: bool = typer.Option(False, "--dry-run", help="count only, change nothing")):
    """Apply the current automatic-publishing rules once to items already waiting for review."""
    from marsad.pipeline import publish_ready

    with session_scope() as s:
        typer.echo(publish_ready(s, get_settings(), dry_run=dry_run))


@app.command("reindex")
def reindex():
    """Rebuild the search index entries of every translated item (after a change to what is indexed)."""
    from marsad.models import Document, Translation
    from marsad.pipeline import index_translation

    with session_scope() as s:
        ids = s.scalars(select(Translation.document_id)).all()
    for start in range(0, len(ids), 50):
        with session_scope() as s:
            for doc in s.scalars(select(Document).where(Document.id.in_(ids[start:start + 50]))):
                index_translation(doc, doc.translation)
    typer.echo(f"reindexed {len(ids)} items")


@app.command("file-items")
def file_items_cmd(limit: int = typer.Option(0, help="stop after this many items (0 = all)")):
    """Place items classified before the site was organised by country and file. Safe to run again."""
    from marsad.sections import file_items
    from marsad.worker import make_llm

    settings = get_settings()
    typer.echo(file_items(session_factory(), make_llm(settings), settings, limit))


@app.command("walkthroughs")
def walkthroughs(limit: int = typer.Option(0, help="stop after this many items (0 = all)")):
    """Write the detailed account for published items that were summarised before it existed. Safe to run again."""
    from marsad.sections import write_walkthroughs
    from marsad.worker import make_llm

    settings = get_settings()
    typer.echo(write_walkthroughs(session_factory(), make_llm(settings), settings, limit))


@app.command("crs-reports")
def crs_reports(match: str = typer.Option(..., help="regular expression for the title"),
                since: str = typer.Option("2026-01-01", help="latest revision on or after this date"),
                limit: int = typer.Option(20)):
    """Queue earlier Congressional Research Service reports, newest first."""
    from marsad.fetch.crs import add_reports
    from marsad.fetch.http import PoliteClient

    with session_factory()() as s:
        typer.echo(f"{add_reports(s, PoliteClient(get_settings()), match, since, limit)} new reports queued")


@app.command("open-texts")
def open_texts(limit: int = typer.Option(0, help="stop after this many items (0 = all)")):
    """Find openly licensed journal articles and send those with a reachable text for full translation."""
    from marsad.fetch.http import PoliteClient
    from marsad.openaccess import find_open_texts

    settings = get_settings()
    with session_factory()() as s:
        typer.echo(find_open_texts(s, PoliteClient(settings), settings, limit))


@sources_app.command("list")
def sources_list():
    """Show sources with rights level and fetch health."""
    from marsad.models import Source

    with session_scope() as s:
        for src in s.scalars(select(Source).order_by(Source.is_active.desc(), Source.slug)):
            state = "active " if src.is_active else "inactive"
            health = "error: " + src.last_error[:60] if src.last_error else (
                f"ok {src.last_success_at:%Y-%m-%d %H:%M}" if src.last_success_at else "never fetched")
            typer.echo(f"{src.slug:24} {state} rights={src.rights_level.value} {src.fetch_method:8} {health}")


@sources_app.command("set")
def sources_set(slug: str, active: bool = typer.Option(None, "--active/--inactive"),
                feed_url: str = typer.Option(None, help="replace the feed or listing URL")):
    """Activate/deactivate a source or fix its feed URL (rights changes go through the editor dashboard)."""
    from marsad.models import Source

    with session_scope() as s:
        src = s.scalar(select(Source).where(Source.slug == slug))
        if src is None:
            raise typer.BadParameter(f"unknown source {slug}")
        if active is not None:
            src.is_active = active
        if feed_url:
            src.feed_url = feed_url
        typer.echo(f"{src.slug}: active={src.is_active} feed={src.feed_url}")


@sources_app.command("check")
def sources_check(slug: str = typer.Argument(None, help="one source; default: all with a feed URL")):
    """Fetch feeds without saving anything, to verify URLs, robots.txt and full-text availability."""
    from marsad.fetch.http import PoliteClient
    from marsad.fetch.run import parse_source
    from marsad.extract.html import paragraphs_from_fragment
    from marsad.models import Source
    from marsad.normalize import word_count

    settings = get_settings().model_copy(update={"per_host_delay_s": 1.0})
    client = PoliteClient(settings)
    with session_scope() as s:
        q = select(Source).where(Source.feed_url.is_not(None)).order_by(Source.slug)
        if slug:
            q = q.where(Source.slug == slug)
        for src in s.scalars(q):
            try:
                res = client.get(src.feed_url)
                entries = parse_source(src, res.content, res.url)
                full = sum(1 for e in entries if e.content_html and word_count(paragraphs_from_fragment(e.content_html)) >= 250)
                first = entries[0].title[:50] if entries else "-"
                typer.echo(f"OK    {src.slug:24} {len(entries):3} items, {full:3} with full text | {first}")
            except Exception as exc:  # noqa: BLE001
                typer.echo(f"FAIL  {src.slug:24} {type(exc).__name__}: {str(exc)[:90]}")
    client.close()


@app.command()
def fetch(slug: str = typer.Argument(None)):
    """Fetch one source (or all due sources) now."""
    from marsad.fetch.http import PoliteClient
    from marsad.fetch.run import due_sources, fetch_source
    from marsad.models import Source

    _logging()
    client = PoliteClient(get_settings())
    with session_scope() as s:
        targets = [s.scalar(select(Source).where(Source.slug == slug))] if slug else due_sources(s)
        for src in targets:
            typer.echo(f"{src.slug}: {fetch_source(s, src, client)} new")


@app.command()
def worker(once: bool = typer.Option(False, help="run a single cycle and exit"), verbose: bool = False):
    """Run the fetch + pipeline worker."""
    from marsad.fetch.http import PoliteClient
    from marsad.worker import make_llm, run_forever, run_once

    _logging(verbose)
    settings = get_settings()
    if once:
        from marsad.embed import make_embedder

        typer.echo(run_once(session_factory(), make_llm(settings), PoliteClient(settings), settings,
                            make_embedder(settings)))
    else:
        run_forever(session_factory(), settings)


@app.command()
def health(strict: bool = typer.Option(True, help="fail when the worker heartbeat is stale")):
    """Exit 0 when the database answers and (with --strict) the worker cycled recently. Used by Docker healthchecks."""
    from marsad.monitoring import worker_status

    with session_scope() as s:
        status = worker_status(s, get_settings())
    typer.echo(f"worker last seen: {status['last_seen']}")
    if strict and status["stale"]:
        raise typer.Exit(1)


@app.command()
def embed():
    """Embed every published document that has no vector yet (backfill after enabling semantic search)."""
    from marsad.embed import embed_pending, make_embedder

    embedder = make_embedder(get_settings())
    if embedder is None:
        raise typer.BadParameter("no embedding backend: set MARSAD_VOYAGE_API_KEY or MARSAD_EMBED_BACKEND")
    total = 0
    with session_scope() as s:
        while n := embed_pending(s, embedder):
            total += n
    typer.echo(f"embedded {total} documents with {embedder.model}")


@app.command()
def api(host: str = "127.0.0.1", port: int = 8000):
    """Serve the HTTP API."""
    import uvicorn

    uvicorn.run("marsad.api.app:app_factory", factory=True, host=host, port=port)


@app.command()
def demo(publish: bool = True):
    """Load three fictional demo articles (no network, no model calls)."""
    from marsad.demo import load_demo
    from marsad.seed import seed_all

    with session_scope() as s:
        seed_all(s)
        ids = load_demo(s, get_settings(), publish_items=publish)
    typer.echo(f"demo documents: {ids}")


@eval_app.command("run")
def eval_run(label: str = typer.Option("", help="name for this run, e.g. the change being tested"),
             model: str = typer.Option(None, help="override MARSAD_MODEL_TRANSLATE for this run"),
             effort: str = typer.Option(None), judge: bool = typer.Option(False, help="also run the model judge"),
             limit: int = typer.Option(0, help="evaluate only the first N items")):
    """Translate every golden item with the current settings and score it against the human reference."""
    import json
    from pathlib import Path

    from marsad.eval.golden import load_golden, run_eval
    from marsad.worker import make_llm

    settings = get_settings()
    updates = {k: v for k, v in (("model_translate", model), ("effort_translate", effort)) if v}
    settings = settings.model_copy(update=updates)
    items = load_golden(settings.golden_dir)
    if limit:
        items = items[:limit]
    with session_scope() as s:
        report = run_eval(s, make_llm(settings), settings, items, judge=judge, label=label)
    out = Path(settings.eval_runs_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{report['run_at'].replace(':', '')}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    sm = report["summary"]
    typer.echo(f"{sm['complete']}/{sm['items']} complete  chrF {sm['chrf_mean']}  QA {sm['qa_score_mean']}  "
               f"high {sm['high_issues']}  terms {sm['terminology_issues']}  numbers {sm['number_issues']}  "
               f"${sm['cost_usd']}")
    for r in report["results"]:
        typer.echo(f"  {r['id']:28} {r['language']}  chrF {r.get('chrf', 0):6}  QA {r.get('qa_score', '-')}")
    typer.echo(f"saved {path}")


@eval_app.command("compare")
def eval_compare(before: str, after: str):
    """Compare two saved runs (paths to their JSON files)."""
    import json
    from pathlib import Path

    from marsad.eval.golden import compare

    a, b = (json.loads(Path(p).read_text(encoding="utf-8")) for p in (before, after))
    for key, x, y, d in compare(a, b):
        typer.echo(f"{key:20} {x:>10} -> {y:>10}  ({'+' if d > 0 else ''}{d})")


@eval_app.command("add")
def eval_add(document_id: int):
    """Add an editor-reviewed published translation to the golden set."""
    from marsad.eval.golden import add_from_document
    from marsad.models import Document

    with session_scope() as s:
        doc = s.get(Document, document_id)
        if doc is None:
            raise typer.BadParameter("unknown document")
        typer.echo(f"added {add_from_document(doc, get_settings().golden_dir)}")


if __name__ == "__main__":
    app()
