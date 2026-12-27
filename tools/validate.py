#!/usr/bin/env python3
"""
furigana-dict 配下の TOML ファイルを検証する。

検出する問題:
- TOML 構文エラー
- 読み (value) が ひらがな / 全角カタカナ / ー / ・ 以外を含む
- 必須セクション / フィールド欠落
- jukugo / unihan の cross-file 重複

検証対象 (main() の targets):
- core/jukugo/**/*.toml, core/works/**/*.toml, core/_inbox.toml, core/loanwords/**/*.toml,
  core/unihan/*.toml, core/kanji/**/*.toml, rules/compat.toml, rules/numbers/counters/*.toml
- rules/numbers/{days,scales,numeric_phrases}.toml と rules/text/*.toml は現状未検証
  (下の TODO(dead-routing) 参照、 schema_version check も targets 経由なので対象外)
- `discover()` は単一ファイル形式 (`<name>.toml`) と sub-dir 形式の両方に対応し、
  両方ある場合は単一ファイルを優先する (エンジン側 load_rules_dir と挙動を揃えるため)。

CI から呼び出し想定: `python3 tools/validate.py`
exit code 0 = OK, 1 = 検証エラーあり

要 Python 3.11+ (tomllib)。
"""

from __future__ import annotations

import re
import unicodedata
import sys
import getpass
import hashlib
import json
import tempfile
import tomllib
from pathlib import Path

# ひらがな + 全角カタカナ + 長音 (ー) + 中点 (・) を許可。
# 加えて intonation bracket marker (`[` `]`) も許容 (ADR-0003)。 旧 `/` (accent 句区切り) は
# deprecated で、 構文上は通すが validate_bracket_syntax が警告を出す。
#
# 訓読みはひらがな、音読みはカタカナで書くのが慣習なので、両方受け入れる。
# エンジン側 (`furigana::kana::kata_to_hira`) で出力時に正規化されるため、
# 内部表現上はどちらで書いても等価。
KANA_RE = re.compile(r'^[ぁ-ゖァ-ヿー・\[\]/]+$')

# lib alpha.10 (★A1b) で必須化された dict schema version。
# 各 dict / rule TOML の `[meta] schema_version = "2"` が必須、 違反は CI fail。
SUPPORTED_SCHEMA_VERSION = "2"


class Errors(list):
    def add_for(self, file: Path, msg: str) -> None:
        self.append(f"{file.name}: {msg}")

    def add(self, msg: str) -> None:
        self.append(msg)


class Warnings(list):
    def add_for(self, file: Path, msg: str) -> None:
        self.append(f"{file.name}: {msg}")

    def add(self, msg: str) -> None:
        self.append(msg)


def is_kana(s: str) -> bool:
    """`s` が ひらがな または 全角カタカナ (+ ー / ・ / intonation bracket [ ] + deprecated な /) のみで構成されているか"""
    return bool(s) and bool(KANA_RE.fullmatch(s))


def validate_bracket_syntax(reading: str) -> tuple[list[str], list[str]]:
    """intonation bracket notation の構文検証 (ADR-0003 準拠)。

    bracket 記法は `[` (アクセント句開始) と `]` (核位置) の 2 記号のみ使用。
    `/` は deprecated (0.2.0 で意味を持たない)。

    returns: (errors, warnings)
    - errors: 構文として不正 (CI fail)
    - warnings: 動作はするが修正推奨 (CI pass、 stderr 表示)
    """
    errors: list[str] = []
    warnings: list[str] = []

    if '/' in reading:
        warnings.append("'/' は deprecated (ADR-0003)、 削除してください")

    stripped = reading.replace('/', '')

    n_open = stripped.count('[')
    n_close = stripped.count(']')

    if n_close > 0 and n_open == 0:
        warnings.append("']' のみで '[' がない — 先頭に '[' が暗黙追加されます、 明示的に '[' を書いてください")

    segments = re.split(r'\[', stripped)
    phrase_idx = 0
    for seg in segments:
        if not seg:
            continue
        c = seg.count(']')
        if c > 1:
            errors.append(f"phrase[{phrase_idx}]: ']' が {c} 個 (最大 1)")
        phrase_idx += 1

    if n_open > 0 and n_close > 0:
        for seg in stripped.split('['):
            if not seg:
                continue
            if ']' in seg:
                pos_close = seg.index(']')
                if pos_close == 0:
                    errors.append("'[' の直後に ']' (= 空アクセント句)")

    return errors, warnings


# matcher condition keys (= lib `scoring/format.rs` の MatchCondition と同期させること)。
#
# lib 側は serde が未知 field を黙って無視し、 全条件が空の match block は
# 「無条件 always-match」 になるため、 condition key の typo (例: next_start_any)
# は **常時発火する match に化ける**。 lib では検出できないので、 ここが唯一の gate。
MATCH_CONDITION_KEYS = {
    'prev_eq', 'prev_eq_any', 'next_eq', 'next_eq_any',
    'prev_ends_any', 'next_starts', 'next_starts_any', 'next2_starts_any',
    'prev_char_type', 'next_char_type',
    'prev_month', 'next_digit',
    'input_contains_any',   # 文スコープ (入力文全体の部分一致、 lib 0.4.0〜)
    'word_boundary',        # input_contains_any の語を長い語の一部では当てない (単独では条件にならない)
}
MATCH_BLOCK_KEYS = MATCH_CONDITION_KEYS | {'reading'}
ALT_BLOCK_KEYS = MATCH_CONDITION_KEYS | {'reading', 'sense', 'weight'}
# detailed entry table 直下に置ける field。 これ以外の bare key が居る場合、
# 「[entries."X"] section の後に root 向け entry を書いてしまい X の迷子 field に
# なっている」 TOML 構造ミス (lib serde は黙って捨てる = entry が辞書に存在しない)
DETAILED_ENTRY_KEYS = {'reading', 'match', 'alt'}


def check_block_keys(path: Path, errors: Errors, label: str, block: dict, allowed: set) -> None:
    """match / alt block の field 名を whitelist 検査する。

    未知 key は lib serde が黙って無視するため、 typo は error として落とす。"""
    unknown = sorted(set(block.keys()) - allowed)
    if unknown:
        errors.add_for(
            path,
            f"{label}: 未知の field {unknown} (matcher vocabulary に無い key は lib が"
            f"黙って無視し、 条件が空の match は常時発火に化けます。 typo を確認)",
        )
    check_run_scoped_values(path, errors, label, block)
    check_condition_values(path, errors, label, block)
    if allowed is MATCH_BLOCK_KEYS and not (set(block) & MATCH_CONDITION_KEYS - {'word_boundary'}):
        errors.add_for(path, f"{label}: 条件が無い match は常に発火します (条件を 1 つ以上書く)")


_STR_KEYS = ('prev_eq', 'next_eq', 'next_starts')
_LIST_KEYS = ('prev_eq_any', 'next_eq_any', 'prev_ends_any', 'next_starts_any',
              'next2_starts_any', 'input_contains_any')
_BOOL_KEYS = ('prev_month', 'next_digit', 'word_boundary')
_CHAR_TYPES = ('漢字', 'ひらがな', 'カタカナ', '英数', '記号')   # lib の CharType


def check_condition_values(path: Path, errors: Errors, label: str, block: dict) -> None:
    """条件値の型。 型の合わない entry は lib が黙って捨てる。"""
    for key, v in block.items():
        if key in _STR_KEYS:
            ok = isinstance(v, str) and v != ''
        elif key in _LIST_KEYS:
            ok = isinstance(v, list) and bool(v) and all(isinstance(x, str) and x != '' for x in v)
        elif key in _BOOL_KEYS:
            ok = isinstance(v, bool)
        elif key in ('prev_char_type', 'next_char_type'):
            ok = v in _CHAR_TYPES
        else:
            continue
        if not ok:
            errors.add_for(path, f"{label}: {key} = {v!r} は型か値が不正")


