"use strict";

const itemTypeLabels = { video: "Video", image: "Image", pdf: "PDF" };

function markdownInline(text) {
  return text.trim().replace(/\s+/g, " ").replace(/[\\\x60*_[\]<>#~&]/g, "\\$&");
}

function formatItemMarkdown(item, level = 1) {
  const heading = "#".repeat(level);
  const title = item.title?.trim() || item.original_filename || item.url || "Untitled item";
  const parts = [
    `${heading} ${markdownInline(title)}`,
    `**Type:** ${itemTypeLabels[item.item_type]}`,
  ];
  if (item.original_filename) {
    parts.push(`**Source file:** ${markdownInline(item.original_filename)}`);
  } else if (item.url) {
    const source = /^https?:\/\//i.test(item.url)
      ? `<${item.url.replace(/[\s<>]/g, encodeURIComponent)}>`
      : markdownInline(item.url);
    parts.push(`**Source link:** ${source}`);
  }
  for (const [label, text] of [
    ["Summary", item.summary],
    ["On-screen text", item.screen_text],
    ["Caption / description", item.caption],
    ["Extracted text", item.extracted_text],
    ["Transcript", item.transcript],
    ["Uncertain notes", item.uncertain_notes],
  ]) {
    if (text?.trim()) parts.push(`${heading}# ${label}\n\n${text.trim()}`);
  }
  return parts.join("\n\n");
}

function formatItemsMarkdown(items, query, itemType) {
  const parts = ["# Simple Inbox search results"];
  if (query) parts.push(`**Search:** ${markdownInline(query)}`);
  if (itemType) parts.push(`**Type filter:** ${itemTypeLabels[itemType]}`);
  if (items.length) return parts.concat(items.map((item) => formatItemMarkdown(item, 2))).join("\n\n");
  return parts.concat("No matching items.").join("\n\n");
}
