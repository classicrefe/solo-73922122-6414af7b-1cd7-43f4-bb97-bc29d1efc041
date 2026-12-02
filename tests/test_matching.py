"""匹配引擎单元测试：左到右、每处最长、未匹配原样保留。"""
from app.matching import apply_changes, render_reading, tokenize


def test_greedy_longest_match_wins():
    entries = {"长": "zhǎng", "长安": "Cháng'ān", "长安街": "Cháng'ān Jiē"}
    tokens = tokenize("长安街长", entries)
    assert tokens == [
        ("长安街", "Cháng'ān Jiē"),  # 最长词条优先，而非 长安+街
        ("长", "zhǎng"),
    ]


def test_unmatched_chars_kept_verbatim():
    tokens = tokenize("你好，长！", {"长": "zhǎng"})
    assert tokens == [
        ("你", "你"), ("好", "好"), ("，", "，"),
        ("长", "zhǎng"), ("！", "！"),
    ]


def test_left_to_right_no_overlap_after_hit():
    # 命中 银行 后从下一个位置继续，不会再在 行 上重复匹配
    tokens = tokenize("银行行长", {"银行": "yín háng", "长": "zhǎng"})
    assert tokens == [("银行", "yín háng"), ("行", "行"), ("长", "zhǎng")]


def test_render_reading_spaces():
    assert render_reading("长", {"长": "zhǎng"}) == "zhǎng"
    assert render_reading("ab", {}) == "a b"


def test_apply_changes_is_non_destructive():
    base = {"长": "zhǎng"}
    out = apply_changes(base, [
        {"op": "add", "term": "长安", "new_reading": "Cháng'ān"},
        {"op": "update", "term": "长", "new_reading": "cháng"},
    ])
    assert base == {"长": "zhǎng"}  # 原字典不被修改
    assert out == {"长": "cháng", "长安": "Cháng'ān"}

    out2 = apply_changes(base, [{"op": "delete", "term": "长"}])
    assert out2 == {} and base == {"长": "zhǎng"}
