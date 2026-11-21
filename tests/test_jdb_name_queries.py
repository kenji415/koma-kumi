from fill_teachers_from_jdb import (
    _split_positions,
    collect_teacher_assignments,
    format_assignments,
    load_attr_targets,
    name_search_queries,
    normalize_gender,
    normalize_subject,
    parse_mode,
    parse_year_month,
    skip_assignment_course,
)


class _FakeWorksheet:
    def __init__(self, rows):
        self._rows = rows

    def get_all_values(self):
        return self._rows


def test_four_char_split_tries_middle_first():
    assert _split_positions(4) == [2, 1, 3]
    queries = name_search_queries("山田太郎")
    assert queries.index("山田　太郎") < queries.index("山　田太郎")
    assert queries.index("山田　太郎") < queries.index("山田太　郎")


def test_name_search_keeps_existing_spacing_variants():
    queries = name_search_queries("山田 太郎")
    assert "山田　太郎" in queries
    assert "山田太郎" in queries


def test_format_assignments_groups_by_subject():
    text = format_assignments(
        [
            ("算数", "山田　太郎", "対面", "代々木校"),
            ("算数", "吉岡　英慈", "OL", ""),
            ("国語", "森　鉄之助", "対面", "四谷校"),
            ("英語", "佐藤　花子", "対面", "四谷校"),
        ]
    )
    assert text == (
        "算数:山田　太郎 対面 代々木校,吉岡　英慈 OL"
        "　国語:森　鉄之助 対面 四谷校"
        "　英語:佐藤　花子 対面 四谷校"
    )


def test_normalize_subject_maps_math_and_english():
    assert normalize_subject("数学") == "算数"
    assert normalize_subject("英語") == "英語"
    assert normalize_subject("英") == "英語"


def test_normalize_gender():
    assert normalize_gender("男性") == "男"
    assert normalize_gender("女性") == "女"
    assert normalize_gender("") == ""


def test_parse_mode():
    assert parse_mode("1") == "all"
    assert parse_mode("all") == "all"
    assert parse_mode("2") == "append"
    assert parse_mode("追記") == "append"
    assert parse_mode("x") is None


def test_load_attr_targets_append_only_blanks_all_includes_filled():
    ws = _FakeWorksheet(
        [
            ["生徒名", "生徒番号", "担当講師", "男女"],
            ["デフォルト", "", "", ""],
            ["山田 太郎", "100", "算数:A 対面 四谷校", "男"],
            ["佐藤 花子", "101", "", ""],
            ["鈴木 次郎", "", "算数:B 対面 四谷校", ""],
        ]
    )
    append_targets = load_attr_targets(ws, mode="append")
    assert [item["name"] for item in append_targets] == ["佐藤 花子", "鈴木 次郎"]
    by_name = {item["name"]: item for item in append_targets}
    assert by_name["佐藤 花子"]["need_teachers"] is True
    assert by_name["佐藤 花子"]["need_gender"] is True
    assert by_name["鈴木 次郎"]["need_teachers"] is False
    assert by_name["鈴木 次郎"]["need_gender"] is True

    all_targets = load_attr_targets(ws, mode="all")
    assert [item["name"] for item in all_targets] == ["山田 太郎", "佐藤 花子", "鈴木 次郎"]
    assert all(item["need_teachers"] and item["need_gender"] for item in all_targets)


def test_parse_year_month_accepts_common_forms():
    assert parse_year_month("2025/3") == (2025, 3)
    assert parse_year_month("2025-03") == (2025, 3)
    assert parse_year_month("2025年3月") == (2025, 3)
    assert parse_year_month("") is None


def test_skip_group_and_trial_courses():
    assert skip_assignment_course("[オンライン]少人数授業 下半期 ２０２６(レギュラー生)")
    assert skip_assignment_course("[オンライン]集団授業 下半期 ２０２６(レギュラー生)")
    assert skip_assignment_course("体験授業")
    assert not skip_assignment_course("個別指導 算数")


def test_collect_skips_header_row_and_returns_empty_when_none():
    snapshot = {
        "headers": ["日付", "時限", "校舎", "講師", "コース", "科目", "状態"],
        "rows": [
            ["日付", "時限", "校舎", "講師", "コース", "教科", "状態"],
            ["", "", "四谷校", "", "体験授業", "算数", ""],
            ["", "", "東京校", "太田　陽光", "[オンライン]集団授業 下半期", "国語", ""],
            ["", "", "麻布十番校", "大貫　竜哉", "個別", "算数", ""],
            ["", "", "四谷校", "田中　一郎", "個別", "数学", ""],
            ["", "", "四谷校", "鈴木　次郎", "個別指導 英語", "", ""],
        ],
    }
    items = collect_teacher_assignments(snapshot)
    assert items == [
        ("算数", "大貫　竜哉", "対面", "麻布十番校"),
        ("算数", "田中　一郎", "対面", "四谷校"),
        ("英語", "鈴木　次郎", "対面", "四谷校"),
    ]
    assert format_assignments([]) == ""
    assert "教科" not in format_assignments(items)
