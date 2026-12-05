# ja-render

[English summary](#english-summary)

日本語の返信に**混じってしまう中国語を、ローカルの小型翻訳モデルで段落単位に修復する** Hermes Agent プラグインです。

中国語混入を直すための「出力段」で、モデル・システムプロンプト・思考言語・履歴には触りません。
翻訳ではなく修復なので、translator は 0.8B クラスで足ります。

```
transform_llm_output
  段落分割 → 送る段落を決める → 並列で PLaMo に POST → span / identifier を検証 → 置換
```

## 何が起きるか

量子化の強い Qwen 系ローカルモデルを日本語で使うと、出力に中国語の語や字が混ざることがあります
（`插件` `数据` `处理` など）。プロンプトで「日本語で」と指示しても、ツール呼び出しが続くと薄れます。

```
before: これは「みんな悩んでる」の正体がそのまま反映された插件ですね。
after : これは「みんな悩んでる」の正体がそのまま反映されたプラグインですね。
```

`処理` や `歩` のような cp932 で書けない字だけでなく、`数据` `插件` のように**日本語の漢字だけで
書けてしまう中国語**も対象にします（検出用の語彙リスト、後述）。

## 仕組み

1. 返信を段落に分ける（フェンス / インデントコード / `<pre>` などの塊の HTML literal / 空行は対象外。
   同一行で閉じる `<code>…</code>` は本文として送り、その要素だけを逐語で保持する。塊の要素が
   同じ行に1つでもあれば、その行は literal）
2. 段落ごとに「中国語の疑い」を**モデルを使わずに**判定する
3. 該当した段落だけを PLaMo 3 Translate に投げ、返ってきた文を検証してから置き換える
4. 1段落も置換できなければ何もしない（フック契約）

判定は決定論的でゼロコストです。清潔な日本語の返信では PLaMo を1回も呼びません（実測 0.00 秒）。

### 何を「疑い」とするか

既定（`render_all: false`）では、次のいずれかに当たる段落だけを送ります。

| 信号 | 拾うもの | 拾えないもの |
|---|---|---|
| cp932 で書けない CJK・ハングル | `处理` `歩` `한` | `数据` `插件`（JIS の漢字だけの語） |
| 中国語の機能語（32語・検出専用） | `或其他` `情况` `信息` `文档` | リスト外の同形語 |
| kana 比 < `render_kana_threshold` | 英語の段落、中国語の文 | 日本語に混じった1語 |

語彙リストは**「送るかどうか」にしか使わず、置換には使いません**。誤って足しても出力は変わりません。
`使用` `可能` `需要` `包括` `当然` のような日本語でも使う語は、健全な文章を言い換えてしまうので入れていません。

### 検証（モデルを信じない）

返ってきた文を採用する前に、原文と照合します。落ちたら原文を残します。

- **span 一致** — 原文のインライン span のうち **CJK を含まないもの** が出力に逐語で含まれる
  （`scripts/x.py` のようなコードは守る。`` `数据` `` のような自然言語の強調は書き換えを許す）
- **identifier** — `_` `/` `.` `:` 区切り・数字を含む語・camelCase が部分文字列として残る
- **HTML 要素** — 同一行で閉じる `<code>…</code>` は逐語で残る（行ごと送る代償）

失敗（接続エラー・タイムアウト・空応答・検証落ち・例外）はすべて **fail-open** で、原文を残します。
返信そのものが壊れることはありません。

## インストール

```bash
hermes plugins install hbworks/ja-render
hermes plugins enable ja-render
```

`transform_llm_output` フックと `hold_stream` に対応した Hermes Agent が必要です。

**`lang-gate` と併用しないでください。** `transform_llm_output` は最初に非空文字列を返した
プラグインが勝ち、core はチェーンしません（`hermes_cli/plugins_dispatch.py` の `run_held_transforms`）。
両方 enabled にすると片方が無言で死にます。

```bash
hermes plugins disable lang-gate
hermes plugins enable  ja-render --no-allow-tool-override
```

## サーバ

翻訳モデルは OpenAI 互換の `/v1/chat/completions` を出せれば何でも動きます。既定は LM Studio。

```bash
~/.lmstudio/bin/lms load plamo-3-translate-0.8b --identifier plamo-translate -y
~/.lmstudio/bin/lms ps        # IDLE/LOADED を確認
```

LM Studio は `chat_template_kwargs` を受け取らないため、設定は**先頭の system メッセージ**でも渡します
（PFML3 仕様）。`engine.system_message()` が組み立て、`chat_template_kwargs` も併送します
（両方あるときは kwargs が優先される仕様なので、llama.cpp 直結でも同じコードで動きます）。

```
[plamo-translate]
target_lang=ja
form=polite
---
ビジネス寄りで、丁寧で綺麗な日本語の文章
```

自前の llama.cpp を使う場合（Splash のエンジンには `plamo3` が無いので注意）:

```bash
llama-server -m ~/Models/plamo-3-translate-0.8b/plamo-3-translate-0.8b-Q4_K_M.gguf \
  --port 8001 -c 4096 -ngl 99 --jinja --alias plamo-translate
```

この場合は `render_api_key_file` を空にし、`render_endpoint` を `:8001` に向けます。

## 設定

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
| `render_endpoint` | `:1234`（manifest）/ `:8001`（engine フォールバック） | OpenAI 互換の chat completions |
| `render_model` | `plamo-translate` | エンドポイント上のモデル ID |
| `render_api_key_file` / `_env` | 空 / `LM_API_KEY` | LM Studio は Bearer 必須。キーは config に書かず .env を指す |
| `render_form` | `polite` | `''`（指定なし）/ `plain` / `polite` |
| `render_context` | 空 | PFML3 の文脈指定（口調・読者など） |
| `render_kana_threshold` | `0.10` | これ未満の kana 比を「日本語でない」と見なす |
| `render_min_chars` | `12` | これ未満の段落は送らない |
| `render_check_tokens` | `true` | span / identifier の検証 |
| `render_hold_stream` | `true` | ターン全体をホールドするか（登録時読み） |
| `render_all` | `false` | 全 prose 段落を送る（下記） |
| `render_parallel` | `1` | 同時に翻訳する段落数 |
| `render_debug` | `false` | `src=` / `out=` をログに出す |

`render_hold_stream` だけは**プラグイン登録時に1回**読むので、変えたら
`hermes plugins disable/enable` か gateway 再起動が必要です。他は毎ターン読みます。

## 動作モード

### ストリーミング（`render_hold_stream`）

`transform_llm_output` は**応答完了後に1回**しか呼ばれず、`on_stream_delta` は観測専用で差分を
書き換えられません。プラグイン側から「1行ずつ翻訳して流す」ことはできないため、選べるのは2つです。

| 値 | 挙動 | 代償 |
|---|---|---|
| `true`（既定） | 全文をホールドし、翻訳後に1回で出す。トークンストリーミングも commentary も止まる | 生成が終わるまで何も見えない |
| `false` | 書かれたまま流し、ターン完了時にデスクトップがバブルを差し替える（`response_transformed`） | 汚染段落が一瞬そのまま見え、最後にパッと直る |

`false` でも**保存される履歴は翻訳後**（変換は永続化の前）。差し替えが起きるのは、手元の実測で
70返信あたり17件（24%）だけでした。残りは普通のストリーミングになります。

### 全段落送信（`render_all`）

検出の穴（`插件` `数据` のような同形語）を**諦めて塞ぐ**モード。`min_chars` 以上の全 prose 段落を
送ります。フェンス / インデントコード / HTML literal / 空行はどちらのモードでも送りません。

| | クリーンな技術日本語6段落の改変 | 時間 |
|---|---:|---:|
| `false` | 0/6（1段落も送らない） | 0.00s |
| `true` | **3/6** | 0.65〜0.75s |

典型的な差分: `影響しません`→`影響はしません`（無害）、`検証するので`→`検証するため`
（**理由→目的で意味が変わる**）、`漏れ`→`忘れ`（**誤り**）。0.8B に書き直させる以上、
語が少し変わるのは避けられないので、**速度とのトレードオフとして受容するかどうかの判断**になります。

### 並列（`render_parallel`）

段落を決めてから `ThreadPoolExecutor` で同時に投げ、順序は index で戻します。失敗は段落単位で
fail-open。手元の実測（17段落・1,739字）では **直列 5.95s → 4並列 1.77s**、出力はバイト一致でした。
LM Studio の `PARALLEL` を超えても待ちが増えるだけです。

### 文体（`render_form` / `render_context`）

既定の `polite` は原文の常体を「です・ます」に均します（`ない`→`ません`、`だから`→`なので`）。
原文の文体を保つなら `''` にして `context` で指示します。

| 設定 | 「意味が1件ズレた。だから全文翻訳ではなく修復です。」 |
|---|---|
| `polite` | 意味が1件ずれ**ました**。**なので**…です |
| `''` | 意味が1件ずれ**ました**。**なので**…です（まだ寄る） |
| `''` + 文体保持の context | 意味が1件ズレ**た**。**だから**…です（原文のまま） |

### ログ（`render_debug`）

`src=` / `out=` を200字ずつ記録します。**プラグイン実行側（plugin host）では INFO が落ちる**ため、
ON のときは WARNING で出します（`hook called` / `jobs` / `done` / `src=/out=`）。
意味ドリフトの監査は `grep 'ja-render: src='` で拾えます。

## 実測

PLaMo 3 Translate 0.8B / LM Studio `:1234` / temp 0 / Apple M シリーズ 32GB。

| 項目 | 値 |
|---|---|
| 1行（20字） | 0.09 秒（初回はロードで 0.77 秒） |
| 60字段落 | 0.22〜0.25 秒 |
| 17段落 1,739字・直列 | 5.95 秒 |
| 同・4並列 | 1.77 秒（出力はバイト一致） |
| 清潔な返信（`render_all: false`） | 0.00 秒（呼び出しなし） |
| 判定の発火率（Qwen4-35B-A3B Q3_K_XL、n=70） | 17件（24%） |

## 制限

- リスト外の同形語は検出できません。見つけたら `_CN_MARKERS` に1語足す運用です
- 0.8B なので稀に誤訳します（`漏れ`→`忘れ`）。`render_all: false` に戻すのが唯一の防御です
- 検証するのは **span と identifier の形だけ**。意味の再構築は検証していません
- 補助平面（U+20000 以上）は、未割り当てのコードポイントも CJK として送ります。Unicode の拡張追加
  （拡張 J 以降）に追従するためで、正常なモデル出力には現れない字です
- 日本語（cp932）前提です。他言語の混入には向きません
- 成果物（`write_file` の中身）と reasoning は対象外です（フックが受け取らない）

## 向いている / 向いていない

- **向いている** — 日本語の返信に中国語が混じるのを、モデルを変えずに直したい。小型モデルで回したい。
  ストリーミングを止めたくない。
- **向いていない** — 日本語そのものの品質（語順・助詞・敬語）を上げたい。中国語を完全にゼロにしたい
  （→ 全文翻訳型か、重み側の対処）。引用した中国語を原文のまま残したい。

## テスト

```bash
python -m unittest discover -s tests -v   # 69 tests
```

## ライセンス

プラグインのコードは MIT（`LICENSE`）。

翻訳モデルは同梱しません。PLaMo 3 Translate は **PLaMo Community License** で、商用利用には
事前登録が必要です。詳細はモデル配布元の条件を確認してください。

## English summary

A Hermes Agent output-stage plugin that repairs Chinese that leaks into Japanese replies. It splits
the reply into paragraphs, flags the ones that look contaminated (a CJK character cp932 cannot
encode, Hangul, a Chinese function word from a 32-entry detection-only list, or a low kana ratio),
and re-renders **only those paragraphs** through a small local translation model (PLaMo 3 Translate
0.8B by default), verifying that code spans and identifiers survive. Model, system prompt,
reasoning language and history are untouched; failures are fail-open. Not a translator: it repairs
prose, so wording may shift slightly — that is the trade for speed.
