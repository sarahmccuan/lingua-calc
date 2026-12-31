"""What every Claude provider shares: the prompt, the chunking, the JSON recovery.

Claude is reachable two ways — through Amazon Bedrock (``bedrock.py``) and
through Anthropic's own API (``anthropic_api.py``). Only the network call
differs, so everything that decides *what* the model is asked and *how* its
answer is read lives here, once. Keeping it in one place is what makes a run on
one service comparable with a run on the other: same prompt, same chunk
boundaries, same retry-and-split behaviour.
"""

from __future__ import annotations

import json
import logging
import re
import textwrap
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from pydantic import TypeAdapter

from lingua_calc.config import Settings, get_settings
from lingua_calc.models import ParsedToken

SYSTEM_PROMPT = textwrap.dedent(
        """\
        You are a classical Greek linguistics assistant. Given a passage of Ancient Greek \
        (Koine or Attic learner text), output a JSON array only—no markdown, no commentary.

        Each element must be an object with exactly these string fields:
        - "type": part of speech or category (noun, verb, adjective, article, pronoun, \
            preposition, conjunction, particle, numeral, other).
        - "lemma": dictionary lemma (Greek script).
        - "form": the surface form as it appears in the text (Greek script).
        - "parse": brief morphological label in a normalized abbreviated format.

        The "parse" field is parsed by a program, so it must follow this grammar exactly.

        Use ONLY these abbreviations, lowercase, separated by single spaces:
        - cases:   nom. gen. dat. acc. voc.
        - numbers: sg. pl.
        - genders: masc. fem. neut.      (always these three spellings — never m., f., n.)
        - tenses:  pres. impf. fut. aor. perf. plup.
        - voices:  act. mid. pass.
        - moods:   ind. subj. opt. imp. inf. part.
        - persons: 1 2 3, fused to the number as 1sg 2sg 3sg 1pl 2pl 3pl

        Field order is fixed:
        - nominals (noun, adjective, article, pronoun, numeral): case, number, gender
          e.g. "nom. sg. fem.", "gen. pl. masc.", "acc. sg. neut."
        - finite verbs: tense, voice, mood, person+number
          e.g. "pres. act. ind. 3sg", "aor. pass. ind. 1pl", "impf. mid. subj. 3pl"
        - infinitives:  tense, voice, "inf."            e.g. "aor. act. inf."
        - participles:  tense, voice, "part.", case, number, gender
          e.g. "pres. act. part. nom. sg. masc."

        Rules that matter most:
        - ALWAYS state voice on every verb form, including participles and infinitives.
          Write "pres. act. ind. 3sg", never "pres. ind. 3sg". If the voice is
          genuinely ambiguous between middle and passive, write "mid./pass.".
        - Do NOT end the parse with a period after a person+number token: write
          "pres. act. ind. 3sg", not "pres. act. ind. 3sg.".
        - Prefix articles with "def. art." or "indef. art." and then the nominal
          fields, e.g. "def. art. nom. sg. fem.". Spell it "def. art.", never
          "definite article".
        - When a form is genuinely ambiguous between two values of the SAME field,
          join them with a slash: "nom./acc. sg. neut.", "gen. sg. masc./neut.".
        - Use "-" only when no morphological parse applies at all (e.g. most
          particles, conjunctions, prepositions, adverbs). Do not invent a label
          and do not write prose such as "abbreviation for X" or "(incomplete)".

        IMPORTANT: Only output one token object per lexical item. Do not output tokens for punctuation or whitespace. Omit any token whose type would be "punctuation" or that represents only spacing.

        Tokenize in reading order left-to-right. Prefer preserving elided forms as the text shows them.

        If uncertain, choose the best scholarly guess and still fill all four fields using the normalized parse format.
        """
)

# Output cap per call. Large enough for a max_chunk_chars chunk (see config.py)
# and small enough that a non-streaming request stays well inside HTTP timeouts.
# Hitting it is not an error: the chunk is re-split and retried.
MAX_OUTPUT_TOKENS = 16000

# A chunk whose answer has fewer tokens than this share of its words is treated
# as incomplete and re-asked in halves. A model can stop early with a valid,
# closed JSON array and a normal stop reason — Sonnet 5.5 at low effort did, on
# 2 of 10 chunks, dropping 16% of a benchmark text — and nothing else would
# notice. One token per word is the norm (elision and crasis keep it so), so a
# genuine answer sits near 1.0; the short ones observed were below 0.4.
SHORT_ANSWER_RATIO = 0.8
# Below this many words the ratio is too noisy to act on.
SHORT_ANSWER_MIN_WORDS = 20

logger = logging.getLogger(__name__)
LOGS_DIR = Path("logs")
LOGS_DIR.mkdir(exist_ok=True)


def _split_paragraphs(text: str) -> list[str]:
    parts = re.split(r"\n\s*\n+", text.strip())
    return [p.strip() for p in parts if p.strip()]


