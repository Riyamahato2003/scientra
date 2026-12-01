import { isSafeId, localError, requestBackend } from "../../_lib/backend";

export const dynamic = "force-dynamic";

export async function GET(
  _request: Request,
  context: { params: Promise<{ documentId: string }> },
) {
  const { documentId } = await context.params;
  if (!isSafeId(documentId)) {
    return localError(400, "invalid_document_id", "The document identifier is invalid.");
  }
  return requestBackend(`/v1/workflow/documents/${encodeURIComponent(documentId)}`);
}
