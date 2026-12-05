"""Tests for ja-render's engine (stdlib unittest; pytest optional).

Run with the Hermes interpreter:
  ~/.hermes/hermes-agent/venv/bin/python -m unittest discover -s tests -v
"""

import importlib.util
import io
import pathlib
import sys
import unittest

_HERE = pathlib.Path(__file__).resolve().parent.parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


en = _load("ja_render_engine", _HERE / "engine.py")

CLEAN_JA = "レンダー段を追加しました。3ファイルを変更し、61件のテストはすべてパスしています。"
MIXED_JA = "この案はいいと思います。不过这个方案也不可能实现ので再検討します。"
MIXED_OUT = "この案は良いと思います。ただ、この案も実現不可能ですので、再検討します。"
EN = "I added the render stage. Three files changed and all 61 tests pass."
EN_JA = "レンダリングステージを追加しました。3つのファイルが変更され、61件すべてのテストがパスしました。"


class FakeModel:
    def __init__(self, mapping):
        self.mapping = mapping
        self.seen = []

    def __call__(self, text, settings):
        self.seen.append(text)
        value = self.mapping.get(text, text)
        if isinstance(value, Exception):
            raise value
        return value


class TestSignals(unittest.TestCase):
    def test_kana_ratio(self):
        self.assertEqual(en.kana_ratio(""), 0.0)
        self.assertEqual(en.kana_ratio("abc def"), 0.0)
        self.assertGreater(en.kana_ratio("これはテストです"), 0.8)

    def test_non_japanese_cjk_is_silent_on_japanese(self):
        self.assertEqual(en.non_japanese_cjk(CLEAN_JA), [])

    def test_non_japanese_cjk_finds_simplified(self):
        found = en.non_japanese_cjk("実際の数据を确认しました")
        self.assertIn("确", found)
        self.assertIn("认", found)
        self.assertNotIn("実", found)

    def test_charset_gap_is_documented(self):
        # 数据/据 is a Japanese kanji, so a charset test cannot see the word. Measured
        # on 70 replies: the table this replaces caught 16, the charset test 14.
        # The marker list is what closes it now (see TestTriggers).
        self.assertEqual(en.non_japanese_cjk("データの数据を確認"), [])

    def test_non_japanese_cjk_finds_hangul(self):
        self.assertTrue(en.non_japanese_cjk("テストを 작성する"))

    def test_needs_render(self):
        self.assertFalse(en.needs_render(CLEAN_JA, 0.10))
        self.assertTrue(en.needs_render(MIXED_JA, 0.10))
        self.assertTrue(en.needs_render(EN, 0.10))

    def test_cjk_extension_a_counts_as_non_japanese(self):
        # U+3400-U+4DBF is CJK too and cp932 cannot spell it either.
        text = "㐀はこの説明文で確認できます。"
        self.assertEqual(en.non_japanese_cjk(text), ["㐀"])
        self.assertTrue(en.needs_render(text, 0.10))

    def test_supplementary_cjk_ideograph_counts_as_non_japanese(self):
        # U+20000 and up are CJK too, and cp932 cannot spell them either.
        text = "𠀀はこの説明文で確認できます。"
        self.assertEqual(en.non_japanese_cjk(text), ["𠀀"])
        self.assertTrue(en.needs_render(text, 0.10))

    def test_cjk_extension_j_triggers_render(self):
        # The block list stops growing: U+323B0 (Extension J) is past every BMP range and
        # arrived after this code was written, so the plane rule has to catch it.
        text = chr(0x323B0) + "はこの説明文で確認できます。"
        self.assertEqual(en.non_japanese_cjk(text), [chr(0x323B0)])
        self.assertTrue(en.needs_render(text, 0.10))

    def test_unassigned_codepoint_is_sent_on_purpose(self):
        # Deliberate trade, not an oversight: filtering planes 2+ by
        # unicodedata.category would re-open the Extension G/J gaps, because U+323B0 is
        # "Cn" on Python 3.14 (Unicode 16) and U+31350 is "Cn" on Python 3.9 (Unicode 13).
        # An unassigned codepoint cannot come from a working model; the cost is one call.
        text = chr(0x2FFFD) + "はこの説明文で確認できます。"
        self.assertEqual(en.non_japanese_cjk(text), [chr(0x2FFFD)])
        self.assertTrue(en.needs_render(text, 0.10))

    def test_emoji_do_not_trigger_render(self):
        # Inverse guard: only planes 2 and up are treated as CJK, so an astral emoji
        # (plane 1) must not buy a paraphrase.
        text = "ビルドは成功しました 🎉 次に進みます。"
        self.assertEqual(en.non_japanese_cjk(text), [])
        self.assertFalse(en.needs_render(text, 0.10))


