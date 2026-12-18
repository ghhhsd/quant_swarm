"""P2：verify_chain 统一入口对 SQLite / JSONL 分派正确性（含负向对照）。"""
import json
import sqlite3

from qledger.event_log import create_event_log, ChainVerifier
from qledger import events as E

_ET = E.BACKTESTED  # 任意合法事件类型常量


def test_sqlite_path_verified_by_size(tmp_path):
    """正向：SQLite 文件（即使后缀 .jsonl）被识别并按 hash 验链通过。"""
    db = str(tmp_path / "events.jsonl")  # 故意用 .jsonl 后缀验证魔数分派
    log = create_event_log(db)
    assert ChainVerifier.is_sqlite(db) is True
    for i in range(3):
        log.append(_ET, {"seq": i})
    errors, n = ChainVerifier.verify_from_path(db)
    assert errors == []
    assert n == 3


def test_sqlite_tamper_detected(tmp_path):
    """负向对照：篡改 SQLite payload 后验链必须报错（content_hash 不匹配）。"""
    db = str(tmp_path / "e.db")
    log = create_event_log(db)
    for i in range(3):
        log.append(_ET, {"seq": i})
    assert ChainVerifier.verify_from_path(db)[0] == []

    # 模拟磁盘级篡改：攻击者可绕过 append-only 触发器直接编辑文件字节。
    # 先删保护触发器再改 payload（content_hash 不重算），验链必须检出。
    conn = sqlite3.connect(db)
    conn.execute("DROP TRIGGER IF EXISTS events_no_update")
    conn.execute("UPDATE events SET payload = ? WHERE id = 1",
                 (json.dumps({"seq": 999}),))
    conn.commit()
    conn.close()

    errors, n = ChainVerifier.verify_from_path(db)
    assert errors, "篡改后必须检出 content_hash 不匹配"
    assert any("content_hash" in e for e in errors)
    assert n == 3


def test_jsonl_path_still_verified(tmp_path):
    """正向：真 JSONL 文本仍走旧路径验链通过。"""
    p = tmp_path / "events.jsonl"
    log = create_event_log(str(tmp_path / "src.db"))
    for i in range(2):
        log.append(_ET, {"seq": i})
    events = log.get_events()
    p.write_text("\n".join(e.to_json() for e in events), encoding="utf-8")
    assert ChainVerifier.is_sqlite(str(p)) is False
    errors, n = ChainVerifier.verify_from_path(str(p))
    assert errors == []
    assert n == 2


def test_jsonl_tamper_detected(tmp_path):
    """负向对照：篡改 JSONL 文本必须报错。"""
    p = tmp_path / "events.jsonl"
    log = create_event_log(str(tmp_path / "src.db"))
    for i in range(2):
        log.append(_ET, {"seq": i})
    events = log.get_events()
    lines = [e.to_json() for e in events]
    obj = json.loads(lines[0])
    obj["payload"] = {"seq": 999}
    lines[0] = json.dumps(obj, ensure_ascii=False, sort_keys=True)
    p.write_text("\n".join(lines), encoding="utf-8")
    errors, n = ChainVerifier.verify_from_path(str(p))
    assert errors
    assert any("content_hash" in e for e in errors)
