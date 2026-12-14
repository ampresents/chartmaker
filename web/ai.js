"use strict";
// AI で作戦を作る (β)。ユーザーがいつも使っているチャット AI (ChatGPT など) に依頼文を貼り、AI が会話で聞き取った条件を
// JSON で返してもらい、それを自動作成 (auto.js) の設定として読み込んで作戦を組む。AI の呼び出しはユーザーのアカウントで行い、
// このサイトは依頼文を作ることと、返答を読むことだけをする (サーバーは変えない)。
// auto.js の後に読み込む。トップレベルの名前は ai / AI_ で始める。

const AI_FORMAT = "auto-v1";
const AI_CHAT_URL = "https://chatgpt.com/";
// 強さの言葉と % の目安 [言葉, 撃破役 kill, 稼ぎ役 grind, Lv21 以降 top]。依頼文に載せ、AI はこれで言葉を % にする
const AI_LEVELS = [
  ["とても強い", 80, 100, 100],
  ["強い", 65, 100, 100],
  ["普通", 50, 100, 90],
  ["控えめ", 35, 85, 70],
  ["弱い", 20, 70, 50],
];
const AI_SETTINGS = [  // settings で変えられる秒数 [キー, 最小, 最大]
  ["killSec", 1, MAX_BATTLE], ["grindSec", 1, MAX_BATTLE], ["topSec", 1, MAX_BATTLE], ["margin", 0, 60],
];

let aiErrors = [];  // 直前の読み込みで見つかった問題 (修正依頼に使う)

// ---------------------------------------------------------------- 依頼文

// 名前のある列の、保存済みの自動作成の設定を返答と同じ形式で返す。名前のある人がいなければ null
function aiCurrent() {
  const named = state.players.filter((p) => p.name);
  if (!named.length) return null;
  const s = autoLoad();
  return {
    chartmaker: AI_FORMAT,
    players: named.map((p) => {
      const [kill, grind, top] = s.power[p.id] || AUTO_POWER;
      const [from, to] = autoAvailOf(s, p.id);
      return { name: p.name, realm: autoTierOf(s, p.id), kill, grind, top, from: +(from / 60).toFixed(2), to: +(to / 60).toFixed(2) };
    }),
  };
}

function aiPrompt() {
  const cur = aiCurrent();
  const levels = AI_LEVELS.map(([w, k, g, t]) => `| ${w} | ${k} | ${g} | ${t} |`).join("\n");
  return `あなたは、ゲームのレイドの作戦作りを手伝うアシスタントです。私と会話して条件を聞き取り、作戦作成ツール「ChartMaker」の自動作成に入れる設定を JSON で作ってください。出撃の時刻表は ChartMaker が計算するので、あなたが作る必要はありません。

## 進め方
1. 最初に、次のことをまとめて 1 回で質問してください。${cur ? "下に「前回の設定」があるので、それをもとに変更点だけ聞けば十分です。" : ""}
   - 参加するプレイヤーの名前 (最大 20 人)
   - 各プレイヤーの強さ (言葉でも % でもよい)
   - 各プレイヤーが Realm ボスをどの階層まで担当できるか
   - 遅れて来る人、途中で抜ける人がいれば、その時間
2. 答えがない項目は既定値を使い、そのことを一言伝えてください。質問を何度も重ねないでください。
3. 次の形式の JSON を、1 つのコードブロック (\`\`\`json) で出力してください。その後に、各プレイヤーの設定を 1 行ずつ短く説明してください。
4. 私が直してほしいと言ったときや、ChartMaker からの修正依頼を貼ったときは、直した JSON の全体をもう一度出力してください。

## JSON の形式
\`\`\`json
{"chartmaker": "${AI_FORMAT}", "players": [
  {"name": "アリス", "realm": 3, "kill": 50, "grind": 100, "top": 90, "from": 0, "to": 60}
]}
\`\`\`
- name: プレイヤー名 (必須、重複しないこと)
- realm: Realm ボスを担当できる範囲。0 = 担当しない (1st / 2nd / 3rd だけ)、1 = Lv10 まで、2 = Lv20 まで、3 = Lv21 以降も (既定 3)
- kill: Lv11–20 の Realm に、撃破役として約 100 秒で与えられる HP の割合 (%、0–100)
- grind: Lv11–20 の Realm に、約 280 秒で与えられる割合 (%)
- top: Lv21 以降の Realm に、約 280 秒で与えられる割合 (%)
- from / to: 参加できる時間。作戦開始からの分 (0–60、小数も可。既定は 0 と 60)。「後半はいない」なら "to": 30 のようにする
- 省略した項目は既定値になります。コメントや末尾のカンマは書かないでください。
- 秒数の見積もりを変えたいと言われたときだけ、"settings": {"killSec": 100, "grindSec": 280, "topSec": 280, "margin": 6} を加えてください (撃破役の秒数、稼ぎ役の秒数、Lv21 以降の秒数、撃破から次の出撃までの余裕の秒数)。

## 強さの言葉の目安 (%)
| 言葉 | kill | grind | top |
|---|---|---|---|
${levels}

% で答えられたら、その数字をそのまま使ってください。
${cur ? `
## 前回の設定 (ChartMaker に保存されているもの)
\`\`\`json
${JSON.stringify(cur)}
\`\`\`
` : ""}`;
}

function aiFixPrompt(errors) {
  return `ChartMaker で読み込めませんでした。次の点を直して、JSON の全体をもう一度コードブロック (\`\`\`json) で出力してください。\n${errors.map((e) => `- ${e}`).join("\n")}`;
}

