"""
v6.24 巨潮 ST 状态机测试。

覆盖：
- 标题分类：实施 / 撤销 / 提示类噪音 / 复合「撤销暨继续实施」
- 事件抽取：同日多事件取 enter 优先
- 区间构建：正常配对、未配对 enter（持续至今）、无前置 enter 的 exit（忽略）、
  叠加实施不重置起点
- 掩码构建：区间内为 True、区间外 False、跨区间边界
- 负向对照：空公告表、无关标题全部被过滤、无 orgId 计入 failed

不联网：fetch 用替身，纯解析函数直接构造输入。
"""
import datetime as dt

import polars as pl
import pytest

from quant_swarm.core.data.cninfo_source import (
    CninfoSource,
    FetchStats,
    build_st_intervals,
    build_st_mask,
    classify_title,
    parse_st_events,
)


# ---------------- 标题分类 ----------------

@pytest.mark.parametrize("title,expected", [
    ("关于公司股票交易实行退市风险警示特别处理的公告", "enter"),
    ("关于公司股票被实施其他风险警示的公告", "enter"),
    ("关于撤销公司A股股票退市风险警示的公告", "exit"),
    ("关于公司股票交易撤销退市风险警示暨停复牌的公告", "exit"),
    # 噪音：提示/预测类，不构成状态变更
    ("关于公司股票可能被实施退市风险警示的提示性公告", None),
    ("关于公司股票可能被终止上市的风险提示公告", None),
    ("关于收到交易所问询函的公告", None),
    # 无关标题
    ("2025年年度报告", None),
    ("关于回购股份的进展公告", None),
    ("", None),
])
def test_classify_title(title, expected):
    assert classify_title(title) == expected


def test_classify_composite_keep_st():
    """撤销 A 暨继续实施 B → 净效果仍是 ST，不得产生退出。"""
    t = "关于撤销公司股票因重整而被实施退市风险警示暨继续被实施退市风险警示的公告"
    assert classify_title(t) == "enter"


# ---------------- 三个实测踩到的坑 ----------------

def test_exit_word_variant_chexiao():
    """000967 用的是「撤消」而非「撤销」，两者都要认。"""
    assert classify_title("关于撤消股票交易退市风险警示和其他特别处理的公告") == "exit"


def test_application_not_effective():
    """「申请撤销」只是过程性公告，真正撤销另有正式公告（000898 2014-03-31 vs 04-09）。"""
    assert classify_title("关于申请撤销公司A股股票退市风险警示的公告") is None
    assert classify_title("关于申请撤销公司股票交易退市风险警示的公告") is None


def test_pending_not_effective():
    """「将被叠加实施」是预告，不构成状态变更。"""
    assert classify_title(
        "关于法院裁定受理公司重整及指定管理人暨公司股票交易将被叠加实施退市风险警示的公告"
    ) is None


def test_real_sequence_000898():
    """真实公告序列 → 区间起点 2013-03-28、终点 2014-04-09（只认正式撤销）。"""
    ann = _ann([
        ("000898.SZ", "2013-03-28", "关于公司股票交易实行退市风险警示特别处理的公告"),
        ("000898.SZ", "2014-03-31", "关于申请撤销公司A股股票退市风险警示的公告"),
        ("000898.SZ", "2014-04-09", "关于撤销公司A股股票退市风险警示的公告"),
    ])
    iv = build_st_intervals(parse_st_events(ann))
    assert iv.height == 1
    assert iv["start_date"][0] == dt.date(2013, 3, 28)
    assert iv["end_date"][0] == dt.date(2014, 4, 9)


def test_real_sequence_002157_stacked():
    """正邦：年报后 2023-04-29 起 ST，重整叠加不重置，2024-06-08 撤销。"""
    ann = _ann([
        ("002157.SZ", "2023-04-29", "关于公司股票交易被实行退市风险警示暨停牌的公告"),
        ("002157.SZ", "2023-07-21",
         "关于法院裁定受理公司重整及指定管理人暨公司股票交易将被叠加实施退市风险警示的公告"),
        ("002157.SZ", "2023-12-26",
         "关于撤销公司股票因重整而被实施退市风险警示暨继续被实施退市风险警示的公告"),
        ("002157.SZ", "2024-04-30", "关于申请撤销公司股票交易退市风险警示的公告"),
        ("002157.SZ", "2024-06-08", "关于公司股票交易撤销退市风险警示暨停复牌的公告"),
    ])
    iv = build_st_intervals(parse_st_events(ann))
    assert iv.height == 1
    assert iv["start_date"][0] == dt.date(2023, 4, 29)
    assert iv["end_date"][0] == dt.date(2024, 6, 8)