def _split_long_paragraph(para: str, max_chars: int) -> list[str]:
    """Break a single paragraph that exceeds ``max_chars`` into smaller pieces.

    Splits on Greek/Latin sentence enders first (. · ; ! ?), and hard-splits by
    character count only as a last resort. This guarantees every piece is
    <= max_chars, so no chunk is large enough to blow past the model's max_tokens
    output cap (which causes a truncated, discarded call + sequential re-split).
    """
    if len(para) <= max_chars:
        return [para]

    sentences = re.split(r"(?<=[.·;!?])\s+", para)
    pieces: list[str] = []
    buf = ""
    for s in sentences:
        if len(s) > max_chars:
            # A single sentence is itself too long: flush, then hard-split it.
            if buf:
                pieces.append(buf)
                buf = ""
            for i in range(0, len(s), max_chars):
                pieces.append(s[i : i + max_chars])
            continue
        if buf and len(buf) + 1 + len(s) > max_chars:
            pieces.append(buf)
            buf = s
        else:
            buf = f"{buf} {s}" if buf else s
    if buf:
        pieces.append(buf)
    return pieces


def chunk_text(text: str, max_chars: int) -> list[str]:

    paras = _split_paragraphs(text)
    if not paras:
        return [text.strip()] if text.strip() else []

    # Expand any oversized paragraph so every unit packed below is <= max_chars.
    paras = [piece for p in paras for piece in _split_long_paragraph(p, max_chars)]

    chunks: list[str] = []
    buf: list[str] = []
    size = 0
    for p in paras:
        add = len(p) + (2 if buf else 0)
        if buf and size + add > max_chars:
            chunks.append("\n\n".join(buf))
            buf = [p]
            size = len(p)
        else:
            if buf:
                size += add
            else:
                size = len(p)
            buf.append(p)
    if buf:
        chunks.append("\n\n".join(buf))
    return chunks


def word_count(text: str) -> int:
    """Whitespace-separated pieces containing Greek script.

    Only Greek counts because only Greek is parsed: an English gloss, a Latin
    phrase or a reference like "§3b" is correctly skipped by the model, and
    counting it would make a complete answer look short.
    """
    return sum(1 for w in text.split() if any(_is_greek(ch) for ch in w))


def _is_greek(ch: str) -> bool:
    # Greek and Coptic, plus Greek Extended (polytonic).
    return "Ͱ" <= ch <= "Ͽ" or "ἀ" <= ch <= "῿"


def split_in_half(text: str) -> list[str]:
    """Cut at the whitespace nearest the middle so no word is broken.

    Returns one or two pieces, never an empty one: an empty piece would go to
    the model as a chunk with no Greek in it, get prose back instead of JSON,
    and fail the chapter. A single unbroken word comes back whole.
    """
    text = text.strip()
    mid = len(text) // 2
    spaces = [m.start() for m in re.finditer(r"\s", text)]
    if not spaces:
        return [text] if text else []
    cut = min(spaces, key=lambda i: abs(i - mid))
    return [piece for piece in (text[:cut].strip(), text[cut:].strip()) if piece]


def extract_json_array(raw: str) -> str:
    s = raw.strip()
    # If code-fenced JSON present, use it first.
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", s, re.I)
    if fence:
        candidate = fence.group(1).strip()
        try:
            json.loads(candidate)
            return candidate
        except Exception:
            # fall through to more robust extraction
            s = candidate

    # Find the first '[' and attempt to find a matching ']' by progressive parsing.
    first = s.find("[")
    if first == -1:
        raise ValueError("Model output did not contain a JSON array.")

    # Try progressively larger slices ending at successive ']' positions.
    end_positions = [m.start() for m in re.finditer(r"\]", s)]
    for end_pos in end_positions:
        if end_pos <= first:
            continue
        candidate = s[first : end_pos + 1]
        try:
            json.loads(candidate)
            return candidate
        except Exception:
            continue

    # As a last resort, try to balance brackets by scanning and counting (naive).
    depth = 0
    for i in range(first, len(s)):
        ch = s[i]
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                candidate = s[first : i + 1]
                try:
                    json.loads(candidate)
                    return candidate
                except Exception:
                    break

    raise ValueError("Model output did not contain a JSON array.")


