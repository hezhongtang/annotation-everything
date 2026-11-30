// Batch cards in the shipped pane: submit with a message, read the cards, recall a waiting batch.
const assert = require("node:assert/strict");

const collection = items => ({items, load() {return this;}});
const empty = {isNullObject: true, load() {}};
const text = node => typeof node === "string" ? node
  : [node.textContent || "", ...(node.children || []).map(text)].join(" ");
const buttons = node => node.querySelectorAll("button");
const named = (node, label) => buttons(node).find(b => b.textContent === label || b.textContent.startsWith(label));

function wordDocument() {
  const word = {tracking: "Off"};
  const start = {compareLocationWith: other => ({value: other === start ? "Equal" : "Before"})};
  const thread = {
    id: "T1", content: "这里加粗对吗？", authorName: "乙", creationDate: new Date("2026-11-30T08:00:00Z"), resolved: false,
    replies: collection([{id: "R1", content: "请对照样式表。", authorName: "甲", creationDate: null}]),
    getRange: () => ({text: "五日", load() {return this;}})
  };
  const range = {
    text: "应于七日内回复", load() {return this;},
    getReviewedText: state => ({value: state === "Original" ? "应于五日内回复" : "应于七日内回复"}),
    getOoxml: () => ({value: JSON.stringify({runs: [{text: "应于"}, {type: "Deleted", text: "五日", author: "甲"},
      {type: "Added", text: "七日", author: "甲"}, {text: "内回复"}], paraId: "1A000001"})}),
    intersectWith() {return this;},
    getComments: () => collection([thread]),
    getTrackedChanges: () => collection([
      {type: "Deleted", text: "五日", author: "甲", date: "", getRange: () => changeRange("五日", "")},
      {type: "Added", text: "七日", author: "甲", date: "", getRange: () => changeRange("", "七日")}
    ])
  };
  function changeRange(original, current) {
    return {text: current, load() {return this;}, getReviewedText: s => ({value: s === "Original" ? original : current}),
      compareLocationWith: () => ({value: "Inside"})};
  }
  const paragraph = {getRange: edge => edge === "Start" ? start : range,
    parentTableCellOrNullObject: empty, parentContentControlOrNullObject: empty};
  const context = {sync: async () => {}, document: {
    get changeTrackingMode() { return word.tracking; },
    set changeTrackingMode(value) { word.tracking = value; },
    isReadOnly: false, protectionType: "NoProtection", load() {},
    getSelection: () => ({paragraphs: collection([paragraph])}),
    body: {paragraphs: collection([paragraph]), tables: collection([]),
      getOoxml: () => ({value: JSON.stringify({layout: [{id: "1A000001", text: "应于七日内回复"}]})})}
  }};
  return {word, Word: {run: action => action(context)}};
}

