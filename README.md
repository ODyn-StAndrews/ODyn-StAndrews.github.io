# ODyn-StAndrews.github.io

Modular Jekyll site for Ocean Dynamics @ St Andrews.

How to add content

- Add a person: create a Markdown file in `_people/` with front matter:

  ---
  title: Dr. Jane Doe
  role: Expert in Computational Biology
  image: https://example.com/jane.jpg
  order: 1
  ---

  Then add the bio below the front matter. A profile page is generated at `/people/jane-doe/`, and the person appears on the homepage automatically.

- Add a research topic: create a Markdown file in `_research/` with front matter:

  ---
  title: Topic Title
  summary: One-line summary shown on home page
  image: https://example.com/topic.jpg
  order: 1
  ---

  Add detailed content below. A page is generated at `/research/topic-title/`, and the topic appears on the homepage automatically.

Structure

- `_layouts/` page templates
- `_includes/` reusable HTML snippets
- `_people/` collection of people (auto-rendered)
- `_research/` collection of research topics (auto-rendered)
- `assets/css/styles.css` site styles
- `assets/js/main.js` site JavaScript
- `assets/video/wash1.mp4` header background video

Local preview (Jekyll)

Option A: Quick one‑liner
- Install dependencies and serve in one go:
  - `BUNDLE_PATH=vendor/bundle bundle install && bundle exec jekyll serve --livereload`
  - Open: http://127.0.0.1:4000/

Option B: Helper script
- Run `./scripts/serve.sh`
- It installs gems locally under `vendor/bundle` and starts the server detached.
- Open: http://127.0.0.1:4000/

Notes
- Requires Ruby (>= 3.0 recommended) and Bundler (`gem install bundler`).
- Live reload rebuilds on file changes. Stop the detached server with `pkill -f jekyll` if needed.

Publications data and author highlighting

- Source: Publications are fetched via ORCID (preferred) and resolved with Crossref.
- Filtering: Only peer‑reviewed journal articles are kept (`type == journal-article`).
- Who is included: current members and alumni with an `orcid` in `_data/members.yml`. A paper is attributed to a member if it is on their ORCID record or their name (or an `alias`) is in the author list.
- Group papers only: each member has `start` / `end` dates (YYYY-MM). A paper is shown only if it was published during a member's time in the group, shifted by `publication_lag_months` (see `_data/publication_rules.yml`, which also has per-DOI `include` / `exclude` overrides). Other papers stay in `publications.json` with `in_group: false` but are not shown.
- Research themes: list DOIs under `papers:` in a `_research/*.md` file; the "Selected papers" list is built from the publications data and only shows group papers.
- Editing `members.yml` or `publication_rules.yml` on GitHub re-runs the updater automatically.
- Highlighting: On the homepage, authors that match an Ocean Dynamics member are bolded.
  - Matching uses case‑insensitive normalization that removes spaces, periods, commas, and hyphens.
  - It also matches on first‑initial + last name (e.g., `gmacgilchrist`, `macgilchristg`).
  - For names with diacritics or known variants, add `aliases:` under that member, e.g.:

    - slug: nelson-poumaere
      name: Nelson Poumaëre
      orcid: 0000-0000-0000-0000
      aliases:
        - Nelson Poumaere

- Update: Trigger the GitHub Action “Update publications” (manual or weekly), or run locally:

  `python3 scripts/update_publications.py`
