"""Find which Techmap companies have a job board the scanner can read.

Usage: uv run python -m tools.discover <techmap_dir> <out.csv> [--limit N]

Reads public career pages, looks for a supported job system, and verifies every hit with
the scanner's own fetchers. Never edits companies.yaml.

Company data: Techmap by Michael Lugassy, https://github.com/mluggy/techmap (ODbL v1.0).
"""

import argparse
import collections
import csv
import html
import json
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse

import requests
import yaml

from scanner import filters, sources

WORKERS = 16
PAGE_TIMEOUT = (8, 15)
MAX_BYTES = 3_000_000
MAX_SUBPAGES = 4
SKIP_HOSTS = ("linkedin.com", "facebook.com", "glassdoor.com", "instagram.com")
FIELDS = [
    "status", "name", "size", "source", "slug", "uid", "token", "tenant", "site",
    "wd_host", "name_match", "openings", "israel", "matched", "careers_url", "note",
]  # fmt: skip

SLUG_PATTERNS = {
    "greenhouse": [
        r"greenhouse\.io/embed/job_(?:board|app)(?:/js)?\?(?:[^\"'\s]*&)?for=([\w-]+)",
        r"boards-api(?:\.eu)?\.greenhouse\.io/v1/boards/([\w-]+)",
        r"(?:job-)?boards(?:\.eu)?\.greenhouse\.io/([\w-]+)",
    ],
    "lever": [
        r"jobs(?:\.eu)?\.lever\.co/([\w.-]+)",
        r"api(?:\.eu)?\.lever\.co/v0/postings/([\w.-]+)",
    ],
    "ashby": [
        r"jobs\.ashbyhq\.com/([\w.%-]+)",
        r"ashbyhq\.com/posting-api/job-board/([\w.%-]+)",
    ],
    "workable": [
        r"apply\.workable\.com/api/v\d/(?:widget/)?accounts/([\w-]+)",
        r"apply\.workable\.com/([\w-]+)",
        r"//([\w-]+)\.workable\.com",
    ],
    "smartrecruiters": [
        r"(?:careers|jobs)\.smartrecruiters\.com/([\w-]+)",
        r"api\.smartrecruiters\.com/v1/companies/([\w-]+)",
    ],
}
NOT_SLUGS = {
    "embed", "v1", "api", "j", "www", "apply", "jobs", "careers", "help", "assets",
    "static", "resources", "oneclick-ui", "favicon.ico", "job-seekers", "get",
}  # fmt: skip
WORKDAY = re.compile(
    r"([\w-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:wday/cxs/[\w-]+/)?"
    r"(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)"
)
COMEET_PAGE = re.compile(r"comeet\.com?/jobs/([\w.-]+)/([0-9A-F]{2}\.[0-9A-F]{3})")
COMEET_UID = re.compile(
    r"(?:careers-api/2\.0/company/|company[-_]?uid[\"']?\s*[:=]\s*[\"'])"
    r"([0-9A-F]{2}\.[0-9A-F]{3})",
    re.IGNORECASE,
)
COMEET_TOKEN = re.compile(r"token[\"']?\s*[:=]\s*[\"']?([0-9A-F]{16,})")
JOB_LINK = re.compile(r"career|job|position|opening|join|vacanc|hiring", re.IGNORECASE)

api_gate = threading.Semaphore(4)  # be gentle with the shared job-board APIs


def get_page(url):
    """Return (text, final_url), capped in size."""
    with requests.get(url, headers=sources.UA, timeout=PAGE_TIMEOUT, stream=True) as r:
        r.raise_for_status()
        body = b""
        for chunk in r.iter_content(65536):
            body += chunk
            if len(body) > MAX_BYTES:
                break
        return body.decode(r.encoding or "utf-8", "replace"), r.url


def find_boards(text):
    """Return candidate board dicts found in page text, most-mentioned first."""
    text = html.unescape(text).replace("\\/", "/").replace("\\u002F", "/")
    hits = collections.Counter()
    for source, patterns in SLUG_PATTERNS.items():
        for pattern in patterns:
            for slug in re.findall(pattern, text):
                slug = unquote(slug).strip(".")
                if slug and slug.lower() not in NOT_SLUGS:
                    hits[(source, slug)] += 1
    for tenant, host, site in WORKDAY.findall(text):
        if site != "wday":
            hits[("workday", tenant, host, site)] += 1
    tokens = COMEET_TOKEN.findall(text)
    pages = {uid: slug for slug, uid in COMEET_PAGE.findall(text)}
    for uid in COMEET_UID.findall(text) + list(pages):
        hits[("comeet", uid)] += 1
    boards = []
    for key, _ in hits.most_common():
        if key[0] == "workday":
            board = {"tenant": key[1], "wd_host": key[2], "site": key[3]}
        elif key[0] == "comeet":
            board = {
                "uid": key[1],
                "token": tokens[0] if tokens else "",
                "slug": pages.get(key[1], ""),
            }
        else:
            board = {"slug": key[1]}
        boards.append({"source": key[0], **board})
    return boards


def add_comeet_token(board):
    """Comeet needs a token; its own hosted jobs page usually carries it."""
    if board["source"] != "comeet" or board.get("token"):
        return
    slug = board.get("slug") or "x"
    with api_gate:
        text, _ = get_page(f"https://www.comeet.com/jobs/{slug}/{board['uid']}")
    found = COMEET_TOKEN.search(text)
    if found:
        board["token"] = found.group(1)


