# Lingua Calc

Upload a `.docx` chapter (or document with Heading 1 sections), get per-chapter **lemma / form / parse** tables and counts from **Claude**, through either **Amazon Bedrock** (the default) or **Anthropic's Claude API**.

## Setup

1. Install **Python 3.10+** (on Windows, check "Add Python to PATH" in the installer).
2. Open a terminal in this folder and install the app:

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -e .
```

3. **Add your AWS credentials** — copy the template and paste in the three values you were given:

```bash
copy .env.template .env
```

Then open `.env` in any text editor (Notepad is fine) and fill in:

```
AWS_REGION=us-east-1
AWS_ACCESS_KEY_ID=...your key...
AWS_SECRET_ACCESS_KEY=...your secret...
```

Save the file. The app reads it automatically every time it starts — **you only do this once.** Keep `.env` private (it's already excluded from git).

### Using the Claude API instead of Bedrock

If you have a Claude API account (at [platform.claude.com](https://platform.claude.com), separate from a claude.ai subscription) rather than AWS access, put these lines in `.env` instead of the AWS ones:

```
LINGUA_PROVIDER=anthropic
ANTHROPIC_API_KEY=...your key...
```

On your own computer you can skip the key and sign in once with Anthropic's `ant` command-line tool (`ant auth login`) instead. Switching back is one line: `LINGUA_PROVIDER=bedrock`.

If you installed Lingua Calc before this option existed, run `pip install -e .` once more so the Claude API package is installed.

## Run

```bash
python -m lingua_calc
```

On Windows, if `python` is not on your PATH, use `.\.venv\Scripts\python.exe -m lingua_calc` from the project folder.

Opens `http://127.0.0.1:8765/` in your browser. Choose one or more `.docx` files, then **Process files**.

## Configuration (optional)

All set via `.env`. The credential values above are required; everything below has sensible defaults.

| Variable | Purpose |
|----------|---------|
| `LINGUA_PROVIDER` | `bedrock` (default) or `anthropic` — which service runs the model |
| `AWS_REGION` (or `AWS_DEFAULT_REGION`) | Region for Bedrock (default `us-east-1`) |
| `BEDROCK_MODEL_ID` | Bedrock model ID (default `us.anthropic.claude-sonnet-4-6`) |
| `ANTHROPIC_API_KEY` | Claude API key, for `LINGUA_PROVIDER=anthropic` |
| `LINGUA_ANTHROPIC_MODEL` | Claude API model ID (default `claude-sonnet-5-5`) |
| `LINGUA_ANTHROPIC_EFFORT` | How much the model reasons before answering: `low`, `medium` (default) … `max`; empty to send none. Avoid `low`: it skipped parts of the text in testing |
| `LINGUA_ANTHROPIC_BASE_URL` | Claude API endpoint (default `https://api.anthropic.com`); an `ANTHROPIC_BASE_URL` set for other tools is ignored |
| `LINGUA_MAX_WORKERS` | Concurrent Bedrock calls per fan-out level (default `8`) |
| `LINGUA_MAX_CHUNK_CHARS` | Max chars per chunk sent to the model (default `1200`) |
| `LINGUA_DEBUG_TRACEBACKS` | `true` to include Python tracebacks in API error JSON (default off) |
| `LINGUA_DB_PATH` | Where run history is stored (default `data/lingua_calc.sqlite3`) |
| `LINGUA_PERSIST_RUNS` | `false` to disable saving run history |
| `LINGUA_HOST` / `LINGUA_PORT` | Where the local UI binds (default `127.0.0.1:8765`) |
| `LINGUA_OPEN_BROWSER` | `false` to skip opening a browser on launch |

The `LINGUA_` prefix is required on every app setting. Names like `DB_PATH`,
`PORT` and `MAX_WORKERS` are deliberately *not* read — other tools set those, and
an inherited value silently repointing the database or the Bedrock concurrency
would look like a normal run. Only the AWS and Bedrock variables above use their
standard unprefixed names, so an existing boto3 setup keeps working. The same goes
for `ANTHROPIC_API_KEY`; the Claude API *model* is `LINGUA_ANTHROPIC_MODEL`
rather than `ANTHROPIC_MODEL`, because Claude Code and other tools set that
name for their own use.

## Chapters

- Paragraphs styled as **Heading 1** in Word start a new chapter.
- If there are no Heading 1s, the whole document is one chapter titled **Document**.

## Project layout

- `lingua_calc/` — FastAPI app, docx extract, Claude providers (`nlp/`), stats
- `ui/` — Static HTML/CSS/JS served from the same origin

## Contributing

Bug reports and pull requests are welcome at
[github.com/sarahmccuan/lingua-calc](https://github.com/sarahmccuan/lingua-calc).

1. Fork and branch off `main`.
2. Install the dev extras: `pip install -e ".[dev]"`.
3. Run the tests: `pytest`.
4. Open a pull request describing what changed and why.

By contributing you agree that your contributions are licensed under the MPL 2.0
(see below).

## License

Licensed under the [Mozilla Public License 2.0](LICENSE.txt).
