"""巨潮资讯 ST / 退市风险警示状态机（v6.24）。

为什么需要：
    v6.23 M3 的 `UniverseDataSource` 用 baostock `code_name` 是否含 "ST" 判 is_st，
    取的是「今天」的快照。今天不叫 ST 的股票，全历史都会被判为非 ST——
    字段存在但信息量为零，属静默失效。
    实测现有 100 只池里有 10 只历史上曾 ST、共 13 段（000898 鞍钢
    2013-03-28~2014-04-09、002157 正邦 2023-04-29~2024-06-08、
    600871 石化油服两段等），这些区间内涨跌幅限制为 ±5%，
    按 ±10% 撮合会系统性污染回测。

数据源：巨潮公告检索 `POST /new/hisAnnouncement/query`，category=category_tbclts_szsh
    精确命中「实施/撤销退市风险警示、其他风险警示、终止上市」。
    零鉴权、约 0.21 s/次，实测 10 连发无限流。600519 对照返回 0 条，无假阳性。

解析规则（基于标题关键词，保守优先判 ST）：
    提示类  含「提示性公告」「可能被实施」「风险提示」           → 不是事件，忽略
    进入    含「实施」/「实行」 + 风险警示，且不含「撤销」        → ST 开始
    退出    含「撤销」 + 风险警示，且不含「继续被实施」/「叠加」  → ST 结束
    复合    「撤销 A 暨继续实施 B」按 B 判定（仍为 ST）

    保守原则：宁可多判 ST 也不漏判。ST 期间价量结构与涨跌停限制都不同，
    误判为 ST 只是少交易几天，漏判会让回测收益虚高。

用法：
    src = CninfoSource()
    ann = src.fetch_st_announcements(["000898", "600519"])
    events = parse_st_events(ann)
    intervals = build_st_intervals(events)   # asset / start_date / end_date / flag
"""
from __future__ import annotations

import datetime as dt
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Iterable, Optional

import polars as pl

BASE = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
STOCK_JSON = "http://www.cninfo.com.cn/new/data/szse_stock.json"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

# 风险警示类公告分类（沪深）。实测覆盖不全：600871 的 2019 年撤销公告
# 未被归入该分类，需配合 searchkey 补查，见 CninfoSource.fetch_st_announcements。
ST_CATEGORY = "category_tbclts_szsh"

# 补查用的关键词。必须带「退市风险警示」与「其他风险警示」两路：
# 前者覆盖 *ST，后者覆盖 ST；只查前者会漏掉纯 ST 的公司。
ST_SEARCHKEYS = ("退市风险警示", "其他风险警示")

# 提示类/预测类/未生效类，不构成状态变更。
# 「申请撤销」「将被实施」都是过程性公告，真正的状态变更另有正式公告
# （000898 有 2014-03-31 申请撤销 + 2014-04-09 撤销，只认后者）。
_NOISE = ("提示性公告", "可能被", "风险提示", "问询", "关注函", "申请", "将被")

_WARN_WORDS = ("退市风险警示", "其他风险警示", "特别处理")

# 「撤销」在公告标题里有异体写法：000967 用的是「撤消」
_EXIT_WORDS = ("撤销", "撤消", "摘帽")

_INTERVAL_SCHEMA = {
    "asset": pl.String,
    "start_date": pl.Date,
    "end_date": pl.Date,
    "flag": pl.String,
}


@dataclass
class FetchStats:
    requested: int = 0
    succeeded: int = 0
    empty: int = 0
    failed: int = 0
    errors: list = field(default_factory=list)


def _norm_code(code: str) -> str:
    """600519 / 600519.SH / sh600519 → 600519。"""
    c = code.strip()
    if "." in c:
        c = c.split(".")[0]
    if c[:2].lower() in ("sh", "sz", "bj"):
        c = c[2:]
    return c


def _to_asset(code: str) -> str:
    """6 位代码 → 带交易所后缀的 asset。"""
    c = _norm_code(code)
    if c.startswith(("6", "9")):
        return f"{c}.SH"
    if c.startswith(("4", "8")):
        return f"{c}.BJ"
    return f"{c}.SZ"


def classify_title(title: str) -> Optional[str]:
    """把公告标题判成 'enter' / 'exit' / None。

    None 表示不构成状态变更（提示类、无关标题）。
    """
    if not title:
        return None
    t = title.replace(" ", "")
    if any(w in t for w in _NOISE):
        return None
    has_warn = any(w in t for w in _WARN_WORDS)
    if not has_warn:
        return None
    # 复合：「撤销…暨继续被实施…」→ 仍为 ST，不产生退出
    if ("撤销" in t or "撤消" in t) and ("继续被实施" in t or "叠加" in t):
        return "enter"
    if any(w in t for w in _EXIT_WORDS):
        return "exit"
    if "实施" in t or "实行" in t:
        return "enter"
    return None