def known_ids(record):
    """Boards Techmap already lists for this company."""
    out = []
    if record.get("greenhouseId"):
        out.append({"source": "greenhouse", "slug": record["greenhouseId"]})
    if record.get("leverId"):
        out.append({"source": "lever", "slug": record["leverId"]})
    if record.get("comeetId") and "/" in record["comeetId"]:
        slug, uid = record["comeetId"].rsplit("/", 1)
        out.append({"source": "comeet", "slug": slug, "uid": uid})
    return out


def squash(value):
    return re.sub(r"[^a-z0-9]", "", (value or "").lower())


def name_matches(record, board):
    """Does the board id look like this company's name or domain?"""
    board_id = squash(board.get("slug") or board.get("tenant"))
    host = urlparse(record.get("websiteUrl") or "").netloc.lower()
    domain = squash(host.removeprefix("www.").split(".")[0])
    return any(
        len(own) >= 3 and len(board_id) >= 3 and (own in board_id or board_id in own)
        for own in (squash(record["name"]), domain)
    )


def crawl(url):
    """Read the career page, then a few job-looking links on the same site."""
    text, final = get_page(url)
    boards = find_boards(final + "\n" + text)
    if boards:
        return boards
    host = urlparse(final).netloc
    links = []
    for href in re.findall(r"href=[\"']([^\"'#]+)", text):
        link = urljoin(final, html.unescape(href))
        parsed = urlparse(link)
        if (
            parsed.scheme in ("http", "https")
            and parsed.netloc == host
            and JOB_LINK.search(parsed.path)
            and not re.search(r"\.(css|js|png|jpe?g|svg|pdf|webp|woff2?)$", parsed.path)
            and link not in links
            and link != final
        ):
            links.append(link)
    for link in links[:MAX_SUBPAGES]:
        try:
            sub, sub_final = get_page(link)
        except requests.RequestException:
            continue
        boards = find_boards(sub_final + "\n" + sub)
        if boards:
            return boards
    return []


def board_key(entry):
    ident = entry.get("uid") or entry.get("slug") or entry.get("tenant")
    return entry["source"], str(ident).lower()


def check(record, tracked):
    """Return one result row for a company."""
    url = record.get("careersUrl") or ""
    row = {"name": record["name"], "size": record["size"], "careers_url": url}
    boards, note = known_ids(record), ""
    host = urlparse(url).netloc.lower()
    if url and not host.endswith(SKIP_HOSTS):
        try:
            boards += crawl(url)
        except (requests.RequestException, ValueError, LookupError) as e:
            code = getattr(getattr(e, "response", None), "status_code", "")
            note = f"page: {type(e).__name__} {code}".strip()
    home = record.get("websiteUrl") or ""
    if not boards and home and home != url:  # career links in Techmap are often stale
        try:
            boards = crawl(home)
        except (requests.RequestException, ValueError, LookupError):
            pass
    if not boards:
        return {**row, "status": "page_error" if note else "no_board", "note": note}

    errors = []
    for board in boards[:4]:
        if board_key(board) in tracked:
            return {**row, **board, "status": "already_tracked"}
        try:
            add_comeet_token(board)
        except requests.RequestException:
            pass
        for wait in (0, 10, 30):
            time.sleep(wait)
            with api_gate:
                jobs, error = sources.fetch_company({"name": record["name"], **board})
            if error != "http 429":
                break
        if error:
            errors.append(f"{board['source']}: {error}")
            continue
        israel = [j for j in jobs if filters.is_israel(j, company_is_israeli=True)]
        matched = [j for j in jobs if filters.passes(j)]
        same = name_matches(record, board)
        status = "ok" if same else "review"
        if not jobs:
            status = "empty" if same else "review"
        return {
            **row, **board, "status": status, "name_match": same,
            "openings": len(jobs), "israel": len(israel), "matched": len(matched),
        }  # fmt: skip
    return {**row, **boards[0], "status": "board_error", "note": "; ".join(errors)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("techmap_dir", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()

    records = [
        json.loads(p.read_text())
        for p in sorted((args.techmap_dir / "companies").glob("*.json"))
    ]
    records = [
        r for r in records if r["isActive"] and (r.get("careersUrl") or known_ids(r))
    ]
    random.Random(0).shuffle(records)  # so --limit is a fair sample
    records = records[: args.limit]
    tracked = {board_key(c) for c in yaml.safe_load(Path("companies.yaml").read_text())}

    rows = []
    with ThreadPoolExecutor(WORKERS) as pool:
        futures = {pool.submit(check, r, tracked): r for r in records}
        for n, future in enumerate(as_completed(futures), 1):
            try:
                rows.append(future.result())
            except Exception as e:  # one odd page must not end the sweep
                record = futures[future]
                rows.append(
                    {"name": record["name"], "status": "crash", "note": repr(e)[:200]}
                )
            if n % 100 == 0:
                print(f"{n}/{len(records)}", flush=True)

    rows.sort(key=lambda r: (r["status"], r["name"].lower()))
    with args.out.open("w", newline="") as f:
        writer = csv.DictWriter(f, FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    print(len(rows), dict(collections.Counter(r["status"] for r in rows)))


if __name__ == "__main__":
    main()
