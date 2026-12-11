#!/usr/bin/env python3
"""Update _data/publications.json from members' ORCID records.

For every member (current or alumni) with an `orcid` in _data/members.yml,
list the DOIs on their public ORCID record, then resolve each DOI's metadata
via Crossref.

Every journal article is stored with its publication date and the members
who wrote it (`members`: listed on their ORCID, or matched by name in the
author list, using `aliases` from members.yml for name variants). `in_group` marks the papers produced during
members' time in the group (rules in _data/publication_rules.yml); the site
only shows those. Keeping the others avoids looking them up again.

Robustness rules (so the site never shows a random subset of papers):
  * Metadata already in publications.json is reused; Crossref is only queried
    for DOIs we have not seen before (or that were only partially resolved).
  * Network calls are retried with backoff.
  * If a Crossref lookup fails, the paper is kept using the previous entry, or
    failing that, the basic metadata from ORCID (and retried next run).
  * If an ORCID fetch fails, that member's previously listed papers are kept.
  * DOIs that are not journal articles (preprints, datasets, ...) are recorded
    in `skipped_dois` so they are not looked up again every week.
  * The file is only rewritten when the list of papers actually changes.
"""
import json
import os
import sys
import time
import unicodedata
from datetime import datetime, timezone

import requests
import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MEMBERS_FILE = os.path.join(ROOT, '_data', 'members.yml')
OUTPUT_FILE = os.path.join(ROOT, '_data', 'publications.json')
RULES_FILE = os.path.join(ROOT, '_data', 'publication_rules.yml')

CR_API = 'https://api.crossref.org/works/{doi}'
ORCID_WORKS = 'https://pub.orcid.org/v3.0/{orcid}/works'

SESSION = requests.Session()
SESSION.headers.update({
    'User-Agent': 'ODyn-StAndrews.github.io/1.0 (+https://github.com/ODyn-StAndrews)'
})

RETRIES = 4


def get_json(url, **kwargs):
    """GET JSON with retries on network errors, 429 and 5xx responses."""
    for attempt in range(RETRIES):
        try:
            r = SESSION.get(url, timeout=30, **kwargs)
            if r.status_code == 404:
                r.raise_for_status()  # permanent; don't retry
            if r.status_code == 429 or r.status_code >= 500:
                raise requests.HTTPError(f'HTTP {r.status_code}', response=r)
            r.raise_for_status()
            return r.json()
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 404:
                raise
            err = e
        except (requests.ConnectionError, requests.Timeout, ValueError) as e:
            err = e
        if attempt < RETRIES - 1:
            time.sleep(2 ** attempt * 2)
    raise err


def format_date(year, month=None, day=None):
    """YYYY-MM-DD; a missing month or day is taken as the middle of the range."""
    try:
        y = int(year)
    except (TypeError, ValueError):
        return None
    m = int(month) if month else 7
    d = int(day) if day else (1 if not month else 15)
    return f'{y:04d}-{m:02d}-{d:02d}'


def to_month(value):
    """Parse a YYYY-MM (or YYYY-MM-DD / date) value to a month index."""
    if value is None or value == '':
        return None
    s = str(value)
    y, m = int(s[:4]), int(s[5:7]) if len(s) >= 7 else 1
    return y * 12 + (m - 1)


def membership_windows(people, lag):
    """{slug: (first_month, last_month or None)} with the publication lag applied."""
    windows = {}
    for p in people:
        start = to_month(p.get('start'))
        if start is None:
            continue
        end = to_month(p.get('end'))
        windows[p['slug']] = (start + lag, end + lag if end is not None else None)
    return windows


def name_key(name):
    """'Graeme A. MacGilchrist' -> ('macgilchrist', 'g'); accents and case ignored."""
    s = unicodedata.normalize('NFKD', name or '')
    s = ''.join(c for c in s if not unicodedata.combining(c)).lower()
    parts = [p for p in s.replace('.', ' ').replace(',', ' ').split() if p]
    if len(parts) < 2:
        return None
    return parts[-1].replace('-', '').replace('\u2010', ''), parts[0][0]