# prev / next の pseudo-token は **同じ文字種の連続** (lib の prev_logical_token /
# next_logical_token)。 漢字とかなをまたぐ文字列を条件に書くと
# **永久に一致しない** (「頭下げた」 の next は 「下」 、
# 「話し合い中」 の prev は 「い」)。 2026-09-19 に 24 件見つかった。
# eq 系も pseudo-token (= run) との比較なので同じ制約を受ける
RUN_SCOPED_KEYS = (
    'prev_ends_any', 'next_starts', 'next_starts_any', 'next2_starts_any',
    'prev_eq', 'prev_eq_any', 'next_eq', 'next_eq_any',
)
_NEUTRAL_CHARS = 'ー々・'


def _char_class(c: str) -> str | None:
    if c in _NEUTRAL_CHARS:
        return None
    if '一' <= c <= '鿿':
        return 'kanji'
    if 'ぁ' <= c <= 'ゖ':
        return 'hiragana'
    if 'ァ' <= c <= 'ヶ':
        return 'katakana'
    if c.isascii() and c.isalnum():
        return 'alnum'
    return 'symbol'


def check_run_scoped_values(path: Path, errors: Errors, label: str, block: dict) -> None:
    """prev / next 系の条件値が文字種をまたいでいないか検査する。"""
    for key in RUN_SCOPED_KEYS:
        value = block.get(key)
        if not value:
            continue
        for s in ([value] if isinstance(value, str) else value):
            if not isinstance(s, str):
                continue
            classes = {c for c in (_char_class(ch) for ch in s) if c}
            if len(classes) > 1:
                errors.add_for(
                    path,
                    f"{label}: {key} = {s!r} は文字種をまたいでいるので **永久に一致しません** "
                    f"(prev / next は同じ文字種の連続。 「下げ」 → 「下」 のように "
                    f"先頭の同種部分だけを書くか、 entry として登録する)",
                )


def validate_alt_blocks(path: Path, errors: Errors, label: str, alts, warnings: Warnings | None = None) -> None:
    """`[[entries."X".alt]]` / `[[kanji.alt]]` (ADR-0004) の検証。

    reading (必須、 kana) + sense (optional string) + weight (optional 0–100 int)
    + matcher conditions。"""
    if not alts:
        return
    if not isinstance(alts, list):
        errors.add_for(path, f"{label}: alt field は array of table (現在 {type(alts).__name__})")
        return
    for i, a in enumerate(alts):
        if not isinstance(a, dict):
            errors.add_for(path, f"{label}: alt[{i}] が table ではない")
            continue
        a_reading = a.get('reading')
        if not isinstance(a_reading, str):
            errors.add_for(path, f"{label}: alt[{i}] に reading field 不在 (= 必須、 string)")
            continue
        check_reading(path, errors, f"{label} alt[{i}]", a_reading, warnings)
        weight = a.get('weight')
        if weight is not None and (not isinstance(weight, int) or isinstance(weight, bool) or not 0 <= weight <= 100):
            errors.add_for(path, f"{label}: alt[{i}] weight は 0–100 の整数 (現在 {weight!r})")
        check_block_keys(path, errors, f"{label} alt[{i}]", a, ALT_BLOCK_KEYS)


def check_reading(path: Path, errors: Errors, label: str, reading: str, warnings: Warnings | None = None) -> None:
    """reading の kana check + bracket 構文 check を統合的に呼ぶヘルパ。

    label は error message の prefix (例: `"'X'"` / `"single_override 'X'"`)。"""
    if not is_kana(reading):
        errors.add_for(path, f"{label} → '{reading}' (ひらがな または 全角カタカナで書いてください)")
        return
    bracket_errors, bracket_warnings = validate_bracket_syntax(reading)
    for be in bracket_errors:
        errors.add_for(path, f"{label} bracket 構文: {be}")
    if warnings is not None:
        for bw in bracket_warnings:
            warnings.add_for(path, f"{label} bracket: {bw}")


def check_root_stray_entries(path: Path, errors: Errors, data: dict) -> None:
    """root 直下 (= どの table にも属さない位置) に書かれた entry を弾く。

    `[entries]` の **前** (ファイル冒頭など) に `"X" = "ヨミ"` を置くと TOML としては
    valid だが lib からは一切見えず、 黙って無視される。 dict file の root value は
    常に table / array (meta / entries / genre / counter / kanji / ...) なので、
    scalar 値の root key は配置ミスと断定できる。
    """
    stray = [k for k, v in data.items() if not isinstance(v, (dict, list))]
    if stray:
        errors.add_for(
            path,
            f"root 直下の迷子 entry {stray[:8]} (= [entries] table の外。 lib から見えない)",
        )


_TOML_CACHE: dict[Path, dict] = {}


def _disk_cache_file(path: Path) -> Path | None:
    """ディスク cache の置き場所 (パス + 更新時刻 + サイズが同じなら同じ内容とみなす)。 取れなければ None"""
    try:
        st = path.stat()
        key = hashlib.sha256(f"{path.resolve()}|{st.st_mtime_ns}|{st.st_size}".encode('utf-8')).hexdigest()
        return Path(tempfile.gettempdir()) / f"furigana-dict-validate-{getpass.getuser()}" / f"{key}.json"
    except Exception:
        return None


def read_toml(path: Path) -> dict:
    """TOML を読む。 同じファイルを検査ごとに読み直さないよう結果を使い回す
    (tomllib は純 Python で遅く、 以前は 1 ファイルを 4 回前後パースして全体で約 7 秒かかっていた)。
    手元では変わっていないファイルのパース結果をディスクにも残し (一時ディレクトリ、 JSON)、 次の実行で飛ばす。
    検査は読み取りだけで dict を書き換えない。 失敗 (例外) は cache しない。"""
    key = path.resolve()
    doc = _TOML_CACHE.get(key)
    if doc is not None:
        return doc
    cache_file = _disk_cache_file(path)
    if cache_file is not None and cache_file.exists():
        try:
            doc = json.loads(cache_file.read_text(encoding='utf-8'))
        except Exception:
            doc = None
    if doc is None:
        with open(path, 'rb') as f:
            doc = tomllib.load(f)
        # 大きいファイルだけ残す (小さいものはパースの方が速い)。 JSON にできない型 (日時など) があれば残さない
        if cache_file is not None and path.stat().st_size > 200_000:
            try:
                cache_file.parent.mkdir(parents=True, exist_ok=True)
                tmp = cache_file.with_suffix('.tmp')
                tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding='utf-8')
                tmp.replace(cache_file)
            except Exception:
                pass
    _TOML_CACHE[key] = doc
    return doc


def load_toml(path: Path, errors: Errors):
    try:
        data = read_toml(path)
        check_root_stray_entries(path, errors, data)
        return data
    except tomllib.TOMLDecodeError as e:
        errors.add_for(path, f"TOML パース失敗: {e}")
        return None
    except OSError as e:
        errors.add_for(path, f"読み込み失敗: {e}")
        return None


