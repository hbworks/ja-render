"""Self-contained render engine: decide, translate, verify.

One mechanism instead of two. This replaces the table gate (``lang-gate``) rather
than sitting on top of it: there is no glyph map, no word list and no substitution
stage. If a paragraph looks Chinese, the paragraph is re-rendered by a translation
model; if it does not, it is never sent anywhere.

The trigger is deliberately simple: **a CJK character that cannot be written in
Japanese (cp932)** or Hangul, or a paragraph that is not Japanese at all. Measured on
70 real replies from the model this exists for: 24% fire.

What this does *not* catch: same-form Chinese whose characters cp932 can spell and whose
words are missing from ``_CN_MARKERS`` (``没有``), because those are ordinary Japanese
characters too. The table gate could not repair that
class either — it only warned about it — so repair capability is unchanged; only the
warning is gone. A charset test cannot tell a model leak from a quoted Chinese source,
which is also true of the gate it replaces.

Measured model behaviour (PLaMo 3 Translate 0.8B Q4_K_M, temp 0):

* prose paragraphs only; fenced/indented code and HTML literal blocks are never sent
* ~190 tok/s; a contaminated paragraph comes back in 0.07-0.18 s (measured again 2026-12-06:
  0.09 s for one line, 0.22-0.25 s for a 60-character paragraph on LM Studio :1234)
* a clean Japanese paragraph usually comes back unchanged, but not reliably: temp 0 still
  paraphrases ("細部の確認が残っています" -> "詳細の確認が残っています", 2026-12-06), so
  sending everything is not free — keep the trigger
* inline spans survive verbatim; a bare identifier in prose does not
  (``scripts/x.py`` -> ``script/x.py``)
"""

from __future__ import annotations

import json
import logging
import os
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context

logger = logging.getLogger(__name__)

#: LM Studio listens here by default; a standalone ``llama-server`` is :8001. This is the
#: effective default: Hermes reads only ``plugins.entries.<id>.settings`` from config.yaml
#: (plugin.yaml's ``settings:`` block is documentation), so this constant must match the docs.
DEFAULT_ENDPOINT = "http://127.0.0.1:1234/v1/chat/completions"
DEFAULT_MODEL = "plamo-translate"
DEFAULT_TIMEOUT = 25.0
DEFAULT_KANA_THRESHOLD = 0.10

#: PFML3 stops.
STOP = ("<|plamo:tag|>", "<|plamo:bos|>")

_BT = chr(96)
_BT_RUN = re.compile(_BT + r"+")
_FENCE = re.compile(r"^[ \t]*(" + _BT + r"{3,}|~{3,})")
#: Raw-text blocks: they must START the line, as in CommonMark. A mid-sentence ``<pre>`` is
#: inline content, not a block — treating it as one silently excluded whole paragraphs that
#: merely mentioned a tag (measured 2026-12-06: a reply about HTML lost every paragraph
#: because of one inline ``<script>``).
_HTML_BLOCK = re.compile(r"^ {0,3}<(pre|script|style|textarea)\b", re.I)
_HTML_CLOSE = {
    name: re.compile(r"</" + name + r"\s*>", re.I)
    for name in ("pre", "code", "script", "style", "textarea")
}
#: A literal element that opens and closes on one line. Its line stays prose, and the element
#: (tags included) is held verbatim by lossy_reason() instead of skipping the paragraph.
_HTML_ELEMENT = re.compile(
    r"<(pre|code|script|style|textarea)\b[^>]*>.*?</\1\s*>", re.I)
#: A lone tag of one of those elements (``<script>`` mentioned mid-sentence).
_HTML_TAG = re.compile(r"</?(?:pre|code|script|style|textarea)\b[^>]*>", re.I)
_KANA = re.compile(r"[\u3040-\u309f\u30a0-\u30ff]")
#: CJK and Hangul, by block rather than by codepoint list. Everything from U+20000 up is
#: a CJK ideograph extension (B through J today, K and later next), so an astral character
#: is treated as CJK without enumerating ranges that Unicode keeps extending; emoji live in
#: plane 1 (U+1F300 and below) and are not caught here.
_CJK_BLOCKS = (
    ("\u1100", "\u11ff"),      # Hangul Jamo
    ("\u3400", "\u4dbf"),      # CJK Extension A
    ("\u4e00", "\u9fff"),      # CJK Unified Ideographs
    ("\uac00", "\ud7af"),      # Hangul Syllables
    ("\uf900", "\ufaff"),      # CJK Compatibility Ideographs
    ("\U00020000", "\U0003ffff"),  # every supplementary-plane CJK extension
)


