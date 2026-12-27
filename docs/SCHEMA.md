# TOML スキーマ詳細

`ja-furigana-dict` の各 TOML ファイルの詳細スキーマ。

> 戻る: [CONTRIBUTING.md](../CONTRIBUTING.md) (クイックパス)
> 関連: [RECIPES.md](./RECIPES.md) (= 「やりたい→こう書く」 cookbook) /
> [DESIGN_NOTES.md](./DESIGN_NOTES.md) (= 設計判断の why) /
> [INLINE_TESTS.md](./INLINE_TESTS.md) (`*.test.toml` の規約)

カテゴリ別のファイル一覧 / 件数 / サイズは [STATS.md](../STATS.md) で auto-gen される。
本書は **TOML スキーマと書き方の reference**。

## 共通: `[meta]` block

すべての TOML ファイルは冒頭に `[meta]` block を置く:

```toml
[meta]
schema_version = "2"   # 必須 (alpha.10〜、 ★A1b)、 lib が format version を判定
role = "jukugo"        # role tag (lib loader が dispatch に使う)
description = "二字・三字の一般熟語 (季節 / 行事 / 慣用句 含む)"
```

- `schema_version`: **必須** (alpha.10〜、 lib が `[meta] schema_version = "2"`
  で受け入れ判定)。 不在 / `"1"` 等は明確 Validation error で reject。 旧
  旧 alpha era format dict (= field 不在) は受け付けない、 alpha.10 以降の dict release を使う。
- `role`: `jukugo` / `unihan` / `kanji` / `works` / `loanwords` / `compat`
  / `counters` / `postprocess` / `days` / `scales` / `units` / `symbols`
  / `numeric_phrases` / `accent` (旧 `single_overrides` / `context` / `latin` は alpha.11 で廃止)
  - `accent` (2026-09-27〜、 lib 0.5.1+、 `core/accent/`): 読みの辞書ではなく **アクセント専用の表**。
    `"表記" = "[キョ]ウ"` / `"表記" = ["[キョ]ウ", "[コ]ンニチ"]` (読みごとに 1 つ、 bracket 必須・かなのみ)。
    lib は bracket の無い token に、 **表記 + 読みが両方一致する時だけ** accent を付ける (読み・区切りは不変)。
    適用順は dict entry の bracket → この表 → rule 推定 (`estimate_accent`)。
    `core/accent/unidic.toml` は `tools/gen_accent_lexicon.py` の生成物なので手で編集しない。
    これを知らない古い lib は role 不明の file として読み飛ばす
  - `[meta] role` 無しでも path-based fallback で動作 (旧 release 互換)
- `description`: 1 行説明、 `tools/regen_stats.py` が STATS.md の用途列に取り込む

## 共通: `[entries]` block

熟語 / 単漢字 / 外来語 / works / numeric_phrases / days / symbols の各 file
は `[entries]` 配下に key = value で書く (基本形):

```toml
[entries]
"灰桜" = "ハイザクラ"
"黎明" = "レイメイ"
```

ルール (全 entry に共通):

- key (表層) と value (読み) は **ダブルクォート** で囲む
- value は **ひらがな または 全角カタカナ** (半角カナ / ローマ字は不可)
  - 慣習: 訓読み = ひらがな / 音読み = カタカナ
  - lib 側で出力時に正規化されるので、 どちらで書いても挙動は同じ
- 1 ファイル内で同じ key を 2 重登録しない (TOML パーサがエラー)

### detailed entry (= inline match block 持ち、 ★A2 alpha.11〜)

文脈分岐 reading が要る surface (例: 「上手」 = ジョウズ / カミテ) は **detailed
form** で書ける。 同 file 内で simple form と detailed form は混在 OK:

```toml
[entries]
"灰桜" = "ハイザクラ"     # simple form (= 99% の entry はこのまま)

# detailed form: expanded sub-table
[entries."上手"]
reading = "ジョウズ"        # default reading (必須)、 全 match miss 時の fallback

[[entries."上手".match]]
next_eq = "から"            # matcher 条件 (= 直後 token surface 完全一致)
reading = "カミテ"          # 条件 hit 時の reading (必須)

[[entries."上手".match]]
prev_eq = "下"
reading = "シタテ"
```

または **inline form** で 1 行に書く (= match block 数が少ない時に推奨):

```toml
[entries]
"上手" = { reading = "ジョウズ", match = [
  { next_eq = "から", reading = "カミテ" },
  { prev_eq = "下", reading = "シタテ" },
] }
```

### detailed entry の matcher vocabulary (★A2、 alpha.11)

`[[entries."x".match]]` block 内で使える matcher 条件:

| 軸 | prev (直前 token) | next (直後 token) | next2 (直後の更に直後) | 値型 |
|---|---|---|---|---|
| literal 完全一致 | `prev_eq` | `next_eq` | — | string |
| literal いずれか | `prev_eq_any` | `next_eq_any` | — | string array |
| literal 末尾一致 | `prev_ends_any` | — | — | string array |
| literal 先頭一致 | — | `next_starts` | — | string |
| literal 先頭いずれか | — | `next_starts_any` | `next2_starts_any` | string array |
| 文字種 | `prev_char_type` | `next_char_type` | — | "漢字" / "ひらがな" / "カタカナ" / "英数" / "記号" |
| 述語 | `prev_month` | `next_digit` | — | bool |
| 文スコープ | `input_contains_any` (= 入力文全体の部分一致、 位置非依存) ||| string array |

**意味**:

- 同 `[[match]]` block 内の condition は **AND** (= 全 hit で match 成立)
- 複数 `[[match]]` block は TOML 出現順で **第一 hit 採用** (= OR ordered)
- 全 match miss なら entry の `reading` (= default) 採用
- `prev_month`: 直前 token surface が `一月`〜`十二月` / `1月`〜`12月` / 全角数字
  含む 月名で終わるか (= lib 内蔵 list、 dict 側で記述不要)