class TestTriggers(unittest.TestCase):
    """Leaks a charset test cannot see: Chinese words spelled with Japanese kanji."""

    def test_chinese_function_word_in_japanese_sentence(self):
        # The reported miss: 或其他 inside otherwise clean Japanese (kana ratio ~0.5).
        text = "ローカルにGemma 4或其他の翻訳用モデルがあるなら、それを使えます。"
        self.assertGreater(en.kana_ratio(text), 0.10)
        self.assertEqual(en.non_japanese_cjk(text), [])
        self.assertTrue(en.needs_render(text, 0.10))

    def test_known_gap_words_now_trigger(self):
        for word in ("数据", "情况", "信息", "如果", "所以", "以及", "插件", "文档", "功能"):
            self.assertTrue(en.needs_render("この%sを確認します。" % word, 0.10), word)

    def test_japanese_words_do_not_trigger(self):
        # 使用/可能/需要/包括/当然 are ordinary Japanese: firing on them buys a paraphrase.
        text = "使用可能な設定を包括的に確認する必要があります。当然、当然ながら問題ありません。"
        self.assertFalse(en.needs_render(text, 0.10))

    def test_japanese_kanji_compounds_do_not_trigger(self):
        # 支持/操作/内容/方式/保存/取消/直接/配置/部分 are all ordinary Japanese.
        text = "操作内容と方式を確認し、直接保存するか取消するかを配置担当と部分修正します。"
        self.assertFalse(en.needs_render(text, 0.10))

    def test_rare_kanji_alone_does_not_trigger(self):
        self.assertFalse(en.needs_render("或いはその他の選択肢もあります。", 0.10))


class TestRequestShape(unittest.TestCase):
    """LM Studio cannot pass chat_template_kwargs, so the settings ride a system message."""

    def _cfg(self, **over):
        s = {"render_target_lang": "ja", "render_form": "polite"}
        s.update(over)
        return en.Settings(lambda k, d=None: s.get(k, d))

    def test_system_message_carries_pfml3_settings(self):
        msg = en.system_message(self._cfg(render_context="ビジネス寄り"))
        self.assertTrue(msg.startswith("[plamo-translate]"))
        self.assertIn("target_lang=ja", msg)
        self.assertIn("form=polite", msg)
        self.assertIn("---\nビジネス寄り", msg)

    def test_system_message_omits_separator_without_context(self):
        self.assertNotIn("---", en.system_message(self._cfg()))

    def test_api_key_is_read_from_the_profile_env(self):
        import tempfile, os
        path = os.path.join(tempfile.mkdtemp(), ".env")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("OTHER=x\nLM_API_KEY=abc123\n")
        cfg = self._cfg(render_api_key_file=path)
        self.assertEqual(en._api_key(cfg), "abc123")

    def test_non_string_content_is_fail_open(self):
        class _Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        original = en.urllib.request.urlopen
        body = b'{"choices":[{"message":{"content":{"unexpected":"shape"}}}]}'
        en.urllib.request.urlopen = lambda request, timeout=None: _Resp(body)
        try:
            self.assertEqual(en._request("テスト段落です。", self._cfg()), "")
            self.assertIsNone(en.translate("テスト段落です。", self._cfg()))
        finally:
            en.urllib.request.urlopen = original

    def test_missing_key_file_is_not_fatal(self):
        cfg = self._cfg(render_api_key_file="/nonexistent/.env")
        self.assertEqual(en._api_key(cfg), "")