def _cjk_or_hangul(char: str) -> bool:
    return any(low <= char <= high for low, high in _CJK_BLOCKS)

#: Chinese function words a Japanese orthography can spell. The charset test cannot see
#: them (``数据`` ``情况`` ``或其他``), and they are frequent in leaks, so they trigger a
#: render on their own. Detection only — nothing here is ever substituted into the text.
#: Deliberately excludes words Japanese also uses (``使用`` ``可能`` ``需要`` ``包括`` ``当然``):
#: those would fire on healthy prose and buy a paraphrase.
_CN_MARKERS = (
    "或其他", "或者", "或是", "也不", "也可", "就是", "就可以", "可以", "以及", "而已",
    "由于", "如果", "所以", "但是", "那个", "而且", "然后", "只是", "不是", "于是",
    "并且", "仍然", "例如", "根据", "情况", "数据", "信息",
    # 2026-12-06: observed in real replies ("插件" in a Japanese sentence, twice in one turn).
    "插件", "文档", "功能", "文件", "修改",
)
_IDENT = re.compile(
    # Lookbehind, not \b: Python's \b is Unicode-aware, so ``設定fooBar`` has no
    # boundary before ``fooBar`` and the identifier would never be checked.
    # A leading underscore run is part of the identifier, or ``設定_fooBar`` and
    # ``__init__`` would yield nothing (the lookbehind rejects starting after it).
    r"(?<![A-Za-z0-9_])_*(?:"
    r"[A-Za-z0-9][A-Za-z0-9_-]*(?:[./:_][A-Za-z0-9_-]+)+"
    r"|[A-Za-z]*[0-9][A-Za-z0-9]*"
    r"|[a-z]+[A-Z][A-Za-z0-9]*"
    r")"
)


# --------------------------------------------------------------------- settings


class Settings:
    """Plugin settings, read once per reply."""

    __slots__ = ("endpoint", "model", "target_lang", "form", "context",
                 "timeout", "min_chars", "kana_threshold", "check_tokens",
                 "api_key_file", "api_key_env", "render_all", "debug", "parallel")

    def __init__(self, get_config=None):
        def raw(key, default):
            if get_config is None:
                return default
            try:
                value = get_config(key, default)
            except Exception:  # a settings read must never break a reply
                return default
            return default if value is None else value

        self.endpoint = str(raw("render_endpoint", DEFAULT_ENDPOINT)).strip()
        self.model = str(raw("render_model", DEFAULT_MODEL)).strip()
        self.target_lang = str(raw("render_target_lang", "ja")).strip()
        self.form = str(raw("render_form", "polite")).strip()
        self.context = str(raw("render_context", "")).strip()
        self.timeout = _number(raw("render_timeout", DEFAULT_TIMEOUT), DEFAULT_TIMEOUT, 1.0, 120.0)
        self.min_chars = _number(raw("render_min_chars", 12), 12, 0, 4000)
        self.kana_threshold = _number(
            raw("render_kana_threshold", DEFAULT_KANA_THRESHOLD), DEFAULT_KANA_THRESHOLD, 0.0, 1.0
        )
        self.check_tokens = _flag(raw("render_check_tokens", True), True)
        #: Send every prose paragraph, not just the ones that look contaminated. Removes the
        #: detection gap by giving it up: the model rewrites clean Japanese too (measured: 3 of 6
        #: clean paragraphs edited, one with a meaning shift), at ~0.1-0.2 s per paragraph.
        self.render_all = _flag(raw("render_all", False), False)
        #: Log each paragraph's source and result (200 chars each) at INFO. For judging quality:
        #: without it the only trace of a rewrite is its length, and the raw text is not stored.
        self.debug = _flag(raw("render_debug", False), False)
        #: Paragraphs translated at once. LM Studio serves 4 slots; order is restored by index.
        self.parallel = int(_number(raw("render_parallel", 1), 1, 1, 8))
        #: LM Studio's API requires a bearer token; a hosted llama.cpp does not.
        #: The gateway has no profile .env in os.environ, so read the file directly.
        self.api_key_file = str(raw("render_api_key_file", "")).strip()
        self.api_key_env = str(raw("render_api_key_env", "LM_API_KEY")).strip()


