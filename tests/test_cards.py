"""合排提词卡（按唱段换卡）端到端测试。

覆盖：
- 无卡折可省略卡号首次换卡，卡上按句序列出换卡时唱词与入账读法；
- 未入账 / 入账过期 / 某句无合平仄入账读法 三类受阻（当前卡照用）；
- 手里卡号已被换掉（或不存在）拒绝切换；
- 备卡时编校更正定音、重新入账；
- 换卡落库前出现新版入账：可改发新版，也可保留当前卡并要求重试；
- 改词、重定音、重建 app（重启服务）后，当前卡快照不变。
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from conftest import import_demo, reading_code_to_id  # type: ignore

from app.main import create_app  # noqa: E402


def _switch(client: TestClient, passage: str, card: str | None = None, **extra):
    body: dict = {"passage_code": passage}
    if card is not None:
        body["current_card_number"] = card
    body.update(extra)
    return client.post("/api/cards/switch", json=body)


def _ledger_all(client: TestClient, act: str = "zhe-chunyuan") -> None:
    """把演示折三段全部入账（先补齐 XING 定音）。"""
    ids = reading_code_to_id(client, act)
    r = client.post("/api/senses/YX-XING-01/decision",
                    json={"reading_id": ids["RD-XING-XING"]})
    assert r.status_code == 200, r.text
    for pc in ("CD-01", "CD-02", "CD-03"):
        r = client.post(f"/api/passages/{pc}/ledger", json={"reviewer": "测试"})
        assert r.status_code == 200, r.text


# ---- 首次换卡与卡内容 ------------------------------------------------------

def test_first_switch_without_card_number_succeeds_and_snapshots_lines(
        demo_client: TestClient):
    _ledger_all(demo_client)

    # 折内还没有卡，卡号可省略
    r = _switch(demo_client, "CD-01", reviewer="提词员甲")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True and body["reissued"] is False
    assert body["previous_card_number"] is None
    card = body["card"]
    assert card["card_number"] == "KA-0001"
    assert card["status"] == "current"
    assert card["passage_code"] == "CD-01"
    assert card["rhyme_group"] == "中东"
    assert card["ledger_version"] == 1
    # 卡上按句序列出换卡时的唱词和入账读法
    assert [ln["order"] for ln in card["lines"]] == [1, 2]
    l1, l2 = card["lines"]
    assert l1["text"] == "曲径寻芳缓缓行"
    assert l1["sense_code"] == "YX-XING-01"
    assert l1["reading"]["reading_code"] == "RD-XING-XING"
    assert l1["reading"]["rhyme_group"] == "中东"
    assert l1["tone_matches"] is True
    assert l2["text"] == "一帘香雾罩春风"
    assert l2["reading"]["reading_code"] == "RD-FENG-FENG"

    # 查询当前卡拿到同一份内容
    cur = demo_client.get("/api/acts/zhe-chunyuan/cards/current")
    assert cur.status_code == 200
    assert cur.json()["card"]["card_number"] == "KA-0001"
    assert cur.json()["card"]["lines"] == card["lines"]

    listed = demo_client.get("/api/acts/zhe-chunyuan/cards").json()
    assert listed["count"] == 1 and listed["current_card_number"] == "KA-0001"
    got = demo_client.get("/api/cards/KA-0001")
    assert got.status_code == 200 and got.json()["card_id"] == card["card_id"]


def test_switch_to_another_passage_replaces_old_card(demo_client: TestClient):
    _ledger_all(demo_client)
    c1 = _switch(demo_client, "CD-01").json()["card"]
    assert c1["card_number"] == "KA-0001"
    c2 = _switch(demo_client, "CD-03", card="KA-0001").json()["card"]
    assert c2["card_number"] == "KA-0002" and c2["passage_code"] == "CD-03"
    assert c2["rhyme_group"] == "发花"

    # 旧卡转为 replaced，当前卡唯一
    old = demo_client.get("/api/cards/KA-0001").json()
    assert old["status"] == "replaced" and old["replaced_at"] is not None
    cur = demo_client.get("/api/acts/zhe-chunyuan/cards/current").json()["card"]
    assert cur["card_number"] == "KA-0002"
    cards = demo_client.get("/api/acts/zhe-chunyuan/cards").json()["cards"]
    assert [c["card_number"] for c in cards] == ["KA-0001", "KA-0002"]


# ---- 受阻：未入账 / 入账过期 / 平仄不合格 -----------------------------------

def test_switch_blocked_when_passage_not_ledgered(demo_client: TestClient):
    ids = reading_code_to_id(demo_client, "zhe-chunyuan")
    demo_client.post("/api/senses/YX-XING-01/decision",
                     json={"reading_id": ids["RD-XING-XING"]})
    # 只入账 CD-03；CD-01 未入账
    assert demo_client.post("/api/passages/CD-03/ledger", json={}).status_code == 200

    r = _switch(demo_client, "CD-01")
    assert r.status_code == 409
    assert r.json()["error"] == "passage_not_ledgered"
    # 折内无卡，current_card 为 None
    assert r.json()["current_card"] is None

    # 目标段不存在 -> 404 not_found
    assert _switch(demo_client, "NO-SUCH-PASSAGE").status_code == 404


def test_switch_blocked_when_ledger_stale_and_current_card_kept(demo_client: TestClient):
    _ledger_all(demo_client)
    card = _switch(demo_client, "CD-03").json()["card"]
    assert card["card_number"] == "KA-0001"

    # 编校更正 CD-03 分量内词义（花：仍是发花平声的新读法）-> 入账标记 stale
    r = demo_client.post(
        "/api/senses/YX-HUA-01/decision",
        json={"reading": {"code": "RD-HUA-ALT", "reading": "huā（又读）",
                          "rhyme_group": "发花", "tone": "平"},
              "action": "correct", "reviewer": "编校"},
    )
    assert r.status_code == 200, r.text
    audit = demo_client.get("/api/passages/CD-03/audit").json()
    assert audit["passage"]["ledger_stale"] is True

    blocked = _switch(demo_client, "CD-03", card="KA-0001")
    assert blocked.status_code == 409
    b = blocked.json()
    assert b["error"] == "ledger_stale"
    assert b["stale_ledger_version"] == 1
    # 当前卡照用
    assert b["current_card"]["card_number"] == "KA-0001"
    cur = demo_client.get("/api/acts/zhe-chunyuan/cards/current").json()["card"]
    assert cur["card_number"] == "KA-0001" and cur["status"] == "current"

    # 备卡：编校重新入账（版本升到 2，stale 清除），再换卡成功
    reled = demo_client.post("/api/passages/CD-03/ledger",
                             json={"reviewer": "编校"})
    assert reled.status_code == 200
    assert reled.json()["ledger"]["version"] == 2
    assert reled.json()["ledger"]["stale"] is False

    ok = _switch(demo_client, "CD-03", card="KA-0001")
    assert ok.status_code == 200, ok.text
    new_card = ok.json()["card"]
    assert new_card["card_number"] == "KA-0002"
    assert new_card["ledger_version"] == 2
    # 新卡快照带更正后的入账读法
    hua_line = next(ln for ln in new_card["lines"]
                    if ln["sense_code"] == "YX-HUA-01")
    assert hua_line["reading"]["reading_code"] == "RD-HUA-ALT"


def test_switch_blocked_when_no_tone_matching_ledger_reading(client: TestClient):
    """某句找不到合平仄的入账读法：拒绝发卡并给出受阻句明细。

    定音写入路径本身会拒绝平仄不合的更正，因此这里模拟备卡阶段编校
    调整了句末所需平仄（改词改谱后重新 upsert 档案，定音与入账保留），
    使既有入账读法不再合该句平仄。
    """
    def build_act(required: str) -> dict:
        return {
            "act_code": "zhe-tone",
            "title": "平仄不合小折",
            "senses": [
                {"code": "S1", "word": "长", "readings": [
                    {"code": "R1A", "reading": "cháng",
                     "rhyme_group": "江阳", "tone": "平"},
                    {"code": "R1B", "reading": "zhǎng",
                     "rhyme_group": "江阳", "tone": "仄"}]},
                {"code": "S2", "word": "阳", "readings": [
                    {"code": "R2", "reading": "yáng",
                     "rhyme_group": "江阳", "tone": "平"}]},
            ],
            "passages": [{
                "code": "P1", "title": "段", "order": 1,
                "lines": [
                    {"code": "L1", "order": 1, "text": "秋水天长", "sense_code": "S1",
                     "required_tone": required},
                    {"code": "L2", "order": 2, "text": "独立斜阳", "sense_code": "S2",
                     "required_tone": "平"},
                ],
            }],
        }

    assert client.post("/api/acts", json=build_act("平")).status_code == 200
    ids = reading_code_to_id(client, "zhe-tone")
    # 先以平声读法 cháng 入账 v1 并发卡
    assert client.post("/api/senses/S1/decision",
                       json={"reading_id": ids["R1A"]}).status_code == 200
    assert client.post("/api/senses/S2/decision",
                       json={"reading_id": ids["R2"]}).status_code == 200
    assert client.post("/api/passages/P1/ledger", json={}).status_code == 200
    first = _switch(client, "P1")
    assert first.status_code == 200, first.text
    assert first.json()["card"]["card_number"] == "KA-0001"

    # 备卡时编校改谱：L1 句末改要求仄声（定音 cháng 与入账均保留）
    assert client.post("/api/acts", json=build_act("仄")).status_code == 200
    # 入账快照因档案变更需要重新确认（求解按当前平仄，cháng 不合仄 → 无解）
    reled = client.post("/api/passages/P1/ledger", json={})
    # 该分量当前已无解，重新入账被 no_solution 阻止，旧入账记录保留；
    # 此时换卡必须在卡面逐句核对中识别出不合平仄的入账读法。
    assert reled.status_code == 409
    assert reled.json()["error"] == "no_solution"

    blocked = _switch(client, "P1", card="KA-0001")
    assert blocked.status_code == 409
    b = blocked.json()
    assert b["error"] == "no_tone_matching_reading"
    assert b["blocked_lines"][0]["line_code"] == "L1"
    assert b["blocked_lines"][0]["reason"] == "tone_mismatch"
    assert b["blocked_lines"][0]["current_reading"]["reading_code"] == "R1A"
    assert b["blocked_lines"][0]["required_tone"] == "仄"
    # 没有新卡产生，旧当前卡照用
    cur = client.get("/api/acts/zhe-tone/cards/current").json()["card"]
    assert cur["card_number"] == "KA-0001"
    assert client.get("/api/acts/zhe-tone/cards").json()["count"] == 1

    # 编校把定音更正为仄声 zhǎng 并重新入账后，换卡恢复
    assert client.post("/api/senses/S1/decision",
                       json={"reading_id": ids["R1B"],
                             "action": "correct"}).status_code == 200
    ok_ledger = client.post("/api/passages/P1/ledger", json={})
    assert ok_ledger.status_code == 200
    ok = _switch(client, "P1", card="KA-0001")
    assert ok.status_code == 200, ok.text
    new_card = ok.json()["card"]
    assert new_card["card_number"] == "KA-0002"
    assert new_card["lines"][0]["reading"]["reading_code"] == "R1B"
    assert all(ln["tone_matches"] for ln in new_card["lines"])


# ---- 卡号校验：已换掉 / 不存在 / 该带没带 -----------------------------------

def test_switch_rejects_superseded_or_unknown_card_numbers(demo_client: TestClient):
    _ledger_all(demo_client)
    c1 = _switch(demo_client, "CD-01").json()["card"]
    c2 = _switch(demo_client, "CD-03", card="KA-0001").json()["card"]
    assert c2["card_number"] == "KA-0002"

    # 手里的卡号已被换掉 -> 409 card_superseded
    r = _switch(demo_client, "CD-01", card="KA-0001")
    assert r.status_code == 409
    assert r.json()["error"] == "card_superseded"
    assert r.json()["current_card"]["card_number"] == "KA-0002"
    assert r.json()["held_card"]["status"] == "replaced"

    # 不存在的卡号 -> 404 card_not_found
    r2 = _switch(demo_client, "CD-01", card="KA-9999")
    assert r2.status_code == 404
    assert r2.json()["error"] == "card_not_found"
    assert r2.json()["current_card"]["card_number"] == "KA-0002"

    # 已有当前卡却省略卡号 -> 409 current_card_required
    r3 = _switch(demo_client, "CD-01")
    assert r3.status_code == 409
    assert r3.json()["error"] == "current_card_required"

    # 全部被拒后当前卡仍是 KA-0002，没有多发卡
    cur = demo_client.get("/api/acts/zhe-chunyuan/cards/current").json()["card"]
    assert cur["card_number"] == "KA-0002"
    assert demo_client.get("/api/acts/zhe-chunyuan/cards").json()["count"] == 2


def test_card_numbers_are_scoped_per_act(client: TestClient, demo_client: TestClient):
    # demo_client 的 zhe-chunyuan 发一张卡
    _ledger_all(demo_client)
    _switch(demo_client, "CD-01")
    # 另一折没有卡：拿别折的卡号来换 -> 404 card_not_found
    payload = {
        "act_code": "zhe-other",
        "title": "另一折",
        "senses": [{"code": "OS1", "word": "风", "readings": [
            {"code": "OR1", "reading": "fēng", "rhyme_group": "中东", "tone": "平"}]}],
        "passages": [{"code": "OP1", "title": "段", "order": 1, "lines": [
            {"code": "OL1", "order": 1, "text": "春风", "sense_code": "OS1",
             "required_tone": "平"}]}],
    }
    assert client.post("/api/acts", json=payload).status_code == 200
    ids = reading_code_to_id(client, "zhe-other")
    client.post("/api/senses/OS1/decision", json={"reading_id": ids["OR1"]})
    client.post("/api/passages/OP1/ledger", json={})
    r = _switch(client, "OP1", card="KA-0001")
    assert r.status_code == 404 and r.json()["error"] == "card_not_found"
    # 省略卡号可在新折首发，新折卡号独立从 KA-0001 起编
    ok = _switch(client, "OP1")
    assert ok.status_code == 200
    assert ok.json()["card"]["card_number"] == "KA-0001"
    assert client.get("/api/cards/NO-CARD").status_code == 404


# ---- 新版入账：改发新版 / 保留当前卡 ---------------------------------------

def _make_two_reading_same_rhyme_act(client: TestClient) -> None:
    payload = {
        "act_code": "zhe-reissue",
        "title": "重新入账换发折",
        "senses": [
            {"code": "T1", "word": "花", "readings": [
                {"code": "TR1", "reading": "huā", "rhyme_group": "发花", "tone": "平"},
                {"code": "TR2", "reading": "huā（文读）", "rhyme_group": "发花",
                 "tone": "平"}]},
            {"code": "T2", "word": "纱", "readings": [
                {"code": "TR3", "reading": "shā", "rhyme_group": "发花", "tone": "平"}]},
        ],
        "passages": [{"code": "TP1", "title": "段", "order": 1, "lines": [
            {"code": "TL1", "order": 1, "text": "开遍花", "sense_code": "T1",
             "required_tone": "平"},
            {"code": "TL2", "order": 2, "text": "锁碧纱", "sense_code": "T2",
             "required_tone": "平"}]}],
    }
    assert client.post("/api/acts", json=payload).status_code == 200
    ids = reading_code_to_id(client, "zhe-reissue")
    client.post("/api/senses/T1/decision", json={"reading_id": ids["TR1"]})
    client.post("/api/senses/T2/decision", json={"reading_id": ids["TR3"]})
    assert client.post("/api/passages/TP1/ledger", json={}).status_code == 200


def test_reissue_new_version_when_ledger_advanced(client: TestClient):
    _make_two_reading_same_rhyme_act(client)
    first = _switch(client, "TP1")
    assert first.status_code == 200
    assert first.json()["card"]["ledger_version"] == 1

    # 编校更正 T1 -> TR2 并重新入账（v2）
    ids = reading_code_to_id(client, "zhe-reissue")
    assert client.post("/api/senses/T1/decision",
                       json={"reading_id": ids["TR2"], "action": "correct"}).status_code == 200
    reled = client.post("/api/passages/TP1/ledger", json={})
    assert reled.json()["ledger"]["version"] == 2

    # 默认 new_version：改发新版卡
    r = _switch(client, "TP1", card="KA-0001")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["reissued"] is True
    assert body["previous_card_number"] == "KA-0001"
    assert body["previous_ledger_version"] == 1
    assert body["target_ledger_version"] == 2
    new_card = body["card"]
    assert new_card["card_number"] == "KA-0002"
    assert new_card["ledger_version"] == 2
    line1 = new_card["lines"][0]
    assert line1["reading"]["reading_code"] == "TR2"
    # 旧卡转 replaced
    assert client.get("/api/cards/KA-0001").json()["status"] == "replaced"


def test_keep_current_policy_asks_prompter_to_retry(client: TestClient):
    _make_two_reading_same_rhyme_act(client)
    _switch(client, "TP1")
    ids = reading_code_to_id(client, "zhe-reissue")
    client.post("/api/senses/T1/decision",
                json={"reading_id": ids["TR2"], "action": "correct"})
    client.post("/api/passages/TP1/ledger", json={})

    blocked = _switch(client, "TP1", card="KA-0001",
                      reissue_policy="keep_current")
    assert blocked.status_code == 409
    b = blocked.json()
    assert b["error"] == "ledger_version_advanced"
    assert b["current_ledger_version"] == 1
    assert b["latest_ledger_version"] == 2
    assert b["current_card"]["card_number"] == "KA-0001"
    # 未换卡：仍是一张卡、当前卡不变
    assert client.get("/api/acts/zhe-reissue/cards").json()["count"] == 1
    cur = client.get("/api/acts/zhe-reissue/cards/current").json()["card"]
    assert cur["card_number"] == "KA-0001"

    # 提词员随后重试（默认改发新版）成功
    ok = _switch(client, "TP1", card="KA-0001")
    assert ok.status_code == 200
    assert ok.json()["card"]["card_number"] == "KA-0002"


# ---- 快照不可变：改词 / 重定音 / 重启 ---------------------------------------

def test_card_snapshot_survives_text_change_redecision_and_restart(
        client: TestClient, tmp_path):
    _make_two_reading_same_rhyme_act(client)
    first = _switch(client, "TP1").json()["card"]
    original_lines = first["lines"]
    assert original_lines[0]["text"] == "开遍花"
    assert original_lines[0]["reading"]["reading_code"] == "TR1"

    # 后来改词（同编号 upsert 改 text）并重定音
    payload = {
        "act_code": "zhe-reissue",
        "title": "重新入账换发折",
        "senses": [
            {"code": "T1", "word": "花", "readings": [
                {"code": "TR1", "reading": "huā", "rhyme_group": "发花", "tone": "平"},
                {"code": "TR2", "reading": "huā（文读）", "rhyme_group": "发花",
                 "tone": "平"}]},
            {"code": "T2", "word": "纱", "readings": [
                {"code": "TR3", "reading": "shā", "rhyme_group": "发花", "tone": "平"}]},
        ],
        "passages": [{"code": "TP1", "title": "段（改词后）", "order": 1, "lines": [
            {"code": "TL1", "order": 1, "text": "满园开遍花", "sense_code": "T1",
             "required_tone": "平"},
            {"code": "TL2", "order": 2, "text": "深院锁碧纱", "sense_code": "T2",
             "required_tone": "平"}]}],
    }
    assert client.post("/api/acts", json=payload).status_code == 200
    ids = reading_code_to_id(client, "zhe-reissue")
    client.post("/api/senses/T1/decision",
                json={"reading_id": ids["TR2"], "action": "correct"})
    client.post("/api/passages/TP1/ledger", json={})
    # 再发一张新卡（模拟后续换卡），旧卡 KA-0001 被替换
    second = _switch(client, "TP1", card="KA-0001").json()["card"]
    assert second["lines"][0]["text"] == "满园开遍花"

    # 重启服务（同库文件重建 app）后：两张卡快照各自保持换卡成功时的内容
    db_url = f"sqlite:///{client.db_path}"  # type: ignore[attr-defined]
    app2 = create_app(database_url=db_url)
    with TestClient(app2) as c2:
        old = c2.get("/api/cards/KA-0001").json()
        assert old["status"] == "replaced"
        assert old["lines"] == original_lines  # 旧卡仍是旧唱词、旧读法
        new = c2.get("/api/acts/zhe-reissue/cards/current").json()["card"]
        assert new["card_number"] == "KA-0002"
        assert new["lines"][0]["text"] == "满园开遍花"
        assert new["lines"][0]["reading"]["reading_code"] == "TR2"