# ─── core/jukugo.toml, core/unihan.toml ────────────────────────────────────
def validate_lookup(path: Path, errors: Errors, warnings: Warnings | None = None) -> dict:
    """[entries] section: surface → reading の検証。

    新 format (★A2、 alpha.11) で entry 値は以下 3 形式が併存:

    1. **Simple** (= 旧 format) — string 値: `"X" = "ヨミ"`
    2. **inline Detailed** — inline table: `"X" = { reading = "ヨミ", match = [...] }`
    3. **expanded Detailed** — sub-table: `[entries."X"]` + `reading = "..."` + `[[entries."X".match]]`

    本関数は default reading だけ flat な dict として返し (= cross-file
    duplicate check 用)、 reading は検証する。 match block 内の reading は
    `validate_match_blocks` で別途検証 (= 後から呼ぶ)。
    """
    data = load_toml(path, errors)
    if data is None:
        return {}
    entries = data.get('entries')
    if not isinstance(entries, dict):
        errors.add_for(path, "[entries] section が無い、または table ではない")
        return {}
    flat: dict[str, str] = {}
    for surface, value in entries.items():
        # Simple form: string value
        if isinstance(value, str):
            reading = value
            check_reading(path, errors, f"'{surface}'", reading, warnings)
            flat[surface] = reading
            continue
        # Detailed form: dict value with required `reading` field
        if isinstance(value, dict):
            reading = value.get('reading')
            if not isinstance(reading, str):
                errors.add_for(
                    path,
                    f"'{surface}': detailed entry に reading field 不在 (= 必須、 string)",
                )
                continue
            check_reading(path, errors, f"'{surface}'", reading, warnings)
            # match block 配列 (optional) を検証
            matches = value.get('match', [])
            if matches and not isinstance(matches, list):
                errors.add_for(
                    path,
                    f"'{surface}': match field は array of table (現在 {type(matches).__name__})",
                )
                matches = []
            for i, m in enumerate(matches):
                if not isinstance(m, dict):
                    errors.add_for(
                        path,
                        f"'{surface}': match[{i}] が table ではない",
                    )
                    continue
                m_reading = m.get('reading')
                if not isinstance(m_reading, str):
                    errors.add_for(
                        path,
                        f"'{surface}': match[{i}] に reading field 不在 (= 必須、 string)",
                    )
                    continue
                check_reading(path, errors, f"'{surface}' match[{i}]", m_reading, warnings)
                check_block_keys(path, errors, f"'{surface}' match[{i}]", m, MATCH_BLOCK_KEYS)
            validate_alt_blocks(path, errors, f"'{surface}'", value.get('alt'), warnings)
            stray = sorted(set(value.keys()) - DETAILED_ENTRY_KEYS)
            if stray:
                errors.add_for(
                    path,
                    f"'{surface}': detailed entry 直下に迷子 field {stray[:8]}"
                    f"{' ...' if len(stray) > 8 else ''} (計 {len(stray)} 件)。 "
                    f"[entries.\"{surface}\"] section の後に root 向け bare entry を"
                    f"書いていませんか (lib は黙って捨てます)",
                )
            flat[surface] = reading
            continue
        # その他 (= bool / array / etc) は型不一致として error
        errors.add_for(path, f"'{surface}': value が string でも detailed entry でもない (型: {type(value).__name__})")
    return flat


# ─── core/single_overrides.toml ───────────────────────────────────────────
# 単漢字 surface (≥1 文字) の default reading override 専用ファイル。
def validate_single_overrides(path: Path, errors: Errors) -> dict:
    """[entries] section: 単漢字 surface (1 字) → カタカナ読み"""
    data = load_toml(path, errors)
    if data is None:
        return {}
    entries = data.get('entries')
    if not isinstance(entries, dict):
        errors.add_for(path, "[entries] section が無い、または table ではない")
        return {}
    for surface, reading in entries.items():
        if not isinstance(reading, str):
            errors.add_for(path, f"single_overrides '{surface}': value が string ではない")
            continue
        if len(surface) == 0 or len(list(surface)) != 1:
            # NOTE: chars().count() を len() で代用 (Python str は文字数 = len)
            char_count = sum(1 for _ in surface)
            if char_count != 1:
                errors.add_for(path, f"single_overrides '{surface}': surface は **必ず 1 字** (現在 {char_count} 字)、 ≥2 字 surface は jukugo に置く")
                continue
        if not is_kana(reading):
            errors.add_for(path, f"single_overrides '{surface}' → '{reading}' (ひらがな または 全角カタカナで書いてください)")
    return entries


# ─── core/loanwords/*.toml ────────────────────────────────────────────────
# ASCII / 全角英字 の surface 専用 (IT 用語等)。 reading はカタカナ。
# 数字始まり (5G / 5ch) も可だが、 英字を 1 文字以上含むこと (数字だけは数値側の責務)。
LOANWORD_SURFACE_RE = re.compile(r'^(?=.*[A-Za-zＡ-Ｚａ-ｚ])[A-Za-z0-9Ａ-Ｚａ-ｚ０-９][A-Za-z0-9Ａ-Ｚａ-ｚ０-９+#._\-＋＃．＿－]*$')
# [digits] table: 英字語 → くっついた数字の読み方 (lib scoring/digit_reading.rs と同じ集合)
DIGIT_STYLES = {'place', 'each', 'each_en', 'english', 'english10', 'pair', 'pair_en'}


def validate_loanwords(path: Path, errors: Errors) -> dict:
    """[entries] section: 英字 surface (≥1 文字) → カタカナ読み"""
    data = load_toml(path, errors)
    if data is None:
        return {}
    entries = data.get('entries')
    sentence_words = data.get('sentence_words')
    if entries is None and isinstance(sentence_words, dict):
        entries = {}
    if not isinstance(entries, dict):
        errors.add_for(path, "[entries] section が無い、または table ではない")
        return {}
    # [sentence_words]: 英文の中でだけ使う語 (a / is / to / don't 等)。 単独では引かれない
    if sentence_words is not None:
        if not isinstance(sentence_words, dict):
            errors.add_for(path, "[sentence_words] が table ではない")
        else:
            for word, reading in sentence_words.items():
                if not re.fullmatch(r"[a-z]+(?:'[a-z]+)?", word):
                    errors.add_for(path, f"[sentence_words] '{word}': 小文字の英字 (と ' 1 つ) のみ可")
                elif not isinstance(reading, str) or not is_kana(reading):
                    errors.add_for(path, f"[sentence_words] '{word}' → '{reading}' (全角カタカナで書いてください)")
    for surface, reading in entries.items():
        if not isinstance(reading, str):
            errors.add_for(path, f"loanword '{surface}': value が string ではない")
            continue
        # 空白は語の間に 1 つずつだけ可 (thank you のような定型句。 lib は空白込みで完全一致する)
        if surface != surface.strip() or '  ' in surface:
            errors.add_for(path, f"loanword '{surface}': 先頭・末尾の空白 / 連続空白は不可")
            continue
        if not LOANWORD_SURFACE_RE.fullmatch(surface.replace(' ', '')):
            errors.add_for(path, f"loanword '{surface}': surface は ASCII / 全角英字始まりの英数+記号 (+#._-) のみ可")
            continue
        if not is_kana(reading):
            errors.add_for(path, f"loanword '{surface}' → '{reading}' (ひらがな または 全角カタカナで書いてください)")
    digits = data.get('digits', {})
    if not isinstance(digits, dict):
        errors.add_for(path, "[digits] が table ではない")
        return entries
    # 読みは別 file (it.toml / english.toml 等) にあってよいので loanwords 全体で引く。
    folded = {k.casefold() for k in entries}
    for other in path.parent.rglob('*.toml'):
        try:
            folded |= {k.casefold() for k in (read_toml(other).get('entries') or {})}
        except Exception:
            pass
    for word, spec in digits.items():
        # "english" か { style = "place", reading = "ナンバー" } (読みの上書き)
        override = None
        if isinstance(spec, dict):
            style, override = spec.get('style'), spec.get('reading')
            if override is not None and not (isinstance(override, str) and is_kana(override)):
                errors.add_for(path, f"[digits] '{word}': reading は全角カタカナ (またはひらがな) の文字列")
        else:
            style = spec
        if style not in DIGIT_STYLES:
            errors.add_for(path, f"[digits] '{word}': 読み方 '{style}' は未知 ({' / '.join(sorted(DIGIT_STYLES))})")
        if not re.fullmatch(r'[A-Za-zＡ-Ｚａ-ｚ]+', word):
            errors.add_for(path, f"[digits] '{word}': 英字だけの語のみ可")
        elif override is None and word.casefold() not in folded:
            errors.add_for(path, f"[digits] '{word}': [entries] に読みが無い")
    return entries


# ─── core/accent/*.toml ─────────────────────────────────────────────────
# アクセント専用の表 (role = "accent"、 tools/gen_accent_lexicon.py が生成)。 表記 → bracket 付き読み
# (または読みごとの配列)。 lib は表記 + 読みが一致する token にだけ accent を付ける (読みには影響しない)
RULE_RE = re.compile(r'^(\*|([^%/@]+%)?(?:[FC][1-5]|P1|P2|P6|P14)(@-?[0-9]+)?)(/([^%/@]+%)?(?:[FC][1-5]|P1|P2|P6|P14)(@-?[0-9]+)?)*$')