def author_matches(pub, people):
    """Slugs of members whose name (or an alias) appears in the author list."""
    authors = {name_key(a) for a in pub.get('authors_list') or []}
    found = set()
    for p in people:
        for n in [p.get('name')] + list(p.get('aliases') or []):
            if name_key(n) in authors:
                found.add(p['slug'])
    return found


def in_group(pub, windows, include, exclude):
    doi = (pub.get('doi') or '').lower()
    if doi in include:
        return True
    if doi in exclude:
        return False
    when = to_month(pub.get('date'))
    if when is None:
        return False
    for slug in pub.get('members', []):
        w = windows.get(slug)
        if w and w[0] <= when and (w[1] is None or when <= w[1]):
            return True
    return False


def extract_pub_from_crossref(item):
    authors = []
    for a in item.get('author', []) or []:
        name = ' '.join(filter(None, [a.get('given'), a.get('family')])) or a.get('name') or ''
        if name:
            authors.append(name)
    issued = (item.get('issued', {}).get('date-parts') or [[None]])[0]
    doi = (item.get('DOI') or '').lower() or None
    date = format_date(*(list(issued) + [None, None])[:3]) if issued else None
    return {
        'title': ' '.join(item.get('title') or []).strip(),
        'authors': ', '.join(authors),
        'authors_list': authors,
        'venue': ' '.join(item.get('container-title') or []).strip(),
        'year': issued[0] if issued else None,
        'date': date,
        'doi': doi,
        'url': f'https://doi.org/{doi}' if doi else item.get('URL'),
        'type': item.get('type'),
    }


def pub_from_orcid_summary(doi, summary):
    """Minimal entry from ORCID data, used when Crossref is unavailable."""
    title = (((summary.get('title') or {}).get('title') or {}).get('value') or '').strip()
    venue = ((summary.get('journal-title') or {}).get('value') or '').strip()
    pdate = summary.get('publication-date') or {}
    year, month, day = (((pdate.get(k) or {}).get('value')) for k in ('year', 'month', 'day'))
    otype = (summary.get('type') or '').lower()
    return {
        'title': title,
        'authors': '',
        'authors_list': [],
        'venue': venue,
        'year': int(year) if year and str(year).isdigit() else None,
        'date': format_date(year, month, day),
        'doi': doi,
        'url': f'https://doi.org/{doi}',
        'type': 'journal-article' if otype == 'journal-article' else otype,
        'partial': True,  # authors missing; retry Crossref next run
    }


def orcid_dois(orcid):
    """Return {doi: work-summary} for works on an ORCID record."""
    data = get_json(ORCID_WORKS.format(orcid=orcid), headers={'Accept': 'application/json'})
    found = {}
    for g in data.get('group', []) or []:
        for s in g.get('work-summary') or []:
            for e in (s.get('external-ids') or {}).get('external-id', []) or []:
                if (e.get('external-id-type') or '').lower() != 'doi':
                    continue
                if (e.get('external-id-relationship') or 'self').lower() != 'self':
                    continue
                doi = (e.get('external-id-value') or '').strip().lower()
                for prefix in ('https://doi.org/', 'http://doi.org/', 'doi:'):
                    if doi.startswith(prefix):
                        doi = doi[len(prefix):]
                if doi and doi not in found:
                    found[doi] = s
    return found


