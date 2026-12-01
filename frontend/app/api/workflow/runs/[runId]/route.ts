import { isLocalWorkflowRequest, isSafeId, localError, localWorkflowOnly, requestBackend } from "../../_lib/backend";

export const dynamic = "force-dynamic";

export async function GET(
  request: Request,
  context: { params: Promise<{ runId: string }> },
) {
  if (!isLocalWorkflowRequest(request)) return localWorkflowOnly();
  const { runId } = await context.params;
  if (!isSafeId(runId)) {
    return localError(400, "invalid_run_id", "The saved run identifier is invalid.");
  }
  return requestBackend(`/v1/workflow/runs/${encodeURIComponent(runId)}`);
}
