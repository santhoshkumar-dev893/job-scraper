"""
Daily scraping report: what the last ingest did and what users can see now.

Runs on GitHub Actions right after the Daily Job Ingest finishes (and on
demand). It reads Supabase and the GitHub Actions API, then:
- always writes the report to the workflow run's summary page;
- emails it when SMTP_USER, SMTP_PASSWORD and REPORT_EMAIL_TO are set
  (Gmail: use an App Password, https://myaccount.google.com/apppasswords).

    python daily_report.py            # build and send
    python daily_report.py --print    # build and print only

Exits non-zero only if the report itself can't be built or sent.
"""
from __future__ import annotations

import argparse
import html
import json
import logging
import os
import smtplib
import sys
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

from dotenv import load_dotenv

load_dotenv()
log = logging.getLogger("daily_report")

IST = timezone(timedelta(hours=5, minutes=30))
CITIES = ["Chennai", "Coimbatore", "Madurai", "Bengaluru", "Hyderabad", "Kochi"]
WORKFLOWS = {"ingest.yml": "Daily Job Ingest", "job_manager.yml": "Nightly cleanup"}
PAGE = 1000


@dataclass
class Report:
    now: datetime
    run: dict | None = None
    active: int = 0
    new_24h: int = 0
    expired_24h: int = 0
    pending_ai: int = 0            # saved hidden, waiting for the AI to read them
    by_provider: Counter = field(default_factory=Counter)
    by_city: Counter = field(default_factory=Counter)
    by_type: Counter = field(default_factory=Counter)
    with_skills: int = 0
    workflows: dict[str, dict] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- data ---
def _active_rows(client) -> list[dict]:
    rows, start = [], 0
    while True:
        resp = (client.table("jobs").select("provider,city,department,skills,scraped_at")
                .eq("is_active", True).is_("duplicate_of", "null")
                .range(start, start + PAGE - 1).execute())
        batch = resp.data or []
        rows += batch
        if len(batch) < PAGE:
            return rows
        start += PAGE


def _has_skills(value) -> bool:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return False
    return bool(value)


def collect(client, now: datetime) -> Report:
    r = Report(now=now)
    since = (now - timedelta(hours=30)).isoformat()
    runs = (client.table("ingest_runs").select("*").gte("started_at", since)
            .order("started_at", desc=True).limit(1).execute()).data or []
    r.run = runs[0] if runs else None

    day_ago = now - timedelta(hours=24)
    for row in _active_rows(client):
        r.active += 1
        r.by_provider[row.get("provider") or "?"] += 1
        r.by_city[row.get("city") or "Other / not stated"] += 1
        r.by_type[row.get("department") or "Not stated"] += 1
        r.with_skills += _has_skills(row.get("skills"))
        seen = row.get("scraped_at")
        if seen and datetime.fromisoformat(seen.replace("Z", "+00:00")) >= day_ago:
            r.new_24h += 1

    expired = (client.table("jobs").select("job_id", count="exact", head=True)
               .eq("job_state", "expired").gte("closed_at", day_ago.isoformat()).execute())
    r.expired_24h = expired.count or 0
    pending = (client.table("jobs").select("job_id", count="exact", head=True)
               .eq("job_state", "pending_ai").execute())
    r.pending_ai = pending.count or 0
    return r


def github_runs(repo: str, token: str) -> dict[str, dict]:
    out = {}
    for file, name in WORKFLOWS.items():
        url = f"https://api.github.com/repos/{repo}/actions/workflows/{file}/runs?per_page=1&exclude_pull_requests=true"
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}",
                                                   "Accept": "application/vnd.github+json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                runs = json.load(resp).get("workflow_runs") or []
        except Exception as e:  # noqa: BLE001 - the report still goes out without this part
            log.warning("Could not read %s runs: %s", file, e)
            continue
        if runs:
            run = runs[0]
            out[name] = {"status": run.get("status"), "conclusion": run.get("conclusion"),
                         "started": run.get("run_started_at"), "url": run.get("html_url")}
    return out


# Hidden jobs waiting for the AI above this count are worth a look.
PENDING_WARN = 200