def _number(value, default, low, high):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number:  # NaN
        return default
    return min(max(number, low), high)


def _flag(value, default):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        token = value.strip().lower()
        if token in ("1", "true", "yes", "on"):
            return True
        if token in ("0", "false", "no", "off"):
            return False
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def hold_stream_enabled(get_config=None) -> bool:
    """Whether to register the hook with ``hold_stream=True`` (read once, at registration).

    ``hold_stream=True`` withholds the whole turn's text: no token streaming, no commentary
    bubbles, the rewrite arrives as one final. ``False`` lets the reply stream as written and
    the desktop swaps the bubble for the transformed text when the turn completes
    (``response_transformed``), so the rare contaminated paragraph corrects itself at the end.
    """
    if get_config is None:
        return True
    try:
        value = get_config("render_hold_stream", True)
    except Exception:  # a settings read must never break plugin registration
        return True
    return _flag(value, True)


# ---------------------------------------------------------------------- signals


def kana_ratio(text: str) -> float:
    visible = [c for c in text if not c.isspace()]
    if not visible:
        return 0.0
    return len(_KANA.findall(text)) / len(visible)


def non_japanese_cjk(text: str) -> list[str]:
    """CJK / Hangul characters that Japanese orthography cannot spell.

    An empty list means "nothing here that Japanese text would not contain".
    """
    try:
        text.encode("cp932")
    except UnicodeEncodeError:
        pass
    else:
        return []
    found = set()
    for char in text:
        if not _cjk_or_hangul(char):
            continue
        try:
            char.encode("cp932")
        except UnicodeEncodeError:
            found.add(char)
    return sorted(found)


def needs_render(block: str, kana_threshold: float) -> bool:
    """Send a paragraph when it is contaminated or not written in Japanese."""
    if non_japanese_cjk(block):
        return True
    if any(marker in block for marker in _CN_MARKERS):
        return True
    return kana_ratio(block) < kana_threshold


# ----------------------------------------------------------------------- verify


def spans(text: str) -> list[str]:
    """Inline code spans, CommonMark rule (N backticks open, exactly N close)."""
    found, pos, n = [], 0, len(text)
    while pos < n:
        open_m = _BT_RUN.search(text, pos)
        if not open_m:
            break
        run = len(open_m.group(0))
        close = re.compile(r"(?<!" + _BT + r")" + _BT * run + r"(?!" + _BT + r")").search(text, open_m.end())
        if not close:
            pos = open_m.end()          # unmatched opener: skip it, keep looking
            continue
        found.append(text[open_m.end():close.start()])
        pos = close.end()
    return found


def html_elements(text: str) -> list[str]:
    """Literal elements and tags that travel with a prose paragraph and must survive.

    Whole elements come first (their inner text is part of the guarantee), then any lone tag,
    so a mentioned ``<script>`` cannot be renamed either.
    """
    found = [m.group(0) for m in _HTML_ELEMENT.finditer(text)]
    found.extend(tag for tag in (m.group(0) for m in _HTML_TAG.finditer(text)) if tag not in found)
    return found


def identifiers(text: str) -> set[str]:
    return {m.group(0) for m in _IDENT.finditer(text)}


def lossy_reason(source: str, target: str) -> str:
    """Why ``target`` may not replace ``source`` ("" when it may).

    Substring, not token, comparison: a source ``12`` legitimately reappears as
    ``12ms``, while a mangled ``scripts/x.py`` -> ``script/x.py`` must fail.

    A span holding CJK is natural language, not code: `` `数据` `` must be allowed to
    change, or the term the model wrapped in backticks is exactly the one that survives.
    Only CJK-free spans are held verbatim.
    """
    for element in html_elements(source):
        if element not in target:
            return "html element %r changed" % (element[:40],)
    for span in spans(source):
        if any(_cjk_or_hangul(char) for char in span):
            continue
        if span not in target:
            return "inline span %r changed" % (span[:40],)
    missing = sorted(ident for ident in identifiers(source) if ident not in target)
    if missing:
        return "identifier(s) %s would change" % (missing[:5],)
    return ""


