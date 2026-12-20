import json
from collections import Counter

import pytest
from sfcloc.core import ConfigError
from sfcloc.font import CodeRange, assign_codes, build_target_table, collect_chars, decode_2bpp, encode_2bpp, render_char
from sfcloc.qa import (check_cells, check_control_codes, check_glyph_coverage, check_jp_residue,
                       check_pointer_targets, check_write_ranges)
from sfcloc.rom import Mapper
from sfcloc.text import Table
from sfcloc.translate import Glossary, build_batches, validate_results
from sfcloc.translate.glossary import check_taiwan_usage
from helpers import TBL_JA, make_rom


def test_collect_chars_ignores_tags_and_newlines():
    c = collect_chars(["你好<LF>你<$49><END>\n"])
    assert c == Counter({"你": 2, "好": 1})


def test_assign_codes_frequency_order_and_overflow():
    r = [CodeRange(0x80, 0x82, 1)]
    a = assign_codes(Counter({"甲": 5, "乙": 9, "丙": 1}), r, set())
    assert a["乙"] == b"\x80" and a["甲"] == b"\x81" and a["丙"] == b"\x82"
    with pytest.raises(ConfigError):
        assign_codes(Counter("abcd"), r, set())
    assert b"\x80" not in assign_codes(Counter("a"), r, {b"\x80"}).values()


def test_two_byte_ranges_sort_after_single_byte():
    a = assign_codes(Counter({"甲": 2, "乙": 1}), [CodeRange(0x8140, 0x8141, 2), CodeRange(0x80, 0x80, 1)], set())
    assert a["甲"] == b"\x80" and a["乙"] == b"\x81\x40"


def test_target_table_keeps_controls_and_ascii():
    src = Table.parse(TBL_JA)
    t, rep = build_target_table(src, Counter({"你": 3, "0": 1}), [CodeRange(0x80, 0xFF, 1)])
    assert t.encode("你0<END><LF>")[1:] == b"\x30\x00\x0a" and rep["new_glyphs"] == 1 and rep["reused_ascii"] == 1
    assert "あ" not in t.by_text            # source kana glyphs are not carried over


def test_tile_codec_roundtrip():
    g = [[(x + y) % 4 for x in range(8)] for y in range(8)]
    assert decode_2bpp(encode_2bpp(g)) == g
    assert encode_2bpp([[1] * 8] + [[0] * 8] * 7)[:2] == b"\xff\x00"
    assert encode_2bpp([[2] * 8] + [[0] * 8] * 7)[:2] == b"\x00\xff"


def test_render_char_with_pillow(tmp_path):
    PIL = pytest.importorskip("PIL")
    from PIL import ImageFont
    try:
        ImageFont.load_default(size=12)
    except TypeError:
        pytest.skip("Pillow too old for scalable default font")
    import glob
    fonts = glob.glob("/usr/share/fonts/**/*.ttf", recursive=True)
    if not fonts:
        pytest.skip("no TTF font installed")
    font_path = None
    for candidate in fonts:
        try:
            ImageFont.truetype(candidate, 16)
        except OSError:
            continue
        font_path = candidate
        break
    if font_path is None:
        pytest.skip("no scalable TTF font available")
    bm = render_char("A", font_path, 16)
    assert len(bm) == 16 and any(any(r) for r in bm)


def test_qa_checks():
    assert check_jp_residue("x", "你好<END>") == [] and check_jp_residue("x", "你ぱ")[0].code == "jp-residue"
    assert check_glyph_coverage("x", "你好<END>\n", {"你"})[0].message.endswith("好")
    assert check_control_codes("x", "あ<LF>い<END>", "你<LF>好<END>") == []
    assert check_control_codes("x", "あ<LF>い<END>", "你好<END>")[0].code == "control-code-mismatch"
    assert check_cells("x", "你好<LF>abcdefghij", 4) [0].where == "x"          # 5 cells on line 2 > 4
    assert check_cells("x", "你好<LF>ab", 4) == []


def test_write_range_check():
    a = bytes(100)
    b = bytearray(a)
    b[10] = 1
    b[50] = 1
    f = check_write_ranges(a, bytes(b), [(8, 12)])
    assert len(f) == 1 and f[0].where.startswith("0x32")
    assert check_write_ranges(a, a + b"\x00", [])[0].code == "size-changed"
    c = bytearray(a)
    c[10:14] = b"\x01" * 4                 # one contiguous edit spanning two adjacent allowed ranges
    assert check_write_ranges(a, bytes(c), [(10, 12), (12, 14)]) == []
    assert len(check_write_ranges(a, bytes(c), [(10, 12), (13, 14)])) == 1


def test_pointer_target_check():
    rom, pcs = make_rom()
    m = Mapper("lorom", len(rom))
    assert check_pointer_targets(rom, m, [(0x40, 2, 0)], set(pcs)) == []
    assert check_pointer_targets(rom, m, [(0x40, 2, 0)], set())[0].code == "pointer-bad-target"
    assert check_pointer_targets(rom, m, [(0x180, 2, 0)], set(pcs))[0].code == "pointer-unmapped"


def test_glossary_and_taiwan_usage(tmp_path):
    p = tmp_path / "g.json"
    p.write_text(json.dumps({"terms": [{"ja": "勇者", "zh": "勇者", "avoid": ["英雄"]}]}, ensure_ascii=False), encoding="utf-8")
    g = Glossary.load(p)
    assert g.check("勇者が来た", "勇者來了") == []
    assert g.check("勇者が来た", "英雄來了") == [("term-mismatch", "「勇者」應譯為「勇者」"),
                                                ("term-avoided", "不得使用「英雄」（勇者 → 勇者）")]
    assert g.check("関係ない", "任何") == []
    codes = [c for c, _ in check_taiwan_usage("请打开软件")]
    assert codes == ["simplified-char"] or "simplified-char" in codes
    assert [c for c, _ in check_taiwan_usage("使用軟件")] == ["mainland-term"]
    assert check_taiwan_usage("請開啟軟體") == []
    with pytest.raises(ConfigError):
        Glossary.load(tmp_path / "missing.json")


def test_batches_and_result_validation():
    entries = [{"id": f"a:{i}", "text": f"あ<LF>い{i}", "length": 8} for i in range(5)]
    bs = build_batches(entries, None, batch_size=2, max_cells=12)
    assert [len(b["items"]) for b in bs] == [2, 2, 1] and bs[0]["items"][0]["max_bytes"] == 8
    good, probs = validate_results(bs[0], [{"id": "a:0", "zh": "你<LF>好0"}, {"id": "a:1", "zh": "你好1"},
                                          {"id": "zz", "zh": "x"}])
    assert list(good) == ["a:0"]
    assert any("control-code-mismatch: a:1" in p for p in probs) and any("unknown-id" in p for p in probs)
    _, p2 = validate_results(bs[2], [])
    assert p2 == ["missing: a:4"]
