# MCP (/mcp): 認証、JSON-RPC の応答、3 つのツール
import base64
import os
import zlib

os.environ.pop("STORE", None)
os.environ.pop("PLAN_BUCKET", None)

import pytest

import app as app_module
import mcp_server
from conftest import read_fixture

TOKEN = "test-token"
HEAD = "::timelag=1\n::1st_boss=blue\n::2nd_boss=red\n::3rd_boss=green\n::Realm_boss=yellow\n::Alpha01=アリス\n::Alpha02=ボブ\n"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(app_module, "limiter", app_module.RateLimiter())
    monkeypatch.setenv("MCP_TOKEN", TOKEN)
    monkeypatch.delenv("PUBLIC_URL", raising=False)
    monkeypatch.delenv("K_SERVICE", raising=False)
    return app_module.app.test_client()


def rpc(client, method, params=None, id_=1, token=TOKEN):
    msg = {"jsonrpc": "2.0", "method": method}
    if id_ is not None:
        msg["id"] = id_
    if params is not None:
        msg["params"] = params
    return client.post("/mcp", json=msg, headers={"Authorization": "Bearer " + token} if token else {})


def call(client, name, **args):
    r = rpc(client, "tools/call", {"name": name, "arguments": args})
    assert r.status_code == 200
    res = r.json["result"]
    return res["content"][0]["text"], res["isError"]


def test_disabled_without_token(client, monkeypatch):
    monkeypatch.delenv("MCP_TOKEN")
    assert rpc(client, "ping").status_code == 404


@pytest.mark.parametrize("token", [None, "wrong"])
def test_unauthorized(client, token):
    r = rpc(client, "ping", token=token)
    assert r.status_code == 401
    assert r.headers["WWW-Authenticate"] == "Bearer"


def test_token_without_bearer_prefix(client):
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers={"Authorization": TOKEN})
    assert r.json["result"] == {}


