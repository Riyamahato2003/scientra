import { isRecord, localError, readBoundedBody, requestBackend } from "../_lib/backend";

export const dynamic = "force-dynamic";

const MAX_FILE_BYTES = 10 * 1024 * 1024;

export async function POST(request: Request) {
  const lengthHeader = request.headers.get("content-length");
  if (lengthHeader !== null) {
    const declaredLength = Number(lengthHeader);
    if (!Number.isFinite(declaredLength) || declaredLength < 1 || declaredLength > MAX_FILE_BYTES) {
      return localError(413, "workflow_upload_too_large", "The selected documents exceed the local upload limit.");
    }
  }
  if (request.headers.get("content-type") !== "application/pdf") {
    return localError(400, "unsupported_document_type", "Only PDF brochures are accepted in this local workflow.");
  }
  const encodedFilename = request.headers.get("x-filename");
  if (!encodedFilename || encodedFilename.length > 1000) {
    return localError(400, "invalid_document_name", "The uploaded document needs a valid filename.");
  }
  let filename: string;
  try {
    filename = decodeURIComponent(encodedFilename);
  } catch {
    return localError(400, "invalid_document_name", "The uploaded document filename is invalid.");
  }
  if (filename.length < 1 || filename.length > 255 || /[\u0000-\u001f\u007f/\\]/.test(filename) || !filename.toLowerCase().endsWith(".pdf")) {
    return localError(400, "invalid_document_name", "Only PDF filenames are accepted.");
  }

  const body = await readBoundedBody(request, MAX_FILE_BYTES);
  if (!body.ok && body.reason === "too_large") {
    return localError(413, "workflow_upload_too_large", "Each PDF must be 10 MiB or smaller.");
  }
  if (!body.ok) return localError(400, "invalid_document_upload", "The document upload could not be read.");
  const bytes = body.bytes;
  const prefix = new TextDecoder("latin1").decode(bytes.subarray(0, Math.min(1024, bytes.byteLength)));
  if (!prefix.includes("%PDF-")) {
    return localError(400, "invalid_document_upload", "The uploaded file does not have a PDF header.");
  }
  const upstreamBytes = new ArrayBuffer(bytes.byteLength);
  new Uint8Array(upstreamBytes).set(bytes);

  const result = await requestBackend("/v1/workflow/documents", {
    method: "POST",
    headers: {
      "Content-Type": "application/pdf",
      "X-Filename": encodedFilename,
    },
    body: upstreamBytes,
  });
  if (!result.ok) return result;

  const payload: unknown = await result.clone().json().catch(() => null);
  if (!isRecord(payload) || typeof payload.document_id !== "string" || typeof payload.filename !== "string") {
    return localError(502, "invalid_workflow_response", "The local service returned an invalid document result.");
  }
  return result;
}
