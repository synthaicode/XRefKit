const jp = {
  "svg text": [
    "ステークホルダーの受け入れ判断",
    "受け入れ",
    "差し戻し",
    "参照情報",
    "実行",
    "証跡",
    "記録の検証",
    "Skill · Knowledge",
    "XID",
  ],
  ".example>div>small": "01 / C# レビュー",
  "nav a:nth-child(2)": "共通基盤",
  "nav a:nth-child(3)": "プロトコル",
  "nav a:nth-child(4)": "スキル",
  "main>div>small": "AIワークフローの基盤",
  h1: "Accept AI work —<br><em>with reasons.</em>",
  "main p":
    "ステークホルダーが、合意した受け入れ条件に照らしてAIの成果を確認します。XRefKitで根拠をたどり、受け入れるか、修正を求めるかを判断できます。",
  ".cta": "導入手順 ↓",
  'a[href="#demo"]': "実例を見る ↓",
  ".example h2": "根拠をたどる。",
  ".example p": "AIが見つけた問題、未実施のテスト、製品責任者が差し戻す理由を確認できます。",
  "article .row": "<small>C# レビュー</small>架空の例",
  h3: "カートが空だと、ゼロで割る可能性があります。",
  dt: ["根拠", "検証", "判断"],
  dd: [
    "商品数がゼロの場合を処理せず、そのまま合計金額を商品数で割っています。",
    "空のカートでのテストは未実施です。",
    "製品責任者は、受け入れ条件である空のカートのテストに合格したことを確認できず、変更案を差し戻します。",
  ],
  "article a": "C# レビューのスキルを見る ↗",
  "#model > small:first-child": "運用モデル",
  "#model h2": "誰が、何を決めるのか",
  ".grid div": [
    "<small>01 / ステークホルダー</small><b>目標を決める</b>求める成果と受け入れ条件を定めます。",
    "<small>02 / AI</small><b>スキルを実行する</b>選んだ手順に沿って作業し、参照した資料を記録します。",
    "<small>03 / 検証</small><b>成果を確認する</b>記録を検証し、必要に応じて成果の品質を評価します。",
    "<small>04 / ステークホルダー</small><b>受け入れを判断する</b>根拠を確かめ、受け入れるか修正を求めるかを決めます。",
  ],
  "#getting-started h2": "XRefKitを導入する",
  "#getting-started a": "AIクライアントを接続する（任意） ↗",
  ".links a": [
    "共通基盤 ↗<span>共通のツールを知る</span>",
    "プロトコル ↗<span>検証と引き継ぎのルールを読む</span>",
    "スキル ↗<span>作業別の例を見る</span>",
  ],

  ".instructions": "対象の作業フォルダーで実行します。",
  "#current h2": "最新リリース",
  ".notice": "開発中の機能には、このリリースに含まれないものがあります。",
  ".more a": ["運用モデル", "ナレッジ", "報告", "人による受け入れ", "組織で判断を共有する仕組み"],
  "footer a": ["英語版資料一覧", "日本語版資料一覧", "リリース情報 ↗", "GitHub ↗"],
};
const toggle = document.getElementById("lang");
const diagram = document.querySelector("figure svg");
const englishLabel = diagram.getAttribute("aria-label");
const translations = [];
for (const [selector, value] of Object.entries(jp)) {
  document.querySelectorAll(selector).forEach((node, i) => {
    translations.push({ node, en: node.innerHTML, ja: Array.isArray(value) ? value[i] : value });
  });
}
function showLanguage(language) {
  document.documentElement.lang = language;
  for (const entry of translations) entry.node.innerHTML = entry[language];
  const japanese = language === "ja";
  diagram.setAttribute(
    "aria-label",
    japanese
      ? "受け入れを担う複数のステークホルダーが参照情報、実行、証跡、記録の検証を確認し、受け入れか差し戻しかを判断します。"
      : englishLabel,
  );
  toggle.textContent = japanese ? "English" : "日本語";
  toggle.lang = japanese ? "en" : "ja";
}
toggle.addEventListener("click", () =>
  showLanguage(document.documentElement.lang === "ja" ? "en" : "ja"),
);
if (location.hash === "#ja") showLanguage("ja");
