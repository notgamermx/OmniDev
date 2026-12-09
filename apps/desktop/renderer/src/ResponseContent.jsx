import React from "react";
import { downloadText } from "./services/download";

const extensions = { javascript: "js", typescript: "ts", python: "py", bash: "sh", shell: "sh", powershell: "ps1", html: "html", css: "css", json: "json", jsx: "jsx", tsx: "tsx", rust: "rs", sql: "sql", yaml: "yaml", markdown: "md" };

function renderInline(line, keyPrefix) {
  const nodes = [];
  const tokenPattern = /(`[^`\n]+`|\*\*[^*\n]+\*\*)/g;
  let last = 0;
  let match;
  while ((match = tokenPattern.exec(line))) {
    if (match.index > last) nodes.push(line.slice(last, match.index));
    const token = match[0];
    if (token.startsWith("`")) {
      nodes.push(<code key={`${keyPrefix}-c-${match.index}`}>{token.slice(1, -1)}</code>);
    } else {
      nodes.push(<strong key={`${keyPrefix}-b-${match.index}`}>{token.slice(2, -2)}</strong>);
    }
    last = tokenPattern.lastIndex;
  }
  if (last < line.length) nodes.push(line.slice(last));
  return nodes;
}

function renderMarkdownText(text, keyPrefix) {
  const lines = text.split("\n");
  const blocks = [];
  let index = 0;
  while (index < lines.length) {
    const line = lines[index];
    if (!line.trim()) {
      index += 1;
      continue;
    }
    const heading = /^(#{1,3})\s+(.+)$/.exec(line.trim());
    if (heading) {
      const level = heading[1].length;
      const Tag = level === 1 ? "h1" : level === 2 ? "h2" : "h3";
      blocks.push(<Tag key={`${keyPrefix}-h-${index}`}>{renderInline(heading[2], `${keyPrefix}-h-${index}`)}</Tag>);
      index += 1;
      continue;
    }
    if (/^\s*[-*]\s+/.test(line)) {
      const items = [];
      const start = index;
      while (index < lines.length && /^\s*[-*]\s+/.test(lines[index])) {
        const content = lines[index].replace(/^\s*[-*]\s+/, "");
        items.push(<li key={`${keyPrefix}-ul-${index}`}>{renderInline(content, `${keyPrefix}-ul-${index}`)}</li>);
        index += 1;
      }
      blocks.push(<ul key={`${keyPrefix}-u-${start}`}>{items}</ul>);
      continue;
    }
    if (/^\s*\d+\.\s+/.test(line)) {
      const items = [];
      const start = index;
      while (index < lines.length && /^\s*\d+\.\s+/.test(lines[index])) {
        const content = lines[index].replace(/^\s*\d+\.\s+/, "");
        items.push(<li key={`${keyPrefix}-ol-${index}`}>{renderInline(content, `${keyPrefix}-ol-${index}`)}</li>);
        index += 1;
      }
      blocks.push(<ol key={`${keyPrefix}-o-${start}`}>{items}</ol>);
      continue;
    }
    const para = [];
    const start = index;
    while (
      index < lines.length &&
      lines[index].trim() &&
      !/^(#{1,3})\s+/.test(lines[index].trim()) &&
      !/^\s*[-*]\s+/.test(lines[index]) &&
      !/^\s*\d+\.\s+/.test(lines[index])
    ) {
      para.push(lines[index]);
      index += 1;
    }
    blocks.push(<p key={`${keyPrefix}-p-${start}`}>{renderInline(para.join("\n"), `${keyPrefix}-p-${start}`)}</p>);
  }
  return blocks;
}

// Render Markdown & fenced code strictly as React elements, never executing HTML returned by a model.
export default function ResponseContent({ text, act, busy, markdown = false }) {
  const normalized = String(text || "").replace(/\r\n?/g, "\n");
  const parts = [];
  const pattern = /^[ \t]{0,3}(`{3,})([^\n`]*)\n([\s\S]*?)(?:^[ \t]{0,3}\1[ \t]*$|\Z)/gm;
  // Use manual scan to handle arbitrary fence lengths and unclosed streaming fences cleanly.
  const lines = normalized.split("\n");
  let plainBuffer = [];
  let inFence = false;
  let fenceTicks = "";
  let fenceLang = "";
  let codeBuffer = [];
  let blockKey = 0;

  const flushPlain = () => {
    if (!plainBuffer.length) return;
    const chunk = plainBuffer.join("\n");
    plainBuffer = [];
    if (markdown) {
      parts.push(<div className="markdown-block" key={`md-${blockKey++}`}>{renderMarkdownText(chunk, `md-${blockKey}`)}</div>);
    } else {
      parts.push(<pre key={`pre-${blockKey++}`}>{chunk}</pre>);
    }
  };

  const flushCode = () => {
    const language = fenceLang.trim().split(/\s+/)[0].toLowerCase();
    const extension = extensions[language] || (/^[a-z0-9]{1,8}$/.test(language) ? language : "txt");
    const code = codeBuffer.join("\n");
    codeBuffer = [];
    parts.push(<div className="code-block" key={`code-${blockKey++}`}>
      <div className="code-heading"><span>{language || "code"}</span>
        {act && <button type="button" disabled={busy} onClick={() => act(() => downloadText(`snippet.${extension}`, code))}>↓ Download code</button>}
      </div>
      <pre><code>{code}</code></pre>
    </div>);
  };

  for (const line of lines) {
    if (!inFence) {
      const open = /^[ \t]{0,3}(`{3,})([^\n`]*)$/.exec(line);
      if (open) {
        flushPlain();
        inFence = true;
        fenceTicks = open[1];
        fenceLang = open[2] || "";
        continue;
      }
      plainBuffer.push(line);
    } else {
      const close = new RegExp(`^[ \\t]{0,3}\`{${fenceTicks.length},}[ \\t]*$`).test(line);
      if (close) {
        flushCode();
        inFence = false;
        fenceTicks = "";
        fenceLang = "";
        continue;
      }
      codeBuffer.push(line);
    }
  }
  if (inFence) flushCode();
  else flushPlain();
  void pattern;
  return parts;
}