- `next_digit`: 直後 token surface が半角 / 全角数字で始まるか (= lib 内蔵 list)
- `input_contains_any`: **入力文全体** のどこかに、 列挙したいずれかの文字列が部分一致で
  含まれるか (lib 0.4.0〜、 ADR-0010)。 隣接 token では届かない話題語で読みを切り替える用
  (例: 「リーチ」 が同じ文にある時だけ 清一色 = チンイーソー)。 位置非依存なので誤爆しやすく、
  **一般語と衝突する surface (平和 / 中 / 親 等) には使わない**。 match_hits の重みは broad (=1)
- `word_boundary`: `true` にすると `input_contains_any` の語を長い語の一部では当てない
  (ロン は メロン に、 立直 は 独立直後 に当たらない)。 語の端がカタカナ / 漢字の側だけを見て、
  同じ block の語だけで切り分けられる並び (リーチツモ) は当てる。 単独では条件にならない。
  この指定を知らない lib (0.6.9 以前) は無視して部分一致で読む

#### ★ prev / next は **同じ文字種の連続** (重要)

matcher が見る 「token」 は Lindera の形態素ではなく、 **入力上で連続する同じ文字種の区間**
(lib の `prev_logical_token` / `next_logical_token`)。 このため:

| 入力 | 対象字 | prev に見える値 | next に見える値 |
|---|---|---|---|
| 話し合い中 | 中 | `い` (漢字の 合 で切れる) | — |
| 頭下げた | 頭 	| — | `下` (ひらがな げた で切れる) |
| 昨日今日声 | 声 | `昨日今日` (漢字連続全体) | — |

従って **漢字とかなをまたぐ値は永久に一致しない**。
`next_starts_any = ["下げ"]` や `prev_ends_any = ["奥の"]` は書いても動かないので、
先頭の同種部分だけを書く (`["下"]`) か、 entry として登録する (`"奥の間" = "オクノマ"`)。
`validate.py` の `check_run_scoped_values` が error にする (2026-09-19 に 26 件検出された)。

`prev_eq` / `next_eq` は **run 全体との一致**なので、 「昨日今日声」 のように
漢字が連続すると `prev_eq_any = ["今日"]` は外れる。 `prev_ends_any` にすれば拾えるが、
語が複合語の末尾に来る形 (一番街 / 一番組 / 大体外) を巻き込むので、 用途で選ぶこと。

**Lindera 品詞 matcher (`pos`) は不採用** (Lindera 撤廃路線)、 「名詞の後 / 動詞の後」
のような汎用条件は `prev_eq_any = ["階段", "段", "梯子"]` 等の literal 列挙で代用。

### `alt` block — 同形異音語の候補列挙 (ADR-0004)

`[[entries."x".alt]]` (単漢字は `[[kanji.alt]]`) で、 default 以外の読み候補を列挙できる。
lib は候補をすべて emit し、 同 band 内で `weight` を加味して選ぶ (match block の hit は
weight より強い)。 出力 token には `ambiguous` / `alternatives` として渡るので、
消費側が自前モデルで選び直せる。

```toml
[entries."上手"]
reading = "ジョウズ"

[[entries."上手".alt]]
reading = "カミテ"        # 必須 (kana)
sense = "stage-left"      # 任意: 消費側向けのヒント (lib の scoring には使わない)
weight = 30               # 任意: 相対頻度 0–100 の整数
```

`validate.py` は `reading` 必須 / `weight` の範囲 / 未知 key を検査する
(matcher 条件 key も書けるが、 通常は上の 3 key のみ)。

### entry の並び順と TOML 構造の注意

`[entries."X"]` (detailed entry) より **後** に bare simple entry
(`"福岡" = "フクオカ"`) を書くと、 TOML 仕様上それは直近 table (= X 本体 or その
match/alt block) の field になり root entry にならない。 lib は非 ASCII string key を
top-level entry として救済する (**hoist**、 explicit entry 優先) ため動作はするが、
tomllib 準拠 tool からは見えず validate も検査できないため、 **`tools/validate.py` は
この構造を error にする**。 simple entry は必ず file 先頭の `[entries]` zone
(= 最初の detailed section より前) に書くこと。

### intonation bracket notation (accent)

reading 内に accent marker `[` / `]` を書ける (ADR-0003)。 `[` はアクセント句の先頭
(最初のモーラの前)、 `]` は核 (直後で音が下がるモーラの後ろ) に置く。 lib 0.2.0+ の
accent 出力 (`--mode=accent` 等) で使われ、 読み (kana) としては strip される:

