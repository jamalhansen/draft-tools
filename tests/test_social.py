from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from typer.testing import CliRunner

from draft_tools import letter, social

runner = CliRunner()
URL = "https://jamalhansen.com/blog/how-did-it-go/"
PAGE = """<head><meta property="og:title" content="How Did It Go?">
<meta name="description" content="Plain &amp; short">
<meta content="/blog/how-did-it-go/cover.jpg" property="og:image"></head>"""
CENTRAL = ZoneInfo("America/Chicago")


def note(body, **extra):
    fields = {"title": "How Did It Go?", "subtitle": "The description.", "category": "'[[Newsletter]]'"}
    fields |= {"status": "draft", "from_post": "how-did-it-go"} | extra
    return "---\n" + "".join(f"{k}: {v}\n" for k, v in fields.items()) + "---\n" + body


def post_note(day):
    return (
        "---\ntitle: How Did It Go?\ncategory: '[[Blog Post]]'\nstatus: published\n"
        f"published_date: {day}\nslug: how-did-it-go\n---\nWords.\n"
    )


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(letter, "newsletter_dir", lambda: tmp_path / "newsletter")
    (tmp_path / "blog/posts").mkdir(parents=True)
    (tmp_path / "newsletter/starters/letter-how-did-it-go").mkdir(parents=True)
    return tmp_path


def write(vault, body="Post.\n\n[Read this on the site](x)\n\nWhat would you build?\n\n-Jamal\n", day=None):
    day = day or datetime.now().astimezone().date() - timedelta(days=1)
    (vault / "blog/posts/how-did-it-go.md").write_text(post_note(day))
    (vault / "newsletter/starters/letter-how-did-it-go/letter-how-did-it-go.md").write_text(note(body))


@pytest.mark.parametrize(
    ("body", "want"),
    [
        ("Post.\n\n[Read this on the site](x)\n\nWhat would\nyou build?\n\n-Jamal\n", "What would you build?"),
        ("Post.\n\n[Read this on the site](x)\n\n> [!todo] Replace this line with one question.\n\n-Jamal\n", ""),
        ("Post.\n\n[Read this on the site](x)\n\n-Jamal\n", ""),
        ("", ""),
    ],
)
def test_closing_question(body, want):
    assert social.closing_question(body) == want


def test_card_comes_from_the_page():
    card = social.page_card(URL, PAGE)
    assert card == social.Card(
        "How Did It Go?", "Plain & short", "https://jamalhansen.com/blog/how-did-it-go/cover.jpg"
    )
    assert social.page_card(URL, "<p>nothing</p>") == social.Card("", "", "")


def test_record_links_the_shown_address_to_the_tagged_one():
    rec = social.record(
        "Café?", URL, "how-did-it-go", social.Card("T", "D", ""), None, datetime(2026, 12, 27, tzinfo=UTC)
    )
    index = rec["facets"][0]["index"]
    assert rec["text"].encode()[index["byteStart"] : index["byteEnd"]].decode() == "jamalhansen.com/blog/how-did-it-go/"
    link = rec["facets"][0]["features"][0]["uri"]
    assert link == URL + "?utm_source=bluesky&utm_medium=social&utm_campaign=how-did-it-go"
    assert rec["embed"]["external"] == {"uri": link, "title": "T", "description": "D"}
    assert rec["createdAt"] == "2026-12-27T00:00:00.000Z"


def test_already_posted_ignores_tags():
    feed = {
        "feed": [
            {"post": {"record": {"embed": {"external": {"uri": URL + "?utm_source=bluesky"}}}}},
            {"post": {"record": {"facets": [{"features": [{"uri": "https://jamalhansen.com/blog/other"}]}]}}},
        ]
    }
    assert social.already_posted(URL, feed)
    assert social.already_posted("https://jamalhansen.com/blog/other/", feed)
    assert not social.already_posted("https://jamalhansen.com/blog/third/", feed)


def test_credentials_from_the_keychain(monkeypatch):
    class Done:
        stdout = '    "acct"<blob>="jamalhansen.bsky.social"\n'
        stderr = 'password: "abcd-efgh"\n'

    monkeypatch.delenv("BLUESKY_HANDLE", raising=False)
    monkeypatch.delenv("BLUESKY_APP_PASSWORD", raising=False)
    monkeypatch.setattr(social.subprocess, "run", lambda *a, **k: Done())
    assert social.credentials() == ("jamalhansen.bsky.social", "abcd-efgh")


