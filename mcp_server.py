# ChartMaker の MCP サーバー (リモート MCP、Streamable HTTP、ステートレス)
# Claude などの AI クライアントから、ルールの参照・作戦の検証・エディタで開くリンクの作成を呼べるようにする。
# AI の推論はユーザーのアカウントで動き、このサーバーは計算だけをする。作戦は保存しない。
#
# 認証は固定のトークン (環境変数 MCP_TOKEN) だけ。未設定なら /mcp は 404 で、公開しない。
# クライアントは Authorization: Bearer <MCP_TOKEN> を付けて呼ぶ。
import base64
import hmac
import json
import os
import re
import zlib

from flask import jsonify, request

from ChartLib import BASE_DIR, BOSSES, REGULAR_BOSSES, COOL_TIME, MAX_PLAYERS, parse, split_action, calc_level, generate_detail

CHART_SEC = 3600
SERVER_NAME = "chartmaker"
SERVER_VERSION = "0.1.0"
# 対応するプロトコルの版 (initialize で始める版)。2026-07-28 の server/discover には答えない (Method not found) ので、
# 新しいクライアントは initialize に切り替えて、この版で話す
PROTOCOL_VERSIONS = ("2025-03-26", "2025-06-18", "2025-11-25")
PROTOCOL_DEFAULT = "2025-06-18"
LIMIT_MCP = (120, 60)  # トークンごとの回数制限 (回数, 秒)。Claude からのリクエストは共通の IP から来るので IP では数えない
RULES_DIR = os.path.join(BASE_DIR, ".claude", "skills", "raid-plan")
RULE_FILES = ("references/rules.md", "references/scoring.md", "references/strategy.md", "references/format.md")
EXAMPLE_FILE = "examples/sample.txt"
SHARE_PREFIX_TEXT = "#plan="  # web/app.js の SHARE_PREFIX_TEXT と同じ (txt を deflate-raw して base64url)
REGULAR_SEC = 30  # 空き枠の数え方: 最後のクールタイム明けから 30 秒の戦闘が入るなら 1 枠

INSTRUCTIONS = """\
ChartMaker は、ゲームのレイド (60 分) の作戦を作るツールです。作戦はテキスト (作戦 txt) で、誰がいつどのボスに出撃するかを書きます。
作戦を作るときは次の順で進めてください。
1. 最初に get_rules を呼び、ルール・得点・定石・txt の書式を読む。
2. ユーザーの条件 (参加者、強さ、Realm の担当、遅刻・早退、要望) を聞く。足りないものはまとめて 1 回で聞く。
3. 作戦 txt を書き、simulate で検証する。エラーと警告がなくなるまで直し、空き枠を減らしてスコアを上げる案を何度か試して比べる。
4. 仕上がったら make_link でエディタのリンクを作り、予定スコア・到達 Lv・要点と一緒にユーザーに渡す。
スコアや階層は simulate の結果だけを根拠にし、自分で計算した値を出さないでください。作戦 txt の全文は、ユーザーに求められたときだけ見せてください。
"""

