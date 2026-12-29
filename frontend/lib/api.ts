import type {
  AuthSession,
  AgentRun,
  AgentRequest,
  Resource,
} from "@/lib/types";

export const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8010/api/v1";

type ApiErrorBody = { detail?: string | Array<{ msg?: string }> };

export class ApiError extends Error {
  constructor(message: string, public readonly status: number) {
    super(message);
    this.name = "ApiError";
  }
}

export async function requestResponse(path: string, init?: RequestInit): Promise<Response> {
  const isFormData = init?.body instanceof FormData;
  const auth = typeof window === "undefined" ? null : window.localStorage.getItem("learnflow.auth");
  let token: string | null = null;
  if (auth) {
    try { token = (JSON.parse(auth) as AuthSession).access_token; } catch { token = null; }
  }
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      Accept: "application/json",
      ...(init?.body && !isFormData ? { "Content-Type": "application/json" } : {}),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...init?.headers,
    },
  });
  if (!response.ok) {
    let body: ApiErrorBody = {};
    try {
      body = (await response.json()) as ApiErrorBody;
    } catch {
      // The status text remains a useful fallback for non-JSON failures.
    }
    const detail = typeof body.detail === "string" ? body.detail
      : Array.isArray(body.detail) ? body.detail.map((item) => item.msg ?? "参数不正确").join("；") : undefined;
    throw new ApiError(detail ?? `${response.status} ${response.statusText}`, response.status);
  }
  return response;
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await requestResponse(path, init);
  return response.json() as Promise<T>;
}

export const api = {
  resources() {
    return request<Resource[]>("/resources?completed_only=true&limit=100");
  },
  runAgent(payload: AgentRequest, requestId: string, signal?: AbortSignal) {
    return request<AgentRun>("/agent/runs", {
      method: "POST", body: JSON.stringify(payload),
      headers: { "Idempotency-Key": requestId }, signal,
    });
  },
  register(payload: { email: string; password: string; display_name: string }) {
    return request<AuthSession>("/auth/register", { method: "POST", body: JSON.stringify(payload) });
  },
  login(payload: { email: string; password: string }) {
    return request<AuthSession>("/auth/login", { method: "POST", body: JSON.stringify(payload) });
  },
  uploadPdf(file: File, payload: { paperId?: string; folder?: string; user_id?: string; display_name: string; title: string }) {
    const form = new FormData();
    form.append("file", file);
    if (payload.paperId) form.append("paper_id", payload.paperId);
    if (payload.folder) form.append("folder", payload.folder);
    form.append("display_name", payload.display_name);
    form.append("title", payload.title);
    if (payload.user_id) form.append("user_id", payload.user_id);
    return request<Resource>("/resources/pdf", { method: "POST", body: form });
  },
  retryResource(resourceId: string, userId: string) {
    return request<Resource>(`/resources/${resourceId}/retry`, {
      method: "POST",
      body: JSON.stringify({ user_id: userId }),
    });
  },
  resource(resourceId: string) {
    return request<Resource>(`/resources/${resourceId}`);
  },

};
