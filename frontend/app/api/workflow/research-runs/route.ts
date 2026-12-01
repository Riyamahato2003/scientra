import { isRecord, localError, readBoundedJson, requestBackend } from "../_lib/backend";

export async function POST(request: Request) {
  const parsed = await readBoundedJson(request);
  if (!parsed.ok) return localError(parsed.reason === "too_large" ? 413 : 400, "invalid_research_request", "The bounded research request is invalid or exceeds the local size limit.");
  const body = parsed.value;
  if (!isRecord(body) || typeof body.assignment_id !== "string" || !isRecord(body.limits)) {
    return localError(400, "invalid_research_request", "Choose an assignment and set the resource limits.");
  }
  const limits = body.limits;
  const bounds: Record<string, [number, number]> = {
    max_candidates: [1, 12],
    max_searches: [0, 20],
    max_source_fetches: [0, 25],
    max_model_attempts: [1, 12],
  };
  for (const [field, [minimum, maximum]] of Object.entries(bounds)) {
    const value = limits[field];
    if (typeof value !== "number" || !Number.isInteger(value) || value < minimum || value > maximum) {
      return localError(400, "invalid_research_limits", "Every resource limit must be an integer within the displayed range.");
    }
  }
  return requestBackend("/v1/workflow/research-runs", {
    method: "POST",
    body: JSON.stringify(body),
  });
}