def find_problems(r: Report) -> list[str]:
    p = []
    run = r.run
    if not run:
        p.append("No ingest run in the last 30 hours.")
    else:
        if run.get("aborted"):
            p.append(f"Ingest aborted: {run['aborted']}")
        if not run.get("finished_at"):
            p.append("The last ingest has no finish time (still running, or it crashed).")
        if run.get("units_failed"):
            p.append(f"{run['units_failed']} of {run['units']} sources failed to load.")
        if run.get("units_not_found"):
            p.append(f"{run['units_not_found']} company boards were not found.")
        if (run.get("jobs_new_saved") or 0) == 0:
            p.append("No new jobs were saved.")
        if run.get("llm_disabled_reason"):
            p.append(f"AI skill extraction was off: {run['llm_disabled_reason']}")
        if (run.get("jobs_new_skipped_cap") or 0) > 0:
            p.append(f"{run['jobs_new_skipped_cap']} new jobs were skipped by the per-run cap.")
    for name, w in r.workflows.items():
        if w.get("status") == "completed" and w.get("conclusion") not in ("success", "skipped"):
            p.append(f"{name} last run: {w.get('conclusion')}.")
    if r.pending_ai > PENDING_WARN:
        p.append(f"{r.pending_ai} new jobs are hidden, waiting for the AI to read them "
                 "(daily AI limit or quota). Raise the limit or turn on Gemini billing.")
    for city in CITIES:
        if r.by_city.get(city, 0) == 0:
            p.append(f"No active jobs in {city}.")
    return p


# -------------------------------------------------------------- render ---
def _ist(ts: str | None) -> str:
    if not ts:
        return "-"
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(IST).strftime("%d %b, %I:%M %p IST")


def _minutes(run: dict) -> str:
    if not run.get("finished_at"):
        return "-"
    a = datetime.fromisoformat(run["started_at"].replace("Z", "+00:00"))
    b = datetime.fromisoformat(run["finished_at"].replace("Z", "+00:00"))
    return f"{(b - a).total_seconds() / 60:.0f} min"


def render(r: Report) -> tuple[str, str]:
    """(subject, markdown body)."""
    status = "OK" if not r.problems else f"{len(r.problems)} issue{'s' if len(r.problems) > 1 else ''}"
    run = r.run or {}
    subject = (f"SetuHire scraping report {r.now.astimezone(IST):%d %b}: {status}, "
               f"{run.get('jobs_new_saved', 0)} new, {r.active} live")
    lines = [f"# SetuHire scraping report, {r.now.astimezone(IST):%A %d %B %Y}", ""]
    if r.problems:
        lines += ["## Needs attention", *[f"- {p}" for p in r.problems], ""]
    else:
        lines += ["**All good.** Nothing needs your attention.", ""]

    lines += ["## Today's ingest"]
    if run:
        lines += [
            f"- Ran {_ist(run.get('started_at'))}, took {_minutes(run)}",
            f"- Sources read: {run.get('units', 0)} ({run.get('units_failed', 0)} failed, "
            f"{run.get('units_not_found', 0)} not found)",
            f"- Jobs listed: {run.get('jobs_listed', 0)}",
            f"- **New jobs saved: {run.get('jobs_new_saved', 0)}** "
            f"(already known: {run.get('jobs_existing', 0)}, duplicates: {run.get('jobs_duplicates', 0)})",
            f"- Too old, skipped: {run.get('jobs_filtered_stale', 0)}",
            f"- Closed because the company removed them: {run.get('jobs_closed', 0)}",
            f"- AI requests: {run.get('llm_calls', 0)} ({run.get('llm_failed', 0)} failed; "
            f"each reads up to 5 jobs); "
            f"{run.get('jobs_pending_ai', 0)} new jobs wait hidden for the AI, "
            f"{run.get('jobs_ai_caught_up', 0)} waiting ones were read and are now shown",
            f"- Not saved, over today's AI limit (come back tomorrow if still listed): "
            f"{run.get('jobs_skipped_ai_limit', 0)}",
            f"- Hidden, waiting for the AI (all days): {r.pending_ai}",
        ]
        errors = run.get("errors") or []
        if errors:
            lines += ["- Errors:", *[f"  - {e}" for e in errors[:10]]]
    else:
        lines += ["- No run found."]
    lines += ["", "## What users can see now",
              f"- **Live jobs: {r.active}** (new in the last 24 hours: {r.new_24h})",
              f"- Hidden for age in the last 24 hours: {r.expired_24h}",
              f"- Jobs with skills found: {r.with_skills} of {r.active}"
              + (f" ({100 * r.with_skills // r.active}%)" if r.active else ""),
              "", "| City | Live jobs |", "|---|---|"]
    lines += [f"| {c} | {r.by_city.get(c, 0)} |" for c in CITIES]
    others = r.active - sum(r.by_city.get(c, 0) for c in CITIES)
    lines += [f"| Other / not stated | {others} |", "", "| Source | Live jobs |", "|---|---|"]
    lines += [f"| {p} | {n} |" for p, n in r.by_provider.most_common()]
    lines += ["", "| Job type (top 10) | Live jobs |", "|---|---|"]
    lines += [f"| {t} | {n} |" for t, n in r.by_type.most_common(10)]
    if r.workflows:
        lines += ["", "## Last workflow runs"]
        lines += [f"- {name}: {w.get('conclusion') or w.get('status')} ({_ist(w.get('started'))}) {w.get('url')}"
                  for name, w in r.workflows.items()]
    return subject, "\n".join(lines) + "\n"


