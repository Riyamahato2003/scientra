import { isLocalWorkflowRequest, localWorkflowOnly, requestBackend } from "../_lib/backend";

export const dynamic = "force-dynamic";

export async function GET(request: Request) {
  if (!isLocalWorkflowRequest(request)) return localWorkflowOnly();
  return requestBackend("/v1/workflow/runs");
}