# ------------------------------------------------------------------ translation


def system_message(cfg: "Settings") -> str:
    """PFML3 settings as a leading system message.

    LM Studio and Ollama cannot pass ``chat_template_kwargs``; the model card says to
    put the same settings in a system message instead, and that ``chat_template_kwargs``
    wins when both are present. Sending both therefore works on either server.
    """
    lines = ["[plamo-translate]", "target_lang=%s" % cfg.target_lang]
    if cfg.form:
        lines.append("form=%s" % cfg.form)
    if cfg.context:
        lines.append("---")
        lines.append(cfg.context)
    return "\n".join(lines)


def _api_key(cfg: Settings) -> str:
    if not cfg.api_key_file:
        return ""
    try:
        with open(os.path.expanduser(cfg.api_key_file), encoding="utf-8") as handle:
            for line in handle:
                if line.startswith(cfg.api_key_env + "="):
                    return line.split("=", 1)[1].strip().strip("\"'")
    except OSError as exc:
        logger.warning("ja-render: cannot read api key file (%s)", exc)
    return ""


def _request(text: str, cfg: Settings) -> str:
    kwargs = {"target_lang": cfg.target_lang}
    if cfg.form:
        kwargs["form"] = cfg.form
    if cfg.context:
        kwargs["context"] = cfg.context
    body = {
        "model": cfg.model,
        "messages": [
            {"role": "system", "content": system_message(cfg)},
            {"role": "user", "content": text},
        ],
        "chat_template_kwargs": kwargs,
        "temperature": 0,
        "max_tokens": max(64, min(4096, len(text) * 3)),
        "stop": list(STOP),
    }
    headers = {"Content-Type": "application/json"}
    key = _api_key(cfg)
    if key:
        headers["Authorization"] = "Bearer %s" % key
    request = urllib.request.Request(cfg.endpoint, json.dumps(body).encode("utf-8"), headers)
    with urllib.request.urlopen(request, timeout=cfg.timeout) as response:
        payload = json.load(response)
    message = payload["choices"][0]["message"]
    content = message.get("content") if isinstance(message, dict) else None
    # A valid JSON body can still carry a non-string content: treat it as empty.
    return content.strip() if isinstance(content, str) else ""


def translate(text: str, cfg: Settings) -> str | None:
    """Translate one paragraph. None means "do not use the result"."""
    try:
        out = _request(text, cfg)
    except Exception as exc:  # noqa: BLE001 - fail-open is the contract (SPEC 6)
        logger.warning("ja-render: endpoint failed (%s); paragraph left as written", exc)
        return None
    if not out:
        logger.warning("ja-render: render returned nothing; paragraph left as written")
        return None
    if cfg.check_tokens:
        reason = lossy_reason(text, out)
        if reason:
            logger.warning("ja-render: refused (%s); paragraph left as written", reason)
            return None
    log = logger.warning if cfg.debug else logger.info   # INFO is dropped in the plugin host
    log("ja-render: rendered %d -> %d chars", len(text), len(out))
    if cfg.debug:
        logger.warning("ja-render: src=%r out=%r", text[:200], out[:200])
    return out


# ---------------------------------------------------------------------- blocks


def _closes_fence(line: str, char: str, least: int) -> bool:
    """Closing fence: same marker as the opener, at least as long, nothing after it."""
    return bool(
        char
        and least >= 3
        # \r? because split("\n") on a CRLF reply leaves the carriage return behind.
        and re.fullmatch(r"[ \t]*" + re.escape(char) + "{%d,}[ \t]*\r?" % least, line)
    )


