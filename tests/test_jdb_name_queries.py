from fill_teachers_from_jdb import (
    _split_positions,
    collect_teacher_assignments,
    format_assignments,
    name_search_queries,
    parse_year_month,
    skip_assignment_course,
)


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
        ]
    )
    assert text == "算数:山田　太郎 対面 代々木校,吉岡　英慈 OL　国語:森　鉄之助 対面 四谷校"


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
        ],
    }
    items = collect_teacher_assignments(snapshot)
    assert items == [("算数", "大貫　竜哉", "対面", "麻布十番校")]
    assert format_assignments([]) == ""
    assert "教科" not in format_assignments(items)