function reviewService() {
  const requests = [];
  const receiver = {state: "waiting", harness: "Codex", sessionId: "synthetic-session-42", bindingId: "binding-A"};
  const state = {reviewId: "R-synthetic", title: "合成合同", documentName: "contract.docx", sourceTailId: "1A000001",
    receiver, browserUrl: "http://127.0.0.1:43911/"};
  const selection = [{n: 0, text: "应于七日内回复"}];
  let cards = [
    {seq: 7, at: "2026-11-30T10:05:00+08:00", status: "pending", userMessage: "格式对吗？", summary: "",
     returned: false, suggestionCount: 0, selection},
    {seq: 5, at: "2026-11-30T09:30:00+08:00", status: "done", userMessage: "", summary: "", returned: true,
     suggestionCount: 0, selection},
    {seq: 3, at: "2026-11-30T09:00:00+08:00", status: "done", userMessage: "", summary: "全文加粗不统一。",
     returned: true, suggestionCount: 1, selection}
  ];
  const suggestions = [
    {id: "word-3-1", n: 0, from: "七日", to: "十日", reason: "与附表一致。", sourceBatch: 3, status: "pending",
     paragraph: "应于七日内回复", bodyParagraph: 0, paraId: "1A000001"},
    {id: "note-1", from: "回复", to: "答复", paragraph: "应于七日内回复", bodyParagraph: 0, paraId: "1A000001"},
    // A batch that has no card here, e.g. one sent from a copy of this document.
    {id: "word-9-1", n: 0, from: "应于", to: "须于", reason: "统一用语。", sourceBatch: 9, status: "needs-relocation",
     writeRestriction: "无法确认建议来自同一文档，请重新提交。", paragraph: "应于七日内回复", bodyParagraph: 0, paraId: "1A000001"}
  ];
  async function fetch(path, request) {
    const body = JSON.parse(request.body);
    requests.push([path, body]);
    const reply = data => ({ok: true, json: async () => JSON.parse(JSON.stringify(data))});
    switch (path) {
      case "/api/bind": return reply({...state, suggestions});
      case "/api/status": return reply(state);
      case "/api/word/list": return reply({suggestions, revisionOperations: [], batches: cards, browserBatches: 2});
      case "/api/suggestion": throw Error("Synthetic connection lost while locating a suggestion");
      case "/api/word/submit": return reply({batch: 8, delivery: "waiting"});
      case "/api/word/ack": {
        cards = [{seq: 8, at: "2026-11-30T10:10:00+08:00", status: "pending", userMessage: body.batch === 8 ? "只看加粗" : "",
                  summary: "", returned: false, suggestionCount: 0, selection}, ...cards];
        return reply({});
      }
      case "/api/word/recall": {
        cards = cards.filter(card => card.seq !== body.batch);
        return reply({recalledSubmitIds: []});
      }
      default: throw Error("Unexpected task pane request: " + path);
    }
  }
  return {fetch, requests};
}

