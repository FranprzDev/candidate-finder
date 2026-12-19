# candidate-finder

Find people for a search profile, then check whether they are real.

Give it a profile in plain text. It pulls candidate LinkedIn profiles from public
search results, verifies each person **outside LinkedIn** (press, company website,
conference pages, SEC filings) and returns a table with the evidence next to the
name, the red flags kept separate, and a confidence score with a one-line reason.

Single file, Python 3, no dependencies.

```
$ python3 candidate_finder.py --profile "power transmission expert: HVDC, power transformers, CIGRE A2" --candidates 8

[1/2] discovering LinkedIn profiles ...
  8 profiles found

[2/2] verifying each profile outside LinkedIn ...
  Roberto Zannol      high   5 independent source(s), 2 with company or title: hitachienergy.com, ...
  Jakob Gaugl        high   5 independent source(s), 2 with company or title: siemens-energy.com, ...

[table]
#   NAME                 COMPANY              PROFILE                CTRY  CONFIDENCE  SCORE
1   Roberto Zannol       Hitachi Energy       roberto-zannol-a1118b19 IT    high (7.0)  5 independent source(s) ...
2   Jakob Gaugl          Siemens Energy       jakob-gaugl-a79579109  AT    high (7.0)  5 independent source(s) ...
```

## Quick start

```bash
python3 candidate_finder.py --profile "your profile in plain text" --candidates 10 --csv out.csv
```

On a clean machine that is all you need: `python3 candidate_finder.py --query "power transformer engineers in Italy"` runs as is, with no extra flags and nothing to install. DuckDuckGo blocks datacenter IPs, so run it from a normal connection; from a server, point `--search-backend custom --search-cmd` at your own provider. The default backends are DuckDuckGo over plain HTTP; the `cli` backends are for the environment this was written in and tell you so if the local `tools` CLI is missing.

Useful flags:

| flag | what it does |
| --- | --- |
| `--profile` / `--profile-file` | the profile text (repeatable, or a file) |
| `--candidates N` | how many profiles to verify (default 6) |
| `--csv FILE` | write the full table to CSV |
| `--json FILE` | write the raw records to JSON |
| `--query "..."` | extra discovery query (repeatable) |
| `--search-backend` | `cli`, `ddg` (default) or `custom` |
| `--search-cmd` | command template for the `custom` backend, `{q}` is the query |
| `--fetch-backend` | `urllib` (default) or `cli` |
| `--pause` | seconds between searches (default 1.0) |

## How it works

1. **Discovery.** Builds queries from the profile's terms (domain, role, standards
   bodies) and searches only public profile pages (`site:linkedin.com`). No session,
   no authenticated scraping. If a result is a post by someone in the field, it takes
   the author and looks for that person's profile; if there is no public profile, the
   lead is dropped instead of inventing a URL.
2. **Verification.** For each candidate:
   - `"Name" Company` - press, event pages, company site;
   - `"Name" + domain terms` - interviews, panels, papers;
   - `"Name" fraud / lawsuit / denuncia` - red-flag pass;
   - the company website (does it resolve, does it mention the company);
   - SEC EDGAR full-text search (does the name appear in filings).
3. **Scoring.** "Strong" evidence is a mention that carries the company or a senior
   title. The score adds independent sources, distinct domains, a verified company
   site and SEC filings, and subtracts red flags.

## Confidence labels

| label | meaning |
| --- | --- |
| `high` | 2+ independent sources naming the person **with their company or title**, or company site + SEC filing |
| `medium` | one strong source, or several weak mentions |
| `low` | name mentions without the company: not attributable, possible namesake |
| `no evidence` | nothing outside LinkedIn. **Not the same as "no problems"** |
| `FLAGS` | negative matches with full name **and** company |

Contact-data brokers (ContactOut, RocketReach, ZoomInfo and friends) are ignored:
they repeat whatever the profile says, so they verify nothing.

## Red flags and namesakes

A red flag only counts when the result carries the person's **full name and the
company**. A negative hit with the name but not the company goes to
`possible_namesakes` and does not affect the score. In the example data an
"Andrew Foster" police note turned out to be a namesake in another state: it was
set aside, not counted.

Red-flag and namesake columns are blank in the CSV files under `examples/` on
purpose: they name private individuals and are only meaningful in context.

## Search backends

- `--search-backend cli` - uses a local search CLI (the one used to produce the
  examples). Handy when you already have a search API wired up.
- `--search-backend ddg` (default) - DuckDuckGo's HTML endpoint, no credentials.
  **Note:** from datacenter IPs DuckDuckGo returns a challenge page; from an ordinary
  connection it works. The tool fails with a clear message instead of faking results.
- `--search-backend custom --search-cmd 'my-command {q}'` - plug any provider that
  prints JSON `[{"title","url","snippet"}]` (Brave, Serper, Google CSE with your key).

## Output columns

`name, linkedin_profile, company, headline, location, country, evidence,
evidence_links, red_flags, red_flag_links, possible_namesakes, company_check,
sec_filings, role_note, score, confidence, reason`

## Limitations

- No LinkedIn session and no scraping behind the login: only what public search
  returns.
- Country comes from the profile itself and is not cross-checked.
- A senior person with no press and no filings lands on `low` or `no evidence`.
  That means "I could not verify", not "this person is fake".
- Search engines return ~10 results per query; common names produce more namesake
  noise.
- Degrees and employment history are not checked with the employer. For that, ask
  for references.

## Examples

`examples/fundraising-search.csv` and `examples/transmission-search.csv` are two real
runs: an infrastructure-finance search (data centers, ABS, GPUs) and a power
transmission search (transformers, HVDC, CIGRE/IEC/IEEE).

## License

MIT. See `LICENSE`.
