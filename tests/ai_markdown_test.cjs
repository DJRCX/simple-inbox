const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = path.join(__dirname, "../app/static/ai-markdown.js");
const { formatItemMarkdown, formatItemsMarkdown } = vm.runInNewContext(
  fs.readFileSync(source, "utf8") + "\n({ formatItemMarkdown, formatItemsMarkdown })",
);

const video = {
  title: "Budget review",
  item_type: "video",
  url: "https://example.org/video?v=2",
  summary: "Budget overview",
  screen_text: "April metrics",
  caption: "Presented at the review",
  transcript: "Thanks for joining",
  uncertain_notes: "Verify the revenue figure",
};
const image = {
  item_type: "image", original_filename: "slide.png", summary: "A bar chart",
  extracted_text: "Q4 revenue", uncertain_notes: "Unclear axis labels",
};
const pdf = {
  item_type: "pdf", title: "Budget report", original_filename: "budget.pdf", summary: "Annual report",
  extracted_text: "Page 1\n\nFinancial results", uncertain_notes: "Unreadable date",
};

assert.equal(formatItemMarkdown(video), [
  "# Budget review", "**Type:** Video", "**Source link:** <https://example.org/video?v=2>",
  "## Summary\n\nBudget overview", "## On-screen text\n\nApril metrics",
  "## Caption / description\n\nPresented at the review", "## Transcript\n\nThanks for joining",
  "## Uncertain notes\n\nVerify the revenue figure",
].join("\n\n"));
assert.equal(formatItemMarkdown(image), [
  "# slide.png", "**Type:** Image", "**Source file:** slide.png", "## Summary\n\nA bar chart",
  "## Extracted text\n\nQ4 revenue", "## Uncertain notes\n\nUnclear axis labels",
].join("\n\n"));
assert.equal(formatItemMarkdown(pdf), [
  "# Budget report", "**Type:** PDF", "**Source file:** budget.pdf", "## Summary\n\nAnnual report",
  "## Extracted text\n\nPage 1\n\nFinancial results", "## Uncertain notes\n\nUnreadable date",
].join("\n\n"));

const results = formatItemsMarkdown([pdf, { ...pdf, title: "Follow-up" }], "budget", "pdf");
assert.ok(results.startsWith("# Simple Inbox search results\n\n**Search:** budget\n\n**Type filter:** PDF"));
assert.ok(results.includes("\n## Budget report\n") && results.includes("\n## Follow-up\n"));
assert.equal((results.match(/### Extracted text/g) || []).length, 2);
assert.equal(formatItemsMarkdown([], "", ""), "# Simple Inbox search results\n\nNo matching items.");
assert.equal(formatItemMarkdown({ item_type: "video", summary: "   " }), "# Untitled item\n\n**Type:** Video");
assert.match(formatItemMarkdown({ ...image, title: "[draft]\n# Finding" }), /^# \\\[draft\\\] \\# Finding/);

const unclosed = formatItemsMarkdown([
  { ...pdf, summary: "````js\nconst open = true;\n```", extracted_text: "An example:\n~~~text\nKeep this" },
  { ...pdf, title: "Follow-up" },
], "", "pdf");
assert.ok(unclosed.includes("````js\nconst open = true;\n```\n````\n\n### Extracted text"));
assert.ok(unclosed.includes("~~~text\nKeep this\n~~~\n\n### Uncertain notes"));
assert.ok(unclosed.includes("\n\n## Follow-up\n"));
const closed = formatItemMarkdown({ ...pdf, summary: "~~~text\nAlready closed\n~~~~" });
assert.ok(closed.includes("~~~text\nAlready closed\n~~~~\n\n## Extracted text"));
const indented = formatItemMarkdown({ ...pdf, summary: "- Example\n  ~~~text\n  Keep this" });
assert.ok(indented.includes("  Keep this\n  ~~~\n\n## Extracted text"));