def prose_blocks(text: str):
    """Yield ``(is_literal, lines)`` groups: prose paragraphs and everything else.

    Literal: fenced blocks, indented code, HTML raw-text elements, blank lines.
    Deliberately simpler than a CommonMark parser — the cases it does not model
    (nested lists, setext headings) are prose either way and cost at most one
    unnecessary call.
    """
    lines = text.split("\n")
    blocks, current, state = [], [], None   # state: None | "fence" | "literal" | "indent"

    def flush():
        if current:
            blocks.append((bool(state), list(current)))
            current.clear()

    in_html = None
    fence_char, fence_len = "", 0
    for line in lines:
        if state == "fence":
            current.append(line)
            if _closes_fence(line, fence_char, fence_len):
                flush()
                state = None
            continue
        if in_html:
            current.append(line)
            if _HTML_CLOSE[in_html].search(line):
                flush()
                in_html = None
                state = None
            continue
        if not line.strip():
            flush()
            state = None
            current.append(line)
            blocks.append((True, list(current)))
            current.clear()
            continue
        fence = _FENCE.match(line)
        if fence:
            flush()
            state = "fence"
            fence_char, fence_len = fence.group(1)[0], len(fence.group(1))
            current.append(line)
            continue
        html_block = _HTML_BLOCK.match(line)
        if html_block:
            # Raw-text blocks are excluded whole. A mid-line element is inline content: the
            # line stays prose and lossy_reason() holds the element verbatim.
            name = html_block.group(1).lower()
            closed = _HTML_CLOSE[name].search(line, html_block.end())
            flush()
            state = "literal"
            current.append(line)
            if closed:
                flush()
                state = None
            else:
                in_html = name
            continue
        indented = line.startswith("    ") or line.startswith("\t")
        wanted = "indent" if indented else None
        if wanted != state:
            flush()
            state = wanted
        current.append(line)
    flush()
    return blocks


def render(text: str, cfg: Settings) -> str:
    """Send the paragraphs that need it; return the reply.

    Paragraphs are decided first, then translated concurrently (``render_parallel``) with the
    order restored by index: the LM Studio server has 4 slots, so a 15-paragraph reply spends
    its time in the queue rather than on the CPU.
    """
    blocks = list(prose_blocks(text))
    jobs = []                                        # (block index, body)
    for index, (is_literal, lines) in enumerate(blocks):
        block = "\n".join(lines)
        body = block.strip()
        if is_literal or len(body) < cfg.min_chars:
            continue
        if not cfg.render_all and not needs_render(block, cfg.kana_threshold):
            continue
        jobs.append((index, body))
    if not jobs:
        if cfg.debug:
            logger.warning("ja-render: dbg no-jobs blocks=%d", len(blocks))
        return text

    results: dict[int, str | None] = {}
    workers = max(1, min(cfg.parallel, len(jobs)))
    if cfg.debug:
        logger.warning("ja-render: dbg jobs=%d blocks=%d workers=%d", len(jobs), len(blocks), workers)
    if workers == 1:
        for index, body in jobs:
            results[index] = translate(body, cfg)
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            # Copy the caller's context per job. A worker thread does not inherit contextvars,
            # so Hermes resolves record.hermes_home to the default profile and every per-
            # paragraph line lands in the wrong log file (measured 2026-12-06).
            pending = {
                pool.submit(copy_context().run, translate, body, cfg): index
                for index, body in jobs
            }
            for future in as_completed(pending):
                index = pending[future]
                try:
                    results[index] = future.result()
                except Exception as exc:  # noqa: BLE001 - one paragraph's failure stays local
                    logger.warning("ja-render: worker failed (%s); paragraph left as written", exc)
                    results[index] = None

    out, changed = [], False
    for index, (is_literal, lines) in enumerate(blocks):
        block = "\n".join(lines)
        rendered = results.get(index)
        if rendered is None:                          # literal, skipped, or fail-open
            out.append(block)
            continue
        out.append(block.replace(block.strip(), rendered, 1))
        changed = True
    if cfg.debug:
        logger.warning("ja-render: dbg done changed=%s replaced=%d",
                       changed, sum(1 for v in results.values() if v))
    return "\n".join(out) if changed else text


# ------------------------------------------------------------------- hook entry


_CONFIG = None


def configure(get_config=None) -> None:
    global _CONFIG
    _CONFIG = get_config


def fix_response(response_text=None, **_kwargs):
    """Hook entry. Returns the new text, or None when nothing changed.

    Never raises: a raising held-stream transform withholds the whole reply.
    """
    if not isinstance(response_text, str) or not response_text:
        return None
    try:
        cfg = Settings(_CONFIG)
        if cfg.debug:
            logger.warning("ja-render: dbg entry chars=%d all=%r par=%r",
                           len(response_text), cfg.render_all, cfg.parallel)
        fixed = render(response_text, cfg)
    except Exception:  # fail open
        logger.warning("ja-render: render failed, reply left as written", exc_info=True)
        return None
    return None if fixed == response_text else fixed