def test_initialize_and_list(client):
    r = rpc(client, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
    res = r.json["result"]
    assert res["protocolVersion"] == "2025-06-18"
    assert res["serverInfo"]["name"] == "chartmaker"
    assert "get_rules" in res["instructions"]
    # 知らない版にはこちらの既定の版で答える
    assert rpc(client, "initialize", {"protocolVersion": "1999-01-01"}).json["result"]["protocolVersion"] == mcp_server.PROTOCOL_DEFAULT
    # 2026-07-28 の discover には答えず、クライアントに initialize へ切り替えさせる
    assert rpc(client, "server/discover").json["error"]["code"] == -32601
    names = [t["name"] for t in rpc(client, "tools/list").json["result"]["tools"]]
    assert names == ["get_rules", "simulate", "make_link"]


def test_notification_and_batch(client):
    assert rpc(client, "notifications/initialized", id_=None).status_code == 202
    r = client.post("/mcp", json=[{"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"jsonrpc": "2.0", "method": "notifications/initialized"}],
                    headers={"Authorization": "Bearer " + TOKEN})
    assert r.json == [{"jsonrpc": "2.0", "id": 1, "result": {}}]


def test_errors(client):
    assert rpc(client, "nope").json["error"]["code"] == -32601
    r = client.post("/mcp", data="{", content_type="application/json", headers={"Authorization": "Bearer " + TOKEN})
    assert r.status_code == 400 and r.json["error"]["code"] == -32700
    assert client.get("/mcp", headers={"Authorization": "Bearer " + TOKEN}).status_code == 405
    text, err = call(client, "nope")
    assert err and "不明なツール" in text


def test_get_rules(client):
    text, err = call(client, "get_rules")
    assert not err
    for part in ("ゲームのルール", "得点の計算方法", "作戦 txt の書式", "作戦の例", "ChartMaker で使うときの決まり"):
        assert part in text
    assert "<!--" not in text  # 書きかけのメモ (HTML コメント) は渡さない


def test_simulate(client):
    plan = HEAD + "Alpha01,1,1st_boss,30\nAlpha01,0,Realm_boss,40\nAlpha02,1,2nd_boss,30\nAlpha02,0,3rd_boss,30\n" \
                  "Alpha01,1,3rd_boss,30\n"
    text, err = call(client, "simulate", plan_text=plan)
    assert not err
    assert "到達 Lv" in text and "アリス (Alpha01)" in text
    # 3rd (05:33) が Realm (05:43) より先に倒れるので、Realm で 2 階に進む。アリスの 3rd は 2 階の戦闘
    assert "到達 Lv2 " in text
    assert " 1  00:00  00:32  00:32  05:33  05:43" in text


def test_simulate_reports_all_line_errors(client):
    plan = HEAD + "Alpha01,1,4th_boss,30\nAlpha01,x,1st_boss,30\nAlpha02,-5,1st_boss,30\nAlpha02,0,2nd_boss,30,1.5\n"
    text, err = call(client, "simulate", plan_text=plan)
    assert not err  # 検証結果としてのエラーはツールの失敗ではない
    assert "エラー 4 件" in text
    for n in (8, 9, 10, 11):
        assert "{} 行目".format(n) in text


def test_simulate_missing_color(client):
    text, _ = call(client, "simulate", plan_text="Alpha01,1,1st_boss,30\n")
    assert "属性色" in text


def test_simulate_dead_sortie_and_overrun(client):
    # ボブの 1st はアリスが 00:32 に倒した後の出撃。アリスの最後の戦闘は 60:00 を過ぎる
    plan = HEAD + "Alpha01,1,1st_boss,30\nAlpha01,3000,2nd_boss,300\nAlpha02,40,1st_boss,30\n"
    text, _ = call(client, "simulate", plan_text=plan)
    assert "撃破後の出撃: ボブ (Alpha02) の 00:40 1st_boss" in text
    assert "60:00 を過ぎて終わります" in text


def test_simulate_free_slots(client):
    # 1 回だけ出撃: クールタイム明けの 05:02 から 301 秒ごとに 55:12 まで、あと 11 回出撃して 60:00 までに終えられる
    text, _ = call(client, "simulate", plan_text=HEAD + "Alpha01,1,1st_boss,30\n", show_battles=True)
    assert "アリス (Alpha01): 1 回 (0) / 50,000 / 空き 11 [05:02–60:00]" in text
    assert "Alpha01 00:01–00:32 1st_boss 30 1.0 Lv1 50,000" in text


def test_simulate_fixture_matches_detail(client):
    plan = read_fixture("plan_full.txt")
    text, err = call(client, "simulate", plan_text=plan)
    d = client.post("/api/detail", json={"text": plan}).json["detail"]
    assert not err
    assert "予定スコア {:,}".format(sum(x["est_score"] for x in d)) in text


def test_make_link_round_trip(client):
    plan = HEAD + "Alpha01,1,1st_boss,30\n"
    text, err = call(client, "make_link", plan_text=plan)
    assert not err
    url = text.splitlines()[1]
    assert url.startswith("http://localhost/#plan=")
    code = url.split("#plan=")[1]
    data = base64.urlsafe_b64decode(code + "=" * (-len(code) % 4))
    assert zlib.decompress(data, -15).decode("utf-8") == plan


def test_make_link_public_url(client, monkeypatch):
    monkeypatch.setenv("K_SERVICE", "chartmaker")
    text, _ = call(client, "make_link", plan_text=HEAD + "Alpha01,1,1st_boss,30\n")
    assert text.splitlines()[1].startswith("https://localhost/#plan=")
    monkeypatch.setenv("PUBLIC_URL", "https://example.test")
    text, _ = call(client, "make_link", plan_text=HEAD + "Alpha01,1,1st_boss,30\n")
    assert text.splitlines()[1].startswith("https://example.test/#plan=")


def test_make_link_refuses_errors(client):
    text, err = call(client, "make_link", plan_text=HEAD + "Alpha01,1,4th_boss,30\n")
    assert err and "simulate" in text
    text, err = call(client, "make_link", plan_text="")
    assert err and "空" in text


def test_rate_limit(client, monkeypatch):
    monkeypatch.setattr(mcp_server, "LIMIT_MCP", (2, 60))
    assert rpc(client, "ping").status_code == 200
    assert rpc(client, "ping").status_code == 200
    assert rpc(client, "ping").status_code == 429