def validate_accent_chain(path: Path, errors: Errors) -> None:
    """role = "accent_chain": [defaults] 品詞 → 結合型 / [functional] 付属語 → 核/拍数|結合型 / [exceptions] 内容語 → 結合型"""
    data = load_toml(path, errors)
    if data is None:
        return
    for section in ('defaults', 'functional', 'exceptions', 'words'):
        table = data.get(section)
        if table is None:
            continue
        if not isinstance(table, dict):
            errors.add_for(path, f"[{section}] が table ではない")
            continue
        for key, value in table.items():
            if not isinstance(value, str):
                errors.add_for(path, f"accent_chain [{section}] '{key}': 値が string ではない")
                continue
            if section == 'words':
                if not re.match(r'^\d+/\d+$', value):
                    errors.add_for(path, f"accent_chain [words] '{key}' → '{value}' (核/拍数 の形)")
                continue
            rule = value.split('|', 1)[1] if section == 'functional' and '|' in value else value
            if section == 'functional' and not re.match(r'^\d+/\d+\|', value):
                errors.add_for(path, f"accent_chain [functional] '{key}' → '{value}' (核/拍数|結合型 の形)")
            if not RULE_RE.match(rule):
                errors.add_for(path, f"accent_chain [{section}] '{key}' → '{rule}' (結合型の書式が不正)")


def validate_accent(path: Path, errors: Errors) -> None:
    data = load_toml(path, errors)
    if data is None:
        return
    if (data.get('meta') or {}).get('role') == 'accent_chain':
        validate_accent_chain(path, errors)
        return
    if (data.get('meta') or {}).get('role') != 'accent':
        errors.add_for(path, "[meta] role = \"accent\" が必要")
    entries = data.get('entries')
    if not isinstance(entries, dict):
        errors.add_for(path, "[entries] section が無い、または table ではない")
        return
    for surface, value in entries.items():
        values = value if isinstance(value, list) else [value]
        for v in values:
            if not isinstance(v, str) or '[' not in v:
                errors.add_for(path, f"accent '{surface}': 値は '[' を含む bracket 付き読み (または その配列)")
                continue
            if not is_kana(v.replace('[', '').replace(']', '')):
                errors.add_for(path, f"accent '{surface}' → '{v}' (bracket を除いた読みは かな のみ)")


# ─── rules/compat.toml ─────────────────────────────────────────────────────
def validate_compat(path: Path, errors: Errors) -> None:
    """[map] section: variant → canonical (どちらも漢字 1〜数文字想定)"""
    data = load_toml(path, errors)
    if data is None:
        return
    mapping = data.get('map')
    if not isinstance(mapping, dict):
        errors.add_for(path, "[map] section が無い")
        return
    for variant, canonical in mapping.items():
        if not isinstance(canonical, str) or not canonical:
            errors.add_for(path, f"'{variant}': canonical が空 or 非 string")
            continue
        # variant も canonical も基本 1 文字 (multi-codepoint 文字含む)。
        # 異常に長い値は警告対象。
        if len(canonical) > 4:
            errors.add_for(path, f"'{variant}' → '{canonical}' (canonical が長すぎる印象)")


# ─── rules/numeric_phrases.toml, rules/symbols.toml, rules/latin.toml ──────
def validate_simple_entries(path: Path, errors: Errors) -> None:
    """[entries] section: key → カタカナ値"""
    data = load_toml(path, errors)
    if data is None:
        return
    entries = data.get('entries')
    if not isinstance(entries, dict):
        errors.add_for(path, "[entries] section が無い")
        return
    for key, value in entries.items():
        if not isinstance(value, str):
            errors.add_for(path, f"'{key}': value が string ではない")
            continue
        if not is_kana(value):
            errors.add_for(path, f"'{key}' → '{value}' (ひらがな または 全角カタカナで書いてください)")


# ─── rules/units.toml ──────────────────────────────────────────────────────
def validate_units(path: Path, errors: Errors) -> None:
    """[entries] symbol → { kana, ci? }"""
    data = load_toml(path, errors)
    if data is None:
        return
    entries = data.get('entries')
    if not isinstance(entries, dict):
        errors.add_for(path, "[entries] section が無い")
        return
    for symbol, info in entries.items():
        if not isinstance(info, dict):
            errors.add_for(path, f"'{symbol}': inline table ({{ kana = ... }}) ではない")
            continue
        kana = info.get('kana')
        if not isinstance(kana, str) or not is_kana(kana):
            errors.add_for(
                path, f"'{symbol}'.kana = '{kana}' (ひらがな または 全角カタカナで書いてください)"
            )


# ─── rules/text/context_cues.toml ──────────────────────────────────────────
CUE_KEYS = {'date_after', 'date_before', 'date_topic', 'fraction_after', 'fraction_before', 'fraction_topic'}


def validate_context_cues(path: Path, errors: Errors) -> None:
    """[slash_pair] の手がかり語: 6 つの key (date_* / fraction_*) の文字列配列。空の語・重複・日付と分数の両方への登録は不可"""
    data = load_toml(path, errors)
    if data is None:
        return
    ph = data.get('placeholder')
    if ph is not None:
        words = ph.get('honorifics') if isinstance(ph, dict) else None
        if not isinstance(words, list) or not all(isinstance(w, str) and w.strip() for w in words):
            errors.add_for(path, "[placeholder].honorifics は空でない文字列の配列にしてください")
        elif len(set(words)) != len(words):
            errors.add_for(path, "[placeholder].honorifics に重複がある")
    sp = data.get('slash_pair')
    if not isinstance(sp, dict):
        errors.add_for(path, "[slash_pair] が無い、または table ではない")
        return
    seen: dict = {}
    for key, words in sp.items():
        if key not in CUE_KEYS:
            errors.add_for(path, f"[slash_pair] 未知の key '{key}' (使えるのは {sorted(CUE_KEYS)})")
            continue
        if not isinstance(words, list) or not all(isinstance(w, str) for w in words):
            errors.add_for(path, f"[slash_pair].{key} は文字列の配列にしてください")
            continue
        for w in words:
            if not w.strip():
                errors.add_for(path, f"[slash_pair].{key} に空の語がある")
            elif w in [x for x, k in seen.items() if k == key]:
                errors.add_for(path, f"[slash_pair].{key} '{w}' が重複している")
            seen.setdefault(w, key)
    # 同じ語を日付側と分数側に同時に置かない (どちらが勝つか分からなくなる)
    kind = lambda k: k.split('_')[0]
    by_word: dict = {}
    for key, words in sp.items():
        if key in CUE_KEYS and isinstance(words, list):
            for w in words:
                by_word.setdefault((w, key.split('_', 1)[1]), set()).add(kind(key))
    for (w, pos), kinds in by_word.items():
        if len(kinds) > 1:
            errors.add_for(path, f"'{w}' を日付側と分数側の両方 ({pos}) に登録している")


# ─── rules/text/person_name_cues.toml ──────────────────────────────────────
PERSON_CUE_LISTS = {'honorifics', 'titles', 'not_given_names', 'compound_heads'}
PERSON_CUE_MAX_WORDS = 1000   # lib の読み込み上限と同じ
PERSON_CUE_MAX_CHARS = 16


def validate_person_name_cues(path: Path, errors: Errors) -> None:
    """[cues] の 4 つの表 (honorifics / titles / not_given_names / compound_heads): 文字列配列。
    空・空白や制御文字を含む語・重複・長すぎる語 (16 字)・多すぎる件数 (1,000) は不可。
    compound_heads は 1 字ずつ。 敬称と肩書きに同じ語を置かない"""
    data = load_toml(path, errors)
    if data is None:
        return
    cues = data.get('cues')
    if not isinstance(cues, dict):
        errors.add_for(path, "[cues] が無い、または table ではない")
        return
    for key, words in cues.items():
        if key not in PERSON_CUE_LISTS:
            errors.add_for(path, f"[cues] 未知の key '{key}' (使えるのは {sorted(PERSON_CUE_LISTS)})")
            continue
        if not isinstance(words, list) or not all(isinstance(w, str) for w in words):
            errors.add_for(path, f"[cues].{key} は文字列の配列にしてください")
            continue
        if len(words) > PERSON_CUE_MAX_WORDS:
            errors.add_for(path, f"[cues].{key} が {len(words)} 語 (上限 {PERSON_CUE_MAX_WORDS})")
        seen = set()
        for w in words:
            if not w.strip():
                errors.add_for(path, f"[cues].{key} に空の語がある")
            elif any(c.isspace() or unicodedata.category(c).startswith('C') for c in w):
                errors.add_for(path, f"[cues].{key} {w!r} に空白・制御文字がある")
            elif len(w) > PERSON_CUE_MAX_CHARS:
                errors.add_for(path, f"[cues].{key} '{w}' が {len(w)} 字 (上限 {PERSON_CUE_MAX_CHARS})")
            elif key == 'compound_heads' and len(w) != 1:
                errors.add_for(path, f"[cues].compound_heads '{w}' は 1 字にしてください")
            if w in seen:
                errors.add_for(path, f"[cues].{key} '{w}' が重複している")
            seen.add(w)
    both = set(cues.get('honorifics') or []) & set(cues.get('titles') or [])
    for w in sorted(both):
        errors.add_for(path, f"'{w}' を敬称と肩書きの両方に登録している")