@pytest.fixture
def online(monkeypatch):
    sent, copied = [], []
    monkeypatch.setattr(social, "credentials", lambda: (social.HANDLE, "pw"))
    monkeypatch.setattr(social, "request", lambda url, **k: PAGE.encode())
    monkeypatch.setattr(social, "recent_feed", lambda handle: {"feed": []})
    monkeypatch.setattr(social, "send", lambda rec, image, kind, handle, pw: sent.append((rec, image)) or "posted-at")
    monkeypatch.setattr(letter, "copy_plain", lambda text: copied.append(text) or True)
    return sent, copied


def test_social_posts_the_question_only_on_a_yes(vault, online):
    sent, copied = online
    write(vault)
    assert runner.invoke(letter.app, ["social"], input="n\n").exit_code == 1
    assert runner.invoke(letter.app, ["social", "--dry-run"]).exit_code == 0
    assert sent == []
    result = runner.invoke(letter.app, ["social"], input="y\n")
    assert result.exit_code == 0, result.output
    ((rec, image),) = sent
    assert rec["text"] == "What would you build?\n\njamalhansen.com/blog/how-did-it-go/"
    assert image == PAGE.encode() and "utm_source=linkedin" in copied[0]


def test_social_other_words_and_unattended(vault, online):
    sent, copied = online
    write(vault)
    assert runner.invoke(letter.app, ["social", "--description", "--yes"]).exit_code == 0
    assert runner.invoke(letter.app, ["social", "--text", "Mine.", "--yes"]).exit_code == 0
    assert [rec["text"].split("\n")[0] for rec, _ in sent] == ["The description.", "Mine."]
    assert copied == []


def test_social_refuses(vault, online, monkeypatch):
    sent, _ = online
    assert runner.invoke(letter.app, ["social", "--yes"]).exit_code == 0  # no letter: nothing to do
    write(vault, body="Post.\n\n> [!todo] Replace this line with one question to reply to.\n\n-Jamal\n")
    assert "no closing question" in runner.invoke(letter.app, ["social", "--yes"]).output
    write(vault, body=f"Post.\n\n{'long ' * 70}?\n\n-Jamal\n")
    assert "characters" in runner.invoke(letter.app, ["social", "--yes"]).output
    write(vault, day=datetime.now().astimezone().date() + timedelta(days=2))
    assert "not out yet" in runner.invoke(letter.app, ["social", "how-did", "--yes"]).output
    write(vault)
    monkeypatch.setattr(social, "credentials", lambda: ("ham-jansen.bsky.social", "pw"))
    assert "no Bluesky login" in runner.invoke(letter.app, ["social", "--yes"]).output
    monkeypatch.setattr(
        social, "recent_feed", lambda handle: {"feed": [{"post": {"record": {"embed": {"external": {"uri": URL}}}}}]}
    )
    assert "Already on Bluesky" in runner.invoke(letter.app, ["social", "--yes"]).output
    assert sent == []


@pytest.mark.parametrize(
    ("post_day", "on", "want"),
    [
        (date(2026, 12, 30), None, datetime(2027, 1, 1, 10, tzinfo=CENTRAL)),  # Wednesday post, Friday letter
        (date(2027, 1, 1), None, datetime(2027, 1, 8, 10, tzinfo=CENTRAL)),  # a Friday post waits a week
        (date(2026, 12, 31), None, datetime(2027, 1, 1, 10, tzinfo=CENTRAL)),
        (None, "2027-01-05", datetime(2027, 1, 5, 10, tzinfo=CENTRAL)),
    ],
)
def test_send_time(post_day, on, want):
    assert letter.send_time(post_day, on, datetime(2026, 12, 27, tzinfo=UTC)) == want


def test_send_time_refuses_the_past_and_no_day():
    now = datetime(2027, 2, 1, tzinfo=UTC)
    with pytest.raises(ValueError, match="has passed"):
        letter.send_time(date(2026, 12, 30), None, now)
    with pytest.raises(ValueError, match="--on"):
        letter.send_time(None, None, now)


def test_not_ready_names_what_does_not_load():
    now = datetime(2026, 12, 31, 13, tzinfo=UTC)
    body = "![alt](https://jamalhansen.com/blog/x/cover.jpg) ![other](https://example.com/a.png)"
    soon = {
        "subject": "Seniors",
        "publish_date": "2027-01-01T16:00:00Z",
        "canonical_url": "https://jamalhansen.com/blog/x/",
        "body": body,
    }
    later = soon | {"publish_date": "2027-01-08T16:00:00Z"}
    assert letter.not_ready([soon, later], now, lambda url: True) == []
    (line,) = letter.not_ready([soon, later], now, lambda url: not url.endswith(".jpg"))
    assert "Seniors" in line and "Friday 10:00" in line and line.endswith("cover.jpg") and "example.com" not in line