TOOLS = [
    {
        "name": "get_rules",
        "title": "ルールと書式",
        "description": "作戦を作る前に必ず読む資料: ゲームのルール (階層の進み方、クールタイム)、得点の式、作戦の定石、作戦 txt の書式、作戦の例。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "simulate",
        "title": "作戦の検証",
        "description": "作戦 txt を ChartMaker と同じ計算で検証し、エラー、警告 (撃破後の出撃、時間外の戦闘など)、予定スコア、到達 Lv、"
                       "各階の撃破時刻、プレイヤーごとの出撃数と空き枠を返す。作戦を書いたり直したりするたびに呼ぶ。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "plan_text": {"type": "string", "description": "作戦 txt の全文"},
                "show_battles": {"type": "boolean", "description": "true なら全戦闘の一覧 (出撃時刻、Lv、得点) も返す。既定は false"},
            },
            "required": ["plan_text"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "make_link",
        "title": "エディタで開くリンク",
        "description": "作戦 txt を ChartMaker のエディタで開く URL を作る。ユーザーはリンクを開くだけで作戦を確認し、画像生成や共有ができる。"
                       "エラーのある作戦では作れないので、先に simulate でエラーをなくす。",
        "inputSchema": {
            "type": "object",
            "properties": {"plan_text": {"type": "string", "description": "作戦 txt の全文"}},
            "required": ["plan_text"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "idempotentHint": True, "openWorldHint": False},
    },
]


class ToolError(Exception):
    """ツールの入力の誤り。JSON-RPC のエラーではなく、isError の結果として AI に返す"""


def clock(sec):
    if sec is None:
        return "--:--"
    return "{}{:02d}:{:02d}".format("-" if sec < 0 else "", abs(sec) // 60, abs(sec) % 60)


def strip_comments(md):
    return re.sub(r"\n?<!--.*?-->", "", md, flags=re.S)


def rules_text():
    parts = []
    for name in RULE_FILES + (EXAMPLE_FILE,):
        path = os.path.join(RULES_DIR, name)
        try:
            with open(path, encoding="utf-8") as f:
                body = f.read()
        except OSError:
            continue
        if name == EXAMPLE_FILE:
            body = "# 作戦の例 (架空のプレイヤー)\n\n```text\n{}```".format(body)
        parts.append(strip_comments(body).strip())
    parts.append("""# ChartMaker で使うときの決まり

- ボスの属性色 (`::1st_boss=` など 4 つ) は必須。ユーザーの指定がなければ 1st=blue、2nd=red、3rd=green、Realm=yellow にする。
- `::timelag=` はユーザーの指定がなければ 1 にする (ChartMaker の新しい作戦と同じ)。
- プレイヤーは最大 {max} 人。ID は `<チーム名><2 文字>` で、チーム名は {teams} のどれかにすると表の上にチーム名と色が出る (例: `Alpha01`)。表示名は `::Alpha01=アリス` のように書く。
- 作戦は 0–{sec} 秒。最後の戦闘も {sec} 秒までに終える。
- simulate の「撃破後の出撃」は、ボスが倒れた後に出撃する戦闘で、計算上は得点に入るが実際には出撃できない。なくすこと。""".format(
        max=MAX_PLAYERS, sec=CHART_SEC, teams="、".join(t for t in team_names() if t != "Shadow")))
    return "\n\n".join(parts)


def team_names():
    with open(os.path.join(BASE_DIR, "config.json"), encoding="utf-8") as f:
        return list(json.load(f)["team"]["team_color"])


# ---------------------------------------------------------------- 検証

def check_lines(text):
    """ChartLib.parse は最初の誤りで止まるので、先に全行を見て誤りをまとめて返す"""
    errors = []
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip("\r\n")
        if line.startswith("#") or line.startswith("::") or len(line.split(",")) <= 1:
            continue
        item, _, _ = split_action(line)
        if len(item) < 5 or item[2] not in BOSSES:
            errors.append("{} 行目: 形式が違います (ID,待ち秒,ボス,戦闘秒[,割合]): {}".format(n, line))
            continue
        try:
            wait, sec, rate = int(item[1]), int(item[3]), float(item[4])
        except ValueError:
            errors.append("{} 行目: 数値が読めません: {}".format(n, line))
            continue
        if wait < 0:
            errors.append("{} 行目: 待ち秒が負です (前の出撃のクールタイム中に出撃している): {}".format(n, line))
        if sec < 1:
            errors.append("{} 行目: 戦闘秒は 1 以上にしてください: {}".format(n, line))
        if not 0 <= rate <= 1:
            errors.append("{} 行目: 割合は 0–1 にしてください: {}".format(n, line))
    return errors


def analyze(text, validate, load_config):
    """作戦 txt を ChartLib で計算し、AI が読む要約を dict で返す"""
    errors = check_lines(text)
    if errors:
        return {"errors": errors}
    try:
        commands, constants = parse(text.splitlines(True))
    except Exception as e:
        return {"errors": ["構文エラー: {}".format(e)]}
    if not commands:
        return {"errors": ["行動行が 1 行もありません"]}
    try:
        setting = validate(commands, constants, load_config(), check_images=False)
    except Exception as e:  # app.InputError
        return {"errors": [str(e)]}
    timelag = int(setting["timelag"])
    detail = generate_detail(commands, setting)
    floor_time, clear = calc_level(commands, timelag, COOL_TIME)

    warnings = []
    for i, d in enumerate(detail):
        who = "{} ({})".format(d["player_name"], d["raw_name"])
        if d["battle_end"] > CHART_SEC:
            warnings.append("{} の {} {} の戦闘が {} を過ぎて終わります ({})".format(who, clock(d["push_start"]), d["action"], clock(CHART_SEC), clock(d["battle_end"])))
        if d["level"] < 1:
            warnings.append("{} の {} {} は 1 階が始まる前の戦闘として数えられます (出撃 0 秒の 1st/2nd/3rd は 1 階に数えない)".format(who, clock(d["push_start"]), d["action"]))
            continue
        kill = clear[d["level"]][d["action"]] if d["level"] < len(clear) else None
        if kill is not None and d["push_start"] >= kill:
            warnings.append("撃破後の出撃: {} の {} {} (Lv{}) は、そのボスが {} に倒れた後の出撃です".format(
                who, clock(d["push_start"]), d["action"], d["level"], clock(kill)))

    floors = []
    for f in range(1, len(clear)):
        c = clear[f]
        if all(c[b] is None for b in BOSSES):
            break
        floors.append({"floor": f, "open": clear[f - 1]["Realm_boss"], **{b: c[b] for b in BOSSES}})

    blen = timelag + COOL_TIME
    players = []
    for raw in dict.fromkeys(d["raw_name"] for d in detail):
        mine = sorted((d for d in detail if d["raw_name"] == raw), key=lambda d: d["push_start"])
        ready, slots, gaps = 0, 0, []
        for d in mine:
            k = max(0, (d["push_start"] - ready) // blen)
            if k:
                slots += k
                gaps.append("{}–{}".format(clock(ready), clock(d["push_start"])))
            ready = d["push_start"] + blen
        tail = CHART_SEC - timelag - REGULAR_SEC - ready
        if tail >= 0:
            k = tail // blen + 1
            slots += k
            gaps.append("{}–{}".format(clock(ready), clock(CHART_SEC)))
        players.append({
            "id": raw, "name": mine[0]["player_name"], "sorties": len(mine),
            "realm": sum(d["action"] == "Realm_boss" for d in mine),
            "score": sum(d["est_score"] for d in mine), "free_slots": slots, "gaps": gaps,
        })
    if len(players) > MAX_PLAYERS:
        warnings.append("プレイヤーが {} 人います (最大 {} 人)".format(len(players), MAX_PLAYERS))

    return {
        "errors": [], "warnings": warnings,
        "est_score": sum(d["est_score"] for d in detail), "max_score": sum(d["score"] for d in detail),
        "max_level": max(d["level"] for d in detail), "battles": len(detail), "timelag": timelag,
        "floors": floors, "players": players, "detail": detail,
    }


def report(r, show_battles=False):
    if r["errors"]:
        return "エラー {} 件 (直してからもう一度 simulate してください)\n".format(len(r["errors"])) + \
            "\n".join("- " + e for e in r["errors"])
    out = ["予定スコア {:,} (全員が倒し切った場合 {:,}) / 到達 Lv{} / {} 戦 / {} 人 / timelag {}".format(
        r["est_score"], r["max_score"], r["max_level"], r["battles"], len(r["players"]), r["timelag"])]
    out.append("警告 {} 件".format(len(r["warnings"])) if r["warnings"] else "警告なし")
    out += ["- " + w for w in r["warnings"]]
    out.append("\n階  開始   1st    2nd    3rd    Realm")
    for f in r["floors"]:
        out.append("{:>2}  {}  ".format(f["floor"], clock(f["open"])) + "  ".join(clock(f[b]) for b in BOSSES))
    out.append("\nプレイヤー: 出撃 (Realm) / 得点 / 空き枠 (クールタイム明けから次の出撃まで、出撃を足せる回数)")
    for p in r["players"]:
        out.append("{} ({}): {} 回 ({}) / {:,} / 空き {}{}".format(
            p["name"], p["id"], p["sorties"], p["realm"], p["score"], p["free_slots"],
            " [{}]".format(", ".join(p["gaps"])) if p["gaps"] else ""))
    if show_battles:
        out.append("\n戦闘: プレイヤー 出撃–終了 ボス 戦闘秒 割合 Lv 得点")
        for d in sorted(r["detail"], key=lambda d: (d["push_start"], d["raw_name"])):
            out.append("{} {}–{} {} {} {} Lv{} {:,}".format(d["raw_name"], clock(d["push_start"]), clock(d["battle_end"]),
                                                        d["action"], d["play_time"], d["score_rate"], d["level"], d["est_score"]))
    return "\n".join(out)


def share_hash(text):
    c = zlib.compressobj(9, zlib.DEFLATED, -15)  # web/app.js の CompressionStream("deflate-raw") と同じ形式
    data = c.compress(text.encode("utf-8")) + c.flush()
    return SHARE_PREFIX_TEXT + base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def public_url():
    url = os.environ.get("PUBLIC_URL", "").strip() or request.url_root
    # Cloud Run の内側では http に見えるので https に直す
    if os.environ.get("K_SERVICE") and url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    return url.rstrip("/") + "/"


# ---------------------------------------------------------------- JSON-RPC

def rpc_result(id_, result):
    return {"jsonrpc": "2.0", "id": id_, "result": result}


def rpc_error(id_, code, message):
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}}


def server_info(version):
    return {
        "protocolVersion": version,
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": {"name": SERVER_NAME, "title": "ChartMaker", "version": SERVER_VERSION},
        "instructions": INSTRUCTIONS,
    }


def register(app, validate, load_config, get_limiter, max_text, too_many):
    """app に /mcp を足す。validate / load_config / get_limiter (RateLimiter を返す) は app.py のもの"""

    def call_tool(name, args):
        if not isinstance(args, dict):
            raise ToolError("arguments はオブジェクトにしてください")
        if name == "get_rules":
            return rules_text()
        if name not in ("simulate", "make_link"):
            raise ToolError("不明なツールです: {}".format(name))
        text = args.get("plan_text")
        if not isinstance(text, str) or not text.strip():
            raise ToolError("plan_text が空です")
        if len(text) > max_text:
            raise ToolError("plan_text が大きすぎます")
        r = analyze(text, validate, load_config)
        if name == "simulate":
            return report(r, bool(args.get("show_battles")))
        if r["errors"]:
            raise ToolError("エラーのある作戦はリンクにできません。simulate で直してください。\n" + report(r))
        url = public_url() + share_hash(text)
        return "エディタで開くリンク:\n{}\n\n予定スコア {:,} / 到達 Lv{} / {} 戦 / 警告 {} 件".format(
            url, r["est_score"], r["max_level"], r["battles"], len(r["warnings"]))

    def handle(msg):
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            return rpc_error(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid Request")
        method, id_ = msg["method"], msg.get("id")
        params = msg.get("params") or {}
        if "id" not in msg:  # 通知 (notifications/initialized など) には応答しない
            return None
        if method == "initialize":
            v = params.get("protocolVersion") if isinstance(params, dict) else None
            return rpc_result(id_, server_info(v if v in PROTOCOL_VERSIONS else PROTOCOL_DEFAULT))
        if method == "ping":
            return rpc_result(id_, {})
        if method == "tools/list":
            return rpc_result(id_, {"tools": TOOLS})
        if method == "tools/call":
            if not isinstance(params, dict):
                return rpc_error(id_, -32602, "Invalid params")
            try:
                text = call_tool(params.get("name"), params.get("arguments") or {})
                return rpc_result(id_, {"content": [{"type": "text", "text": text}], "isError": False})
            except ToolError as e:
                return rpc_result(id_, {"content": [{"type": "text", "text": str(e)}], "isError": True})
        if method in ("resources/list", "prompts/list"):
            return rpc_result(id_, {method.split("/")[0]: []})
        return rpc_error(id_, -32601, "Method not found: {}".format(method))

    def authorized():
        token = os.environ.get("MCP_TOKEN", "")
        got = request.headers.get("Authorization", "")
        if got[:7].lower() == "bearer ":
            got = got[7:]
        return bool(token) and hmac.compare_digest(got.strip().encode(), token.encode())

    @app.route("/mcp", methods=["GET", "POST", "DELETE"])
    def mcp():
        if not os.environ.get("MCP_TOKEN"):
            return jsonify(error="not found"), 404
        if not authorized():
            return jsonify(error="unauthorized"), 401, {"WWW-Authenticate": "Bearer"}
        if request.method != "POST":
            # ステートレスなのでサーバーからの通知の流れ (GET) もセッションの終了 (DELETE) もない
            return "", 405, {"Allow": "POST"}
        if not get_limiter().allow(("mcp", "token"), *LIMIT_MCP):
            raise too_many()
        try:
            body = json.loads(request.get_data(as_text=True))
        except ValueError:
            return jsonify(rpc_error(None, -32700, "Parse error")), 400
        if isinstance(body, list):  # 古い版の一括リクエスト
            out = [r for r in (handle(m) for m in body) if r is not None]
            return (jsonify(out), 200) if out else ("", 202)
        out = handle(body)
        return (jsonify(out), 200) if out is not None else ("", 202)
