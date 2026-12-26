"""Experience parsing. Most lines are from real postings seen on 2026-12-26."""

import pytest

from scanner import email_digest, experience, filters, run, sources, store


@pytest.mark.parametrize(
    "text,expected",
    [
        ("5+ years of experience in visual design", 5),
        ("At least 3 years of Product Management experience", 3),
        ("3-5 years of hands-on marketing operations experience", 3),
        ("4–7 years of experience as a Project Manager", 4),
        ("5+ years in partnerships, channel, or direct sales", 5),
        ("3+ years designing B2C digital products at scale.", 3),
        ("Minimum of five years of experience", 5),
        ("2-4 years of experience in marketing operations or marketing automation - "
         "B2B, SaaS or cybersecurity experience is an advantage.", 2),
        ("ניסיון של 3 שנים לפחות בהנחיית קבוצות", 3),
        ("שנתיים ניסיון בניהול פרויקטים", 2),
        ("5+ years of product experience\n2+ years of experience with AI", 5),
        ("Proven experience in product management", None),
        ("5 years of experience in fintech - an advantage", None),
        ("Nice to have: 5+ years of experience in gaming", None),
        ("We are a company with over 20 years of experience", None),
        ("Founded 10 years ago", None),
        ("", None),
    ],
)  # fmt: skip
def test_minimum_years(text, expected):
    assert experience.minimum_years(text) == expected


def test_to_text_reads_escaped_html_line_by_line():
    text = experience.to_text(
        "&lt;ul&gt;&lt;li&gt;4+ years in ops&lt;/li&gt;&lt;li&gt;Nice&lt;/li&gt;"
    )
    assert experience.minimum_years(text) == 4


@pytest.mark.parametrize("years,fits", [(None, True), (1, True), (3, True), (4, False)])
def test_experience_limit(years, fits):
    assert filters.experience_fits(years) is fits


def test_new_jobs_over_the_limit_are_dropped(monkeypatch):
    monkeypatch.setattr(sources, "fetch_description", lambda job: None)
    jobs = [
        {"title": "junior", "description": "2+ years of experience"},
        {"title": "veteran", "description": "6+ years of experience"},
        {"title": "unknown"},
    ]
    kept = run.fits_experience(jobs)
    assert [(j["title"], j["min_years"]) for j in kept] == [
        ("junior", 2),
        ("unknown", None),
    ]


def test_old_ledger_gains_the_years_column(tmp_path):
    path = tmp_path / "old.sqlite"
    conn = store.connect(path)
    conn.execute("ALTER TABLE jobs DROP COLUMN min_years")
    conn.commit()
    conn.close()
    job = dict.fromkeys(("title", "company", "location", "url", "source"), "x")
    conn = store.connect(path)
    store.record_new(conn, [{**job, "job_uid": "a:1", "min_years": 2}], "2026-12-26")
    assert store.unemailed(conn)[0]["min_years"] == 2


def test_email_shows_the_years():
    assert email_digest.experience_label({"min_years": 1}) == "1+ year"
    assert email_digest.experience_label({"min_years": 3}) == "3+ years"
    assert email_digest.experience_label({}) == "experience not listed"
