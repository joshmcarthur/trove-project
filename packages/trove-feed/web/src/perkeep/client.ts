import { sha224 } from '@noble/hashes/sha2.js';
import { bytesToHex, utf8ToBytes } from '@noble/hashes/utils.js';

import { isBlobRef } from '../model/route';
import type {
  Claim,
  ClaimType,
  Discovery,
  Meta,
  SearchPage,
  SearchQuery,
} from './types';

export class PerkeepError extends Error {
  constructor(
    readonly operation: string,
    detail: string,
    readonly status?: number,
  ) {
    super(`${operation}: ${detail}`);
    this.name = 'PerkeepError';
  }
}

export function blobRef(bytes: Uint8Array): string {
  return `sha224-${bytesToHex(sha224(bytes))}`;
}

/** Discovery paths must stay on this origin, or credentials would leave it. */
function requireLocal(path: unknown, name: string): string {
  if (typeof path !== 'string' || !path.startsWith('/') || /^\/[/\\]/.test(path)) {
    throw new PerkeepError('discover', `${name} is not origin-relative`);
  }
  return path;
}

export class PerkeepClient {
  private constructor(
    readonly config: Discovery,
    private readonly fetch: typeof globalThis.fetch,
  ) {}

  /** The browser adds the owner's Basic credentials to same-origin requests. */
  static async discover(
    fetch: typeof globalThis.fetch = globalThis.fetch.bind(globalThis),
  ): Promise<PerkeepClient> {
    const response = await fetch('/?camli.mode=config', {
      headers: { Accept: 'text/x-camli-configuration' },
    });
    if (!response.ok) {
      throw new PerkeepError('discover', response.statusText, response.status);
    }
    const config = (await response.json()) as Discovery;
    requireLocal(config.blobRoot, 'blobRoot');
    requireLocal(config.searchRoot, 'searchRoot');
    requireLocal(config.uiRoot, 'uiRoot');
    requireLocal(config.uploadHelper, 'uploadHelper');
    requireLocal(config.signing?.signHandler, 'signHandler');
    return new PerkeepClient(config, fetch);
  }

  private async request(
    operation: string,
    url: string,
    init?: RequestInit,
  ): Promise<Response> {
    const response = await this.fetch(url, init);
    if (!response.ok) {
      const detail = (await response.text()).slice(0, 500);
      throw new PerkeepError(operation, detail, response.status);
    }
    return response;
  }

  private searchUrl(endpoint: string): string {
    return `${this.config.searchRoot}camli/search/${endpoint}`;
  }

  async query(query: SearchQuery): Promise<SearchPage> {
    const response = await this.request('query', this.searchUrl('query'), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(query),
    });
    const body = (await response.json()) as {
      blobs: { blob: string }[] | null;
      description?: { meta: Meta };
      continue?: string;
    };
    return {
      refs: (body.blobs ?? []).map((hit) => hit.blob),
      meta: body.description?.meta ?? {},
      next: body.continue,
    };
  }

  /** Every page of a query, in order. Stop iterating to stop fetching. */
  async *pages(query: SearchQuery): AsyncGenerator<SearchPage> {
    let next = query.continue;
    do {
      const page = await this.query({ ...query, continue: next });
      yield page;
      next = page.next;
    } while (next);
  }

  /** `at` shows the record as it was at that time. */
  async describe(ref: string, options: SearchQuery['describe'] = {}): Promise<Meta> {
    const response = await this.request('describe', this.searchUrl('describe'), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ blobref: ref, ...options }),
    });
    return ((await response.json()) as { meta: Meta }).meta;
  }

  async claims(permanode: string): Promise<Claim[]> {
    const params = new URLSearchParams({ permanode });
    const response = await this.request('claims', this.searchUrl(`claims?${params}`));
    return ((await response.json()) as { claims: Claim[] | null }).claims ?? [];
  }

  /** The text of a schema blob. */
  async schema(ref: string): Promise<string> {
    const url = `${this.config.blobRoot}camli/${encodeURIComponent(ref)}`;
    return (await this.request('blob', url)).text();
  }

  /** A file's bytes, or only the first `length` of them. */
  async bytes(url: string, length?: number): Promise<Uint8Array> {
    const init = length ? { headers: { Range: `bytes=0-${length - 1}` } } : undefined;
    const response = await this.request('download', url, init);
    return new Uint8Array(await response.arrayBuffer()).subarray(0, length);
  }

  /**
   * Stores a file through the upload helper, which splits it and writes its
   * file schema. Gives the schema's ref. The modtime part must precede the file.
   */
  async uploadFile(file: Blob, name: string, modtime: string): Promise<string> {
    const form = new FormData();
    form.append('modtime', modtime);
    form.append('ui-upload-file-helper-form', file, name);
    const response = await this.request('upload', this.config.uploadHelper, { method: 'POST', body: form });
    const body = (await response.json()) as { got?: { fileref?: unknown }[] | null };
    const ref = body.got?.[0]?.fileref;
    if (typeof ref !== 'string' || !isBlobRef(ref)) {
      throw new PerkeepError('upload', `${name} was not confirmed`);
    }
    return ref;
  }

  async uploadBlob(text: string): Promise<string> {
    const bytes = utf8ToBytes(text);
    const ref = blobRef(bytes);
    const form = new FormData();
    form.append(ref, new Blob([text]), ref);
    const response = await this.request('upload', `${this.config.blobRoot}camli/upload`, {
      method: 'POST',
      body: form,
    });
    const body = (await response.json()) as { received?: { blobRef: string }[] };
    if (!body.received?.some((blob) => blob.blobRef === ref)) {
      throw new PerkeepError('upload', `${ref} was not confirmed`);
    }
    return ref;
  }

  /** Perkeep signs with the owner's key. The signed text is the blob. */
  private async signAndUpload(schema: Record<string, string | number>): Promise<string> {
    const unsigned = {
      camliVersion: 1,
      camliSigner: this.config.signing.publicKeyBlobRef,
      ...schema,
    };
    const response = await this.request('sign', this.config.signing.signHandler, {
      method: 'POST',
      body: new URLSearchParams({ json: JSON.stringify(unsigned) }),
    });
    return this.uploadBlob(await response.text());
  }

  createPermanode(): Promise<string> {
    return this.signAndUpload({ camliType: 'permanode', random: crypto.randomUUID() });
  }

  /**
   * A del-attribute with no value removes every value. Perkeep reads an empty
   * value the same way, so that is refused: it must be asked for by leaving
   * the value out.
   */
  async claim(
    permanode: string,
    type: ClaimType,
    attribute: string,
    value?: string,
    date = new Date(),
  ): Promise<string> {
    if (type === 'del-attribute' ? value === '' : value === undefined) {
      throw new PerkeepError('claim', `${type} ${attribute} has no value`);
    }
    return this.signAndUpload({
      camliType: 'claim',
      claimDate: date.toISOString(),
      permaNode: permanode,
      claimType: type,
      attribute,
      ...(value === undefined ? {} : { value }),
    });
  }
}