class CninfoSource:
    """巨潮公告检索（只读，不落 L1，供 ST 状态机构建使用）。"""

    def __init__(self, request_interval: float = 0.3, timeout: int = 25):
        self.request_interval = request_interval
        self.timeout = timeout
        self._orgid: dict[str, str] = {}
        self._last = 0.0

    def _throttle(self) -> None:
        gap = time.time() - self._last
        if gap < self.request_interval:
            time.sleep(self.request_interval - gap)
        self._last = time.time()

    def load_orgids(self) -> dict[str, str]:
        if self._orgid:
            return self._orgid
        req = urllib.request.Request(STOCK_JSON, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            payload = json.loads(r.read().decode("utf-8", "ignore"))
        self._orgid = {s["code"]: s["orgId"] for s in payload.get("stockList", [])}
        return self._orgid

    def _query(self, code: str, orgid: str, page_size: int = 100,
               category: str = ST_CATEGORY, searchkey: str = "",
               page_num: int = 1) -> dict:
        body = urllib.parse.urlencode({
            "pageNum": page_num, "pageSize": page_size,
            "column": "szse", "tabName": "fulltext",
            "plate": "", "stock": f"{code},{orgid}", "searchkey": searchkey, "secid": "",
            "category": category, "trade": "", "seDate": "", "sortName": "", "sortType": "",
            "isHLtitle": "true",
        }).encode()
        req = urllib.request.Request(BASE, data=body, headers={
            "User-Agent": UA,
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "Referer": "https://www.cninfo.com.cn/",
        })
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.loads(r.read().decode("utf-8", "ignore"))

    def _collect(self, code: str, orgid: str, asset: str,
                 rows: list[dict], stats: FetchStats) -> int:
        """对单只股票做「category + 两个 searchkey」三路查询并合并去重。

        为什么必须多路：实测 category_tbclts_szsh 覆盖不全 ——
        600871 的 2019-04-01「撤销退市风险警示」公告不在该分类内，
        只用 category 会得到「至今仍 ST」的错误区间。
        返回本只命中的公告条数。
        """
        seen: set[tuple[str, str]] = set()
        found = 0
        queries = [{"category": ST_CATEGORY, "searchkey": ""}]
        queries += [{"category": "", "searchkey": k} for k in ST_SEARCHKEYS]

        for q in queries:
            try:
                self._throttle()
                # 巨潮硬限制：pageSize>30 会被静默截成 30，且此时 pageNum 失效
                # （实测 000670 传 pageSize=100 时四页返回完全相同的 30 条）。
                # 必须显式 pageSize=30，pageNum 才会真正翻页。
                payload = self._query(code, orgid, page_size=30, **q)
            except (urllib.error.URLError, TimeoutError, ValueError) as e:
                stats.errors.append(f"{code} {q}: {type(e).__name__}: {e}")
                continue

            anns = list(payload.get("announcements") or [])
            total = payload.get("totalAnnouncement") or 0
            page = 1
            while total > len(anns) and page < 20:
                page += 1
                try:
                    self._throttle()
                    nxt = self._query(code, orgid, page_size=30,
                                      page_num=page, **q)
                except (urllib.error.URLError, TimeoutError, ValueError) as e:
                    stats.errors.append(f"{code} {q} p{page}: {type(e).__name__}: {e}")
                    break
                batch = nxt.get("announcements") or []
                if not batch:
                    break
                anns.extend(batch)
            if total > len(anns):
                stats.errors.append(
                    f"{code} {q}: total={total} 仅取到 {len(anns)}，仍可能漏公告")
            for a in anns:
                ts = a.get("announcementTime")
                if ts is None:
                    continue
                title = (a.get("announcementTitle") or "").replace("<em>", "").replace("</em>", "")
                key = (str(ts), title)
                if key in seen:
                    continue
                seen.add(key)
                rows.append({"asset": asset,
                             "date": dt.datetime.fromtimestamp(ts / 1000).date(),
                             "title": title})
                found += 1
        return found

    def fetch_st_announcements(self, codes: Iterable[str]) -> tuple[pl.DataFrame, FetchStats]:
        """逐只拉取风险警示类公告（category + searchkey 三路合并）。

        返回 (asset / date / title 长表, 统计)。
        失败不抛，计入 stats.failed 并在 errors 里留痕——状态机宁缺毋滥。
        """
        orgids = self.load_orgids()
        codes = [_norm_code(c) for c in codes]
        stats = FetchStats(requested=len(codes))
        rows: list[dict] = []

        for code in codes:
            orgid = orgids.get(code)
            if not orgid:
                stats.failed += 1
                stats.errors.append(f"{code}: 无 orgId（可能已退市或非沪深标的）")
                continue
            n = self._collect(code, orgid, _to_asset(code), rows, stats)
            stats.succeeded += 1
            if n == 0:
                stats.empty += 1

        df = pl.DataFrame(rows, schema={"asset": pl.String, "date": pl.Date,
                                        "title": pl.String}) if rows else \
            pl.DataFrame(schema={"asset": pl.String, "date": pl.Date, "title": pl.String})
        return df, stats


def parse_st_events(ann: pl.DataFrame) -> pl.DataFrame:
    """公告长表 → 状态变更事件 (asset, date, action)。同日多事件按 enter 优先。"""
    if ann.height == 0:
        return pl.DataFrame(schema={"asset": pl.String, "date": pl.Date, "action": pl.String})
    out = ann.with_columns(
        pl.col("title").map_elements(classify_title, return_dtype=pl.String).alias("action")
    ).filter(pl.col("action").is_not_null())
    if out.height == 0:
        return pl.DataFrame(schema={"asset": pl.String, "date": pl.Date, "action": pl.String})
    out = (
        out.group_by(["asset", "date"])
        .agg(
            # 同日既有 enter 又有 exit 时保守取 enter（不能靠字符串 max——
            # 字典序 'exit' > 'enter'，会取反）
            pl.when((pl.col("action") == "enter").any())
            .then(pl.lit("enter"))
            .otherwise(pl.lit("exit"))
            .alias("action")
        )
        .sort(["asset", "date"])
    )
    return out


def build_st_intervals(events: pl.DataFrame) -> pl.DataFrame:
    """状态事件 → 区间表。

    输出 asset / start_date / end_date / flag，end_date 为 None 表示至今仍 ST。
    enter 缺配对 exit 视为持续；exit 无前置 enter 忽略（多为窗口外开始）。
    """
    if events.height == 0:
        return pl.DataFrame(schema=_INTERVAL_SCHEMA)

    rows: list[dict] = []
    for (asset,), g in events.sort(["asset", "date"]).group_by(["asset"], maintain_order=True):
        open_at: Optional[dt.date] = None
        for d, act in zip(g["date"].to_list(), g["action"].to_list()):
            if act == "enter":
                if open_at is None:
                    open_at = d
                # 已处于 ST 时的重复 enter（叠加实施）不重置起点
            else:  # exit
                if open_at is not None:
                    rows.append({"asset": asset, "start_date": open_at,
                                 "end_date": d, "flag": "ST"})
                    open_at = None
        if open_at is not None:
            rows.append({"asset": asset, "start_date": open_at,
                         "end_date": None, "flag": "ST"})

    if not rows:
        return pl.DataFrame(schema=_INTERVAL_SCHEMA)
    return pl.DataFrame(rows, schema=_INTERVAL_SCHEMA).sort(["asset", "start_date"])


def build_st_mask(
    prices: pl.DataFrame,
    intervals: pl.DataFrame,
) -> pl.DataFrame:
    """区间表 → 逐日掩码长表 (date, asset, is_st)。

    prices: 含 date / asset 的长表（提供实际网格，避免用 cross join 造出
            交易日 × 标的 的笛卡尔积，那会在全市场 1000 万行级别撑爆内存）。
    未命中任何区间的组合为 False。
    """
    cols = ["date", "asset"]
    if intervals.height == 0 or prices.height == 0:
        return prices.select(cols).with_columns(pl.lit(False).alias("is_st"))

    grid = prices.select(cols).unique()
    iv = intervals.rename({"start_date": "start_date", "end_date": "end_date"})
    hit = (
        grid.join(iv, on="asset", how="inner")
        .filter(
            (pl.col("date") >= pl.col("start_date"))
            & (pl.col("end_date").is_null() | (pl.col("date") <= pl.col("end_date")))
        )
        .select(cols)
        .unique()
        .with_columns(pl.lit(True).alias("is_st"))
    )
    return grid.join(hit, on=cols, how="left").with_columns(
        pl.col("is_st").fill_null(False)
    )