# ─── rules/text/models.toml ────────────────────────────────────────────────
MODEL_STYLES = {'place', 'each', 'each_en', 'english', 'pair', 'pair_en', 'dotted', 'part', 'spell'}
MODEL_PLACEHOLDER_RE = re.compile(r'\{([^{}]*)\}')


def validate_models(path: Path, errors: Errors) -> None:
    """[parts] 接尾辞 → 読み / [[model]] pattern + reading (+ first)"""
    data = load_toml(path, errors)
    if data is None:
        return
    parts = data.get('parts', {})
    if not isinstance(parts, dict):
        errors.add_for(path, "[parts] が table ではない")
        parts = {}
    for key, reading in parts.items():
        if not isinstance(reading, str) or not is_kana(reading):
            errors.add_for(path, f"[parts] '{key}' = '{reading}' (全角カタカナで書いてください)")
    models = data.get('model')
    if not isinstance(models, list) or not models:
        errors.add_for(path, "[[model]] array が無い")
        return
    for i, m in enumerate(models):
        label = f"model[{i}]"
        if not isinstance(m, dict):
            errors.add_for(path, f"{label} が table ではない")
            continue
        pattern = m.get('pattern')
        reading = m.get('reading')
        if not isinstance(pattern, str) or not isinstance(reading, str):
            errors.add_for(path, f"{label}: pattern / reading は文字列")
            continue
        label = f"model '{pattern}'"
        try:
            groups = re.compile(pattern, re.IGNORECASE).groups
        except re.error as e:
            errors.add_for(path, f"{label}: 正規表現が不正 ({e})")
            continue
        first = m.get('first')
        if first is None:
            if not pattern[:1].isascii() or not pattern[:1].isalpha():
                errors.add_for(path, f"{label}: 先頭が英字ではないので first = \"...\" が必要")
        elif not isinstance(first, str) or not any(c.isascii() and c.isalpha() for c in first):
            errors.add_for(path, f"{label}: first に英字が無い")
        literal = MODEL_PLACEHOLDER_RE.sub('', reading)
        if '{' in literal or '}' in literal:
            errors.add_for(path, f"{label}: reading の {{ }} が対になっていない")
        if literal and not is_kana(literal):
            errors.add_for(path, f"{label}: reading の固定部分 '{literal}' が全角カタカナではない")
        for ph in MODEL_PLACEHOLDER_RE.findall(reading):
            num, _, style = ph.partition(':')
            if not num.isdigit() or not (1 <= int(num) <= groups):
                errors.add_for(path, f"{label}: {{{ph}}} は括弧の数 ({groups}) の範囲外")
            if style and style not in MODEL_STYLES:
                errors.add_for(path, f"{label}: 未知の style '{style}'")


# ─── rules/scales.toml ─────────────────────────────────────────────────────
# ─── rules/text/postprocess.toml ───────────────────────────────────────────
POSTPROCESS_MAX_RULES = 10_000          # lib の読み込み上限 (rules/postprocess.rs の MAX_RULES) と同じ
POSTPROCESS_MAX_REPLACEMENT_BYTES = 1024  # 同 MAX_REPLACEMENT_BYTES
POSTPROCESS_MAX_PATTERN_CHARS = 1000


def validate_postprocess(path: Path, errors: Errors, warnings: Warnings | None = None) -> None:
    """[[rule]] の後処理 regex: pattern / replacement は文字列、 modes は文字列の配列 (省略可)。
    lib が読み込みを拒否する上限 (規則 10,000 件・replacement 1,024 bytes) をここでも弾く。
    **空の文字列にマッチする pattern** は、 全ての位置に replacement を差し込むので出力が膨らむ
    (80 字の入力が 100 MB になった実例がある)。 意図したものでなければ書き直す"""
    data = load_toml(path, errors)
    if data is None:
        return
    rules = data.get('rule', [])
    if not isinstance(rules, list) or not all(isinstance(r, dict) for r in rules):
        errors.add_for(path, "[[rule]] は table の配列にしてください")
        return
    if len(rules) > POSTPROCESS_MAX_RULES:
        errors.add_for(path, f"規則が {len(rules)} 件 (上限 {POSTPROCESS_MAX_RULES})")
    for i, r in enumerate(rules, 1):
        label = f"[[rule]] #{i}"
        pat = r.get('pattern')
        rep = r.get('replacement')
        modes = r.get('modes', [])
        if not isinstance(pat, str) or not pat:
            errors.add_for(path, f"{label}: pattern は空でない文字列にしてください")
            continue
        if not isinstance(rep, str):
            errors.add_for(path, f"{label}: replacement は文字列にしてください")
            continue
        if len(pat) > POSTPROCESS_MAX_PATTERN_CHARS:
            errors.add_for(path, f"{label}: pattern が {len(pat)} 字 (上限 {POSTPROCESS_MAX_PATTERN_CHARS})")
        if len(rep.encode('utf-8')) > POSTPROCESS_MAX_REPLACEMENT_BYTES:
            errors.add_for(
                path,
                f"{label}: replacement が {len(rep.encode('utf-8'))} bytes (上限 {POSTPROCESS_MAX_REPLACEMENT_BYTES})",
            )
        if not isinstance(modes, list) or not all(isinstance(m, str) and m for m in modes):
            errors.add_for(path, f"{label}: modes は空でない文字列の配列にしてください")
        # 空の文字列にマッチする pattern (Python の re で近似。 Rust の regex と書き方が違って
        # 読めないものは検査できないので警告に留める)
        try:
            if re.compile(pat).search(""):
                errors.add_for(
                    path,
                    f"{label}: pattern {pat!r} は空の文字列にマッチする。 全ての位置に replacement が入り出力が膨らむので、 書き直してください",
                )
        except re.error:
            if warnings is not None:
                warnings.add_for(path, f"{label}: pattern {pat!r} は Python の re で読めず、 空マッチの検査を省略した")


def validate_scales(path: Path, errors: Errors) -> None:
    """[[entry]] kanji + kana"""
    data = load_toml(path, errors)
    if data is None:
        return
    entries = data.get('entry')
    if not isinstance(entries, list):
        errors.add_for(path, "[[entry]] array が無い")
        return
    for i, e in enumerate(entries):
        if not isinstance(e, dict):
            errors.add_for(path, f"entry[{i}] が table ではない")
            continue
        kanji = e.get('kanji')
        kana = e.get('kana')
        if not isinstance(kanji, str) or not kanji:
            errors.add_for(path, f"entry[{i}]: kanji 欠落")
        if not isinstance(kana, str) or not is_kana(kana):
            errors.add_for(
                path, f"entry[{i}]: '{kanji}' → kana = '{kana}' (ひらがな または 全角カタカナで書いてください)"
            )


# ─── rules/days.toml ───────────────────────────────────────────────────────
def validate_days(path: Path, errors: Errors) -> None:
    """key (1〜31 の str) → カタカナ"""
    data = load_toml(path, errors)
    if data is None:
        return
    for key, value in data.items():
        if not key.isdigit():
            errors.add_for(path, f"key '{key}' は数値文字列であるべき (例: \"1\")")
            continue
        n = int(key)
        if not (1 <= n <= 31):
            errors.add_for(path, f"key '{key}' は 1〜31 の範囲外")
        if not isinstance(value, str) or not is_kana(value):
            errors.add_for(path, f"'{key}' → '{value}' (ひらがな または 全角カタカナで書いてください)")


