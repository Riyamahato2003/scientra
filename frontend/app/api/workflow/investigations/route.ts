import {
  isLocalWorkflowRequest,
  isRecord,
  localError,
  localWorkflowOnly,
  readBoundedJson,
  requestBackend,
} from "../_lib/backend";

const bounds = {
  max_candidates: [1, 12],
  max_model_attempts: [2, 40],
  max_searches: [0, 20],
  max_source_fetches: [0, 25],
} as const;

export async function POST(request: Request) {
  if (!isLocalWorkflowRequest(request, true)) return localWorkflowOnly();
  const parsed = await readBoundedJson(request, 16_384);
  if (!parsed.ok) {
    return localError(
      parsed.reason === "too_large" ? 413 : 400,
      "invalid_investigation_request",
      "Select public brochure files and check the investigation limits.",
    );
  }

  const body = parsed.value;
  if (!isRecord(body) || !Array.isArray(body.document_ids) ||
    body.document_ids.length < 1 || body.document_ids.length > 5 ||
    !body.document_ids.every((id) => typeof id === "string" && /^[a-f0-9]{64}$/.test(id)) ||
    new Set(body.document_ids).size !== body.document_ids.length) {
    return localError(400, "invalid_investigation_documents", "Select one to five different public brochures.");
  }

  const attemptNonce = body.attempt_nonce;
  if (attemptNonce !== undefined &&
    (typeof attemptNonce !== "string" || !/^[A-Fa-f0-9-]{16,64}$/.test(attemptNonce))) {
    return localError(400, "invalid_attempt_nonce", "The new-attempt identifier is invalid.");
  }

  const limits = body.limits;
  if (limits !== undefined && (!isRecord(limits) || Object.entries(limits).some(([field, value]) => {
    const range = bounds[field as keyof typeof bounds];
    return !range || typeof value !== "number" || !Number.isInteger(value) ||
      value < range[0] || value > range[1];
  }))) {
    return localError(400, "invalid_investigation_limits", "Enter whole numbers within the displayed limits.");
  }

  return requestBackend("/v1/workflow/investigations", {
    method: "POST",
    body: JSON.stringify({
      document_ids: body.document_ids,
      limits,
      ...(attemptNonce === undefined ? {} : { attempt_nonce: attemptNonce }),
    }),
  });
}