def load_previous():
    try:
        with open(OUTPUT_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {'items': []}


def main():
    with open(MEMBERS_FILE) as f:
        members = yaml.safe_load(f) or {}
    try:
        with open(RULES_FILE) as f:
            rules = yaml.safe_load(f) or {}
    except OSError:
        rules = {}
    lag = int(rules.get('publication_lag_months') or 0)
    include = {(r.get('doi') or '').lower() for r in rules.get('include') or []}
    exclude = {(r.get('doi') or '').lower() for r in rules.get('exclude') or []}

    everyone = (members.get('current') or []) + (members.get('alumni') or [])
    people = [m for m in everyone if m.get('orcid')]
    for p in people:
        if not p.get('start'):
            print(f"NOTE: {p.get('name')} has no start date, so none of their papers "
                  f"count unless a co-author's dates cover them.", file=sys.stderr)
    windows = membership_windows(everyone, lag)

    previous = load_previous()
    prev_items = previous.get('items', [])
    cache = {p['doi'].lower(): p for p in prev_items if p.get('doi')}
    prev_skipped = sorted(previous.get('skipped_dois', []))
    skipped = set(prev_skipped)

    # 1. Gather DOIs from ORCID, remembering which members list each one.
    dois = {}
    listed_by = {}
    failed = set()
    for m in people:
        try:
            for doi, summary in orcid_dois(m['orcid']).items():
                dois.setdefault(doi, summary)
                listed_by.setdefault(doi, set()).add(m['slug'])
        except Exception as e:
            failed.add(m['slug'])
            print(f"WARN: ORCID fetch failed for {m.get('name')} ({m['orcid']}): {e}", file=sys.stderr)

    # If a member's ORCID record could not be read, keep the papers we
    # previously attributed to them, so an outage never removes papers.
    if failed:
        for doi, p in cache.items():
            kept = failed.intersection(p.get('members', []))
            if kept:
                dois.setdefault(doi, None)
                listed_by.setdefault(doi, set()).update(kept)

    # 2. Resolve metadata: reuse cache, query Crossref only when needed.
    pubs = []
    queried = 0
    for doi, summary in dois.items():
        cached = cache.get(doi)
        if cached and not cached.get('partial') and cached.get('date'):
            pubs.append(dict(cached))
            continue
        if doi in skipped and not cached:
            continue
        try:
            queried += 1
            item = get_json(CR_API.format(doi=requests.utils.quote(doi))).get('message', {})
            pub = extract_pub_from_crossref(item)
            if pub.get('type') == 'journal-article':
                pubs.append(pub)
            else:
                skipped.add(doi)
        except Exception as e:
            if (isinstance(e, requests.HTTPError) and e.response is not None
                    and e.response.status_code == 404 and not cached):
                skipped.add(doi)  # not a Crossref DOI (e.g. a DataCite dataset)
                continue
            print(f'WARN: Crossref lookup failed for {doi}: {e}', file=sys.stderr)
            if cached:
                pubs.append(dict(cached))
            elif summary:
                pubs.append(pub_from_orcid_summary(doi, summary))

    # Keep only peer-reviewed journal articles with a title; attribute them.
    pubs = [p for p in pubs if p.get('type') == 'journal-article' and p.get('title')]
    for p in pubs:
        listed = listed_by.get((p.get('doi') or '').lower(), set())
        p['members'] = sorted(set(listed) | author_matches(p, everyone))
        p['in_group'] = in_group(p, windows, include, exclude)
    pubs.sort(key=lambda x: (x.get('date') or '', x.get('title') or ''), reverse=True)

    n_group = sum(p['in_group'] for p in pubs)
    print(f'{len(dois)} DOIs from ORCID; {queried} Crossref lookups; '
          f'{len(pubs)} journal articles, {n_group} from time in the group.')

    skipped = sorted(skipped)
    if pubs == prev_items and skipped == prev_skipped:
        print('No changes to publications.')
        return

    out = {
        'generated_at': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'count': n_group,
        'items': pubs,
        'skipped_dois': skipped,
    }
    with open(OUTPUT_FILE, 'w') as f:
        json.dump(out, f, indent=2, ensure_ascii=False)
        f.write('\n')
    print(f'Wrote {len(pubs)} publications ({n_group} in group) to {OUTPUT_FILE}')


if __name__ == '__main__':
    main()