# ---------------- 事件抽取 ----------------

def _ann(rows):
    return pl.DataFrame({
        "asset": [r[0] for r in rows],
        "date": [dt.date.fromisoformat(r[1]) for r in rows],
        "title": [r[2] for r in rows],
    })


def test_parse_filters_noise():
    ann = _ann([
        ("000001.SZ", "2020-01-02", "关于股票可能被实施退市风险警示的提示性公告"),
        ("000001.SZ", "2020-02-02", "关于公司股票被实施退市风险警示的公告"),
    ])
    ev = parse_st_events(ann)
    assert ev.height == 1
    assert ev["action"][0] == "enter"


def test_parse_same_day_prefers_enter():
    """同日既有撤销又有实施 → 取 enter（保守判 ST）。"""
    ann = _ann([
        ("000001.SZ", "2020-03-02", "关于撤销退市风险警示的公告"),
        ("000001.SZ", "2020-03-02", "关于实施其他风险警示的公告"),
    ])
    ev = parse_st_events(ann)
    assert ev.height == 1
    assert ev["action"][0] == "enter"


def test_parse_empty():
    ev = parse_st_events(pl.DataFrame(
        schema={"asset": pl.String, "date": pl.Date, "title": pl.String}))
    assert ev.height == 0


# ---------------- 区间构建 ----------------

def _events(rows):
    return pl.DataFrame({
        "asset": [r[0] for r in rows],
        "date": [dt.date.fromisoformat(r[1]) for r in rows],
        "action": [r[2] for r in rows],
    })


def test_interval_normal_pair():
    ev = _events([
        ("000898.SZ", "2013-03-28", "enter"),
        ("000898.SZ", "2014-04-09", "exit"),
    ])
    iv = build_st_intervals(ev)
    assert iv.height == 1
    assert iv["start_date"][0] == dt.date(2013, 3, 28)
    assert iv["end_date"][0] == dt.date(2014, 4, 9)
    assert iv["flag"][0] == "ST"


def test_interval_open_ended():
    """只有 enter 没有 exit → 持续至今（end_date 为 None）。"""
    ev = _events([("000001.SZ", "2024-05-06", "enter")])
    iv = build_st_intervals(ev)
    assert iv.height == 1
    assert iv["end_date"][0] is None


def test_interval_orphan_exit_ignored():
    """窗口外开始、只有 exit → 无前置 enter，忽略（不臆造起点）。"""
    ev = _events([("000001.SZ", "2015-01-05", "exit")])
    iv = build_st_intervals(ev)
    assert iv.height == 0


def test_interval_stacked_enter_no_reset():
    """叠加实施不重置起点：2023-07-21 enter, 2023-12-26 enter, 2024-06-08 exit。"""
    ev = _events([
        ("002157.SZ", "2023-07-21", "enter"),
        ("002157.SZ", "2023-12-26", "enter"),
        ("002157.SZ", "2024-06-08", "exit"),
    ])
    iv = build_st_intervals(ev)
    assert iv.height == 1
    assert iv["start_date"][0] == dt.date(2023, 7, 21)
    assert iv["end_date"][0] == dt.date(2024, 6, 8)


def test_interval_multiple_rounds():
    """两次独立 ST 周期 → 两个区间。"""
    ev = _events([
        ("X", "2010-05-04", "enter"),
        ("X", "2011-06-01", "exit"),
        ("X", "2018-04-26", "enter"),
        ("X", "2019-05-10", "exit"),
    ])
    iv = build_st_intervals(ev)
    assert iv.height == 2
    assert iv["start_date"].to_list() == [dt.date(2010, 5, 4), dt.date(2018, 4, 26)]


def test_interval_empty():
    assert build_st_intervals(_events([])).height == 0


