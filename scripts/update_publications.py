#!/usr/bin/env python3
"""Update _data/publications.json from members' ORCID records.

For every current member with an `orcid` in _data/members.yml, list the DOIs
on their public ORCID record, then resolve each DOI's metadata via Crossref.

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
from datetime import datetime, timezone

import requests
import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MEMBERS_FILE = os.path.join(ROOT, '_data', 'members.yml')
OUTPUT_FILE = os.path.join(ROOT, '_data', 'publications.json')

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


def extract_pub_from_crossref(item):
    authors = []
    for a in item.get('author', []) or []:
        name = ' '.join(filter(None, [a.get('given'), a.get('family')])) or a.get('name') or ''
        if name:
            authors.append(name)
    issued = (item.get('issued', {}).get('date-parts') or [[None]])[0]
    doi = (item.get('DOI') or '').lower() or None
    return {
        'title': ' '.join(item.get('title') or []).strip(),
        'authors': ', '.join(authors),
        'authors_list': authors,
        'venue': ' '.join(item.get('container-title') or []).strip(),
        'year': issued[0] if issued else None,
        'doi': doi,
        'url': f'https://doi.org/{doi}' if doi else item.get('URL'),
        'type': item.get('type'),
    }


def pub_from_orcid_summary(doi, summary):
    """Minimal entry from ORCID data, used when Crossref is unavailable."""
    title = (((summary.get('title') or {}).get('title') or {}).get('value') or '').strip()
    venue = ((summary.get('journal-title') or {}).get('value') or '').strip()
    year = (((summary.get('publication-date') or {}).get('year') or {}).get('value'))
    otype = (summary.get('type') or '').lower()
    return {
        'title': title,
        'authors': '',
        'authors_list': [],
        'venue': venue,
        'year': int(year) if year and str(year).isdigit() else None,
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
    current = [m for m in members.get('current', []) if m.get('orcid')]

    previous = load_previous()
    prev_items = previous.get('items', [])
    cache = {p['doi'].lower(): p for p in prev_items if p.get('doi')}
    prev_skipped = sorted(previous.get('skipped_dois', []))
    skipped = set(prev_skipped)

    # 1. Gather DOIs from ORCID.
    dois = {}
    orcid_failed = False
    for m in current:
        try:
            for doi, summary in orcid_dois(m['orcid']).items():
                dois.setdefault(doi, summary)
        except Exception as e:
            orcid_failed = True
            print(f"WARN: ORCID fetch failed for {m.get('name')} ({m['orcid']}): {e}", file=sys.stderr)

    # If any ORCID record could not be read, keep everything we listed before
    # so that a temporary outage never removes papers from the site.
    if orcid_failed:
        for doi in cache:
            dois.setdefault(doi, None)

    # 2. Resolve metadata: reuse cache, query Crossref only when needed.
    pubs = []
    queried = 0
    for doi, summary in dois.items():
        cached = cache.get(doi)
        if cached and not cached.get('partial'):
            pubs.append(cached)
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
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 404 and not cached:
                skipped.add(doi)  # not a Crossref DOI (e.g. a DataCite dataset)
                continue
            print(f'WARN: Crossref lookup failed for {doi}: {e}', file=sys.stderr)
            if cached:
                pubs.append(cached)
            elif summary:
                pubs.append(pub_from_orcid_summary(doi, summary))
        except Exception as e:
            print(f'WARN: Crossref lookup failed for {doi}: {e}', file=sys.stderr)
            if cached:
                pubs.append(cached)
            elif summary:
                pubs.append(pub_from_orcid_summary(doi, summary))

    # Keep only peer-reviewed journal articles with a title.
    pubs = [p for p in pubs if p.get('type') == 'journal-article' and p.get('title')]
    pubs.sort(key=lambda x: (x.get('year') or 0, x.get('title') or ''), reverse=True)

    print(f'{len(dois)} DOIs from ORCID; {queried} Crossref lookups; '
          f'{len(pubs)} journal articles (previously {len(prev_items)}).')

    skipped = sorted(skipped)
    if pubs == prev_items and skipped == prev_skipped:
        print('No changes to publications.')
        return

    out = {
        'generated_at': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'count': len(pubs),
        'items': pubs,
        'skipped_dois': skipped,
    }
    with open(OUTPUT_FILE, 'w') as f:
        json.dump(out, f, indent=2, ensure_ascii=False)
        f.write('\n')
    print(f'Wrote {len(pubs)} publications to {OUTPUT_FILE}')


if __name__ == '__main__':
    main()
