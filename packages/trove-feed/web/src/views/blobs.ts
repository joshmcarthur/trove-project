/** The blobs that make up a record: permanode, claims, file and data parts. */
import { LitElement, css, html, nothing } from 'lit';

import { fileSize } from '../handlers/parts';
import { isBlobRef } from '../model/route';
import type { PerkeepClient } from '../perkeep/client';
import type { Claim } from '../perkeep/types';

interface Part {
  ref: string;
  size: number;
  /** A `bytes` schema blob: a list of further parts. */
  parts?: Part[];
}

// A large file has thousands of parts.
const MOST_PARTS = 200;

/** The parts a schema blob lists, to a total of `budget`. A gap has no ref. */
async function readParts(client: PerkeepClient, schema: string, budget: { left: number }): Promise<Part[]> {
  const { parts } = JSON.parse(schema) as { parts?: { blobRef?: unknown; bytesRef?: unknown; size?: unknown }[] };
  const found: Part[] = [];
  for (const { blobRef, bytesRef, size } of Array.isArray(parts) ? parts : []) {
    const ref = String(blobRef ?? bytesRef ?? '');
    if (!isBlobRef(ref)) continue;
    if (budget.left-- <= 0) break;
    const part: Part = { ref, size: Number(size) || 0 };
    if (bytesRef) part.parts = await readParts(client, await client.schema(ref), budget);
    found.push(part);
  }
  return found;
}

class Blobs extends LitElement {
  static properties = {
    client: { attribute: false },
    record: { attribute: false },
    content: { attribute: false },
    tree: { state: true },
    error: { state: true },
  };

  declare client: PerkeepClient;
  declare record: string;
  /** The ref of the record's file. */
  declare content?: string;
  declare private tree?: { permanode: string; claims: Claim[]; file?: string; parts: Part[]; cut: boolean };
  declare private error: string;

  protected willUpdate(changed: Map<string, unknown>) {
    if (changed.has('record') || changed.has('content')) void this.load();
  }

  private async load(): Promise<void> {
    const { client, record, content } = this;
    this.tree = undefined;
    this.error = '';
    try {
      const file = content && isBlobRef(content) ? content : undefined;
      const [permanode, claims, schema] = await Promise.all([
        client.schema(record),
        client.claims(record),
        file ? client.schema(file) : undefined,
      ]);
      const budget = { left: MOST_PARTS };
      const parts = schema ? await readParts(client, schema, budget) : [];
      if (record !== this.record || content !== this.content) return;
      this.tree = { permanode, claims, file: schema, parts, cut: budget.left < 0 };
    } catch (error) {
      if (record !== this.record || content !== this.content) return;
      this.error = error instanceof Error ? error.message : String(error);
    }
  }

  private schema(text: string) {
    return html`<details>
      <summary>Show the blob</summary>
      <pre>${text}</pre>
    </details>`;
  }

  private parts(parts: Part[]): unknown {
    return html`<ul>
      ${parts.map(
        (part) => html`<li>
          <code>${part.ref}</code> · ${fileSize(part.size)} ${part.parts ? this.parts(part.parts) : nothing}
        </li>`,
      )}
    </ul>`;
  }

  render() {
    if (this.error) return html`<p role="alert">Could not read the blobs. ${this.error}</p>`;
    if (!this.tree) return html`<p role="status">Loading…</p>`;
    const { permanode, claims, file, parts, cut } = this.tree;
    return html`<h3>Record (permanode)</h3>
      <code>${this.record}</code>
      ${this.schema(permanode)}
      <h3>Claims (${claims.length})</h3>
      <ul>
        ${claims.map((claim) => html`<li><code>${claim.blobref}</code> · ${claim.type} ${claim.attr}</li>`)}
      </ul>
      ${file
        ? html`<h3>File</h3>
            <code>${this.content}</code>
            ${this.schema(file)}
            <h3>Data parts</h3>
            ${this.parts(parts)} ${cut ? html`<p>Only the first ${MOST_PARTS} parts are listed.</p>` : nothing}`
        : nothing}`;
  }

  static styles = css`
    h3 {
      margin: 12px 0 4px;
      font-size: 14px;
    }
    ul {
      margin: 0;
      padding-left: 16px;
    }
    li,
    code {
      font-size: 12px;
      overflow-wrap: anywhere;
    }
    summary {
      display: flex;
      align-items: center;
      min-height: 44px;
      cursor: pointer;
    }
    pre {
      max-height: 240px;
      overflow: auto;
      margin: 0;
      font-size: 12px;
      white-space: pre-wrap;
      overflow-wrap: anywhere;
    }
  `;
}

customElements.define('pk-blobs', Blobs);
