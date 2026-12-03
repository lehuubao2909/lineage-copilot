// JSON client for the FastAPI endpoints in web_app.py. Throws ApiError with the server's message.

export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

async function call(path, options = {}) {
  let res;
  try {
    res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...options });
  } catch {
    throw new ApiError(0, "The Lineage Copilot server is not reachable. Is `lineage-copilot ui` still running?");
  }
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    let detail = body.detail;
    if (Array.isArray(detail)) detail = detail.map((d) => d.msg).join("; "); // pydantic validation list
    throw new ApiError(res.status, detail || `Request failed (${res.status})`);
  }
  return body;
}

const q = (params) => new URLSearchParams(params).toString();

export const api = {
  meta: () => call("/api/meta"),
  resolve: (text, limit = 8) => call(`/api/resolve?${q({ text, limit })}`),
  impact: (ref) => call(`/api/impact?${q({ ref })}`),
  rootCause: (ref) => call(`/api/root-cause?${q({ ref })}`),
  examples: () => call("/api/examples"),
  prImpact: (diff) => call("/api/pr-impact", { method: "POST", body: JSON.stringify({ diff }) }),
  ask: (question, offline) => call("/api/ask", { method: "POST", body: JSON.stringify({ question, offline }) }),
};