# ---------------- 掩码 ----------------

def test_mask_covers_interval():
    iv = pl.DataFrame({
        "asset": ["X", "X"],
        "start_date": [dt.date(2020, 1, 2), dt.date(2020, 1, 6)],
        "end_date": [dt.date(2020, 1, 3), dt.date(2020, 1, 7)],
        "flag": ["ST", "ST"],
    }, schema={"asset": pl.String, "start_date": pl.Date,
               "end_date": pl.Date, "flag": pl.String})
    px = pl.DataFrame({
        "date": [dt.date(2020, 1, d) for d in (2, 3, 6, 7)],
        "asset": ["X"] * 4,
    })
    m = build_st_mask(px, iv).sort("date")
    assert m["is_st"].to_list() == [True, True, True, True]


def test_mask_outside_interval_false():
    iv = pl.DataFrame({
        "asset": ["X"], "start_date": [dt.date(2020, 1, 2)],
        "end_date": [dt.date(2020, 1, 2)], "flag": ["ST"],
    }, schema={"asset": pl.String, "start_date": pl.Date,
               "end_date": pl.Date, "flag": pl.String})
    px = pl.DataFrame({
        "date": [dt.date(2020, 1, 2), dt.date(2020, 1, 3)],
        "asset": ["X", "X"],
    })
    m = build_st_mask(px, iv).sort("date")
    assert m["is_st"].to_list() == [True, False]


def test_mask_empty_intervals_all_false():
    px = pl.DataFrame({"date": [dt.date(2020, 1, 2)], "asset": ["X"]})
    iv = pl.DataFrame(schema={"asset": pl.String, "start_date": pl.Date,
                              "end_date": pl.Date, "flag": pl.String})
    m = build_st_mask(px, iv)
    assert m["is_st"].to_list() == [False]


# ---------------- fetch 替身 ----------------

def test_fetch_missing_orgid_counted_as_failed(monkeypatch):
    src = CninfoSource(request_interval=0.0)
    monkeypatch.setattr(src, "load_orgids", lambda: {"600519": "gssh0600519"})
    _, stats = src.fetch_st_announcements(["999999"])
    assert stats.failed == 1
    assert stats.succeeded == 0
    assert "无 orgId" in stats.errors[0]


def test_collect_paginates_when_total_exceeds_page(monkeypatch):
    """巨潮 pageSize>30 会被截断且 pageNum 失效，必须显式 30 并翻页。"""
    src = CninfoSource(request_interval=0.0)
    rows: list[dict] = []
    stats = FetchStats(requested=1)
    seen_pages: list[tuple[int, int]] = []

    def fake_query(code, orgid, page_size=100, category="", searchkey="",
                   page_num=1):
        seen_pages.append((page_size, page_num))
        titles = (["退市风险警示公告 A", "退市风险警示公告 B"]
                  if page_num == 1 else
                  ["其他风险警示撤销公告 C"] if page_num == 2 else [])
        return {
            "totalAnnouncement": 3,
            "announcements": [
                {"announcementTime": 1700000000000 + page_num,
                 "announcementTitle": t} for t in titles
            ],
        }

    monkeypatch.setattr(src, "_query", fake_query)
    n = src._collect("000670", "org", "000670.SZ", rows, stats)
    assert n == 3
    assert (30, 1) in seen_pages and (30, 2) in seen_pages
    assert not any(e.startswith("000670") for e in stats.errors)


def test_collect_stops_on_empty_page(monkeypatch):
    """页为空即停，避免 total 虚高时无限翻页。"""
    src = CninfoSource(request_interval=0.0)
    calls: list[int] = []

    def fake_query(code, orgid, page_size=100, category="", searchkey="",
                   page_num=1):
        calls.append(page_num)
        return {
            "totalAnnouncement": 1000,
            "announcements": [{"announcementTime": 1700000000000,
                               "announcementTitle": "退市风险警示公告"}]
            if page_num == 1 else [],
        }

    monkeypatch.setattr(src, "_query", fake_query)
    rows: list[dict] = []
    src._collect("000001", "org", "000001.SZ", rows, FetchStats(requested=1))
    assert len(calls) <= 20
    assert calls[-1] == 2