# ─── rules/counters.toml ───────────────────────────────────────────────────
def validate_counters(path: Path, errors: Errors) -> None:
    """[simple] と [counter."X"] を軽く検証"""
    data = load_toml(path, errors)
    if data is None:
        return

    simple = data.get('simple', {})
    if not isinstance(simple, dict):
        errors.add_for(path, "[simple] が table ではない")
    else:
        for c, suffix in simple.items():
            if not isinstance(suffix, str) or not is_kana(suffix):
                errors.add_for(
                    path, f"simple.'{c}' = '{suffix}' (ひらがな または 全角カタカナで書いてください)"
                )

    counters = data.get('counter', {})
    if not isinstance(counters, dict):
        errors.add_for(path, "[counter] table が無い")
        return

    for c, rule in counters.items():
        if not isinstance(rule, dict):
            errors.add_for(path, f"counter.'{c}' が table ではない")
            continue
        d = rule.get('default')
        if d is not None and (not isinstance(d, str) or not is_kana(d)):
            errors.add_for(
                path, f"counter.'{c}'.default = '{d}' (ひらがな または 全角カタカナで書いてください)"
            )
        # rules / replacements / specials の suffix も軽く確認
        for r in rule.get('rules', []):
            if isinstance(r, dict):
                s = r.get('suffix')
                if s is not None and (not isinstance(s, str) or not is_kana(s)):
                    errors.add_for(
                        path, f"counter.'{c}'.rules: suffix = '{s}' (ひらがな または 全角カタカナ)"
                    )
        for r in rule.get('replacements', []):
            if isinstance(r, dict):
                t = r.get('to')
                if t is not None and (not isinstance(t, str) or not is_kana(t)):
                    errors.add_for(
                        path, f"counter.'{c}'.replacements: to = '{t}' (ひらがな または 全角カタカナ)"
                    )
        specials = rule.get('specials', {})
        if isinstance(specials, dict):
            for k, v in specials.items():
                if not isinstance(v, str) or not is_kana(v):
                    errors.add_for(
                        path, f"counter.'{c}'.specials.'{k}' = '{v}' (ひらがな または 全角カタカナ)"
                    )

        # not_before (lib 0.4.8+): 直後がこの文字列で始まる時は counter 候補を出さない。 空文字は全部に当たるので禁止
        nb = rule.get('not_before')
        if nb is not None and (
            not isinstance(nb, list) or not all(isinstance(x, str) and x for x in nb)
        ):
            errors.add_for(path, f"counter.'{c}'.not_before = {nb!r} (空でない文字列の配列で書いてください)")

        st = rule.get('scale_trailing')
        if st is not None and not isinstance(st, bool):
            errors.add_for(path, f"counter.'{c}'.scale_trailing = {st!r} (true / false で書いてください)")

        # 連濁/促音化 (euphonic) ルールを持つ助数詞は kanji_numeral の明示を必須化する。
        # 理由: lib の try_counter_kanji は bare 漢数字 + 助数詞 (「六本」) を
        # `kanji_numeral = true` の助数詞でしか採用しない。euphonic rule があるのに
        # フラグ未指定だと、アラビア数字 (「6本→ロッポン」) は正しく動くのに漢数字
        # (「六本→ロクホン」) だけ silent に default 連結へ落ちる。両経路の乖離は
        # テストでも実用でも気づきにくいため、author に true/false の判断を強制する。
        # OFF が正しい助数詞 (「分」= 十分/五分/三分の一 の衝突) は明示的に false を書く。
        euphonic = any(
            isinstance(r, dict)
            and (
                r.get('sokuonize') is True
                or any(n in (6, 8, 0) for n in (r.get('last_digit') or []))
            )
            for r in rule.get('rules', [])
        )
        if euphonic and 'kanji_numeral' not in rule:
            errors.add_for(
                path,
                f"counter.'{c}': 連濁/促音化ルールがあるのに kanji_numeral が未指定。"
                f"漢数字 bare (「六{c}」等) を有効にするなら true、"
                f"意図的に無効化するなら false を明示してください "
                f"(漢数字経路だけ silent に誤読する事故防止)",
            )


# ─── rules/context.toml ────────────────────────────────────────────────────
def validate_context(path: Path, errors: Errors) -> None:
    """[[rule]] surface + default? + [[rule.match]] reading"""
    data = load_toml(path, errors)
    if data is None:
        return
    rules = data.get('rule', [])
    if not isinstance(rules, list):
        errors.add_for(path, "[[rule]] array が無い")
        return
    for i, r in enumerate(rules):
        if not isinstance(r, dict):
            errors.add_for(path, f"rule[{i}] が table ではない")
            continue
        surface = r.get('surface')
        if not isinstance(surface, str) or not surface:
            errors.add_for(path, f"rule[{i}]: surface 欠落")
            surface = '<unknown>'
        default = r.get('default')
        if default is not None and (not isinstance(default, str) or not is_kana(default)):
            errors.add_for(
                path, f"rule[{i}] '{surface}': default = '{default}' (ひらがな または 全角カタカナ)"
            )
        for j, m in enumerate(r.get('match', [])):
            if not isinstance(m, dict):
                continue
            reading = m.get('reading')
            if reading is not None and (
                not isinstance(reading, str) or not is_kana(reading)
            ):
                errors.add_for(
                    path,
                    f"rule[{i}] '{surface}'.match[{j}]: reading = '{reading}' (ひらがな または 全角カタカナ)",
                )


# ─── cross-file 重複検出 ──────────────────────────────────────────────────
def check_cross_file_duplicates(
    jukugo: dict, unihan: dict, errors: Errors
) -> None:
    overlap = set(jukugo.keys()) & set(unihan.keys())
    for surface in sorted(overlap):
        errors.add(
            f"cross-file 重複: '{surface}' が core/jukugo.toml と core/unihan.toml の両方に登場"
        )


def check_names_kana(core_dir: Path, errors: Errors) -> None:
    """core/names/ の読みがかなかどうか。"""
    for f in sorted((core_dir / 'names').glob('**/*.toml')):
        if f.name.endswith('.test.toml') or f.name == '_genre.toml':
            continue
        try:
            entries = read_toml(f).get('entries') or {}
        except Exception as e:
            errors.add_for(f, f"parse error: {e}")
            continue
        for surface, v in entries.items():
            readings = v if isinstance(v, list) else [v]
            for r in readings:
                if isinstance(r, str) and not is_kana(r):
                    errors.add_for(f, f"'{surface}' → '{r}' (かなで書いてください)")


def _normalize_kata(s: str) -> str:
    """ひらがな → 全角カタカナ正規化 (jukugo merge と同じ等価判定)。"""
    return ''.join(chr(ord(c) + 0x60) if 'ぁ' <= c <= 'ゖ' else c for c in s)


def check_jukugo_divergent_reading(
    per_file_jukugo: dict, errors: Errors
) -> None:
    """jukugo 同士で同 surface だが異なる reading の cross-file 重複を ERROR にする。

    `Dict::from_toml_dir` は後勝ち merge なので、 異 reading 重複が放置されると
    file 名 alphabetical で末尾のファイルが prevail し、 動作が予測不能になる
    (例: abstracts.toml の 一蓮托生=イチレントクショウ vs four_char.toml の
    一蓮托生=イチレンタクショウ が放置されると four_char 側が後勝ちで反映される)。
    同一 reading の重複は実害がないので silent (tools/list_dups.py で別途 list 化)。
    """
    seen: dict[str, list[tuple[str, str]]] = {}
    for filename, entries in per_file_jukugo.items():
        for surface, reading in entries.items():
            if not isinstance(reading, str):
                continue
            seen.setdefault(surface, []).append((filename, reading))
    for surface, lst in sorted(seen.items()):
        if len(lst) <= 1:
            continue
        normalized = {_normalize_kata(r) for _, r in lst}
        if len(normalized) > 1:
            details = ', '.join(f"{f}={r!r}" for f, r in lst)
            errors.add(
                f"cross-file divergent reading: '{surface}' の読みがファイル間でズレている: {details}"
            )