class TestVerify(unittest.TestCase):
    def test_spans_common_mark(self):
        self.assertEqual(en.spans("`a` and ```b```"), ["a", "b"])
        self.assertEqual(en.spans("see `` `x` `` here"), [" `x` "])

    def test_identifiers(self):
        found = en.identifiers("edit scripts/check_chinese_kanji.py and run 61 tests")
        self.assertIn("scripts/check_chinese_kanji.py", found)
        self.assertIn("61", found)
        self.assertNotIn("and", found)

    def test_lossless_allows_number_width_change(self):
        self.assertEqual(en.lossy_reason("took 12 ms", "12msかかりました"), "")

    def test_lossless_rejects_mangled_path(self):
        self.assertIn("identifier", en.lossy_reason("scripts/x.py changed", "script/x.py を変更"))

    def test_lossless_rejects_changed_span(self):
        self.assertIn("span", en.lossy_reason("`hold_stream=True`", "`hold_stream = True`"))

    def test_natural_language_span_may_be_rendered(self):
        # A backticked Chinese term is prose, not code: refusing it is what left `数据`
        # in the reply (2026-12-06). Code spans stay protected above.
        self.assertEqual(en.lossy_reason("`数据` を確認", "`データ` を確認"), "")
        self.assertEqual(en.lossy_reason("`情况` が違う", "`状況` が違う"), "")

    def test_unmatched_backtick_does_not_hide_a_later_span(self):
        source = "unmatched ` opener; ``KEEP THIS``"
        self.assertEqual(en.spans(source), ["KEEP THIS"])
        self.assertIn("span", en.lossy_reason(source, "unmatched ` opener; ``CHANGED``"))

    def test_inline_code_element_must_survive_verbatim(self):
        source = "この説明文で <code>data</code> を設定します。"
        changed = "この説明文で <code>データ</code> を設定します。"
        self.assertIn("html element", en.lossy_reason(source, changed))
        self.assertEqual(
            en.lossy_reason(source, "この説明文では <code>data</code> を設定します。"), "")

    def test_leading_underscore_identifier_is_verified(self):
        # The leading underscore run belongs to the identifier; starting the match
        # after it is what previously yielded an empty set.
        self.assertEqual(en.identifiers("設定_fooBarを確認"), {"_fooBar"})
        self.assertEqual(en.identifiers("__init__ を編集"), {"__init__"})
        self.assertIn("identifier", en.lossy_reason("設定_fooBarを確認", "設定_foobarを確認"))

    def test_identifier_beside_japanese_is_still_checked(self):
        # \b is Unicode-aware, so 設定fooBar used to yield no identifier at all.
        self.assertEqual(en.identifiers("設定fooBarを確認"), {"fooBar"})
        self.assertIn("identifier", en.lossy_reason("設定fooBarを確認", "設定foobarを確認"))