```toml
[entries]
"天気" = "[テ]ンキ"           # 1型 (頭高、 テの後で下降)
"霧雨" = "[キリサメ"          # 0型 (平板、 下降なし)
"卵" = "[タマ]ゴ"             # 2型 (中高、 マの後で下降)
"東京都立" = "[トウキョウ][ト]リツ"  # 複数アクセント句は `[` を並べる (ADR-0003 の例)

[entries."上手"]
reading = "[ジョウズ]"        # 3型 (尾高)。 detailed entry の reading にも書ける

[[entries."上手".match]]
next_eq = "から"
reading = "[カミテ"           # match 候補の reading にも書ける
```

**書き方 rule** (`tools/validate.py` で CI check):

- `[`: アクセント句の開始。 句ごとに 1 個 (複数句なら複数個)
- `]`: accent 核 (= 直後で下がる)、 各句に最大 1 個 (無ければ平板 = 0型)
- `]` があるのに `[` が無い reading は先頭に `[` が暗黙補完される (validate.py が警告)
- bracket 文字を除いた reading 部分は通常通り **ひらがな または 全角カタカナ** のみ
- **`/` (旧: アクセント句区切り) は deprecated** — 構文上は通るが validate.py が警告を出す。
  使わないこと

詳細仕様: lib 側 [`docs/PROPOSALS/intonation.md`](https://github.com/RyuuNeko1107/ja-furigana/blob/master/docs/PROPOSALS/intonation.md)。

**例外 layout** (file 単位で異なる、 各 file 別 section 参照):

- `units.toml`: `[entries]` 内の value が inline-table (`{ kana = "...", ci = true }`)
- `scales.toml`: `[[entry]]` array of tables (`kanji = X / kana = Y` の pair)
- `compat.toml`: `[map]` dict (異体字 → 標準字 の正規化マップ)
- `counters/*.toml`: `[counter."X"]` table + `[[counter."X".rules]]` array
- `postprocess.toml`: `[[rule]]` array of tables
- `core/kanji/*.toml`: `[[kanji]]` array of tables (後述)

## array marker 規約

TOML の array of tables (`[[counter."X".rules]]` / `[[rule]]` / `[[rule.match]]`)
は 1 つの logical block (= 1 個の counter) が複数 table に
分散する。 これを視覚的に / programmatic に拾えるよう、 各 block を
**`# === begin: <名前> ===` / `# === end: <名前> ===`** で囲む規約を採用している。

```toml
# === begin: 本 ===
[counter."本"]
default = "ホン"

[[counter."本".rules]]
last_digit = [1, 6, 8, 0]
suffix = "ポン"
sokuonize = true

[[counter."本".rules]]
last_digit = [3]
suffix = "ボン"
# === end: 本 ===
```

### counter の `kanji_numeral` flag (lib 0.1.9+)

`[counter."X"]` table に `kanji_numeral = true` を書くと、 **漢数字 + 助数詞の
bare 形** (「五匹」 「六畳」) も counter 化される (default は false = 「5匹」 等の
算用数字と 「一個目」 等の recursive 形のみ)。 「一日中」 の 「一日」 のような
非 counter 用法と衝突しない助数詞だけ opt-in すること。 音便 (連濁 / 促音) は
lib 側 euphony が自動適用する。 flat 形式 (`simple.toml` の `"X" = "ヨミ"`) では
書けないため、 opt-in する場合は `objects.toml` 等の table 形式へ移す。

### counter の `not_before` (lib 0.5.0+)

`[counter."X"]` table に `not_before = ["っ", "く"]` を書くと、 **直後がそのどれかで始まる時は
counter 候補を出さない**。 助数詞の字が動詞の語幹も兼ねる時の衝突よけ
(`行` = `["っ", "く", "け"]` で 「4000行って / 1000万行くな / 300万行ける」 を 行く の活用として読む。
「3行で / 2行目 / 1行から / 5行こわい」 は助数詞のまま)。 大数 + 助数詞 (1000万行) では
助数詞だけを外して数として読む。 古い lib はこの key を無視する (= 従来どおり counter 化)。

`scale_trailing = false` (lib 0.5.0+、 既定 true) を書くと、 大数の後ろ (「1000万X」) の助数詞としては拾わない
(flat 形式 `simple` の助数詞と同じ扱い)。 `simple` から table 形式へ移す時、 大数の後ろの挙動を変えないために使う。

**適用先**:
- `rules/numbers/counters/{objects,places,percent,time}.toml` — 各 counter (`本` / `匹` 等)

**適用しない**:
- `rules/numbers/counters/{simple,people,recursive}.toml` — single-table / flat 構造で
  block 概念が無いため
- `rules/numbers/days.toml` 等の `[entries]` 単一 table file

`<名前>` には counter 名 (例: `本`) をそのまま入れる。 file 内で重複しなければ良い。

**Why**: TOML 仕様には「array of tables の論理的 block の終わり」 を明示する構文が
ないため、 慣行コメントで補う。 PR diff レビュー時に block 範囲が一目で分かる /
将来 tooling (例: 「rule 本 の定義部分だけ抽出」) を書く時の anchor になる。

## 共通の採録ポリシー

すべての jukugo / works 共通の採録方針:

- **古典的読みは現代読みが無い場合のみ** — 現代口頭 (TTS 用途) を想定するため、
  現代でも読まれる surface に古典読みを default にすると現代の利用者が聞き取れない /
  読めない。 古典作品の固有名詞等、 現代の定着読みが存在しない場合に限り古典定本ベース
- **同 surface 異 reading の競合時は一般的な読みを優先** — works / specialized 等で
  特殊文脈読みを採録しても、 一般文脈で同じ surface が出てくる場合、 一般読みを残す
  方針 (自動振り分けはしないが、 maintainer review で判断)。 例: 作品固有の特殊読み
  「○○ → ××」 が一般語 「○○ → △△」 と衝突した場合、 一般読み △△ を維持し、
  作品 file 側からは削除する (jukugo / works / _inbox 間で同 surface の読みが異なると
  `validate.py` の `check_jukugo_divergent_reading` が CI を fail させる)

## ファイル別: `core/_inbox.toml` — 分類前の一時 inbox

```toml
[meta]
schema_version = "2"
role = "jukugo"
description = "分類前の一時 inbox (≥2 字 surface、 内容が貯まったら適切な genre dir に振り分ける)"

[entries]
```

「読みは追加したいが、 どの genre dir (basic / nature / society / 等) に入れるべきか
判断付かない」 ときに 1 行追加してここに置く。 lib 側は `[meta] role = "jukugo"` で
jukugo として load される (≥2 字 surface 限定)。 maintainer の整理タイミングで
適切な `core/jukugo/<genre>/<file>.toml` に移動する。

**入れない**:
- 単漢字 (1 字 surface) → `core/unihan/<水準>.toml`
- 外来語 (英字始まり surface) → `core/loanwords/`

## ファイル別: `core/jukugo/` — 一般熟語 + 固有名詞

ジャンル別に複数の dir + 多数の file に細分化されている (basic / humanities /
nature / objects / proper / society 等)。 最新の dir 構成 / file 数 / 件数 は
[STATS.md](../STATS.md) (各 TOML の `[meta] description` から自動生成) を参照。

代表カテゴリ:

| ファイル | 用途 | 例 |
|---|---|---|
| `general.toml` | 二字 / 三字の一般熟語 + 季節 / 行事 / 慣用句 | 灰桜 / 黎明 / 立春 / お盆 |
| `four_char.toml` | 四字熟語 (4 字 + 全部 CJK 漢字) | 一期一会 / 四面楚歌 / 一目瞭然 |
| `proper_nouns.toml` | 大学・中央官庁・元号・歴史的事象 | 早稲田大学 / 文部科学省 / 令和 |
| `place_names.toml` | 国・都道府県・駅・寺社仏閣・観光地 | 北海道 / 京都駅 / 東大寺 / 富士山 |
| `personal_names.toml` | 姓・名・著名人 (古典・歴史中心) | 紫式部 / 夏目漱石 / 渡邊 |
| `animals.toml` / `foods.toml` / `weather.toml` / `colors.toml` | 自然・物質系 | 蝙蝠 / 餃子 / 時雨 / 茜色 |
| `specialized.toml` | 専門用語 (医学 / 軍事 / 法学 / 経済 / IT) | 蕁麻疹 / 駆逐艦 / 量子力学 |
| `body_parts.toml` | 体の部位 / 内臓 / 骨格 / 筋肉 / 神経 | 鳩尾 / 副腎 / 三角筋 |
| `arts.toml` / `music.toml` | 古典芸能 / 武道 / 茶華香 / 工芸 / 楽典 | 三味線 / 歌舞伎 / 撥弦楽器 |
| `architecture.toml` / `vehicles.toml` / `clothes.toml` | 建築 / 乗物 / 衣服 | 天守 / 連絡船 / 狩衣 |
| `literature.toml` / `abstracts.toml` / `idioms.toml` | 古典文学 / 美意識 / 慣用句 | 太平記 / 物の哀れ / 蛇足 |
| `science.toml` | 自然科学 (天文 / 物理 / 化学 / 生物 / 地学) | 突然変異 / 円周率 / 鍾乳洞 |
| `emotions.toml` / `religions.toml` / `politics.toml` / `sports.toml` | 心理 / 宗教 / 政治 / 近代スポーツ | 戦慄 / 修験道 / 公示 / 競歩 |

例 (`core/jukugo/basic/general.toml`):

```toml
[meta]
schema_version = "2"
role = "jukugo"
description = "二字・三字の一般熟語 (季節 / 行事 / 慣用句 含む)"

[entries]
"灰桜" = "ハイザクラ"
"黎明" = "レイメイ"
"曙光" = "ショコウ"
```

**新規 entry は該当する genre file に追加し、 判断に迷う場合は [`core/_inbox.toml`](../core/_inbox.toml)
に置く** (review / maintainer の整理で振り分ける)。 `basic/general.toml` は肥大化しているため
新規追加先にはしない。

**制約**:
- **単漢字 (1 字 surface) は jukugo に絶対追加しない** — `core/unihan/` 専用領域、
  混入すると `validate.py` が cross-file 重複として CI を fail させる
- **異体字 (compat の key 側) を jukugo に追加しない** — Step 1 で標準字に正規化
  されるため dead 経路、 master push 時に `dedup_compat.py` が自動削除する

### 人物名の登録方針 (`personal_names.toml`)

人物名は形態素解析で苗字 / 名前 単独 token に分割される場合と、 フルネームで 1 token
として認識される場合の両方が起きる。 どの形でも正しく読まれるよう、
**苗字 / 名前 / フルネーム の 3 通り登録を推奨**:

```toml
[entries]
"夏目"     = "ナツメ"        # 苗字単独
"漱石"     = "ソウセキ"      # 名前単独
"夏目漱石" = "ナツメソウセキ" # フルネーム (formal な並び)
```

理由:
- フルネームだけ登録 → 「夏目」 が単独で出てくる文 (例: 「夏目先生」) で hit しない
- 苗字 / 名前だけ登録 → フルネームが Lindera で 2 token に分割される時に jukugo
  prefix-match が hit しなくて IPADIC の推測読みになり、 結果的に苗字 / 名前単独で
  hit するが連続感が無い読みになる (「ナツメ ソウセキ」)
- 3 通りあると: フルネーム文 → ≥3 字 jukugo prefix-match で 1 chunk 確定、
  苗字単独 → 苗字 entry hit、 名前単独 → 名前 entry hit、 すべての形を網羅

例外: 苗字 / 名前 単体が **一般語と衝突して誤読を引き起こす** 場合は、 衝突する側の
登録を控える (例: 「桜」 という名前を `personal_names.toml` に入れると一般語
「桜 = サクラ」 を override してしまう)。 フルネーム側だけ残す判断もあり。

#### 一般語と同形の姓: suffix match (`surnames.toml`)

「大谷 = オオヤ / オオタニ」 のように **姓が一般語と同形** の場合、 登録を控えるだけだと
「大谷さん」 が誤読のまま残る。 この場合は **default = 一般語読み + 敬称 suffix で姓読み**
という第 3 の形を採る (`tools/gen_surname_suffix.py` が生成):

```toml
"大谷" = { reading = "オオヤ", match = [ { next_starts_any = ["さん", "くん", "ちゃん", "君", "様", "氏", "先生", "選手", "監督", "議員"], reading = "オオタニ" } ] }
```

**注意 — entry を新設する副作用**: それまで dict に entry が無かった surface に entry を
足すと、 Lindera が人名として読めていた 「姓 + 名」 文脈まで一般語読みに固定される
(実測: 山中伸弥 = やまなか → さんちゅう、 平野歩夢 = ひらの → へいや)。
suffix 文脈だけ確認しても気付けないので、 **追加前後で 「姓 + 名」 を含む文脈を
batch-read して差分を取り、 suffix 以外が変わるなら追加しない**こと
(gen_surname_suffix.py の `--battery` と `EXCLUDED` はこのための仕組み)。

同じ形は地名にも使える (`国立 = コクリツ` だが `国立市 = クニタチ`、
suffix は 市 / 町 / 村 / 区 / 郡 / 駅 / 県 / 府)。

## ファイル別: `core/works/` — 作品単位辞書

特定の作品 (アニメ / ゲーム / 漫画 等) の固有名詞・造語を **1 作品 = 1 ファイル**
で集める専用ディレクトリ。 loader が全階層再帰でスキャンするため、
`core/works/<medium>/<title>.toml` の構造で配置する (例: `core/works/game/touhou.toml`)。

**追加要件 (jukugo より厳しい)**:
- **原則は公式読み**。 ファン推測 / 同人解釈 / 派生作品の独自設定は **非推奨**
  (広く一般的な通称として定着している場合のみ採録可)
- ファイル先頭に **出典 URL** を comment で必須記載
- **古典的読みは現代読みが無い場合のみ** (TTS = 現代口頭用途を想定)
- 商標的にグレーなコラボ商品名 / 二次商標は入れない
- **同 surface が `core/jukugo/*` に既存する場合は一般読みを優先** (works 側削除 or
  残置 + 説明 comment、 詳細は上の「共通の採録ポリシー」)

詳細サブポリシーは [`core/works/README.md`](../core/works/README.md) を参照。

## ファイル別: `core/loanwords/` — 外来語 (英字 surface)

ASCII / 全角英字の surface (数字始まりの `5G` / `5ch` も可) に対するカタカナヨミを置く専用ディレクトリ。
ja-furigana 側 chunks 階層 4.7 で **完全一致 lookup** (case-fold + 全角→半角) で参照される。
カテゴリ細分化を許容するサブディレクトリ構造 (例: `core/loanwords/it.toml`)。

```toml
[meta]
schema_version = "2"
role = "loanwords"
description = "IT 用語 / プログラミング言語 / OSS / クラウドサービス / 技術企業"

[entries]
"Anthropic" = "アンソロピック"
"Kubernetes" = "クバネティス"
"PostgreSQL" = "ポストグレスキューエル"
```

**重要な制約 (jukugo と異なる)**:
- surface は **ASCII / 全角英字** + 英数字 + 記号 (`+ # . - _`) のみ。 数字始まり (`5G` / `5ch`) も可だが 英字を 1 文字以上含むこと
- `validate.py::LOANWORD_SURFACE_RE` で形式チェック (CI で fail)
- reading は カタカナ表記 (lib 側で出力時にひらがな化されないので、 そのままカタカナで残る)
- substring 切断ゼロ なので「Post」 entry を作っても「PostgreSQL」 chunk には部分 hit しない
- canonical form (大文字始まり) で書く ーー 入力側のブレ (大小 / 全角) は lib 側で正規化される

**NG**:
- 「.NET」 「@types/node」 のような **記号始まり** surface (regex に match しない)
- 短すぎる ASCII (例: 「IT」 「OS」) は誤マッチを起こしやすいので慎重に検討

### `[digits]` — 英字語にくっついた数字の読み方 (lib 0.5.7 以降)

数字の読みは語ごとに違う (`Switch2` = ツー / `Windows11` = イレブン / `RTX4090` = 1 桁ずつ / `iPhone15` = ジュウゴ)。
`[digits]` に載せた語だけ、 「語 + 数字」 (`Windows11` / `Windows 10` / `GPT-5` / `No.1`) を 1 語として読む。
**載せていない語は従来どおり素通し** (勝手に数字を読まない)。 語の読みは `[entries]` (別 file でも可)。

```toml
[digits]
"Windows" = "english"                                        # 11 = イレブン、 10 = テン
"iPhone"  = "place"                                          # 15 = ジュウゴ
"RTX"     = "each"                                           # 4090 = ヨンゼロキュウゼロ
"No"      = { style = "english", reading = "ナンバー" }      # No.1 = ナンバーワン (単独の No は ノー のまま)
```

| 読み方 | 内容 | 例 |
|---|---|---|
| `place` | 位取り (1〜4 桁。 5 桁以上 / 先頭 0 は `each`) | 15 = ジュウゴ |
| `each` | 1 桁ずつ日本語 | 4090 = ヨンゼロキュウゼロ |
| `each_en` | 1 桁ずつ英語 | 4090 = フォーゼロナインゼロ |
| `english` | 英語の数詞 0〜99 (範囲外は `each_en`) | 11 = イレブン、 2 = ツー |
| `english10` | 0〜10 は英語、 11 以上は位取り (lib 0.5.9 以降) | No.1 = ナンバーワン、 No.21 = ナンバーニジュウイチ |
| `pair` | 下から 2 桁ずつ位取り | 4090 = ヨンジュウキュウジュウ |
| `pair_en` | 下から 2 桁ずつ英語 | 4090 = フォーティーナインティー |

- `reading` を付けると、 その語 + 数字の時だけ読みを上書きする (`[entries]` 側の読みは変わらない)
- 区切りは なし / 空白 / ハイフン / ドット (`Windows11` / `Windows 10` / `GPT-5` / `No.1`)。 数字の直後が `.数字` (`iOS 17.2` / `Ver2.0`) の時は小数・バージョンとして別に読む
- 語は英字だけ。 `validate.py` が 読み方の種類・語の読みの有無を検査する
- 大文字小文字・全角半角は区別しない (`WINDOWS11` / `ｗｉｎｄｏｗｓ１１` も同じ)

### `[sentence_words]` — 英文の中でだけ使う短い語 (lib 0.5.9 以降)

`a` `is` `to` `you` `so` のような短い機能語は、 `[entries]` に置くと日本語の中の `to` `so` `no` まで読んでしまう。
`[sentence_words]` の語は **次の場合だけ** 引かれる (単独では引かれない):

- 空白でつながった複数語の英字 (`thank you so much` / `I love you`) の 1 語として
- 空白なしの連結 (`thankyou` / `iloveyou` / `GameOver`) を辞書の語に区切った 1 部分として

```toml
[sentence_words]
"you" = "ユー"
"don't" = "ドント"    # 小文字の英字 + ' が 1 つまで
```

- 読みは全角カタカナ (`validate.py` が検査)。 `[sentence_words]` だけの file は `[entries]` を持たなくてよい
- 内容語 (`thank` / `love` / `much` …) は通常どおり `[entries]` に置く。 連結の区切りは 「内容語を 1 つ以上含む」 時だけ有効
- 全部の語が `[entries]` か `[sentence_words]` にある時だけ英文として読まれる (1 語でも未知なら英字のまま)

## ファイル別: `rules/numbers/counters/` — 助数詞ルール

サブディレクトリ内の `*.toml` 全てが自動 merge される。 ファイル名は何でも構わない。
現在の分け方 (各 file の件数は [STATS.md](../STATS.md) 参照):

| ファイル | 形式 | 範囲 |
|---|---|---|
| `simple.toml` | `[simple]` flat (`"円" = "エン"`) + 少数の `[counter."X"]` | 音便の無い単純サフィックス助数詞 (円 / 点 / 度 / 名 等) |
| `objects.toml` | `[counter."X"]` table | 物・事を数える助数詞 (本 / 匹 / 杯 / 個 / 冊 / 軒 / 皿 / 試合 / 打席 等、 連濁・促音化あり) |
| `time.toml` | `[counter."X"]` table | 時間系 (年 / ヶ月 / 月 / 日 / 時 / 分 / 週間 / 回 等、 4/7/9 の特殊読み + カナ末尾置換) |
| `places.toml` | `[counter."X"]` table | 場所 (階 / ヶ所 / 箇所 / か所) |
| `people.toml` | `[counter."X"]` table | 人 (1=ヒトリ / 2=フタリ) |
| `percent.toml` | `[counter."X"]` table | % / ％ |
| `recursive.toml` | 再帰モード | 目 (個目 / 階目 等、 既存助数詞解決後に末尾連結) |

### 連濁 / 促音化を持つ助数詞 (例: 「本」 / 「匹」)

```toml
# === begin: 本 ===
[counter."本"]
default = "ホン"             # どの rule にも当てはまらない数値で使う読み

[[counter."本".rules]]
last_digit = [1, 6, 8, 0]    # 1 / 6 / 8 / 10 / 100 等で
suffix = "ポン"              # 「ポン」 (1 本 = イッポン)
sokuonize = true             # 直前数値末尾を促音化 (1 → イッ、 6 → ロッ、 8 → ハッ、 10 → ジッ)

[[counter."本".rules]]
last_digit = [3]             # 3 で
suffix = "ボン"              # 「ボン」 (3 本 = サンボン、 連濁のみ)
# === end: 本 ===
```

書きどころ:

- counter 名 (`"本"`) は同 file 内で 3 回登場 (`[counter."本"]` + 2 つの `[[counter."本".rules]]`)
- `last_digit` は **末尾 1 桁** で match (例: `100 → 0`、 `13 → 3`)
- `sokuonize = true` は「促音化」 (直前数字の末尾を ッ に)、 `false` (or 省略) は連濁のみ
- 連濁も促音化も無い助数詞は `default` だけ書く (rules 不要)

```toml
[counter."回"]
default = "カイ"             # 1 回 = イチカイ、 3 回 = サンカイ、 連濁なし
```

### kana 末尾置換 (例: 「分」 ジュウフン → ジップン)

```toml
[counter."分"]
default = "フン"

[[counter."分".rules]]
last_digit = [1, 3, 4, 6, 8, 0]
suffix = "プン"
sokuonize = true
kana_replace = { "ジュウ" = "ジッ" }   # 「ジュウフン」 → 「ジップン」
```

`kana_replace` は数値 surface 側の kana を rule マッチ時に置き換える (限定的、 必要時のみ)。

## (廃止) `rules/context/` / `core/single_overrides.toml` / `rules/text/latin.toml`

いずれも alpha.11 で削除済 (git 履歴上のみ残る)。 文脈依存の読み分けは
entry inline match ([detailed entry](#detailed-entry--inline-match-block-持ち-a2-alpha11))
か、 単漢字なら `[[kanji]]` block (下記 `core/kanji/`) で書く。

## ファイル別: `core/unihan/*.toml` — 単漢字フォールバック (水準別)

漢字 1 文字 → カタカナ or ひらがな。 形態素解析でも辞書でもヒットしない単漢字の最終フォールバック。
**水準別に分割** されており (利用頻度の高い常用漢字に review を集中させるため)、
具体的な file 名 / 件数は [STATS.md](../STATS.md) を参照。

```toml
[entries]
"鬱" = "ウツ"
"曰" = "イワク"
```

> 単漢字は文脈で読みが変わるため、**最も一般的な音/訓読み 1 つ** を採用。
> 文脈依存が必要な場合は `[[kanji]]` block で書く (次節)。

## ファイル別: `core/kanji/` — 単漢字の default 上書き + 文脈分岐 (`[[kanji]]` block)

1 字 surface の default reading を上書きし、 必要なら文脈で読みを切り替える
(`core/kanji/overrides.toml`)。 unihan より優先される。 matcher vocabulary は
entry inline match と同一で、 `[[kanji.alt]]` も書ける:

```toml
[meta]
schema_version = "2"
role = "kanji"

[[kanji]]
char = "上"                   # 1 字 surface (必須)
default = "うえ"              # default reading (必須)

[[kanji.match]]
next_starts_any = ["がっ", "がる", "げ"]   # 上がって / 上がる / 上げる
reading = "あ"
```

- `[[kanji.match]]` は TOML 出現順で第一 hit 採用 (entry inline match と同じ)
- `next_char_type = "ひらがな"` / `prev_char_type = "ひらがな"` のような雑な指定は使わず、
  送り仮名 / 助詞を literal で列挙する
- `[[kanji]]` block を足したら、 同じ字の `core/unihan/*.toml` の行も消す
  (unihan が残ると `validate.py` の cross-file 重複で fail する)

## ファイル別: `rules/compat.toml` — 異体字 → 標準字

「髙→高」のように、字形が違うが同じ漢字として扱いたい異体字の正規化マップ。
エンジン側に他の compat 表は無いので、ここが正典 (上乗せではなく単独の出典)。
lib は `rules_dir` を走査して `role = "compat"` を読むため、 core/ ではなく rules/ に置く。

```toml
[map]
"瀧" = "滝"
"靑" = "青"
```

## ファイル別: `rules/text/postprocess.toml` — 後処理 regex (Step 7)

`Furigana::to_{hiragana,ruby,tts,romaji}` の **出力直前** に適用される regex 置換ルール。
辞書 / context rule で表現しづらい文字列レベルの最終調整用 (例: 促音化補正、mode 別の整形)。

```toml
[[rule]]
pattern = "ジュウパー"             # regex (Rust の regex crate 構文)
replacement = "ジュッパー"          # $1, $2 で capture group 参照可
modes = ["hiragana", "tts"]      # 適用 mode (空 = 全 mode)

[[rule]]
pattern = "(\\d+)\\s*ヶ"
replacement = "$1カ"
modes = []                       # 空 = 全 mode に適用
```

**書くとき注意**:

- pattern は Rust `regex` クレートの構文。POSIX 風 + `(?P<name>...)` 名前付きキャプチャ可
- replacement で `$0` は全マッチ、`$1`〜`$N` は順番のキャプチャ
- modes に書ける値: `"hiragana"` / `"ruby"` / `"tts"` / `"romaji"` (or 空 = 全 mode)
- **`ruby` mode は出力に `{漢字|読み}` 構造を含む** ので、`{` `|` `}` を壊さない
  pattern にすること。 心配なら modes に `"ruby"` を入れない
- 起動時に regex を pre-compile するため、不正な pattern は loader 段で fail
- regex 圧縮 size は 10 MB で cap (regex bomb 防御)、 通常 pattern は数百 byte なので問題なし

### よくあるパターン例集

```toml
# (1) 単純な置換 (全 mode 共通)
[[rule]]
pattern = "ジュウパー"
replacement = "ジュッパー"
modes = []

# (2) capture group で一部を残す
[[rule]]
pattern = "(\\d+)\\s*ヶ"               # 数字 + 任意の空白 + ヶ
replacement = "$1カ"                   # 数字を保持して 「ヶ」 → 「カ」
modes = []

# (3) hiragana mode 限定
[[rule]]
pattern = "ぱーせんと"
replacement = "パーセント"
modes = ["hiragana"]

# (4) tts mode で句読点直後の半角スペース除去 (発話時の不自然な間を抑制)
[[rule]]
pattern = "([、。!?])\\s+"
replacement = "$1"
modes = ["tts"]

# (5) 名前付きキャプチャ (可読性アップ)
[[rule]]
pattern = "(?P<num>\\d+)度"
replacement = "${num}ド"
modes = []
```

PR で追加するときは、**該当する例文** (before / after) を comment or PR description に
書いてくれると review しやすい。

## ファイル別: `rules/numbers/numeric_phrases.toml` — 数字を含む例外語句

通常の数値 + 助数詞ロジックでは扱えない、 慣用的な読み (二十歳=ハタチ、 八十=ヤソ 等):

```toml
[entries]
"二十歳" = "ハタチ"
"八十"   = "ヤソ"
"百個"   = "ヒャッコ"        # counter 連濁を超えた特殊読み
"千個"   = "センコ"
```

`[entries]` table に key=value 形式で書くだけ。 数字を含む surface (or 慣用語句的に
固定読みされるもの) を ad-hoc に上書きする領域。

## ファイル別: `rules/numbers/days.toml` — 1〜31 日の特殊読み

```toml
[meta]
role = "days"
description = "1〜31 日の特殊読み (1→ツイタチ 等)"

[entries]
"1"  = "ツイタチ"
"2"  = "フツカ"
"3"  = "ミッカ"
"4"  = "ヨッカ"
"10" = "トオカ"
"14" = "ジュウヨッカ"
"20" = "ハツカ"
"24" = "ニジュウヨッカ"
# ... 他は default (ニチ) 適用
```

数字 (1〜31) → 特殊読み の単純 mapping。 「N 日」 文脈でのみ参照される
(= 通常の数値文脈には影響なし)。

旧形式 (top-level に entries 直書き) も引き続き受け入れる (互換)。 新規 PR は
`[entries]` block 形式で書く。

## ファイル別: `rules/numbers/scales.toml` — 大数 (万 / 億 / 兆 / 京 ...)

`[[entry]]` array of tables で `kanji` / `kana` を pair で書く (大→小 順、 lib 側は
この順序を尊重して大きい単位から処理):

```toml
[[entry]]
kanji = "無量大数"
kana = "ムリョウタイスウ"

[[entry]]
kanji = "万"
kana = "マン"

[[entry]]
kanji = "億"
kana = "オク"
```

scale + 漢字単位 1 文字 (「1 万円」「3 億ドル」) を 1 chunk として処理する基盤。

## ファイル別: `rules/text/units.toml` — SI 単位 + 通貨 + %

`[entries]` 配下に key = inline-table (`{ kana = "..." }`) で書く。 必要に応じて
`ci` で大文字小文字の扱いを指定する (**既定は case-insensitive**、 区別したい entry だけ
`ci = false` を付ける):

```toml
[entries]
"km" = { kana = "キロメートル" }
"kg" = { kana = "キログラム" }
"m"  = { kana = "メートル", ci = false }   # 小文字限定 (「3M」 を メートル にしない)
"mL" = { kana = "ミリリットル" }
"円" = { kana = "エン" }
"%"  = { kana = "パーセント" }
```

数値 + 単位 を 1 chunk で読む (「3 km」「100 円」)。 `ci = true` は既定値と同じ
(明示しても挙動は変わらない)。

## ファイル別: `rules/text/models.toml` — 型番パターン

`RTX 4070 Ti` / `Ryzen 7 5800X3D` / `i9-13900K` / `iPhone 15 Pro` のような **ブランド + 数字 + 接尾辞** を 1 語として読む。
数字の読み方も英字の読み方も語ごとに違う (RTX 4090 = ヨンゼロキュウゼロ / iPhone 15 = ジュウゴ / Pixel 8 = エイト) ので、
型番ごとに 「どの部分をどう読むか」 を正規表現 + 雛形で宣言する。

```toml
[meta]
schema_version = "2"
role = "models"

[parts]                 # 接尾辞の読み (大文字小文字は区別しない)。 無い部分は英字 1 字ずつ (K = ケー)
"Ti" = "ティーアイ"

[[model]]
pattern = 'RTX\s?([0-9]{4})(?:\s?(Ti|Super))?'
reading = "アールティーエックス{1:each}{2:part}"
```

- `pattern`: 先頭一致の正規表現 (大文字小文字は区別しない)。 読みたい部分を括弧で囲む。 数字は `[0-9]` と書く。
  **語の途中 (直前が英数字) と、 型番の途中 (直後が英数字) では当たらない**。 同じ位置で複数当たれば最も長いもの
- `reading`: カタカナ + `{N}` / `{N:style}` (N は括弧の番号。 マッチしなかった括弧は空)
  - style: `place` (位取り) / `each` (1 桁ずつ) / `each_en` / `english` (0〜99 の英語) / `pair` / `pair_en` (`[digits]` と同じ)、
    `dotted` (5.0 = ゴテンゼロ)、 `part` (`[parts]` の読み。 無ければ `spell`)、 `spell` (英字 1 字ずつ + 数字は英語)
  - 省略時は 数字だけ → `each`、 それ以外 → `part`
- `first`: pattern の頭が英字でない時、 先頭になりうる英字 (検索の絞り込み用。 省略時は pattern の頭の英字)
- 小数点を含む版 (3.5) と含まない版 (3) は **別の [[model]] に分ける** (雛形の `テン` は括弧が空でも出るため)
- 曖昧な型番 (`A100` / `G502` / `M2` だけ 等) は入れない。 他の語に当たると読みが壊れる

型番の直前の英単語 (`Intel Core i7-...` の `Intel Core`) は、 外来語表 (`core/loanwords/`) に載っている語だけ語ごとに読まれる。
`validate.py` は pattern の正規表現・雛形の `{N}` の範囲・style・カタカナを検査する。

## ファイル別: `rules/text/symbols.toml`

```toml
[entries]
"+" = "プラス"
"−" = "マイナス"
"%" = "パーセント"
"〜" = "から"             # 「3〜5 個」 のような表現
```

単一文字 → 読み の単純 mapping (`[entries]` flat 文字列形式)。
chunks/split() で個別文字 chunk として hit する。

## ファイル別: `rules/text/person_name_cues.toml` — 人名の手がかり (敬称・肩書き)

人名の専用経路 (lib の `PersonNamePass`) が、 漢字の並びを 「人名だ」 と判断する手がかりの語。
姓の表 (`role = "name_sei"`) と名の表 (`role = "name_mei"`) は、 直後に手がかりがある時だけ引かれる
(水田 = みずた を一般語の辞書に混ぜないため)。

```toml
[meta]
schema_version = "2"
role = "person_name_cues"

[cues]
honorifics      = ["さん", "ちゃん", "くん", "氏"]      # 敬称 (肩書きより強い手がかり)
titles          = ["選手", "監督", "先生", "..."]       # 肩書き・職名
not_given_names = ["新人", "初代", "勝利"]              # 名の表にあっても名として扱わない語
compound_heads  = ["会", "団", "連", "協"]              # 肩書き + この字で始まる語 = 別の複合語 (医師会 / 記者会見)
```

- このファイルが **正** で、 このファイルを読む lib は既定値を持たない。 古い lib (このファイルを知らない版) は
  読み飛ばして、 自前の同じ値で動く
- 手がかり語そのもの、 または 手がかり語 + ひらがな (「選手たち」 「さんが」) だけを認める。 「選手権」 のように
  後ろに漢字が続く語は手がかりにしない
- 敬称は 2 点、 肩書きは 1 点
- 複数のファイルに分けて置いてもよい (合算される)
- 制限 (validate が弾く): 1 語 16 字まで、 1 つの表は 1,000 語まで。 空・空白・制御文字・重複は不可。
  `compound_heads` は 1 字ずつ。 敬称と肩書きに同じ語を置かない
- 語を足す前に: 一般語と衝突しないか、 実コメントで確かめる
  (様 / 君 / 殿 は 王子様・神様・諸君 と衝突するので敬称にしていない)

## レビュー方針

「正しい読み」 vs 「自然な読み」で意見が割れた場合は、**TTS 読み上げで
実用上自然な方** を採用する。

## ファイル別: `rules/text/emoji.toml` — 絵文字の読み (lib 0.5.19+)

```toml
[meta]
schema_version = "2"
role = "emoji"

[entries]
"♪" = ""                                   # 空 = 常に読まない (装飾)
"⏰" = "めざましどけい|目覚まし|時計|アラーム"   # 名詞の読み | 別表記…
"🍣" = "!すし"                              # 先頭 ! = 前後を問わず常に読む
```

- キーは絵文字 1 つ (肌色・ZWJ・国旗・keycap を含む 1 まとまり)。 VS16 (U+FE0F) と肌色を除いた形で書けば、 付いている形も同じに引く。
  肌色つきだけ別の読みにしたい時は、 肌色まで書いたキーが先に当たる
- **名詞の読みは、 文の中で名詞として使われている時だけ読む**: 直後が格助詞 (を が は の に で と も へ や) か語が続き、
  直前が名詞 (漢字・カタカナ・英数字・絵文字)・文末の形 (ます・です・た・よ…)・行頭・空白・開き括弧のどれでもなく、
  直前・直後の語が同じ読み・別表記 (`|` の後ろ) でなく、 行末に同じ絵文字が付いていない。
  `アイス🍨楽しみー` / `ラーメン🍜が` / `🌸本日の配信🌸` のような装飾は読まない (読むと 「アイスアイス」 になるため)
- 載っていない絵文字は従来どおり表記のまま通す (TTS 側に任せる)
- 顔のように意味が文脈で変わる絵文字は、 決めきれないので書かない

### emoji.toml の文脈読み (lib 0.5.22+)

漢字の辞書と同じ形の `[[entries."X".match]]` で、 文脈によって読みを変えられる。

```toml
[entries."🙏"]
reading = ""                   # どの match にも当たらない時 (省略 = 辞書に載っていないのと同じ = 表記のまま)
[[entries."🙏".match]]
alone = true                   # 発言がこの絵文字だけの時
reading = "ありがとう"
[[entries."🙏".match]]
prev_ends_any = ["お願い"]       # 直前がどれかで終わる時
reading = ""                   # 読まない
```

条件は `prev_ends_any` (直前) / `next_starts_any` (直後) / `input_contains_any` (文中の語) / `alone = true` (発言がその絵文字だけ)。
書いた条件が**全部**揃った時に当たり、 match は上から見て最初に当たったものを使う (reading が空なら読まない)。
絵文字の連なり (`🙏🙏`) の途中は前後が絵文字なので文脈を持たず、 `alone` には当たらない。