def check_jukugo_compat_surface(core_dir: Path, rules_dir: Path, errors: Errors) -> None:
    """entry の見出しに rules/compat.toml で置き換わる字 (蟲 / 來 / 澤 / 條 等) があったら ERROR。

    lib は入力だけを compat で正規化して辞書を引くので、 見出しに置き換え元の字が残っている entry は
    一生引かれない (★2026-09-29: 翔蟲 / 倖田來未 / 百閒 が効いていなかった。 相澤消太 等は正規化後の
    相沢消太 が別にあって読めていただけ)。 見出しは正規化後の形 (翔虫 / 倖田来未) で書く。
    """
    compat_path = rules_dir / 'compat.toml'
    if not compat_path.exists():
        return
    compat = read_toml(compat_path)
    mapping: dict[str, str] = {}

    def walk(d: dict) -> None:
        for k, v in d.items():
            if isinstance(v, str) and len(k) == 1:
                mapping[k] = v
            elif isinstance(v, dict):
                walk(v)

    walk(compat)
    for f in sorted(core_dir.glob('**/*.toml')):
        rel = f.relative_to(core_dir).as_posix()
        if rel.startswith(('accent/', 'unihan/')) or f.name.endswith('.test.toml') or f.name == '_genre.toml':
            continue
        try:
            doc = read_toml(f)
        except Exception:
            continue
        blocks = [(k, m) for k, v in (doc.get('entries') or {}).items() if isinstance(v, dict)
                  for m in (v.get('match') or []) + (v.get('alt') or [])]
        blocks += [(b.get('char'), m) for b in (doc.get('kanji') or [])
                   for m in (b.get('match') or []) + (b.get('alt') or [])]
        for owner, m in blocks:
            for key in _STR_KEYS + _LIST_KEYS:
                v = m.get(key)
                for val in (v if isinstance(v, list) else [v]):
                    if isinstance(val, str) and any(c in mapping for c in val):
                        norm = ''.join(mapping.get(c, c) for c in val)
                        errors.append(f'{rel}: 「{owner}」 の {key} = 「{val}」 は compat で正規化した入力に一致しない。 「{norm}」 にする')
        for key in (doc.get('entries') or {}):
            if any(c in mapping for c in key):
                norm = ''.join(mapping.get(c, c) for c in key)
                errors.append(f'{rel}: entry 「{key}」 は compat で 「{norm}」 に正規化されてから引かれるので効かない。 見出しを 「{norm}」 にする')


def check_jukugo_match_shadowed(core_dir: Path, errors: Errors) -> None:
    """match 付きの entry と同じ surface が別ファイルで単純 entry (文字列) として重複していたら ERROR。

    後勝ち merge で単純 entry が prevail すると match が丸ごと消える。 読みが同じなので
    divergent reading の検査には掛からず、 条件付きで直したはずの読みが黙って効かなくなる
    (★2026-09-28 被った: _inbox の 損害を被った = コウムッタ が general.toml の 被った = カブッタ に消されていた)。
    """
    kinds: dict[str, list[tuple[str, str]]] = {}
    for f in sorted(core_dir.glob('**/*.toml')):
        rel = f.relative_to(core_dir).as_posix()
        if rel.startswith(('accent/', 'names/')) or f.name.endswith('.test.toml') or f.name == '_genre.toml':  # names/ = 人名の専用経路の表 (一般辞書とは別に引く)
            continue
        try:
            doc = read_toml(f)
        except Exception:
            continue  # パース失敗は別の検査で ERROR 済み
        for surface, v in (doc.get('entries') or {}).items():
            kind = 'match' if isinstance(v, dict) and v.get('match') else 'simple'
            kinds.setdefault(surface, []).append((rel, kind))
    for surface, lst in sorted(kinds.items()):
        ks = {k for _, k in lst}
        if len(lst) > 1 and 'match' in ks and 'simple' in ks:
            details = ', '.join(f"{f}({k})" for f, k in lst)
            errors.add(
                f"match shadowed: '{surface}' の match 付き entry が別ファイルの単純 entry と重複 (match が消える): {details}"
            )
        # match 付き同士も後勝ちで片方の match が消える (被る: _inbox の 損害を被る が general の条件に上書き)。
        # works/ は作品の話題語がある時だけ効くので、 一般辞書側に写しを置くのは意図的 (扇要) = 対象外
        general_matches = [f for f, k in lst if k == 'match' and not f.startswith('works/')]
        if len(general_matches) > 1:
            errors.add(
                f"match shadowed: '{surface}' の match 付き entry が複数ファイルにある (後勝ちで片方の match が消える): {', '.join(general_matches)}"
            )


# ─── 単一ファイル / 細分化サブディレクトリ どちらにも対応 ─────────────────
def discover(base_dir: Path, name: str, *, recursive: bool = False) -> list[Path]:
    """`base_dir/name.toml` 単一ファイル → 無ければ `base_dir/name/*.toml` を返す。

    `recursive=True` の場合は `base_dir/name/**/*.toml` で全階層スキャン
    (ja-furigana 0.1.0-alpha.6 以降の loader と挙動を揃える)。

    どちらも存在しない場合は空リスト。両方ある場合は単一ファイルを優先
    (エンジン側 load_rules_dir / Dict::from_toml_dir と同じ挙動)。
    """
    single = base_dir / f"{name}.toml"
    if single.is_file():
        return [single]
    subdir = base_dir / name
    if not subdir.is_dir():
        return []
    pattern = '**/*.toml' if recursive else '*.toml'
    # _genre.toml (STATS sub-section description) と *.test.toml (CI 専用 inline test)
    # は dict entries を持たないので validate 対象外。
    return sorted(
        p for p in subdir.glob(pattern)
        if p.is_file() and p.name != '_genre.toml' and not p.name.endswith('.test.toml')
    )


def validate_kanji_blocks(path: Path, errors: Errors, warnings: Warnings | None = None) -> dict[str, str]:
    """`[[kanji]]` array of tables の検証 (★A2、 alpha.11、 `core/kanji/`)。

    各 block は `char` (1 字 surface 必須) + `default` reading + optional
    `[[kanji.match]]` 配列 (= entry inline match と同 vocabulary)。

    返り値: `{ char: default_reading }` (= cross-file 重複 check 用 flat dict)。
    """
    data = load_toml(path, errors)
    if data is None:
        return {}
    blocks = data.get("kanji")
    if blocks is None:
        # [[kanji]] が無くても OK (= 純 [entries] 形式 file の場合)
        return {}
    if not isinstance(blocks, list):
        errors.add_for(path, "[[kanji]] は array of tables (現在 不正型)")
        return {}
    flat: dict[str, str] = {}
    seen_chars: dict[str, int] = {}
    for i, b in enumerate(blocks):
        if not isinstance(b, dict):
            errors.add_for(path, f"[[kanji]][{i}] が table ではない")
            continue
        char = b.get("char")
        if not isinstance(char, str) or len(char) != 1:
            errors.add_for(
                path,
                f"[[kanji]][{i}]: char field が 1 字 string ではない (現在 {char!r})",
            )
            continue
        default = b.get("default")
        if not isinstance(default, str):
            errors.add_for(
                path,
                f"[[kanji]][{i}] (char={char!r}): default field が string ではない",
            )
            continue
        check_reading(path, errors, f"[[kanji]] char={char!r}", default, warnings)
        # 同じ字の [[kanji]] block が 2 つあると、 後ろの block の match は
        # 先頭 block の default に衝突して挙動が読めなくなる
        if char in seen_chars:
            errors.add_for(
                path,
                f"[[kanji]][{i}] (char={char!r}): 同じ字の block が既にある "
                f"([{seen_chars[char]}])。 match を 1 つの block にまとめる",
            )
        seen_chars[char] = i
        # match 配列 (optional) を検証
        matches = b.get("match", [])
        if matches and not isinstance(matches, list):
            errors.add_for(
                path,
                f"[[kanji]][{i}] (char={char!r}): match field は array of table (現在 {type(matches).__name__})",
            )
            matches = []
        seen_conds: dict[str, int] = {}
        for j, m in enumerate(matches):
            if not isinstance(m, dict):
                errors.add_for(
                    path,
                    f"[[kanji]][{i}] (char={char!r}): match[{j}] が table ではない",
                )
                continue
            m_reading = m.get("reading")
            if not isinstance(m_reading, str):
                errors.add_for(
                    path,
                    f"[[kanji]][{i}] (char={char!r}): match[{j}] に reading 不在",
                )
                continue
            # 完全に同じ match は 2 つ目以降が永遠に到達しない (第一 hit 採用)
            cond_key = repr(sorted(
                (k, tuple(v) if isinstance(v, list) else v) for k, v in m.items()
            ))
            if cond_key in seen_conds:
                errors.add_for(
                    path,
                    f"[[kanji]][{i}] (char={char!r}): match[{j}] は match[{seen_conds[cond_key]}] と"
                    f"完全に同じなので到達しない (第一 hit 採用)。 削除する",
                )
            seen_conds[cond_key] = j
            check_reading(path, errors, f"[[kanji]] char={char!r} match[{j}]", m_reading, warnings)
            check_block_keys(path, errors, f"[[kanji]] char={char!r} match[{j}]", m, MATCH_BLOCK_KEYS)
        validate_alt_blocks(path, errors, f"[[kanji]] char={char!r}", b.get("alt"), warnings)
        flat[char] = default
    return flat