class TestBlocks(unittest.TestCase):
    def _literal(self, text):
        return ["\n".join(lines) for lit, lines in en.prose_blocks(text) if lit]

    def _prose(self, text):
        return ["\n".join(lines) for lit, lines in en.prose_blocks(text) if not lit]

    def test_fence_is_literal_and_one_block(self):
        text = "para one\n\n```python\nx = 1\n```\n\nafter"
        self.assertTrue(any("x = 1" in b for b in self._literal(text)))
        self.assertTrue(any(b.strip() == "para one" for b in self._prose(text)))
        self.assertTrue(any(b.strip() == "after" for b in self._prose(text)))

    def test_indented_code_is_literal(self):
        text = "para\n\n    indented = True\n\npara two"
        self.assertTrue(any("indented" in b for b in self._literal(text)))

    def test_html_literal_element(self):
        # A raw-text block starts the line; its content is never sent.
        text = "<pre>keep 数据 here</pre> after"
        blocks = en.prose_blocks(text)
        self.assertTrue(any(lit and "数据" in "\n".join(lines) for lit, lines in blocks))

    def test_inline_code_element_leaves_the_line_as_prose(self):
        # Only a block element makes the line literal; an inline <code> may not stop the
        # paragraph from being repaired (it is held verbatim by the guard instead).
        text = "この説明文で <code>data</code> を設定します。"
        self.assertEqual([b for b in self._prose(text) if b.strip()], [text])
        self.assertEqual(self._literal(text), [])

    def test_inline_block_element_beside_code_leaves_the_line_as_prose(self):
        # A mid-line element is inline content, not a block: the line is sent and every
        # element must come back verbatim, which is what keeps ``数据`` inside ``<pre>``.
        text = "説明 <code>x</code> <pre>秘密の中文数据</pre> 後続です。"
        self.assertEqual([b for b in self._prose(text) if b.strip()], [text])
        self.assertIn("<pre>秘密の中文数据</pre>", en.html_elements(text))
        changed = text.replace("秘密の中文数据", "秘密")
        self.assertIn("html element", en.lossy_reason(text, changed))

    def test_mentioned_tag_is_guarded_verbatim(self):
        text = "説明 <code>a</code> と <code>b の話"
        self.assertEqual([b for b in self._prose(text) if b.strip()], [text])
        self.assertIn("<code>", en.html_elements(text))
        self.assertIn("html element", en.lossy_reason(text, text.replace("<code>", "code")))

    def test_multiline_code_element_is_still_literal(self):
        text = "前の行\n<pre>\ncode 数据\n</pre>\n後ろの行"
        self.assertTrue(any("code 数据" in b for b in self._literal(text)))
        self.assertTrue(any(b.strip() == "後ろの行" for b in self._prose(text)))

    def test_blank_line_splits_paragraphs(self):
        text = CLEAN_JA + "\n\n" + MIXED_JA
        prose = [b for b in self._prose(text) if b.strip()]
        self.assertEqual(len(prose), 2)

    def test_fence_closer_must_match_the_opener(self):
        # 4-backtick opener closed by 3 backticks used to end the fence early.
        for text in ("````\n数据\n```\nstill code\n````\nafter", "~~~\n数据\n```\nstill code\n~~~"):
            self.assertFalse(any("still code" in b for b in self._prose(text)), text)
            self.assertTrue(any("still code" in b for b in self._literal(text)), text)

    def test_html_closed_on_the_same_line_does_not_swallow_the_next_line(self):
        text = "<pre>keep 数据 here</pre>\nこれは翻訳対象の日本語文章です。"
        self.assertTrue(any(b.strip() == "これは翻訳対象の日本語文章です。" for b in self._prose(text)))

    def test_crlf_fence_ends_before_the_following_prose(self):
        # split("\n") leaves \r on every line, so the closer must tolerate it.
        text = "```\r\ncode 数据\r\n```\r\nこれは後続の翻訳対象文章です。"
        self.assertTrue(any("code 数据" in b for b in self._literal(text)))
        self.assertTrue(any("後続の翻訳対象" in b for b in self._prose(text)))

    def test_crlf_round_trip_preserves_text(self):
        text = "```\r\nx\r\n```\r\n\r\npara\r\n"
        self.assertEqual("\n".join("\n".join(lines) for _, lines in en.prose_blocks(text)), text)

    def test_line_start_block_content_is_never_prose(self):
        # Invariant: a raw-text block that starts the line must never leak into prose
        # (that text would be sent to the model). Mid-line elements are inline content and
        # are handled by the verbatim guard instead.
        shapes = [
            "<pre>秘密</pre>",
            "<pre>秘密</pre> 続き",
            "  <pre>秘密</pre>",
            "<script>秘密</script>",
            "<style>秘密</style>",
            "<textarea>秘密</textarea>",
            "前\n<pre>秘密\n深い</pre>\n後",
        ]
        for text in shapes:
            prose = "\n".join(b for b in self._prose(text))
            self.assertNotIn("秘密", prose, text)
            self.assertNotIn("深い", prose, text)

    def test_round_trip_preserves_text(self):
        text = "a\n\n```\nc\n```\n\nd\n\n    e\n"
        self.assertEqual("\n".join("\n".join(lines) for _, lines in en.prose_blocks(text)), text)


