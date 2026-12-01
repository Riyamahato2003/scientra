const TIMEOUT_MS = 30_000;

function backendBase(): URL | null {
  try {
    const base = new URL(process.env.BACKEND_URL ?? "http://127.0.0.1:8000");
    const loopbackHosts = new Set(["127.0.0.1", "localhost", "[::1]", "::1"]);
    if (!loopbackHosts.has(base.hostname) || !["http:", "https:"].includes(base.protocol)) {
      return null;
    }
    return base;
  } catch {
    return null;
  }
}

function errorCode(status: number): { code: string; message: string } {
  if (status === 400 || status === 422) {
    return { code: "invalid_workflow_request", message: "Review the form and try again." };
  }
  if (status === 401 || status === 403) {
    return { code: "workflow_not_authorized", message: "The local workflow is not authorized." };
  }
  if (status === 404) {
    return { code: "workflow_item_not_found", message: "That saved workflow item could not be found." };
  }
  if (status === 409) {
    return { code: "workflow_conflict", message: "This action is unavailable for the current run. Check its progress and try again." };
  }
  if (status === 413) {
    return { code: "workflow_upload_too_large", message: "The selected documents exceed the local upload limit." };
  }
  if (status === 503) {
    return { code: "workflow_unavailable", message: "The local research service is unavailable." };
  }
  return { code: "workflow_request_failed", message: "The local workflow request failed." };
}

export function localError(status: number, code: string, message: string) {
  return Response.json({ error: { code, message } }, {
    status,
    headers: { "Cache-Control": "no-store" },
  });
}

export async function requestBackend(
  path: string,
  init: RequestInit = {},
): Promise<Response> {
  const base = backendBase();
  const token = process.env.SCIENTRA_SHOWCASE_TOKEN;
  if (!base || !token) {
    return localError(
      503,
      "workflow_unavailable",
      "The local workflow service is not configured.",
    );
  }

  const target = new URL(path, base);
  const headers = new Headers(init.headers);
  headers.set("X-Showcase-Token", token);
  if (typeof init.body === "string") headers.set("Content-Type", "application/json");

  try {
    const response = await fetch(target, {
      ...init,
      headers,
      cache: "no-store",
      redirect: "manual",
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    if (response.status >= 300 && response.status < 400) {
      return localError(502, "invalid_workflow_response", "The local service returned an invalid response.");
    }
    if (!response.ok) {
      const error = errorCode(response.status);
      return localError(response.status, error.code, error.message);
    }

    const contentType = response.headers.get("content-type") ?? "";
    if (!contentType.includes("application/json")) {
      return localError(502, "invalid_workflow_response", "The local service returned an invalid response.");
    }
    const body: unknown = await response.json();
    return Response.json(body, {
      status: response.status,
      headers: { "Cache-Control": "no-store" },
    });
  } catch {
    return localError(503, "workflow_unavailable", "The local workflow service could not be reached.");
  }
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function isSafeId(value: string): boolean {
  return /^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$/.test(value);
}

export type BoundedBodyResult =
  | { ok: true; bytes: Uint8Array }
  | { ok: false; reason: "empty" | "too_large" | "invalid" };

export async function readBoundedBody(request: Request, maxBytes: number): Promise<BoundedBodyResult> {
  if (!request.body) return { ok: false, reason: "empty" };
  const reader = request.body.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if (!value) continue;
      size += value.byteLength;
      if (size > maxBytes) {
        await reader.cancel().catch(() => undefined);
        return { ok: false, reason: "too_large" };
      }
      chunks.push(value);
    }
  } catch {
    return { ok: false, reason: "invalid" };
  } finally {
    reader.releaseLock();
  }
  if (size === 0) return { ok: false, reason: "empty" };
  const bytes = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return { ok: true, bytes };
}

export async function readBoundedJson(request: Request, maxBytes = 256 * 1024): Promise<
  | { ok: true; value: unknown }
  | { ok: false; reason: "too_large" | "invalid" }
> {
  const result = await readBoundedBody(request, maxBytes);
  if (!result.ok) return { ok: false, reason: result.reason === "too_large" ? "too_large" : "invalid" };
  try {
    const text = new TextDecoder("utf-8", { fatal: true }).decode(result.bytes);
    return { ok: true, value: JSON.parse(text) as unknown };
  } catch {
    return { ok: false, reason: "invalid" };
  }
}

export function isInvestigationId(value: string): boolean {
  return /^investigation-[a-f0-9]{64}$/.test(value);
}

/** Restrict the local proxy to the browser's own loopback origin. */
export function isLocalWorkflowRequest(request: Request, mutation = false): boolean {
  const origin = request.headers.get("origin");
  const host = request.headers.get("host")?.toLowerCase();
  const site = request.headers.get("sec-fetch-site");
  if (!host || !/^(?:localhost|127\.0\.0\.1|\[::1\])(?::\d{1,5})?$/.test(host)) {
    return false;
  }
  if (site && site !== "same-origin" && (mutation || site !== "none")) return false;
  if (!origin) return !mutation;
  try {
    const parsed = new URL(origin);
    return parsed.host === host && parsed.origin === origin &&
      (parsed.protocol === "http:" || parsed.protocol === "https:");
  } catch {
    return false;
  }
}

export function localWorkflowOnly() {
  return localError(403, "invalid_workflow_origin", "Open the workflow on its own loopback origin.");
}