def to_html(markdown: str) -> str:
    """Just enough Markdown for this report: headings, bullets, bold, tables."""
    out, in_list, in_table = [], False, False
    for raw in markdown.splitlines():
        line = html.escape(raw)
        while "**" in line:
            line = line.replace("**", "<b>", 1).replace("**", "</b>", 1)
        if in_list and not raw.lstrip().startswith("- "):
            out.append("</ul>")
            in_list = False
        if in_table and not raw.startswith("|"):
            out.append("</table>")
            in_table = False
        if raw.startswith("# "):
            out.append(f"<h2>{line[2:]}</h2>")
        elif raw.startswith("## "):
            out.append(f"<h3>{line[3:]}</h3>")
        elif raw.lstrip().startswith("- "):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{line.lstrip()[2:]}</li>")
        elif raw.startswith("|---"):
            continue
        elif raw.startswith("|"):
            if not in_table:
                out.append('<table cellpadding="4" style="border-collapse:collapse">')
                in_table = True
            cells = [c.strip() for c in line.strip("|").split("|")]
            out.append("<tr>" + "".join(f'<td style="border:1px solid #ddd">{c}</td>' for c in cells) + "</tr>")
        elif raw.strip():
            out.append(f"<p>{line}</p>")
    if in_list:
        out.append("</ul>")
    if in_table:
        out.append("</table>")
    return '<div style="font-family:Arial,sans-serif;font-size:14px">' + "\n".join(out) + "</div>"


# ---------------------------------------------------------------- send ---
def send_email(subject: str, body_md: str) -> bool:
    user, password, to = (os.environ.get(k) for k in ("SMTP_USER", "SMTP_PASSWORD", "REPORT_EMAIL_TO"))
    if not (user and password and to):
        log.info("SMTP_USER / SMTP_PASSWORD / REPORT_EMAIL_TO not set; not emailing")
        return False
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, user, to
    msg.set_content(body_md)
    msg.add_alternative(to_html(body_md), subtype="html")
    host = os.environ.get("SMTP_HOST") or "smtp.gmail.com"
    port = int(os.environ.get("SMTP_PORT") or 465)
    with smtplib.SMTP_SSL(host, port, timeout=30) as smtp:
        smtp.login(user, password)
        smtp.send_message(msg)
    log.info("Report emailed")
    return True


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--print", action="store_true", help="Print the report; don't send it")
    args = parser.parse_args(argv)

    url, key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not url or not key:
        log.error("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set")
        return 2
    from supabase import create_client
    report = collect(create_client(url, key), datetime.now(timezone.utc))
    repo, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN")
    if repo and token:
        report.workflows = github_runs(repo, token)
    report.problems = find_problems(report)
    subject, body = render(report)

    print(subject + "\n\n" + body)
    if args.print:
        return 0
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as f:
            f.write(body)
    try:
        send_email(subject, body)
    except Exception:  # noqa: BLE001
        log.exception("Could not send the report email")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
