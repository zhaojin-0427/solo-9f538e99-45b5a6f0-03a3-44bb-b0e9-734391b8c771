#!/usr/bin/env python3
"""对正在运行的审音 API 做“合排提词卡”端到端走查（仅用标准库）。

前提：服务已启动且使用全新数据库并已灌入演示数据（容器入口或
`DATABASE_URL=... python -m app.seed --reset` 后启动 uvicorn）。

用法：
    python3 scripts/card_walkthrough.py [BASE_URL]
默认 BASE_URL=http://127.0.0.1:8000

走查叙事（对应任务书）：
  编校补齐定音并入账三段 -> 提词员无卡号首换 CD-01 成功 -> 按句核对卡面
  -> 换 CD-03（旧卡替换）-> 用过时卡号被拒 -> 未入账唱段换卡受阻
  -> 备卡时更正定音致入账过期，换卡受阻且当前卡照用 -> 重新入账后改发新版
  -> 再改词/重定音并发新卡 -> 查询旧卡与当前卡，快照各自不变。
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from typing import Any

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"

PASS = 0
FAIL = 0


def call(method: str, path: str, body: dict[str, Any] | None = None,
         expect: int | None = None) -> tuple[int, dict[str, Any]]:
    url = f"{BASE}{path}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url, data=data, method=method,
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            status, raw = resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read().decode("utf-8")
    try:
        parsed = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        parsed = {"_raw": raw}
    if expect is not None and status != expect:
        check(f"{method} {path} 状态码 {expect}", False, f"实际 {status}: {raw[:400]}")
    return status, parsed


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL += 1
        print(f"  ❌ {name} {detail}")


def wait_health() -> None:
    import time
    for _ in range(60):
        try:
            status, body = call("GET", "/health")
            if status == 200 and body.get("status") == "ok":
                print(f"服务就绪：{BASE}\n")
                return
        except Exception:
            pass
        time.sleep(1)
    raise SystemExit(f"服务 {BASE} 60 秒内未就绪")


def switch(passage: str, card: str | None = None, **extra) -> tuple[int, dict[str, Any]]:
    body: dict[str, Any] = {"passage_code": passage}
    if card is not None:
        body["current_card_number"] = card
    body.update(extra)
    return call("POST", "/api/cards/switch", body)


def main() -> int:
    wait_health()

    _, acts = call("GET", "/api/acts")
    codes = {a["act_code"] for a in acts} if isinstance(acts, list) else set()
    check("演示折 zhe-chunyuan 已录入", "zhe-chunyuan" in codes, str(codes))
    if "zhe-chunyuan" not in codes:
        print("请先运行：python -m app.seed --reset（或使用 docker compose 启动）")
        return 1

    def rid(act: str, code: str) -> int:
        detail = call("GET", f"/api/acts/{act}")[1]
        for sense in detail["senses"]:
            for rd in sense["readings"]:
                if rd.get("reading_code") == code:
                    return rd["reading_id"]
        raise KeyError(code)

    # 1) 编校备卡：补 XING 定音，三段全部入账
    xing_ok = rid("zhe-chunyuan", "RD-XING-XING")
    st, dec = call("POST", "/api/senses/YX-XING-01/decision",
                   {"reading_id": xing_ok, "action": "confirm",
                    "reviewer": "编校甲"}, expect=200)
    check("补齐 YX-XING-01 定音 xíng",
          dec.get("decision", {}).get("reading_code") == "RD-XING-XING", str(dec)[:200])
    for pc, rhyme in (("CD-01", "中东"), ("CD-02", "中东"), ("CD-03", "发花")):
        st, led = call("POST", f"/api/passages/{pc}/ledger",
                       {"reviewer": "编校甲"}, expect=200)
        check(f"{pc} 入账成功（{rhyme}）", led.get("rhyme_group") == rhyme, str(led)[:200])

    # 2) 首换 CD-01：折内无卡，省略卡号
    st, sw = switch("CD-01", reviewer="提词员", expect=200)
    card1 = sw.get("card", {})
    check("首换成功且卡号 KA-0001", card1.get("card_number") == "KA-0001", str(sw)[:300])
    check("首换 reissued=false、无前卡",
          sw.get("reissued") is False and sw.get("previous_card_number") is None)
    check("卡面按句序两句、带唱词与入账读法",
          [ln["order"] for ln in card1.get("lines", [])] == [1, 2]
          and card1["lines"][0]["text"] == "曲径寻芳缓缓行"
          and card1["lines"][0]["reading"]["reading_code"] == "RD-XING-XING"
          and card1["lines"][0]["tone_matches"] is True
          and card1["lines"][1]["reading"]["reading_code"] == "RD-FENG-FENG",
          str(card1)[:400])

    # 3) GET 当前卡内容一致
    _, cur = call("GET", "/api/acts/zhe-chunyuan/cards/current", expect=200)
    check("GET 当前卡返回 KA-0001 同一快照",
          cur.get("card", {}).get("card_number") == "KA-0001"
          and cur["card"]["lines"] == card1["lines"])

    # 4) 换到 CD-03：旧卡替换
    st, sw2 = switch("CD-03", card="KA-0001", expect=200)
    card2 = sw2.get("card", {})
    check("换卡 CD-03 发 KA-0002（发花）",
          card2.get("card_number") == "KA-0002" and card2.get("rhyme_group") == "发花",
          str(sw2)[:300])
    _, old = call("GET", "/api/cards/KA-0001", expect=200)
    check("旧卡 KA-0001 已转 replaced", old.get("status") == "replaced")

    # 5) 手里卡号已被换掉 -> 拒绝
    st, blocked = switch("CD-01", card="KA-0001", expect=409)
    check("过时卡号换卡被拒 card_superseded",
          blocked.get("error") == "card_superseded"
          and blocked.get("current_card", {}).get("card_number") == "KA-0002",
          str(blocked)[:300])
    st, unknown = switch("CD-01", card="KA-9999", expect=404)
    check("不存在卡号返回 card_not_found", unknown.get("error") == "card_not_found")
    st, no_num = switch("CD-01", expect=409)
    check("有当前卡却省略卡号被拒 current_card_required",
          no_num.get("error") == "current_card_required")

    # 6) 未入账唱段（无解折 CD-X1 从未入账）换卡受阻
    st, not_led = switch("CD-X1")
    check("未入账唱段换卡受阻 passage_not_ledgered",
          st == 409 and not_led.get("error") == "passage_not_ledgered",
          str(not_led)[:300])
    # 别折的卡号拿到本折使用：先按卡号校验拒绝（404 card_not_found）
    st, cross = switch("CD-X1", card="KA-0002", expect=404)
    check("跨折使用卡号被拒 card_not_found", cross.get("error") == "card_not_found")

    # 7) 备卡更正 CD-03 分量定音 -> 入账过期 -> 换卡受阻、当前卡照用
    st, cor = call(
        "POST", "/api/senses/YX-HUA-01/decision",
        {"reading": {"code": "RD-HUA-ALT", "reading": "huā（又读）",
                     "rhyme_group": "发花", "tone": "平"},
         "action": "correct", "reviewer": "编校乙"}, expect=200)
    check("备卡时更正 YX-HUA-01 读法成功",
          cor.get("decision", {}).get("reading_code") == "RD-HUA-ALT", str(cor)[:200])
    st, stale_block = switch("CD-03", card="KA-0002", expect=409)
    check("入账过期换卡受阻 ledger_stale 且回带当前卡",
          stale_block.get("error") == "ledger_stale"
          and stale_block.get("current_card", {}).get("card_number") == "KA-0002",
          str(stale_block)[:300])

    # 8) 重新入账（v2）后换卡：默认改发新版
    st, reled = call("POST", "/api/passages/CD-03/ledger",
                     {"reviewer": "编校乙"}, expect=200)
    check("重新入账版本升到 v2、stale 清除",
          reled.get("ledger", {}).get("version") == 2
          and reled.get("ledger", {}).get("stale") is False, str(reled)[:200])
    st, sw3 = switch("CD-03", card="KA-0002", expect=200)
    card3 = sw3.get("card", {})
    check("改发新版卡 KA-0003（reissued=true）",
          sw3.get("reissued") is True
          and sw3.get("previous_card_number") == "KA-0002"
          and card3.get("card_number") == "KA-0003"
          and card3.get("ledger_version") == 2, str(sw3)[:300])
    hua_line = next((ln for ln in card3.get("lines", [])
                     if ln.get("sense_code") == "YX-HUA-01"), {})
    check("新卡卡面带更正后的入账读法 RD-HUA-ALT",
          hua_line.get("reading", {}).get("reading_code") == "RD-HUA-ALT",
          str(hua_line)[:300])

    # 9) 再制造一次新版入账，用 keep_current 策略：保留当前卡并请重试
    call("POST", "/api/senses/YX-HUA-01/decision",
         {"reading_code": "RD-HUA-HUA", "action": "correct",
          "reviewer": "编校乙"}, expect=200)
    call("POST", "/api/passages/CD-03/ledger", {"reviewer": "编校乙"}, expect=200)
    st, keep = switch("CD-03", card="KA-0003",
                      reissue_policy="keep_current", expect=409)
    check("keep_current 保留当前卡 ledger_version_advanced",
          keep.get("error") == "ledger_version_advanced"
          and keep.get("current_card", {}).get("card_number") == "KA-0003"
          and keep.get("latest_ledger_version") == 3, str(keep)[:300])
    _, listed = call("GET", "/api/acts/zhe-chunyuan/cards", expect=200)
    check("保留策略下未多发卡（仍 3 张，当前 KA-0003）",
          listed.get("count") == 3 and listed.get("current_card_number") == "KA-0003",
          str(listed)[:300])

    # 10) 提词员重试 -> 改发 v3 新卡
    st, sw4 = switch("CD-03", card="KA-0003", expect=200)
    check("重试后发 KA-0004", sw4.get("card", {}).get("card_number") == "KA-0004",
          str(sw4)[:200])

    # 11) 历史卡快照不可变：KA-0003 仍记录 RD-HUA-ALT、KA-0002 是最初 huā
    _, c3 = call("GET", "/api/cards/KA-0003", expect=200)
    c3_hua = next((ln for ln in c3.get("lines", [])
                   if ln.get("sense_code") == "YX-HUA-01"), {})
    check("历史卡 KA-0003 快照保留换卡时读法 RD-HUA-ALT",
          c3_hua.get("reading", {}).get("reading_code") == "RD-HUA-ALT",
          str(c3)[:300])
    _, c2 = call("GET", "/api/cards/KA-0002", expect=200)
    c2_hua = next((ln for ln in c2.get("lines", [])
                   if ln.get("sense_code") == "YX-HUA-01"), {})
    check("历史卡 KA-0002 快照保留最早读法 RD-HUA-HUA",
          c2_hua.get("reading", {}).get("reading_code") == "RD-HUA-HUA",
          str(c2)[:300])
    _, final_cur = call("GET", "/api/acts/zhe-chunyuan/cards/current", expect=200)
    check("当前卡为 KA-0004",
          final_cur.get("card", {}).get("card_number") == "KA-0004")

    print(f"\n走查结果：{PASS} 通过，{FAIL} 失败")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
