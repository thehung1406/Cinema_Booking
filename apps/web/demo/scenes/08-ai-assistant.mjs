import { WEB, hold, clickOn, typeInto, spot, sleep, agentTrace, tracePanel } from "../lib.mjs";
export const meta = { title: "Trợ lý AI: RAG và vòng lặp Function Calling", slug: "ai-assistant", account: "CUSTOMER" };
const Q_RAG = "Chính sách hủy vé của rạp như thế nào?";
const Q_LOOP = process.env.DEMO_LOOP_QUESTION
  || "Ngày mai ở CGV Vincom Landmark 81 có những phim hoạt hình nào? Suất sớm nhất mấy giờ, giá vé bao nhiêu và còn bao nhiêu ghế trống?";
const GRAPH = {
  matched: "khớp khái niệm → liên kết nguồn",
  no_match: "không khớp khái niệm (dùng nguồn văn bản)",
  unavailable: "không truy cập được (dùng nguồn văn bản)",
  disabled: "tắt",
};
const STRATEGY = { hybrid: "hybrid (BM25 + pgvector, gộp RRF)", bm25: "BM25", lexical: "lexical", "bm25+graph": "BM25 + Neo4j" };

async function ask(page, chat, question) {
  const since = new Date(Date.now() - 1000).toISOString();
  const reply = page.waitForResponse(r => new URL(r.url()).pathname.endsWith("/ai/chat") && r.request().method() === "POST", { timeout: 90000 });
  await typeInto(page, chat.getByLabel("Câu hỏi cho trợ lý"), question, { delay: 38 });
  await sleep(400);
  await clickOn(page, chat.getByRole("button", { name: "Gửi", exact: true }), { pause: 200 });
  const data = await (await reply).json();
  await chat.locator(".assistant-loading").waitFor({ state: "detached", timeout: 60000 });
  await sleep(500);
  return { data, since };
}

export async function run({ page, mark }) {
  await page.goto(WEB);
  await page.getByRole("region", { name: "Phim nổi bật" }).waitFor();
  await mark("ready");
  await hold(1500);
  await clickOn(page, page.getByRole("button", { name: "Hỏi trợ lý", exact: true }));
  const chat = page.getByRole("dialog", { name: "Trợ lý Cinema" });
  await chat.waitFor();
  const fresh = chat.getByRole("button", { name: "Hội thoại mới" });
  if (await fresh.isEnabled()) await fresh.click();
  await chat.locator(".assistant-welcome").waitFor({ timeout: 10000 }).catch(() => {});
  await mark("assistant_open");
  await hold(2500);

  // 1) Basic RAG: answer grounded in approved knowledge-base documents, with numbered citations.
  const { data: rag } = await ask(page, chat, Q_RAG);
  const strategy = STRATEGY[rag.retrieval_strategy] || rag.retrieval_strategy || "?";
  await tracePanel(page, "ai-service · truy xuất RAG (phản hồi API thật)", [
    ["chiến lược:", strategy],
    ...(rag.retrieval_fallback ? [["hạ cấp:", String(rag.retrieval_fallback)]] : []),
    ...(rag.graph_retrieval ? [["đồ thị Neo4j:", GRAPH[rag.graph_retrieval] || rag.graph_retrieval]] : []),
    ["nguồn trích dẫn:", `${rag.sources?.length || 0} — ${(rag.sources || []).map(s => s.title).filter(Boolean).slice(0, 2).join("; ")}`],
  ]);
  if (rag.retrieval_fallback) console.warn(`  ! RAG fell back: ${rag.retrieval_fallback}`);
  console.log(`  rag: strategy=${rag.retrieval_strategy} graph=${rag.graph_retrieval ?? "(absent)"} sources=${rag.sources?.length || 0}`);
  await mark("rag_answer", `RAG ${rag.retrieval_strategy}, graph=${rag.graph_retrieval ?? "-"}${rag.retrieval_fallback ? ` (fallback ${rag.retrieval_fallback})` : ""}, ${rag.sources?.length || 0} nguồn`);
  await hold(4000);
  const cite = chat.getByRole("button", { name: /^Xem nguồn/ }).last();
  if (await cite.count()) {
    await clickOn(page, cite);
    await sleep(900);
    const panel = chat.locator(".assistant-sources[open]").last();
    if (await panel.count()) {
      await spot(page, panel);
      await mark("source_opened", "mở nguồn: tài liệu, phiên bản, đoạn trích");
      await hold(4500);
      await spot(page, null);
    }
  }
  await tracePanel(page, null);

  // 2) Function Calling loop: the model chains read-only tools until it can answer.
  const { data: loop, since } = await ask(page, chat, Q_LOOP);
  await sleep(1200); // let the log line flush
  const trace = await agentTrace(since);
  if (trace && trace.reason !== "final_answer") throw new Error(`tool loop stopped with ${trace.reason} after ${trace.steps} steps — re-take this scene`);
  if (trace) {
    console.log(`  loop: ${trace.steps} steps, tools=${trace.tools.join(" → ")}, reason=${trace.reason}`);
    await tracePanel(page, "ai-service · vòng lặp Function Calling (log thật)", [
      ["tool đã gọi:", trace.tools.length ? trace.tools.join(" → ") : "(không)"],
      ["số vòng:", `${trace.steps} / tối đa 6 · dừng: ${trace.reason}`],
      ["độ trễ:", `${(trace.latencyMs / 1000).toFixed(1)} s · ${trace.inTokens + trace.outTokens} token · $${trace.costUsd.toFixed(4)}`],
    ]);
  } else console.warn("  ! no tool_agent_run log line found");
  const answer = chat.locator(".assistant-transcript > *").filter({ hasNot: page.locator(".assistant-user-message") }).last();
  await answer.scrollIntoViewIfNeeded().catch(() => {});
  await mark("loop_answer", trace ? `${trace.steps} vòng, tools: ${trace.tools.join(", ")}` : `mode=${loop.mode}`);
  await hold(6000);
  await spot(page, answer);
  await mark("loop_grounded", "câu trả lời chỉ dùng dữ liệu tool trả về");
  await hold(4000);
  await spot(page, null);
  await tracePanel(page, null);
  await hold(1000);
}