async function cardsScenario(openPane, page) {
  for (const [before, after] of [["wordSubmission", "batches"], ["batches", "diagnostics"]]) {
    assert.ok(page.indexOf('id="' + before + '"') < page.indexOf('id="' + after + '"'), before + " precedes " + after);
  }
  assert.equal(page.match(/<button id="refresh"/g).length, 1, "One refresh entry");
  const {word, Word} = wordDocument();
  const service = reviewService();
  const nodes = await openPane(Word, service.fetch);
  const card = seq => nodes["batch-cards"].children.find(c => c.dataset.card === String(seq));

  // Top line: connection, document, receiver state and one refresh. Details stay folded.
  // The mock DOM has no static hierarchy, so read the nodes that each block contains.
  const top = ["status", "documentName", "receiver", "elsewhereCount"].map(id => text(nodes[id])).join(" ");
  const details = ["title", "documentPath", "reviewId", "receiverDetail"].map(id => text(nodes[id])).join(" ");
  assert.equal(nodes.status.textContent, "已连接");
  assert.equal(nodes.documentName.textContent, "contract.docx");
  assert.equal(nodes.receiver.textContent, "接收会话 等待中");
  for (const hidden of ["/synthetic/A", "R-synthetic", "synthetic-session-42"]) {
    assert.doesNotMatch(top, new RegExp(hidden));
    assert.match(details, new RegExp(hidden));
  }
  assert.equal(nodes.diagnostics.open, false);
  assert.equal(nodes.elsewhere.hidden, false);
  assert.match(nodes.elsewhereCount.textContent, /另有 2 批来自浏览器对照页/);
  assert.equal(nodes.browserBatches.href, "http://127.0.0.1:43911/");

  // Cards: newest first; only the shown batches; the AE annotation rewrites form their own card.
  assert.deepEqual(nodes["batch-cards"].children.map(c => c.dataset.card), ["7", "5", "3", "notes", "others"]);
  assert.equal(card("notes").children[0].textContent, "浏览器批注的改写");
  assert.deepEqual(card("notes").querySelectorAll("input").map(i => i.dataset.id), ["note-1"]);
  assert.equal(card("others").children[0].textContent, "其他建议");
  assert.match(text(card("others")), /第 9 批/);
  assert.ok(!named(card("others"), "用当前选区重新定位"), "Relocation cannot grant a write for a different document.");
  assert.match(text(card(7)), /第 7 批/);
  assert.match(text(card(7)), /等待接收/);
  assert.match(text(card(7)), /附言：格式对吗？/);
  assert.match(text(card(7)), /第 1 段「应于七日内回复」/);
  assert.ok(named(card(7), "收回"));
  assert.match(text(card(5)), /已交回，无建议/);
  assert.match(text(card(5)), /未填写附言/);
  assert.ok(!named(card(5), "收回"));
  assert.match(text(card(3)), /已交回/);
  assert.match(text(card(3)), /Agent 说明：全文加粗不统一。/);
  const [row] = card(3).querySelectorAll("li");
  assert.match(text(row), /七日 → 十日/);
  assert.match(text(row), /与附表一致/);
  assert.deepEqual(buttons(row).map(b => b.textContent), ["在 Word 定位", "撤回建议"]);
  assert.equal(buttons(row)[1].className, "minor");
  assert.equal(row.querySelectorAll("input")[0].checked, true, "Writable suggestions start selected.");
  assert.equal(named(card(3), "写入所选").textContent, "写入所选（1）");
  assert.equal(named(card("notes"), "写入所选").textContent, "写入所选（1）");
  assert.ok(!named(card(5), "写入所选"), "A card without suggestions has no write button.");

  // Tracking off: only then does the card offer to enable it, next to the write button.
  assert.match(text(card(3)), /修订跟踪已关闭/);
  await named(card(3), "启用 Word 修订跟踪").events.click();
  assert.equal(word.tracking, "TrackAll");
  assert.ok(!named(card(3), "启用 Word 修订跟踪"));
  assert.doesNotMatch(text(card(3)), /修订跟踪已关闭/);
  assert.match(text(card(3)), /修订跟踪已启用/, "The result stays in the card.");
  assert.equal(nodes.status.textContent, "已连接");

  // Submit: the button appears only after a preview with text, revisions, authors and attachable Word comments.
  assert.equal(nodes["word-compose"].hidden, true);
  await nodes["word-preview"].events.click();
  assert.equal(nodes["word-compose"].hidden, false);
  const preview = text(nodes["word-selection"]);
  for (const shown of ["原文「应于五日内回复」", "改后「应于七日内回复」", "删除 · 甲 · 五日", "新增 · 甲 · 七日",
                       "Word 批注", "乙：这里加粗对吗？", "甲：请对照样式表。"]) {
    assert.ok(preview.includes(shown), shown + " in " + preview);
  }
  const [attach] = nodes["word-selection"].querySelectorAll("input");
  attach.checked = true;
  nodes["word-message"].value = "只看加粗";
  await nodes["word-submit"].events.click();
  const [, submitted] = service.requests.find(([path]) => path === "/api/word/submit");
  assert.equal(submitted.message, "只看加粗");
  assert.deepEqual(submitted.paragraphs[0].threads.map(t => [t.id, t.resolved, t.replies.map(r => r.content)]),
    [["T1", false, ["请对照样式表。"]]]);
  assert.match(nodes["word-status"].textContent, /已提交第 8 批/);
  assert.equal(nodes["word-compose"].hidden, true);
  assert.equal(nodes["word-message"].value, "");
  assert.equal(nodes["batch-cards"].children[0].dataset.card, "8");

  // Recall from inside the card; the result is shown in the batch section.
  await named(card(7), "收回").events.click();
  assert.deepEqual(service.requests.filter(([path]) => path === "/api/word/recall").map(([, b]) => b.batch), [7]);
  assert.ok(!card(7));
  assert.match(nodes["batches-status"].textContent, /已收回第 7 批/);
  assert.equal(nodes.status.textContent, "已连接");

  // One refresh reloads the connection, the batches and the suggestions.
  const before = service.requests.length;
  await nodes.refresh.events.click();
  assert.deepEqual(service.requests.slice(before).map(([path]) => path), ["/api/status", "/api/word/list"]);

  await named(card(3), "在 Word 定位").events.click();
  assert.match(nodes.status.textContent, /已断开。审阅服务无法连接/);
}

module.exports = {cardsScenario};
