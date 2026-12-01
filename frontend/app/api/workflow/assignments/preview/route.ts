import { isRecord, localError, readBoundedJson, requestBackend } from "../../_lib/backend";

export async function POST(request: Request) {
  const parsed = await readBoundedJson(request);
  if (!parsed.ok) return localError(parsed.reason === "too_large" ? 413 : 400, "invalid_assignment_request", "The assignment request is invalid or exceeds the local size limit.");
  const body = parsed.value;
  if (!isRecord(body) || !Array.isArray(body.document_ids) || body.document_ids.length < 1 || body.document_ids.length > 3) {
    return localError(400, "invalid_assignment_request", "Select one to three uploaded documents.");
  }
  if (!Array.isArray(body.document_ids) || body.document_ids.some((item) => typeof item !== "string" || item.length > 120)) {
    return localError(400, "invalid_assignment_request", "The selected document identifiers are invalid.");
  }
  if (!isRecord(body.product)) {
    return localError(400, "invalid_assignment_request", "Add the reviewed product profile fields first.");
  }
  const product = body.product;
  const productBounds: Record<string, number> = { manufacturer: 120, family: 200, category: 160 };
  for (const [field, maximum] of Object.entries(productBounds)) {
    if (typeof product[field] !== "string" || product[field].trim().length < 1 || product[field].length > maximum) {
      return localError(400, "invalid_assignment_request", "Manufacturer, product family, and category are required.");
    }
  }
  if (!Array.isArray(body.claims) || body.claims.length > 50) {
    return localError(400, "invalid_assignment_request", "Add no more than fifty document-backed product claims.");
  }
  const allowedKinds = new Set(["capability", "method", "application", "material", "experiment"]);
  const allowedStatuses = new Set(["documented", "optional", "unknown", "excluded", "disputed"]);
  for (const item of body.claims) {
    if (!isRecord(item) || typeof item.document_id !== "string" || !body.document_ids.includes(item.document_id)) {
      return localError(400, "invalid_assignment_request", "Every claim must refer to one of the selected documents.");
    }
    if (typeof item.kind !== "string" || !allowedKinds.has(item.kind) || typeof item.status !== "string" || !allowedStatuses.has(item.status)) {
      return localError(400, "invalid_assignment_request", "Each claim needs a supported kind and evidence status.");
    }
    for (const field of ["term", "field", "exact_quote", "locator"]) {
      const value = item[field];
      const tooShortQuote = field === "exact_quote" && typeof value === "string" && value.trim().length < 12;
      if (typeof value !== "string" || value.trim().length < 1 || value.length > (field === "exact_quote" ? 2000 : 500) || tooShortQuote) {
        return localError(400, "invalid_assignment_request", "Each claim needs a bounded term, field, exact quote, and locator.");
      }
    }
    if (typeof item.page_number !== "number" || !Number.isInteger(item.page_number) || item.page_number < 1) {
      return localError(400, "invalid_assignment_request", "Each claim needs a valid source page number.");
    }
    if (item.configuration_dependency != null && typeof item.configuration_dependency !== "string") {
      return localError(400, "invalid_assignment_request", "Configuration dependencies must be text or blank.");
    }
  }
  return requestBackend("/v1/workflow/assignments/preview", {
    method: "POST",
    body: JSON.stringify(body),
  });
}