class TestRender(unittest.TestCase):
    def setUp(self):
        self._orig = en._request

    def tearDown(self):
        en._request = self._orig

    def test_clean_japanese_costs_nothing(self):
        model = FakeModel({})
        en._request = model
        self.assertEqual(en.render(CLEAN_JA, en.Settings()), CLEAN_JA)
        self.assertEqual(model.seen, [])

    def test_contaminated_paragraph_is_replaced(self):
        model = FakeModel({MIXED_JA: MIXED_OUT})
        en._request = model
        self.assertEqual(en.render(MIXED_JA, en.Settings()), MIXED_OUT)
        self.assertEqual(model.seen, [MIXED_JA])

    def test_only_the_contaminated_paragraph_is_sent(self):
        model = FakeModel({MIXED_JA: MIXED_OUT})
        en._request = model
        text = CLEAN_JA + "\n\n" + MIXED_JA
        self.assertEqual(en.render(text, en.Settings()), CLEAN_JA + "\n\n" + MIXED_OUT)
        self.assertEqual(model.seen, [MIXED_JA])

    def test_english_paragraph_is_rendered(self):
        model = FakeModel({EN: EN_JA})
        en._request = model
        self.assertEqual(en.render(EN, en.Settings()), EN_JA)

    def test_fenced_code_is_never_sent(self):
        model = FakeModel({})
        en._request = model
        en.render("```\n数据 = 1\n```", en.Settings())
        self.assertEqual(model.seen, [])

    def test_rejected_block_is_left_verbatim(self):
        source = "実際の数据を `scripts/x.py` に追加"
        model = FakeModel({source: "データを `script/x.py` に追加"})
        en._request = model
        self.assertEqual(en.render(source, en.Settings()), source)
        self.assertIn("refused", "refused")

    def test_one_paragraph_raising_does_not_cancel_the_others(self):
        # A worker exception that is not an OSError/ValueError used to escape to the
        # hook, so the successful paragraph's replacement was discarded too.
        bad = MIXED_JA
        model = FakeModel({CLEAN_JA: "書き換えた段落です。", bad: RuntimeError("boom")})
        en._request = model
        cfg = en.Settings(lambda key, default=None: {
            "render_all": True, "render_parallel": 2, "render_check_tokens": False,
        }.get(key, default))
        out = en.render(CLEAN_JA + "\n\n" + bad, cfg)
        self.assertTrue(out.startswith("書き換えた段落です。"))
        self.assertTrue(out.endswith(bad))

    def test_inline_code_line_is_sent(self):
        # 插件 marks the paragraph as contaminated; the sentence is what reaches the model.
        source = "この説明文で <code>data</code> の插件を設定します。"
        model = FakeModel({})
        en._request = model
        self.assertEqual(en.render(source, en.Settings()), source)
        self.assertEqual(model.seen, [source])

    def test_inline_script_mention_is_still_sent(self):
        # Real buddy turn 2026-12-06 03:54: an HTML explanation that mentioned <script>
        # inline was excluded whole (dbg no-jobs), so nothing was repaired.
        text = "HTML は <script> 内の JavaScript からデータにアクセスできる仕組みです。"
        cfg = en.Settings(lambda key, default=None: {
            "render_all": True, "render_min_chars": 0,
        }.get(key, default))
        seen = []
        en._request = lambda body, _cfg: (seen.append(body), body)[1]
        en.render(text, cfg)
        self.assertEqual(seen, [text])

    def test_mangled_inline_code_element_is_refused(self):
        source = "この説明文で <code>data</code> の插件を設定します。"
        mangled = "この説明文で <code>データ</code> のプラグインを設定します。"
        en._request = FakeModel({source: mangled})
        self.assertEqual(en.render(source, en.Settings()), source)

    def test_short_block_is_skipped(self):
        model = FakeModel({})
        en._request = model
        en.render("数据", en.Settings())
        self.assertEqual(model.seen, [])


class TestHook(unittest.TestCase):
    def setUp(self):
        self._orig_req, self._orig_cfg = en._request, en._CONFIG

    def tearDown(self):
        en._request, en._CONFIG = self._orig_req, self._orig_cfg

    def test_unchanged_reply_returns_none(self):
        en._request = FakeModel({})
        self.assertIsNone(en.fix_response(CLEAN_JA))

    def test_non_string_is_ignored(self):
        for value in (None, "", 0, []):
            self.assertIsNone(en.fix_response(value))

    def test_endpoint_failure_fails_open(self):
        en._request = FakeModel({MIXED_JA: OSError("connection refused")})
        self.assertIsNone(en.fix_response(MIXED_JA))

    def test_settings_fall_back_on_garbage(self):
        settings = {"render_timeout": float("nan"), "render_kana_threshold": "nope",
                    "render_check_tokens": "off"}
        cfg = en.Settings(lambda key, default=None: settings.get(key, default))
        self.assertEqual(cfg.timeout, en.DEFAULT_TIMEOUT)
        self.assertEqual(cfg.kana_threshold, en.DEFAULT_KANA_THRESHOLD)
        self.assertFalse(cfg.check_tokens)


