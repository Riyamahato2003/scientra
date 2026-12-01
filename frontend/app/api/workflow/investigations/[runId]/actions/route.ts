import {
  isInvestigationId,
  isLocalWorkflowRequest,
  isRecord,
  localError,
  localWorkflowOnly,
  readBoundedJson,
  requestBackend,
} from "../../../_lib/backend";

const actions = new Set(["interpret", "research", "cancel", "resume"]);

export async function POST(
  request: Request,
  { params }: { params: Promise<{ runId: string }> },
) {
  if (!isLocalWorkflowRequest(request, true)) return localWorkflowOnly();
  const { runId } = await params;
  if (!isInvestigationId(runId)) {
    return localError(400, "invalid_investigation_id", "The investigation identifier is invalid.");
  }

  const parsed = await readBoundedJson(request, 4096);
  if (!parsed.ok) {
    return localError(parsed.reason === "too_large" ? 413 : 400, "invalid_investigation_action", "The action is invalid.");
  }
  const body = parsed.value;
  if (!isRecord(body) || typeof body.action !== "string" || !actions.has(body.action) ||
    (body.assignment_index !== undefined && (body.action !== "research" ||
      typeof body.assignment_index !== "number" || !Number.isInteger(body.assignment_index) ||
      body.assignment_index < 0 || body.assignment_index >= 20))) {
    return localError(400, "invalid_investigation_action", "The action or assignment selection is invalid.");
  }
  return requestBackend(`/v1/workflow/investigations/${runId}/actions`, {
    method: "POST",
    body: JSON.stringify({ action: body.action, assignment_index: body.assignment_index }),
  });
}