def validate_schema_version(path: Path, errors: Errors) -> None:
    """`[meta] schema_version = "2"` が宣言されているかを check (★A1b、 alpha.10〜)。

    lib alpha.10 以降は schema_version "2" のみ accept、 不在 / 別値はエラー。
    `_genre.toml` / `*.test.toml` / `tests/corpus/` 配下は対象外 (= 呼び出し側の
    discover が既に弾いている前提)、 本関数は呼ばれた file 全部を check する。
    """
    data = load_toml(path, errors)
    if data is None:
        return  # parse error は load_toml 側で記録済み
    meta = data.get("meta")
    if not isinstance(meta, dict):
        errors.add_for(path, "[meta] block が無い (= alpha.10〜 必須、 ★A1b)")
        return
    sv = meta.get("schema_version")
    if sv is None:
        errors.add_for(
            path,
            f'[meta] schema_version = "{SUPPORTED_SCHEMA_VERSION}" が必須 (alpha.10〜、 ★A1b)',
        )
        return
    if sv != SUPPORTED_SCHEMA_VERSION:
        errors.add_for(
            path,
            f'[meta] schema_version = {sv!r} は未対応 (期待: "{SUPPORTED_SCHEMA_VERSION}")',
        )


def discover_works(core_dir: Path) -> list[Path]:
    """`core/works/**/*.toml` を全階層再帰でスキャン。

    works/ は作品単位 1 ファイル (例: `works/game/touhou.toml`) の
    細分化構造を許容する。jukugo と同様に ≥2 字 surface の固定読み辞書として
    扱う (load_jukugo に流す)。
    """
    works = core_dir / 'works'
    if not works.is_dir():
        return []
    return sorted(
        p for p in works.glob('**/*.toml')
        if p.is_file() and p.name != '_genre.toml' and not p.name.endswith('.test.toml')
    )


# ─── main ──────────────────────────────────────────────────────────────────
def main() -> int:
    root = Path(__file__).resolve().parent.parent  # tools/.. = repo root
    errors = Errors()
    warnings = Warnings()
    core = root / 'core'
    rules = root / 'rules'

    jukugo: dict = {}
    unihan: dict = {}
    # check_jukugo_divergent_reading 用に per-file の entries を保持
    per_file_jukugo: dict[str, dict] = {}

    def load_jukugo(p: Path) -> None:
        entries = validate_lookup(p, errors, warnings)
        jukugo.update(entries)
        per_file_jukugo[p.relative_to(core).as_posix()] = entries

    single_sources: dict[str, list[str]] = {}

    def add_singles(p: Path, entries: dict) -> None:
        for ch in entries:
            single_sources.setdefault(ch, []).append(p.relative_to(core).as_posix())
        unihan.update(entries)

    def load_unihan(p: Path) -> None:
        add_singles(p, validate_lookup(p, errors, warnings))

    # 各 (paths, validator) ペア。paths は単一ファイル or 細分化サブディレクトリ配下。
    # jukugo / works はどちらも ≥2 字 surface の固定読み辞書として load_jukugo に流す
    # (works は作品単位 1 ファイル、ja-furigana 0.1.0-alpha.6 以降の loader 全階層対応)。
    # ★A2 alpha.11: `core/kanji/` の [[kanji]] block (= 旧 single_overrides の後継)
    # を unihan map にマージ (= cross-file 重複 check の対象)
    def load_kanji(p: Path) -> None:
        add_singles(p, validate_kanji_blocks(p, errors, warnings))

    # ★A2 alpha.11: 旧 format file (= core/single_overrides.toml + rules/context/)
    # は削除済 (= entry inline match + [[kanji]] block format に migration 完了)、
    # validate.py の target からも除外。 validate_single_overrides() / validate_context()
    # 関数自体は将来 reference 用に残置するが、 main() の target list には載せない。
    targets: list[tuple[list[Path], callable]] = [
        (discover(core, 'jukugo', recursive=True), load_jukugo),
        (discover_works(core),                     load_jukugo),
        ([core / '_inbox.toml'],                   load_jukugo),
        (discover(core, 'loanwords', recursive=True), lambda p: validate_loanwords(p, errors)),
        (discover(core, 'accent', recursive=True),  lambda p: validate_accent(p, errors)),
        (discover(core, 'unihan'),                 load_unihan),
        (discover(core, 'kanji', recursive=True),  load_kanji),
        ([rules / 'compat.toml'],            lambda p: validate_compat(p, errors)),
        ([rules / 'text' / 'models.toml'],   lambda p: validate_models(p, errors)),
        ([rules / 'text' / 'context_cues.toml'], lambda p: validate_context_cues(p, errors)),
        ([rules / 'text' / 'person_name_cues.toml'], lambda p: validate_person_name_cues(p, errors)),
        # ★ counters の実ファイルは rules/numbers/counters/ 配下。旧 `discover(rules,
        #   'counters')` (= rules/counters/ を探す) は dict ディレクトリ再編成で dead に
        #   なっており validate_counters が一度も走っていなかった (= kanji_numeral lint 等が
        #   不発)。実パスへ修正。
        (discover(rules / 'numbers', 'counters'),  lambda p: validate_counters(p, errors)),
        ([rules / 'text' / 'postprocess.toml'], lambda p: validate_postprocess(p, errors, warnings)),
        # ★TODO(dead-routing): 以下 5 validator も同じ再編成で dead-routed のまま:
        #   numeric_phrases → rules/numbers/numeric_phrases.toml
        #   symbols         → rules/text/symbols.toml
        #   units           → rules/text/units.toml
        #   scales          → rules/numbers/scales.toml
        #   days            → rules/numbers/days.toml
        #   実パスへ繋ぐと validator 側の format drift (days = entries 構造、symbols = 空読み
        #   許容) が露出するため、validator の現行 format 追従と合わせて別タスクで対応する。
        #   schema_version pass は全 file を walk するので最低限の検証は効いている。
    ]

    found = 0
    for paths, validator in targets:
        for path in paths:
            if path.exists():
                validator(path)
                found += 1

    # ★A1b: 全 dict / rule TOML が `[meta] schema_version = "2"` を持つことを check。
    # 既に走った各 validator の結果と独立した別 pass、 全 targets の path を再 walk。
    schema_checked = 0
    for paths, _validator in targets:
        for path in paths:
            if path.exists():
                validate_schema_version(path, errors)
                schema_checked += 1

    check_cross_file_duplicates(jukugo, unihan, errors)
    for ch, files in sorted(single_sources.items()):
        if len(files) > 1:
            errors.add(f"単漢字の重複: '{ch}' が {', '.join(files)} にある (unihan と [[kanji]] はどちらか 1 か所)")
    check_names_kana(core, errors)
    check_jukugo_divergent_reading(per_file_jukugo, errors)
    check_jukugo_match_shadowed(core, errors)
    check_jukugo_compat_surface(core, rules, errors)

    if warnings:
        print(f"[WARN] {len(warnings)} 件の bracket 警告", file=sys.stderr)
        for w in warnings:
            print(f"  ⚠ {w}", file=sys.stderr)

    if errors:
        print(f"[FAIL] {len(errors)} 件の検証エラー", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1

    print(
        f"[OK] {found} ファイル検査済 (jukugo {len(jukugo)} / unihan {len(unihan)} entries)"
    )
    return 0


if __name__ == '__main__':
    sys.exit(main())