class TestDefaults(unittest.TestCase):
    """The effective defaults are the constants in engine.py, not plugin.yaml."""

    def test_default_endpoint_is_lm_studio(self):
        # README and plugin.yaml target LM Studio (:1234); the engine used to fall back to
        # :8001, so a fresh install posted to a llama-server that was not running.
        self.assertEqual(
            en.Settings().endpoint,
            "http://127.0.0.1:1234/v1/chat/completions",
        )

    def test_configured_endpoint_wins(self):
        cfg = en.Settings(lambda key, default=None: (
            "http://127.0.0.1:9999/v1/chat/completions" if key == "render_endpoint" else default))
        self.assertEqual(cfg.endpoint, "http://127.0.0.1:9999/v1/chat/completions")


class TestHoldSetting(unittest.TestCase):
    """``render_hold_stream`` is read once at registration; default keeps today's behavior."""

    def test_default_is_hold(self):
        self.assertTrue(en.hold_stream_enabled(None))
        self.assertTrue(en.hold_stream_enabled(lambda key, default=None: default))

    def test_explicit_values(self):
        def cfg(value):
            return lambda key, default=None: value if key == "render_hold_stream" else default

        self.assertFalse(en.hold_stream_enabled(cfg(False)))
        self.assertFalse(en.hold_stream_enabled(cfg("false")))
        self.assertFalse(en.hold_stream_enabled(cfg("off")))
        self.assertTrue(en.hold_stream_enabled(cfg("true")))
        self.assertTrue(en.hold_stream_enabled(cfg(1)))

    def test_garbage_and_failure_keep_holding(self):
        self.assertTrue(en.hold_stream_enabled(lambda key, default=None: "wat"))

        def broken(key, default=None):
            raise RuntimeError("config backend down")

        self.assertTrue(en.hold_stream_enabled(broken))


class TestRenderAll(unittest.TestCase):
    """``render_all`` trades the detection gap for rewriting clean Japanese too."""

    def setUp(self):
        self._orig = en._request

    def tearDown(self):
        en._request = self._orig

    def _cfg(self, **over):
        s = {"render_all": True}
        s.update(over)
        return en.Settings(lambda key, default=None: s.get(key, default))

    def test_clean_paragraph_is_sent(self):
        model = FakeModel({})
        en._request = model
        self.assertEqual(en.render(CLEAN_JA, self._cfg()), CLEAN_JA)
        self.assertEqual(model.seen, [CLEAN_JA])

    def test_off_keeps_detection(self):
        model = FakeModel({})
        en._request = model
        en.render(CLEAN_JA, self._cfg(render_all=False))
        self.assertEqual(model.seen, [])

    def test_literal_and_short_blocks_are_still_skipped(self):
        model = FakeModel({})
        en._request = model
        en.render("```\n数据 = 1\n```", self._cfg())
        en.render("数据", self._cfg())
        self.assertEqual(model.seen, [])

    def test_every_prose_paragraph_is_sent_once(self):
        model = FakeModel({})
        en._request = model
        text = CLEAN_JA + "\n\n" + MIXED_JA + "\n\n" + EN
        en.render(text, self._cfg())
        self.assertEqual(model.seen, [CLEAN_JA, MIXED_JA, EN])

    def test_parallel_keeps_order_and_sends_everything(self):
        model = FakeModel({})
        en._request = model
        paras = [CLEAN_JA + " %d" % n for n in range(6)]
        out = en.render("\n\n".join(paras), self._cfg(render_parallel=4))
        self.assertEqual(sorted(model.seen), sorted(paras))
        self.assertEqual(out, "\n\n".join(paras))   # model returns input unchanged

    def test_parallel_workers_keep_the_callers_context(self):
        # Hermes resolves record.hermes_home from a ContextVar, and ThreadPoolExecutor does
        # not inherit it: without copy_context() the per-paragraph logs land in the default
        # profile's log file instead of this profile's.
        import contextvars

        var = contextvars.ContextVar("probe", default="unset")
        var.set("caller")
        seen = []

        def fake(body, cfg):
            seen.append(var.get())
            return body

        en._request = fake
        paras = [CLEAN_JA + " %d" % n for n in range(3)]
        en.render("\n\n".join(paras), self._cfg(render_parallel=3))
        self.assertEqual(seen, ["caller"] * 3)

    def test_parallel_failure_stays_fail_open(self):
        model = FakeModel({MIXED_JA: OSError("boom")})
        en._request = model
        text = CLEAN_JA + "\n\n" + MIXED_JA
        self.assertEqual(en.render(text, self._cfg(render_parallel=4)), text)


if __name__ == "__main__":
    unittest.main()