async function aiCopy(text, btn) {
  try {
    await navigator.clipboard.writeText(text);
  } catch (e) {
    // クリップボード API が使えないとき (http のページなど) は、選択してコピーする
    const ta = h("textarea", { style: "position:fixed;opacity:0" });
    ta.value = text;
    document.body.append(ta);
    ta.select();
    const ok = document.execCommand("copy");
    ta.remove();
    if (!ok) { aiLog("コピーできませんでした。ブラウザの設定を確かめてください", "err"); return; }
  }
  flashLabel(btn, "コピーしました");
}

// ---------------------------------------------------------------- 返答の読み込み

// 返答のテキストから JSON を探す。コードブロックを優先し、なければ最初の { から最後の } まで
function aiExtract(text) {
  const cands = [...String(text).matchAll(/```[^\n`]*\n?([\s\S]*?)```/g)].map((m) => m[1]);
  const a = text.indexOf("{"), b = text.lastIndexOf("}");
  if (a >= 0 && b > a) cands.push(text.slice(a, b + 1));
  let found = false;
  for (const c of cands) {
    let obj;
    try { obj = JSON.parse(c.trim()); } catch (e) { continue; }
    found = true;
    if (obj && typeof obj === "object" && Array.isArray(obj.players)) return obj;
  }
  throw new Error(found ? "JSON に \"players\" の配列がありません" : "返答の中に JSON が見つかりません。AI に「JSON をコードブロックで出して」と頼んでください");
}

// 分 (数値か "mm:ss") を秒にする。読めなければ NaN
function aiMinutes(v) {
  if (typeof v === "number") return Math.round(v * 60);
  const m = /^\s*(\d+):([0-5]\d)\s*$/.exec(String(v));
  if (m) return Number(m[1]) * 60 + Number(m[2]);
  const x = Number(String(v).trim());
  return String(v).trim() !== "" && Number.isFinite(x) ? Math.round(x * 60) : NaN;
}

// JSON を確かめ、{players: [{name, tier, power, avail}], settings, errors} を返す。
// 範囲外の % は丸め、読めない値や矛盾はエラーにする
function aiValidate(obj) {
  const errors = [];
  const s = autoLoad();
  const byName = new Map(state.players.filter((p) => p.name).map((p) => [p.name, p.id]));
  if (!obj.players.length) errors.push("players が空です");
  if (obj.players.length > MAX_PLAYERS) errors.push(`プレイヤーは ${MAX_PLAYERS} 人までです (今は ${obj.players.length} 人)`);
  const seen = new Set();
  const players = [];
  obj.players.forEach((x, k) => {
    const where = `${k + 1} 人目`;
    if (!x || typeof x !== "object") { errors.push(`${where}がオブジェクトではありません`); return; }
    const name = sanitize(x.name).trim();
    if (!name) { errors.push(`${where}の name が空です`); return; }
    if (seen.has(name)) { errors.push(`name「${name}」が重複しています`); return; }
    seen.add(name);
    const id = byName.get(name);
    const old = (id && s.power[id]) || AUTO_POWER;
    const power = ["kill", "grind", "top"].map((key, i) => {
      if (x[key] === undefined || x[key] === null) return old[i];
      const v = Number(x[key]);
      if (!Number.isFinite(v)) { errors.push(`${name} の ${key} が数値ではありません`); return old[i]; }
      return clamp(Math.round(v), 0, 100);
    });
    let tier = id ? autoTierOf(s, id) : AUTO_TIER;
    if (x.realm !== undefined && x.realm !== null) {
      const v = Number(x.realm);
      if (Number.isInteger(v) && v >= 0 && v < AUTO_TIERS.length) tier = v;
      else errors.push(`${name} の realm は 0〜${AUTO_TIERS.length - 1} の整数にしてください`);
    }
    const from = x.from === undefined || x.from === null ? 0 : aiMinutes(x.from);
    const to = x.to === undefined || x.to === null ? CHART_SEC : aiMinutes(x.to);
    if (!Number.isFinite(from) || !Number.isFinite(to)) errors.push(`${name} の from / to は分の数値にしてください`);
    else if (from < 0 || to > CHART_SEC || from >= to) errors.push(`${name} の参加時間は 0〜60 分で、from を to より小さくしてください`);
    players.push({ name, tier, power, avail: [clamp(from, 0, CHART_SEC), clamp(to, 0, CHART_SEC)] });
  });
  const settings = {};
  if (obj.settings !== undefined && obj.settings !== null) {
    if (typeof obj.settings !== "object") errors.push("settings はオブジェクトにしてください");
    else for (const [key, lo, hi] of AI_SETTINGS) {
      if (obj.settings[key] === undefined) continue;
      const v = Number(obj.settings[key]);
      if (Number.isFinite(v) && v >= lo && v <= hi) settings[key] = Math.round(v);
      else errors.push(`settings.${key} は ${lo}〜${hi} の数値にしてください`);
    }
  }
  return { players, settings, errors };
}

// 名前を列に割り当てる: 同じ名前の列 → 名前も戦闘もない列 → 今回の返答にない人の列 の順。足りなければ null
function aiAssign(players) {
  const names = new Set(players.map((p) => p.name));
  const used = new Set();
  const cols = new Map();
  for (const p of players) {
    const k = state.players.findIndex((q) => q.name === p.name);
    if (k >= 0) { cols.set(p.name, k); used.add(k); }
  }
  const spare = [
    ...state.players.map((q, k) => k).filter((k) => !state.players[k].name && !state.players[k].actions.length),
    ...state.players.map((q, k) => k).filter((k) => !state.players[k].name && state.players[k].actions.length),
    ...state.players.map((q, k) => k).filter((k) => state.players[k].name && !names.has(state.players[k].name)),
  ].filter((k) => !used.has(k));
  for (const p of players) {
    if (cols.has(p.name)) continue;
    if (!spare.length) return null;
    cols.set(p.name, spare.shift());
  }
  return cols;
}

function aiLog(msg, cls = "") {
  $("#ai-log").append(h("div", { class: cls }, msg));
}

function aiShowErrors(errors) {
  aiErrors = errors;
  $("#ai-fix").hidden = !errors.length;
  for (const e of errors) aiLog(e, "err");
}

// 貼り付けた返答を読み、名前を列に入れ、設定を保存して自動作成を始める
function aiLoad() {
  $("#ai-log").replaceChildren();
  aiShowErrors([]);
  const text = $("#ai-reply").value;
  if (!text.trim()) { aiLog("AI の返答を貼り付けてください", "err"); return; }
  let obj;
  try { obj = aiExtract(text); } catch (e) { aiShowErrors([e.message]); return; }
  const { players, settings, errors } = aiValidate(obj);
  if (errors.length) { aiShowErrors(errors); return; }
  const cols = aiAssign(players);
  if (!cols) { aiShowErrors([`列が足りません。プレイヤーは ${MAX_PLAYERS} 人までです`]); return; }
  if (autoRunning) { aiLog("自動作成の実行中です。終わってからもう一度読み込んでください", "err"); return; }

  // 名前を列に入れる (変わるときだけ、1 回の「元に戻す」で戻せる)
  if (players.some((p) => state.players[cols.get(p.name)].name !== p.name)) {
    mutate(() => { for (const p of players) state.players[cols.get(p.name)].name = p.name; });
  }
  const s = autoLoad();
  for (const p of players) {
    const id = state.players[cols.get(p.name)].id;
    s.power[id] = p.power;
    s.tier[id] = p.tier;
    s.avail[id] = p.avail;
  }
  Object.assign(s, settings);
  autoSave(s);
  $("#ai-dialog").close();
  openAutoDialog(new Set(players.map((p) => state.players[cols.get(p.name)].id)));
  runAuto();
}

function openAiDialog() {
  $("#ai-log").replaceChildren();
  aiShowErrors([]);
  $("#ai-dialog").showModal();
}

function bindAi() {
  $("#btn-ai").addEventListener("click", openAiDialog);
  $("#ai-close").addEventListener("click", () => $("#ai-dialog").close());
  $("#ai-chat").href = AI_CHAT_URL;
  $("#ai-copy").addEventListener("click", (e) => aiCopy(aiPrompt(), e.currentTarget));
  $("#ai-load").addEventListener("click", aiLoad);
  $("#ai-fix").addEventListener("click", (e) => aiCopy(aiFixPrompt(aiErrors), e.currentTarget));
}

bindAi();
