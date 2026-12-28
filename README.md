# draft-tools

Move blog post outlines in the vault toward drafts. Neither command writes the post for
you: `scaffold` gives the outline a drafting structure, and `talk` puts your spoken words
under the right headings.

```bash
uv tool install '~/projects/local-first/draft-tools[voice]'   # [voice] adds mlx-whisper for audio

draft list                       # outlines by series and position (--status draft for drafts)
draft scaffold <note.md>         # outline -> drafting skeleton, status: draft
draft talk <note.md> memo.m4a    # spoken first draft into the note's sections
```

Every write backs the note up to `~/.local/share/draft-tools/backups/<timestamp>/` first, and
`--dry-run` prints the result instead of writing.

## scaffold

- Prose, code and tables in the outline stay as they are.
- Bullet lists become `<!-- outline: ... -->` comments: prompts to write over, then delete.
- A direct-answer slot goes under the title, and each section gets a word budget from
  `--target-words` (default 1200 for the whole post).
- Fill-in markers (`[fill ...]`, `(Fill in ...)`) are collected in a TODO comment at the top.
- Code blocks without a test annotation get `<!-- test:skip -->` (with a TODO above it).
  blog-validate starts running a post's code once it leaves `outline`, and outlines are
  full of illustrative snippets.
- `status: outline` becomes `status: draft`. Anything else is refused unless `--force`.

## talk

Record yourself explaining the post, e.g. on a walk, and pass the recording. Keep it out
of the Voice folder that voice-watcher processes, or it becomes a journal entry.

1. Audio is transcribed locally with Whisper (mlx-whisper). A `.txt`/`.md` transcript works too.
2. The transcript is split into sentences, and a local model only decides which section
   each sentence belongs to. It never writes text: the draft is your sentences, with
   filler (um, uh, "you know", "like") removed by rule.
3. Each section gets its sentences under a `<!-- spoken draft (rough) -->` marker. Asides
   and anything unassigned go under `## Spoken, not yet placed`, so nothing is dropped.

An outline is scaffolded first (`--no-scaffold` to skip). The default model is `gemma4` when
it's installed: in a side-by-side on a real outline it was the only local model that sorted
sentences by topic (phi4, which `@best` picks, assigned them in order).

## Checking and sending

| Command | What it does |
|---|---|
| `draft check <note>` | What is left to fix in a post, and paragraphs over 80 words to break up. Also the cut from the spoken draft, hedges and repeated points. `make publish` in jamalhansen.com runs it first. |
| `letter from-post [name]` | Starts the week's letter from a published post. |
| `letter check [name]` | The same for a newsletter letter, plus length, sign-off and a closing question. |
| `letter preview [name]` | The letter in the browser. |
| `letter publish [name]` | Checks it and makes a draft in Buttondown through its API (key in the Keychain item `buttondown`, or `BUTTONDOWN_API_KEY`). `--test` also sends the draft to the feed mailbox (address read from the Keychain item `tldr-feed`; the feeds ignore it), and `--test-to you@example.com` sends it anywhere else. It never sends to the list: you press send in Buttondown. With no key it copies the Markdown and opens a new email to paste into. |
| `letter publish --schedule` | The same, then schedules it: it goes to the list by itself on the first Friday after its post's day, 10 AM Central (`send_weekday`, `send_time`, `send_zone` in the tool's settings). `--on YYYY-MM-DD` names another day. It refuses a day that already has a letter. To stop one, move it back to draft in Buttondown. |
| `letter social [name]` | Posts the letter's closing question and its post's link to Bluesky, with the page's own card, after showing it and asking. No name: the letter whose post came out most recently. `--description` uses the post's description, `--text "..."` your own words, `--yes` skips the question. It posts only from `jamalhansen.bsky.social` (login from `BLUESKY_HANDLE` and `BLUESKY_APP_PASSWORD`, or the Keychain item `bluesky`), never twice for one post, and never before the post is out. The same words with a LinkedIn-tagged link are copied for pasting there. |
| `letter sync` | Each morning it also checks every letter scheduled for the next two days: if its post or a picture on the blog does not load, it says so. Reads Buttondown's public archive feed; sent letters become `published` and move to `newsletter/issues/`. A note that still points to the old beehiiv page gets the Buttondown address. |
| `draft tidy` | Moves the working files of published posts and letters to `archive/working-files/`, whole. |

Links to jamalhansen.com are tagged on the way out (`utm_source=newsletter`, `utm_medium=email`, and the letter's file name
as `utm_campaign`), so Plausible shows which letter sent a visitor. The note itself is not changed.

### from-post

With no name it takes the newest post published in the last seven days and lists the others; a name (part of the title or
slug) picks any published post, however old. It writes `newsletter/starters/letter-<slug>/letter-<slug>.md` with an embed of
the post (`![[post]]`, which Obsidian shows in place) and two placeholders for your own words: three opening lines and a
question to reply to. The post is not copied: `letter check`, `preview` and `publish` read it when they run and put it
where the embed is, under its cover picture, with links and images pointed at jamalhansen.com (image names are read from
the site repo, `site_repo` setting, default `~/projects/jamalhansen.com`) and a link to the post. So the email always has
the post as it is now. If `letter-<slug>-working.md` is already in that folder with a `## For the letter` section (the queue
job saves the weekly two-question recording there), those words go in a box under the first placeholder, word for word,
and `letter check` stops until the box is deleted. To change the post's words for one email only, replace the embed with the text. A letter written
before 2026-12-27 holds a full copy and works as before. `letter check` stops while either is there. It will not write a
second letter for the same post, and `--dry-run` prints instead of writing. Because the letter carries the whole post, the
length warning is off for it.

### What `draft check` shows for cutting

- Words in the draft against the `## Draft zero` of `<slug>-working.md`, beside the note or in `archive/working-files/`.
- Hedges ("I think", "maybe", "kind of" and so on) by line, outside quotes and code.
- Up to ten pairs of sentences in different paragraphs that share five words in a row or most of their main words.

These only point. Nothing is rewritten and none of it blocks publishing.

`name` is any part of the title; leave it out when only one letter is in draft. `letter sync` and
`draft tidy` run every morning (`com.localfirst.letter-sync`).

The wording rules are [Vale](https://vale.sh) patterns in `src/draft_tools/vale/styles/` (`brew install vale`), plus the
phrases in Contexta's `ops/banned-phrases.txt`. STOP lines block publishing: working notes, bracketed words, starter
prompts, and in letters anything an email cannot show. The rest are for a look. The ready-made Vale styles are off on
purpose: they raised 2,311 alerts on 24 published posts.

If a subject was changed in Buttondown, `letter sync` says so; put the page address in the note's `canonical_url`.
