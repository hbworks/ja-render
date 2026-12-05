# ja-render Plugin for Hermes Agent

[ English | [日本語](#japanese) ]

An output-stage Hermes Agent plugin that **repairs Chinese text that leaks into Japanese replies by re-rendering only the affected paragraphs** through a small local translation model (PLaMo 3 Translate 0.8B by default).

Because it repairs contaminated paragraphs rather than translating whole conversations, it leaves the main LLM, system prompt, reasoning language, and earlier turns untouched, and a 0.8B-class translator is sufficient.

```text
transform_llm_output
  Split into paragraphs → Flag contaminated paragraphs → POST to PLaMo in parallel → Verify spans / identifiers → Replace
```

---

## 🎯 Background & Problem

When heavily quantized local Qwen-family models are used in Japanese, Chinese words or characters frequently leak into responses (`插件`, `数据`, `处理`, etc.). Even when the system prompt instructs the model to reply in Japanese, that constraint degrades across long tool-calling turns.

```text
before: これは「みんな悩んでる」の正体がそのまま反映された插件ですね。
after : これは「みんな悩んでる」の正体がそのまま反映されたプラグインですね。
```

`ja-render` catches both characters that `cp932` cannot encode (such as `处理`, `步`, or Hangul) and **Chinese words written entirely with Japanese-compatible kanji** (such as `数据` and `插件`) using a detection-only marker list.

---

## ⚙️ Architecture & Pipeline

```text
[ LLM Reply ]
       │
       ▼
┌────────────────────────────────────────────────────────┐
│ 1. Block Splitting (prose_blocks)                      │
│  ・Excludes fenced code, indented code, line-start     │
│    HTML raw-text blocks (<pre>/<script>/<style>/       │
│    <textarea>), and blank lines                        │
│  ・Mid-line HTML elements (<code>…</code>, <script>)   │
│    stay in prose and are preserved verbatim            │
└────────────────────────────────────────────────────────┘
       │
       ▼
┌────────────────────────────────────────────────────────┐
│ 2. Deterministic Contamination Detection (Zero LLM Cost) │
│  ・cp932-unencodable CJK / Hangul                      │
│  ・32-entry Chinese function/leak word list            │
│  ・Kana ratio < render_kana_threshold (default: 0.10)  │
└────────────────────────────────────────────────────────┘
       │
       ├── Clean Japanese reply ──▶ Return None (0.00s, no API call)
       │
       ▼ Flagged paragraphs only (or all prose if render_all: true)
┌────────────────────────────────────────────────────────┐
│ 3. Parallel Re-rendering & Verification                │
│  ・POST to OpenAI-compatible /v1/chat/completions      │
│  ・Verify HTML elements, CJK-free spans, identifiers   │
│  ・Fail-open: any error or failed check keeps original │
└────────────────────────────────────────────────────────┘
       │
       ▼
[ User / Client ]
```

### 1. Block Splitting (`prose_blocks`)
* Splits the reply into prose paragraphs and literal blocks.
* **Excluded (never sent)**: Fenced code blocks (` ``` ` / `~~~`), 4-space or tab-indented code, raw-text HTML blocks starting at the beginning of a line (up to 3 leading spaces; `<pre>`, `<script>`, `<style>`, `<textarea>`), blank lines, and paragraphs shorter than `render_min_chars` (default `12`).
* **Inline HTML preserved in prose**: Inline elements (`<code>…</code>`, `<pre>…</pre>`, etc.) or lone tags (`<script>`) appearing mid-line remain part of the prose paragraph so the paragraph can still be repaired, while the tags and element contents are protected verbatim during verification.

### 2. Contamination Detection (`needs_render`)
By default (`render_all: false`), a prose paragraph is sent only when it matches at least one of the following signals:

| Signal | What it catches | What it misses |
|---|---|---|
| CJK / Hangul not encodable in `cp932` | `处理`, `步`, `한`, supplementary CJK (`U+20000`+) | `数据`, `插件` (words made solely of JIS-valid kanji) |
| Chinese function / leak words (32-entry list, detection-only) | `或其他`, `情况`, `信息`, `文档`, `插件`, etc. | Same-form words outside the list |
| Kana ratio < `render_kana_threshold` | English paragraphs, pure Chinese sentences | A single Chinese word inside an otherwise Japanese sentence |

* Detection is deterministic and zero-cost: clean Japanese replies never call PLaMo (measured `0.00s`).
* The marker list (`_CN_MARKERS`) is **only used to decide whether to send a paragraph**, never for substitution. Words commonly used in Japanese (`使用`, `可能`, `需要`, `包括`, `当然`) are intentionally excluded so healthy prose is not unnecessarily paraphrased.
* Supplementary-plane codepoints (`U+20000`–`U+3FFFF`) are treated as CJK by plane rule rather than fixed sub-ranges so future Unicode CJK extensions (Extension J and beyond) are automatically covered, while plane-1 emoji (`U+1F300` and below) are unaffected.

### 3. Verification (`lossy_reason`, Fail-Open)
Before replacing a paragraph, the rendered output is checked against the source. If verification fails, the original paragraph is preserved:

* **HTML elements & tags**: Inline literal elements (`<code>…</code>`, etc.) and lone tags (`<script>`) from the source must survive verbatim.
* **CJK-free inline spans**: CommonMark backtick spans without CJK/Hangul (such as `` `scripts/x.py` ``) must survive verbatim. Backticked CJK spans (such as `` `数据` ``) are treated as natural language and may be translated.
* **Identifiers**: Underscore-prefixed or delimited identifiers (`_`, `/`, `.`, `:`), alphanumeric tokens containing digits, and `camelCase` words must remain present as substrings.

All failures (connection errors, timeouts, empty/non-string responses, verification rejections, or worker exceptions) are **fail-open** and leave the original paragraph intact. If no paragraph changes, the hook returns `None` per Hermes hook contract.

> [!NOTE]
> **A held turn has a hard ceiling.** With `render_hold_stream: true`, core runs the hook under `plugins.hook_callback_timeout` (default 30 s) and withholds the whole reply when it overruns — the reply is not delivered unrepaired. `render_timeout` (25 s) is per request, so a serial run (`render_parallel: 1`) over two slow paragraphs can reach the ceiling. Lower `render_timeout`, raise `render_parallel`, or raise the core timeout.

---

## 📁 Directory Structure

```text
ja-render/
├── __init__.py          # Plugin registration & transform_llm_output hook entry
├── engine.py            # Block splitting, detection, PLaMo client, verification
├── plugin.yaml          # Plugin manifest (its `settings:` block is documentation)
├── tests/               # Unit test suite (72 tests)
│   └── test_ja_render.py
├── LICENSE              # MIT License
└── README.md            # Documentation
```

---

## 🚀 Installation & Setup

### 1. Install and Enable

```bash
hermes plugins install hbworks/ja-render
hermes plugins enable ja-render
```

Requires a Hermes Agent version supporting the `transform_llm_output` hook and `hold_stream`.

> [!WARNING]
> **Do NOT enable `ja-render` alongside `lang-gate`.**
> `transform_llm_output` awards the result to the first plugin returning a non-empty string and core does not chain hooks (`run_held_transforms` in `hermes_cli/plugins_dispatch.py`). Enabling both will silently disable one of them.

```bash
hermes plugins disable lang-gate
hermes plugins enable ja-render --no-allow-tool-override
```

Alternatively, install manually into `~/.hermes/plugins/` and add `ja-render` to your profile configuration (`~/.hermes/config.yaml` or `~/.hermes/profiles/<profile_name>/config.yaml`).

---

## 🖥️ Translation Server Setup

Any server exposing an OpenAI-compatible `/v1/chat/completions` endpoint works. The default target is **LM Studio**.

```bash
~/.lmstudio/bin/lms load plamo-3-translate-0.8b --identifier plamo-translate -y
~/.lmstudio/bin/lms ps        # Confirm IDLE/LOADED
```

Because LM Studio does not accept `chat_template_kwargs`, `engine.system_message()` formats the PFML3 settings in the leading `system` message while also sending `chat_template_kwargs` (where `chat_template_kwargs` takes precedence when both are present, so direct `llama.cpp` servers work with the same code):

```text
[plamo-translate]
target_lang=ja
form=polite
---
<render_context if configured>
```

If using standalone `llama.cpp` (note that Splash does not support `plamo3`):

```bash
llama-server -m ~/Models/plamo-3-translate-0.8b/plamo-3-translate-0.8b-Q4_K_M.gguf \
  --port 8001 -c 4096 -ngl 99 --jinja --alias plamo-translate
```

When using `llama-server`, leave `render_api_key_file` empty and set `render_endpoint` to `:8001`.

---

## ⚙️ Configuration

Example profile configuration (`~/.hermes/config.yaml` or `~/.hermes/profiles/<profile>/config.yaml`):

```yaml
plugins:
  entries:
    ja-render:
      settings:
        render_endpoint: http://127.0.0.1:1234/v1/chat/completions
        render_api_key_file: ~/.hermes/profiles/<profile>/.env   # LM_API_KEY
        render_api_key_env: LM_API_KEY
        render_model: plamo-translate
        render_target_lang: ja
        render_form: ''                # '' = unspecified | plain | polite
        render_context: 原文の敬体・常体をそのまま保ち、語尾や文末表現を変えないでください。
        render_kana_threshold: 0.10
        render_timeout: 25
        render_min_chars: 12
        render_check_tokens: true
        render_hold_stream: true       # Read once at plugin registration
        render_all: false
        render_parallel: 1
        render_debug: false
```

| Key | Default | Description |
|---|---|---|
| `render_endpoint` | `http://127.0.0.1:1234/v1/chat/completions` | OpenAI-compatible chat completions URL (`:8001` for a standalone `llama-server`) |
| `render_api_key_file` | `""` | Path to `.env` file containing the bearer token (LM Studio requires auth; keep secrets out of `config.yaml`) |
| `render_api_key_env` | `LM_API_KEY` | Environment variable name to read from `render_api_key_file` |
| `render_model` | `plamo-translate` | Model ID on the endpoint |
| `render_target_lang` | `ja` | Target language passed to PFML3 |
| `render_form` | `polite` | `""` (unspecified) / `plain` / `polite` |
| `render_context` | `""` | PFML3 context instruction (tone, audience, style preservation) |
| `render_kana_threshold` | `0.10` | Minimum kana share; paragraphs below this are treated as non-Japanese |
| `render_timeout` | `25` | HTTP timeout in seconds (`1.0`–`120.0`) |
| `render_min_chars` | `12` | Paragraphs shorter than this are skipped (`0`–`4000`) |
| `render_check_tokens` | `true` | Verify HTML elements, CJK-free spans, and identifiers before replacing |
| `render_hold_stream` | `true` | Hold the entire turn before emitting (`read once at registration`) |
| `render_all` | `false` | Send every prose paragraph instead of only flagged ones |
| `render_parallel` | `1` | Number of paragraphs translated concurrently (`1`–`8`) |
| `render_debug` | `false` | Log `src=` / `out=` (200 chars each) at `WARNING` level |

> [!NOTE]
> `render_hold_stream` is read **once at plugin registration**. Changing it requires `hermes plugins disable/enable` or restarting the gateway. All other settings are read on every reply.

> [!NOTE]
> These defaults are the constants in `engine.py`. The `settings:` block in `plugin.yaml` mirrors them for readers; Hermes reads only `plugins.entries.<id>.settings` from `config.yaml` (and validates a `config_schema`, which this plugin does not declare).

---

## 🎛️ Operating Modes

### Streaming (`render_hold_stream`)

Because `transform_llm_output` runs **once after generation completes** and `on_stream_delta` is observation-only, the plugin cannot translate token-by-token mid-stream. Two behaviors are available:

| Value | Behavior | Trade-off |
|---|---|---|
| `true` (default) | Holds the entire reply, translates, and emits once at the end (no token streaming or commentary bubbles) | Nothing is visible until generation and repair finish |
| `false` | Streams as written; the desktop swaps the message bubble at turn end (`response_transformed`) | Contaminated paragraphs appear briefly before snapping to the repaired text |

Even with `render_hold_stream: false`, **persisted conversation history stores the repaired text** (transformation runs prior to persistence). In the same `n=70` sample, 17 replies (24%) contained leak-class Chinese; clean replies were never sent.

### Render All Paragraphs (`render_all`)

Disables selective detection to eliminate false negatives on same-form Chinese (`插件`, `数据`), sending every prose paragraph of at least `render_min_chars` characters. Fenced code, indented code, HTML literal blocks, and blank lines are still excluded.

| `render_all` | Edits on 6 clean Japanese tech paragraphs | Latency |
|---|---:|---:|
| `false` | `0/6` (nothing sent) | `0.00s` |
| `true` | `3/6` | `0.65–0.75s` |

Typical diffs on clean Japanese include harmless phrasing tweaks (`影響しません` → `影響はしません`), **meaning shifts** (`検証するので` → `検証するため`, reason → purpose), and occasional mistranslations (`漏れ` → `忘れ`). Accepting `render_all: true` is a trade-off between closing the same-form detection gap and tolerating occasional paraphrasing by a 0.8B model.

### Parallelism (`render_parallel`)

Flagged paragraphs are dispatched concurrently via `ThreadPoolExecutor` (each worker preserves the caller's `contextvars` via `copy_context().run` so profile logs go to the right destination) and reassembled in index order. Failures remain isolated per paragraph (fail-open).

In a measured 17-paragraph (1,739-character) reply, **`render_parallel: 1` took `5.95s` while `render_parallel: 4` took `1.77s`** with byte-identical output. Setting this higher than LM Studio's `PARALLEL` slot count simply queues requests.

### Style & Register (`render_form` / `render_context`)

The default `polite` setting normalizes plain forms into polite Japanese (`ない` → `ません`, `だから` → `なので`). To preserve the original register, set `render_form: ''` and provide an explicit `render_context`:

| Setting | Output for `「意味が1件ズレた。だから全文翻訳ではなく修復です。」` |
|---|---|
| `polite` | `意味が1件ずれ**ました**。**なので**…です` |
| `''` | `意味が1件ずれ**ました**。**なので**…です` (still drifts polite) |
| `''` + style-preserving `render_context` | `意味が1件ズレ**た**。**だから**…です` (preserves original register) |

### Debug Logging (`render_debug`)

Logs up to 200 characters of `src=` and `out=` per paragraph along with `dbg entry` / `dbg jobs` / `dbg done` traces. Because the Hermes plugin host drops `INFO` logs, debug entries are emitted at `WARNING` level when enabled. Audit wording drift with `grep 'ja-render: src='`.

---

## 📊 Benchmarks

All numbers are from recorded runs on one Apple M-series 32 GB machine, with PLaMo 3 Translate 0.8B (`Q4_K_M`, temperature `0`). The leakage A/B uses Qwen4-35B-A3B **Q3_K_XL**, the quant that actually leaked in this setup.

### Effect on leakage (`n=70` replies, 2026-12-06)

The 70 replies were generated fresh by Qwen4-35B-A3B `Q3_K_XL` (5 plain Japanese prompts × 14, temp `1.0`, `reasoning_effort: none`). The same stored text was then re-scored after ja-render v0.6.8 — detection on, `form: polite`, `render_parallel: 4` — so the two arms differ only by the transform.

| Arm | Contaminated replies | Defects | Density /1k CJK | Paragraphs sent | Wall |
|---|---:|---:|---:|---:|---:|
| Q3 base | 15 / 70 (21%) | 22 | 3.34 | — | — |
| **Q3 + ja-render v0.6.8** | **1 / 70 (1%)** | **1** | **0.15** (22× lower) | 37 | 9.6 s total |

Caveats:
* Post-hoc transform of the stored text, not a live model+plugin turn; a real turn pays the latency below.
* One run. 22 of 70 replies were rewritten; 5 of the 37 sent paragraphs came back unchanged.
* The remaining defect is a model miss, not a detection miss: the paragraph was sent, but PLaMo kept `异` in 「差异」 and the verifier has no "no CJK left" rule, so the output was accepted.
* The scorer is table-based: a simplified character outside its tables is counted separately as an extra.
* An earlier archived run (2026-12-05, v0.2 engine) measured 2.93 → 0.40, and 0.00 combined with a separate model-side mitigation; the table above is the current-version number.

### Leak rate depends on the quant (`n=15`)

Same 5 Japanese prompts × 3, temperature `1.0`, thinking off. This is why the 70-reply A/B above uses Q3_K_XL — the leak has to exist before it can be repaired.

| Model / quant | Contaminated replies | Density /1k CJK |
|---|---:|---:|
| Qwen4-35B-A3B `UD-Q4_K_M` | 5 / 15 | 21.12 |
| Qwen4-35B-A3B `UD-Q3_K_XL` | 2 / 15 | 1.45 |
| **Qwen4-35B-A3B `UD-IQ2_M`** | **0 / 15** | **0.00** |
| Qwen3.6-35B-A3B `UD-Q2_K_XL` | 1 / 15 | 0.66 |

`0 / 15` means "not observed", not "cannot happen": the 95% upper bound is ≈20%, and each arm was run once. IQ2_M was measured with `--effort none` (its template rejects `off` with HTTP 400); the others with thinking off. The `n=15` table is 3 repetitions per prompt and the `n=70` A/B is 14, so the Q3 rate differs between the two tables (1.45 vs 3.34) from sampling alone.

### Latency

Single-run probes from 2026-12-05 unless a row is dated.

| Metric | Measured Result |
|---|---|
| Single line (20 chars) | `0.09s` (`0.77s` on initial cold load) |
| 60-character paragraph | `0.22–0.25s` |
| 17 paragraphs (1,739 chars), serial | `5.95s` |
| 17 paragraphs (1,739 chars), 4-parallel | `1.77s` (byte-identical output) |
| Real turn (2026-12-06): 4 paragraphs (≈1,100 chars), 4 workers | `1.23s` |
| Clean Japanese reply (`render_all: false`) | `0.00s` (0 API calls) |

### Translator size

| Model | Paragraph (105 in / 113 out) | decode | 18-token line |
|---|---:|---:|---:|
| 0.8B (default) | `0.55s` | `185–200 tok/s` | `0.09s` |
| 2B | `1.70s` | `66 tok/s` | `0.29s` |

---

## ⚠️ Limitations & Fit

### Limitations
* Same-form Chinese words outside `_CN_MARKERS` are not detected unless `render_all: true` (add newly observed words to `_CN_MARKERS`).
* Because the translator is a 0.8B model, rare mistranslations can occur (`漏れ` → `忘れ`); `render_all: false` limits exposure strictly to flagged paragraphs.
* Verification checks **HTML elements, inline spans, and identifier shapes**—not semantic equivalence.
* With `render_hold_stream: true`, a turn whose repair overruns `plugins.hook_callback_timeout` (default 30 s) is withheld by core rather than delivered unrepaired; keep `render_timeout` × serial paragraphs under that, or raise `render_parallel`.
* Unassigned codepoints in supplementary planes (`U+20000`+) are treated as CJK to stay future-proof for Unicode CJK extensions; these do not appear in normal model output.
* Designed specifically for Japanese (`cp932`) output; not suitable for filtering other language pairs.
* File artifacts (`write_file` payloads) and reasoning blocks (`<think>`) are outside scope, as `transform_llm_output` does not receive them.

### Good Fit / Not a Fit
* **Good fit**: You want to remove Chinese leakage from Japanese replies without changing your main LLM, keep model footprint small, and optionally preserve streaming.
* **Not a fit**: You want to improve general Japanese prose quality (word order, particles, honorifics), guarantee zero Chinese leakage under all circumstances (requires full-reply translation or model-level fixes), or preserve intentionally quoted Chinese verbatim.

---

## 🧪 Running Unit Tests

```bash
python3 -m unittest discover -s tests -v   # 72 tests
```

---

## 📄 License

Plugin code is licensed under the MIT License ([LICENSE](LICENSE)).

The translation model is not bundled. **PLaMo 3 Translate** is distributed under the **PLaMo Community License**: non-commercial use is free; commercial use by a party whose revenue or sales are ¥1 billion or less requires registration through PFN's form; commercial use above that threshold needs a separate license agreement. Please review the model provider's license terms.

<br>

---
<a id="japanese"></a>

# ja-render Plugin for Hermes Agent (日本語)

[ [English](#ja-render-plugin-for-hermes-agent) | 日本語 ]

日本語の返信に**混じってしまう中国語を、ローカルの小型翻訳モデルで段落単位に修復する** Hermes Agent プラグインです。

中国語混入を直すための「出力段」であり、メインのモデル・システムプロンプト・思考言語・過去ターンの履歴には触りません。全文翻訳ではなく汚染箇所の修復に特化しているため、翻訳モデルは 0.8B クラスで足ります。

```text
transform_llm_output
  段落分割 → 送る段落を決める → 並列で PLaMo に POST → span / identifier を検証 → 置換
```

---

## 🎯 背景と課題

量子化の強い Qwen 系ローカルモデルを日本語で使うと、出力に中国語の語や字が混ざることがあります（`插件` `数据` `处理` など）。プロンプトで「日本語で」と指示しても、ツール呼び出しが続くと制約が薄れます。

```text
before: これは「みんな悩んでる」の正体がそのまま反映された插件ですね。
after : これは「みんな悩んでる」の正体がそのまま反映されたプラグインですね。
```

`处理` や `步` のような cp932 で書けない字だけでなく、`数据` `插件` のように**日本語の漢字だけで書けてしまう中国語**も、検出専用の語彙リストで対象にします。

---

## ⚙️ 仕組み・アーキテクチャ

```text
[ LLM の返信テキスト ]
       │
       ▼
┌────────────────────────────────────────────────────────┐
│ 1. 段落・ブロック分割 (prose_blocks)                   │
│  ・フェンス / インデントコード / 行頭の raw-text HTML  │
│    (<pre>/<script>/<style>/<textarea>) / 空行は除外    │
│  ・行中の HTML 要素 (<code>…</code>, <script>) は      │
│    prose として送り、要素とタグは逐語で保持            │
└────────────────────────────────────────────────────────┘
       │
       ▼
┌────────────────────────────────────────────────────────┐
│ 2. 決定論的な混入判定（モデル呼び出しゼロ）            │
│  ・cp932 で書けない CJK・ハングル                      │
│  ・中国語の機能語 / 混入語リスト（32語・検出専用）     │
│  ・kana 比 < render_kana_threshold (既定: 0.10)        │
└────────────────────────────────────────────────────────┘
       │
       ├── 清潔な日本語 ──▶ None を返却（実測 0.00秒・API呼び出しなし）
       │
       ▼ 該当段落のみ（または render_all: true 時は全 prose 段落）
┌────────────────────────────────────────────────────────┐
│ 3. 並列再描画 & 検証 (fail-open)                       │
│  ・OpenAI 互換 /v1/chat/completions へ POST            │
│  ・HTML 要素 / CJK を含まない span / identifier を照合 │
│  ・失敗や検証落ちはすべて原文のまま残す                │
└────────────────────────────────────────────────────────┘
       │
       ▼
[ ユーザー / クライアント ]
```

### 1. 段落分割 (`prose_blocks`)
* 返信を prose 段落と literal ブロックに分割します。
* **対象外（送信しない）**: フェンスコード（` ``` ` / `~~~`）、4スペースまたはタブのインデントコード、**行頭（最大3スペース）の** raw-text HTML ブロック（`<pre>` `<script>` `<style>` `<textarea>`）、空行、および `render_min_chars`（既定 `12`）未満の短い段落。
* **行中の HTML 要素**: 行の途中に現れる `<code>…</code>` `<pre>…</pre>` などの要素や単独タグ（`<script>`）は本文として送り、検証時に要素とタグを逐語で保持します（行頭の塊だけが literal 扱い）。

### 2. 混入判定 (`needs_render`)
既定（`render_all: false`）では、次のいずれかに当たる prose 段落だけを送ります。

| 信号 | 拾うもの | 拾えないもの |
|---|---|---|
| cp932 で書けない CJK・ハングル | `处理` `步` `한`・補助平面 CJK（`U+20000`〜） | `数据` `插件`（JIS の漢字だけの語） |
| 中国語の機能語・混入語（32語・検出専用） | `或其他` `情况` `信息` `文档` `插件` 等 | リスト外の同形語 |
| kana 比 < `render_kana_threshold` | 英語の段落、中国語の文 | 日本語に混じった1語 |

* 判定は決定論的でゼロコストです。清潔な日本語の返信では PLaMo を1回も呼びません（実測 0.00 秒）。
* 語彙リスト（`_CN_MARKERS`）は**「送るかどうか」の判定にしか使わず、置換には使いません**。`使用` `可能` `需要` `包括` `当然` のような日本語でも使う語は、健全な文章を言い換えてしまうため除外しています。
* 補助平面（`U+20000`〜`U+3FFFF`）は Unicode の拡張追加（拡張 J 以降）に追従するため、未割り当てのコードポイントも面ルールで CJK として扱います（第1面の絵文字 `U+1F300` 以下は対象外）。

### 3. 検証（モデルを信じない・`lossy_reason`）
返ってきた文を採用する前に原文と照合し、落ちた場合は原文を残します。

* **HTML 要素・タグ**: 行中に現れる literal 要素（`<code>…</code>` 等）と単独タグ（`<script>`）は逐語で残ること。
* **CJK を含まないインライン span**: CommonMark のバッククォート span のうち **CJK・ハングルを含まないもの**（`` `scripts/x.py` `` 等）は逐語で含まれること（`` `数据` `` のような自然言語の強調は書き換えを許す）。
* **identifier**: 先頭 `_` 付きや `_` `/` `.` `:` 区切りの識別子、数字を含む語、`camelCase` が部分文字列として残ること。

接続エラー・タイムアウト・空/非文字列応答・検証落ち・ワーカー例外はすべて **fail-open** で原文を残します。1段落も置換できなければフック契約に従い `None` を返します。

> [!NOTE]
> **ホールド時は core 側にも上限がある。** `render_hold_stream: true` ではフックが `plugins.hook_callback_timeout`（既定30秒）で打ち切られ、超えると原文ではなく withheld 通知に差し替わります。`render_timeout`（25秒）は**1リクエストあたり**なので、直列（`render_parallel: 1`）で遅い段落が2つ続くと上限に届きます。`render_timeout` を下げる、`render_parallel` を上げる、core の上限を上げる、のいずれかで回避してください。

---

## 📁 ディレクトリ構成

```text
ja-render/
├── __init__.py          # プラグイン登録・transform_llm_output フック入口
├── engine.py            # 段落分割・混入判定・PLaMo API 呼び出し・検証
├── plugin.yaml          # プラグイン定義マニフェスト（`settings:` はドキュメント）
├── tests/               # ユニットテスト（72件）
│   └── test_ja_render.py
├── LICENSE              # MIT ライセンス
└── README.md            # 本ドキュメント
```

---

## 🚀 インストールと設定

```bash
hermes plugins install hbworks/ja-render
hermes plugins enable ja-render
```

`transform_llm_output` フックと `hold_stream` に対応した Hermes Agent が必要です。

> [!WARNING]
> **`lang-gate` と併用しないでください。**
> `transform_llm_output` は最初に非空文字列を返したプラグインが勝ち、core はチェーンしません（`hermes_cli/plugins_dispatch.py` の `run_held_transforms`）。両方有効にすると片方が無言で死にます。

```bash
hermes plugins disable lang-gate
hermes plugins enable  ja-render --no-allow-tool-override
```

手動で `~/.hermes/plugins/` に配置し、`~/.hermes/config.yaml` または `~/.hermes/profiles/<profile_name>/config.yaml` で有効化することも可能です。

---

## 🖥️ 翻訳サーバの準備

OpenAI 互換の `/v1/chat/completions` を提供できれば何でも動作します。既定は **LM Studio** です。

```bash
~/.lmstudio/bin/lms load plamo-3-translate-0.8b --identifier plamo-translate -y
~/.lmstudio/bin/lms ps        # IDLE/LOADED を確認
```

LM Studio は `chat_template_kwargs` を受け取らないため、設定は**先頭の system メッセージ**でも渡します（PFML3 仕様）。`engine.system_message()` が組み立て、`chat_template_kwargs` も併送します（両方あるときは kwargs が優先される仕様のため、llama.cpp 直結でも同じコードで動きます）。

```text
[plamo-translate]
target_lang=ja
form=polite
---
<render_context（設定した場合）>
```

自前の `llama.cpp` を使う場合（Splash のエンジンには `plamo3` が無いので注意）:

```bash
llama-server -m ~/Models/plamo-3-translate-0.8b/plamo-3-translate-0.8b-Q4_K_M.gguf \
  --port 8001 -c 4096 -ngl 99 --jinja --alias plamo-translate
```

この場合は `render_api_key_file` を空にし、`render_endpoint` を `:8001` に向けます。

---

## 🛠️ 設定

プロファイル設定例（`~/.hermes/config.yaml` または `~/.hermes/profiles/<profile>/config.yaml`）：

```yaml
plugins:
  entries:
    ja-render:
      settings:
        render_endpoint: http://127.0.0.1:1234/v1/chat/completions
        render_api_key_file: ~/.hermes/profiles/<profile>/.env   # LM_API_KEY
        render_api_key_env: LM_API_KEY
        render_model: plamo-translate
        render_target_lang: ja
        render_form: ''                # '' = 指定なし | plain | polite
        render_context: 原文の敬体・常体をそのまま保ち、語尾や文末表現を変えないでください。
        render_kana_threshold: 0.10
        render_timeout: 25
        render_min_chars: 12
        render_check_tokens: true
        render_hold_stream: true       # 登録時に1回だけ読む
        render_all: false
        render_parallel: 1
        render_debug: false
```

| キー | 既定 | 説明 |
|---|---|---|
| `render_endpoint` | `http://127.0.0.1:1234/v1/chat/completions` | OpenAI 互換の chat completions URL（`llama-server` 直結なら `:8001`） |
| `render_api_key_file` | `""` | Bearer トークンを読む `.env` ファイルパス（LM Studio は認証必須。キーは config に書かず `.env` を指す） |
| `render_api_key_env` | `LM_API_KEY` | `render_api_key_file` から読み取る環境変数名 |
| `render_model` | `plamo-translate` | エンドポイント上のモデル ID |
| `render_target_lang` | `ja` | PFML3 に渡す出力言語 |
| `render_form` | `polite` | `""`（指定なし）/ `plain` / `polite` |
| `render_context` | `""` | PFML3 の文脈指定（口調・読者・文体保持など） |
| `render_kana_threshold` | `0.10` | これ未満の kana 比を「日本語でない」と見なす（`0.0`〜`1.0`） |
| `render_timeout` | `25` | API タイムアウト秒数（`1.0`〜`120.0`） |
| `render_min_chars` | `12` | これ未満の文字数の段落は送らない（`0`〜`4000`） |
| `render_check_tokens` | `true` | HTML 要素 / span / identifier の検証を行うか |
| `render_hold_stream` | `true` | ターン全体をホールドするか（**登録時のみ読み込み**） |
| `render_all` | `false` | 全 prose 段落を送る（下記） |
| `render_parallel` | `1` | 同時に翻訳する段落数（`1`〜`8`） |
| `render_debug` | `false` | `src=` / `out=`（各200字）を `WARNING` でログ出力 |

> [!NOTE]
> `render_hold_stream` だけは**プラグイン登録時に1回だけ**読むため、変更時は `hermes plugins disable/enable` または gateway の再起動が必要です。他の設定は毎ターン読み込まれます。

> [!NOTE]
> 既定値の実体は `engine.py` の定数です。`plugin.yaml` の `settings:` は同じ値を並べた**ドキュメント**で、Hermes が読むのは `config.yaml` の `plugins.entries.<id>.settings` だけです（`config_schema` は未宣言）。

---

## 🎛️ 動作モード

### ストリーミング（`render_hold_stream`）

`transform_llm_output` は**応答完了後に1回**しか呼ばれず、`on_stream_delta` は観測専用で差分を書き換えられません。プラグイン側から「1行ずつ翻訳して流す」ことはできないため、以下の2通りから選びます。

| 値 | 挙動 | 代償 |
|---|---|---|
| `true`（既定） | 全文をホールドし、翻訳後に1回で出す。トークンストリーミングも commentary も止まる | 生成が終わるまで何も見えない |
| `false` | 書かれたまま流し、ターン完了時にデスクトップがバブルを差し替える（`response_transformed`） | 汚染段落が一瞬そのまま見え、最後にパッと直る |

`false` でも**保存される履歴は翻訳後**（変換は永続化の前）です。同じ70応答のサンプルでは、混入していたのは 17 件（24%）だけで、清潔な返信は1回も送っていません。

### 全段落送信（`render_all`）

検出の穴（`插件` `数据` のような同形語）を**諦めて塞ぐ**モードです。`render_min_chars` 以上の全 prose 段落を送ります（フェンス / インデントコード / HTML literal ブロック / 空行は引き続き除外）。

| `render_all` | クリーンな技術日本語6段落の改変 | 時間 |
|---|---:|---:|
| `false` | `0/6`（1段落も送らない） | `0.00s` |
| `true` | **`3/6`** | `0.65〜0.75s` |

典型的な差分: `影響しません` → `影響はしません`（無害）、`検証するので` → `検証するため`（**理由→目的で意味が変わる**）、`漏れ` → `忘れ`（**誤り**）。0.8B に書き直させる以上、語が少し変わるのは避けられないため、**検出漏れゼロとのトレードオフとして受容するかの判断**になります。

### 並列（`render_parallel`）

送信対象の段落を決めてから `ThreadPoolExecutor` で同時に投げ、順序は index で戻します（ワーカーごとに `copy_context().run` で呼び出し側の contextvars を引き継ぐため、プロファイル別のログ宛先も維持されます）。失敗は段落単位で fail-open です。

手元の実測（17段落・1,739字）では **直列 `5.95s` → 4並列 `1.77s`**、出力はバイト一致でした。LM Studio の `PARALLEL` スロット数を超えても待ちが増えるだけです。

### 文体（`render_form` / `render_context`）

既定の `polite` は原文の常体を「です・ます」に均します（`ない` → `ません`、`だから` → `なので`）。原文の文体を保つなら `render_form: ''` にして `render_context` で指示します。

| 設定 | 「意味が1件ズレた。だから全文翻訳ではなく修復です。」の出力 |
|---|---|
| `polite` | 意味が1件ずれ**ました**。**なので**…です |
| `''` | 意味が1件ずれ**ました**。**なので**…です（まだ敬体に寄る） |
| `''` + 文体保持の context | 意味が1件ズレ**た**。**だから**…です（原文のまま） |

### ログ（`render_debug`）

`src=` / `out=` を200字ずつ、`dbg entry` / `dbg jobs` / `dbg done` とともに記録します。**プラグイン実行側（plugin host）では INFO が落ちる**ため、ON のときは `WARNING` レベルで出力します。意味ドリフトの監査は `grep 'ja-render: src='` で拾えます。

---

## 📊 実測ベンチマーク

数値はすべて、Apple M シリーズ 32GB の同一機での記録から。翻訳は PLaMo 3 Translate 0.8B（`Q4_K_M` / temp `0`）。混入の A/B は、この環境で実際に漏れた **Q3_K_XL** を使う。

### 混入への効果（70応答、2026-12-06）

70応答を Qwen4-35B-A3B `Q3_K_XL` で新規生成し（素の日本語5プロンプト×14、temp `1.0`、`reasoning_effort: none`）、**同じ保存テキスト**に ja-render v0.6.8 を当てて再採点（検出 on / `form: polite` / `render_parallel: 4`）。両アームの差は変換だけ。

| アーム | 混入応答 | 欠陥 | 密度 /1k CJK | 送信段落 | wall |
|---|---:|---:|---:|---:|---:|
| Q3 base | 15 / 70（21%） | 22 | 3.34 | — | — |
| **Q3 + ja-render v0.6.8** | **1 / 70（1%）** | **1** | **0.15**（22倍減） | 37 | 合計 9.6 秒 |

留保:
* 保存済みテキストへの後処理であり、モデル＋プラグインを同時に回した実ターンではない（実ターンの遅延は下記）。
* 1ラン。70応答中22件を書き換え、送信37段落のうち5段落は同一文が返った。
* 残存1件は**検出漏れではなく生成側の取りこぼし**: 段落は送信されたが PLaMo が「差**异**」の `异` を残し、検証に「CJK が残っていないこと」の条件が無いため受理された。
* 採点器は表ベース。表に無い簡体字は extra として別計上。
* 2026-12-05 の旧ラン（v0.2）は 2.93 → 0.40、別途のモデル側対処との併用で 0.00。上の表が現行版の値。

### 量子化で混入率が変わる（15応答）

同じ日本語5プロンプト×3、temp `1.0`・thinking off。上の70応答 A/B が **Q3_K_XL** なのは、修復対象になる混入が先に存在する必要があるため。

| モデル / 量子化 | 混入応答 | 密度 /1k CJK |
|---|---:|---:|
| Qwen4-35B-A3B `UD-Q4_K_M` | 5 / 15 | 21.12 |
| Qwen4-35B-A3B `UD-Q3_K_XL` | 2 / 15 | 1.45 |
| **Qwen4-35B-A3B `UD-IQ2_M`** | **0 / 15** | **0.00** |
| Qwen3.6-35B-A3B `UD-Q2_K_XL` | 1 / 15 | 0.66 |

`0 / 15` は「観測されなかった」であって「起きない」ではありません（95%上限は約20%、各アーム1回）。IQ2_M は `--effort none`（このテンプレートは `off` を HTTP 400 で拒否）、他は thinking off で測定。15応答側は各プロンプト3回、70応答側は14回なので、Q3 の値は2つの表で異なります（1.45 と 3.34。標本差）。

### 遅延

日付のない行は 2026-12-05 の単発計測。

| 項目 | 値 |
|---|---|
| 1行（20字） | `0.09 秒`（初回はロードで `0.77 秒`） |
| 60字段落 | `0.22〜0.25 秒` |
| 17段落 1,739字・直列 | `5.95 秒` |
| 同・4並列 | `1.77 秒`（出力はバイト一致） |
| 実ターン（2026-12-06）: 4段落 ≒1,100字・4並列 | `1.23 秒` |
| 清潔な返信（`render_all: false`） | `0.00 秒`（呼び出しなし） |

### 翻訳モデルのサイズ

| モデル | 段落（in 105 / out 113 tok） | decode | 18トークン行 |
|---|---:|---:|---:|
| 0.8B（既定） | `0.55 秒` | `185〜200 tok/s` | `0.09 秒` |
| 2B | `1.70 秒` | `66 tok/s` | `0.29 秒` |

---

## ⚠️ 制限と向き・不向き

### 制限
* リスト外の同形語は検出できません。見つけたら `_CN_MARKERS` に1語足す運用です（または `render_all: true`）。
* 0.8B なので稀に誤訳します（`漏れ` → `忘れ`）。`render_all: false` に戻すのが唯一の防御です。
* 検証するのは **HTML 要素・span・identifier の形だけ**であり、意味の等価性は検証していません。
* `render_hold_stream: true` では、修復が `plugins.hook_callback_timeout`（既定30秒）を超えると core が返信を withheld 扱いにします（原文のまま出るのではありません）。`render_timeout` × 直列段落数を上限内に収めるか、`render_parallel` を上げてください。
* 補助平面（`U+20000` 以上）は、未割り当てのコードポイントも CJK として送ります。Unicode の拡張追加（拡張 J 以降）に追従するためで、正常なモデル出力には現れない字です。
* 日本語（`cp932`）前提です。他言語の混入には向きません。
* 成果物（`write_file` の中身）と reasoning（`<think>`）は対象外です（フックが受け取りません）。

### 向いている / 向いていない
* **向いている** — 日本語の返信に中国語が混じるのをモデルを変えずに直したい。小型モデルで回したい。ストリーミングを止めたくない。
* **向いていない** — 日本語そのものの品質（語順・助詞・敬語）を上げたい。中国語を完全にゼロにしたい（→ 全文翻訳型か、重み側の対処）。引用した中国語を原文のまま残したい。

---

## 🧪 テストの実行

```bash
python3 -m unittest discover -s tests -v   # 72 tests
```

---

## 📄 ライセンス

プラグインのコードは MIT ライセンス（[LICENSE](LICENSE)）です。

翻訳モデルは同梱しません。**PLaMo 3 Translate** は **PLaMo Community License** で提供されています。非商用は無償、売上10億円以下の商用は PFN の登録フォーム、10億円超は別途ライセンス契約が必要です。詳細はモデル配布元の条件を確認してください。

---

## 📝 Changelog

### v0.6.8
* **Default endpoint aligned with the docs**: `engine.py` now defaults to LM Studio (`http://127.0.0.1:1234/v1/chat/completions`); the previous `:8001` fallback sent a fresh install to a `llama-server` that was not running. Hermes does not read the `settings:` block in `plugin.yaml`, so the engine constant is the effective default.
* **README corrections**: cp932 examples (`步`, `处理`), profile config path (`~/.hermes/profiles/<profile>/config.yaml`), the held-turn timeout caveat, the license thresholds, and the trigger-rate wording.
* **Benchmarks**: the README now records the fresh `n=70` leakage A/B on v0.6.8 (Q3_K_XL: 3.34 → 0.15 / 1k CJK), the `n=15` leak rate by quant (Q4 / Q3 / IQ2_M / Qwen3.6), a logged real-turn latency, and the translator-size comparison.

### v0.6.7
* **Inline HTML handling**: Mid-line HTML elements and lone tags (e.g., mentioning `<script>`) no longer cause the entire paragraph to be treated as literal and skipped; only line-start raw-text blocks are literal, while mid-line elements/tags are kept verbatim by `lossy_reason()`.
* **Parallel logging context**: `render_parallel > 1` now runs workers via `copy_context().run` so `contextvars` (and profile-scoped log paths) are preserved across threads.

### v0.6.6
* **Block element ordering in HTML lines** (superseded by v0.6.7): A line containing any block raw-text element (`<pre>`, `<script>`, `<style>`, `<textarea>`) after an inline `<code>` element was treated as literal rather than leaking block contents to translation.

### v0.6.5
* **Inline `<code>` prose preservation**: Single-line `<code>…</code>` inside prose no longer marks the paragraph as literal; the paragraph is repaired while `html_elements()` ensures the `<code>…</code>` element survives verbatim.

### v0.6.4
* **Leading-underscore identifiers**: Updated `_IDENT` so `_fooBar` and `__init__` are extracted and checked instead of being skipped by lookbehind.

### v0.6.3
* **Plane-based supplementary CJK detection**: Replaced fixed supplementary sub-ranges with a plane rule (`U+20000`–`U+3FFFF`) so Unicode Extension J and future CJK extensions trigger detection while plane-1 emoji stay untouched.

### v0.6.2
* **CRLF fences & supplementary CJK**: `_closes_fence` now accepts trailing `\r` from CRLF replies, and BMP-only CJK detection was expanded to include supplementary CJK ideographs.

### v0.6.1
* Fixed 7 review findings: matching fence closer symbol/length, single-line HTML block closure, unmatched backtick span scanning, Unicode-adjacent camelCase identifier boundaries, CJK Extension A (`U+3400`–`U+4DBF`) detection, per-paragraph exception isolation, and non-string API content handling.

### v0.6.0
* Initial public release.