class ChunkedClaudeProvider:
    """Chunk a chapter, ask Claude to parse each chunk, stitch the answers back.

    Subclasses supply ``_invoke`` — one request, returning the model's text and
    its stop reason — and nothing else. ``stop_reason == "max_tokens"`` must be
    reported as that exact string: it is what triggers the re-split below.
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()
        self._adapter = TypeAdapter(list[ParsedToken])
        self._models_used: set[str] = set()
        self._models_lock = threading.Lock()

    def _invoke(self, user_message: str) -> tuple[str, str | None]:
        raise NotImplementedError

    def _note_model(self, model: str) -> None:
        with self._models_lock:
            self._models_used.add(model)

    @property
    def models_used(self) -> list[str]:
        """Every model that answered a chunk so far — more than one only if a
        refusal fallback stepped in. What a stored run should record."""
        with self._models_lock:
            return sorted(self._models_used)

    def analyze_chapter(self, text: str, chapter_title: str) -> list[ParsedToken]:
        if not text.strip():
            return []

        chunks = chunk_text(text, self._settings.max_chunk_chars)
        if not chunks:
            return []

        merged: list[ParsedToken] = []

        def _process_chunk(
            chunk_text_: str, chunk_index: int, depth: int = 0, reasked: bool = False
        ) -> list[ParsedToken]:
            """Process a single chunk, splitting further on max_tokens stop if necessary.

            ``reasked`` marks the halves of a chunk already re-asked for a short
            answer, so that check fires at most once per original chunk.
            """
            user = textwrap.dedent(
                f"""\
                Chapter title (context only): {chapter_title!r}
                Chunk {chunk_index} of {len(chunks)}.

                Greek text:
                {chunk_text_}
                """
            )

            model_text, stop_reason = self._invoke(user)

            if stop_reason == "max_tokens" and depth < 4:
                # split into smaller chunks and retry
                sub_max = max(1000, int(self._settings.max_chunk_chars // (2 ** (depth + 1))))
                subchunks = chunk_text(chunk_text_, sub_max)
                if len(subchunks) == 1:
                    # fall back to a midpoint split, at a space so no word is cut in two
                    subchunks = split_in_half(chunk_text_)
                out: list[ParsedToken] = []
                for j, sc in enumerate(subchunks, start=1):
                    out.extend(_process_chunk(sc, f"{chunk_index}.{j}", depth + 1, reasked))
                return out

            # try extraction (with clarifier retry on failure)
            try:
                arr_json = extract_json_array(model_text)
            except ValueError:
                try:
                    (LOGS_DIR / f"bedrock_fail_{datetime.utcnow().strftime('%Y%m%dT%H%M%SZ')}_{chunk_index}.txt").write_text(model_text, encoding="utf-8")
                except Exception:
                    logger.exception("Failed to write failing raw_text to logs")
                # retry once with clarifier
                clarifier = "\n\nReturn exactly a single JSON array only, containing objects with fields: type, lemma, form, parse. Use normalized parse labels such as nom. sg., gen. pl., pres. act. ind. 3sg, aor. pass. ind. 1pl, or '-' when not applicable. Do NOT output punctuation or whitespace tokens. Do NOT include any commentary or code fences."
                model_text2, stop2 = self._invoke(user + clarifier)
                if stop2 == "max_tokens" and depth < 4:
                    # treat as max_tokens and split
                    return [
                        t
                        for j, piece in enumerate(split_in_half(chunk_text_), start=1)
                        for t in _process_chunk(piece, f"{chunk_index}.r{j}", depth + 1, reasked)
                    ]
                arr_json = extract_json_array(model_text2)

            try:
                data = json.loads(arr_json)
            except json.JSONDecodeError as e:
                raise ValueError(f"Invalid JSON from model: {e}") from e
            tokens = self._adapter.validate_python(data)

            words = word_count(chunk_text_)
            short = words >= SHORT_ANSWER_MIN_WORDS and len(tokens) < SHORT_ANSWER_RATIO * words
            if short and not reasked and depth < 4:
                halves = split_in_half(chunk_text_)
                if len(halves) == 2:
                    logger.warning(
                        "Chunk %s: %d tokens for %d words; re-asking in halves.",
                        chunk_index, len(tokens), words,
                    )
                    retry = [
                        t
                        for j, half in enumerate(halves, start=1)
                        for t in _process_chunk(half, f"{chunk_index}.s{j}", depth + 1, reasked=True)
                    ]
                    # Re-asking once is the whole budget. If the halves did no
                    # better, the text itself yields fewer tokens than words.
                    if len(retry) > len(tokens):
                        return retry
            if short:
                logger.warning(
                    "Chunk %s: keeping %d tokens for %d Greek words.", chunk_index, len(tokens), words,
                )
            return tokens

        if len(chunks) == 1:
            return _process_chunk(chunks[0], 1)

        # Chunks are independent; process them concurrently. ThreadPoolExecutor.map
        # preserves input order, so `merged` stays in reading order.
        workers = max(1, min(self._settings.max_workers, len(chunks)))
        with ThreadPoolExecutor(max_workers=workers) as ex:
            per_chunk = ex.map(
                lambda ic: _process_chunk(ic[1], ic[0]),
                list(enumerate(chunks, start=1)),
            )
        for tokens in per_chunk:
            merged.extend(tokens)
        return merged

    @staticmethod
    def _log_call(record: dict) -> None:
        """Append one request/response record to the payload log.

        The file keeps its historical name; ``provider`` and ``model_id`` in each
        record say which service answered.
        """
        record = {"ts": datetime.utcnow().isoformat() + "Z", **record}
        try:
            with (LOGS_DIR / "bedrock_payloads.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception:
            logger.exception("Failed to write model call log record")
